"""
backup/archive.py
==================
Backup COMPLETO in un solo file .zip, e relativo ripristino. Usato sia
dalla pagina Backup (backup/routes.py) sia dal comando `flask backup`
(cli.py), pensato per i backup programmati.

Perché uno zip e non più il solo file del database: il database
contiene utenti, cataloghi, viaggi e valigie, ma NON i file che vivono
accanto a lui nella cartella dati —

    item-photos/         le foto degli oggetti e dei modelli
    cover-uploads/       le copertine dei viaggi caricate a mano
    catalogo_base.json   il catalogo di base personalizzato dall'admin

Prima un "backup completo" li lasciava fuori: dopo un ripristino su una
macchina nuova le foto erano perse, senza che nulla lo avesse detto.

Il database dentro lo zip NON è una copia del file così com'è: è
un'istantanea presa con l'API di backup di SQLite, l'unico modo di
ottenere una copia coerente mentre l'app sta scrivendo (in modalità WAL
una parte dei dati recenti vive in un file separato, e una semplice
copia del .db può risultare incompleta o, nel caso peggiore, corrotta).
"""

import json
import re
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

DB_MEMBER = "valigia.db"
MANIFEST_MEMBER = "MANIFEST.json"
CATALOG_MEMBER = "catalogo_base.json"
MEDIA_DIRS = ("item-photos", "cover-uploads")

# Un file dentro una cartella di foto: solo un nome semplice, mai un
# percorso (niente "/", "..", nomi nascosti). Tutto ciò che in uno zip
# caricato non corrisponde a queste forme viene ignorato — un archivio
# costruito ad arte non può far scrivere file fuori dalla cartella dati.
_SAFE_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}$")

# Tetto ai dati ESTRATTI da uno zip caricato: un archivio piccolo può
# dichiarare contenuti enormi e riempire il disco.
MAX_EXTRACTED_BYTES = 8 * 1024 * 1024 * 1024


class BackupError(Exception):
    """Errore con un messaggio già adatto ad essere mostrato all'utente."""


def snapshot_database(db_path: Path, target_path: Path) -> None:
    """Scrive in `target_path` un'istantanea coerente del database `db_path` (API di backup di SQLite)."""
    source = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        target = sqlite3.connect(target_path)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def looks_like_valigia_db(path: Path) -> bool:
    """Controllo minimo di validità: è un SQLite reale, integro, e ha una tabella 'users'."""
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='users'"
            ).fetchone()
            if row is None:
                return False
            return conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def write_backup_archive(fileobj, db_path: Path, data_dir: Path, app_version: str = "") -> dict:
    """
    Scrive lo zip del backup completo dentro `fileobj` (un file aperto in
    scrittura binaria) e restituisce il contenuto del manifesto.
    """
    counts = {name: 0 for name in MEDIA_DIRS}
    with tempfile.TemporaryDirectory(dir=db_path.parent, prefix="_backup_") as tmp:
        snapshot_path = Path(tmp) / DB_MEMBER
        snapshot_database(db_path, snapshot_path)

        with zipfile.ZipFile(fileobj, "w", allowZip64=True) as archive:
            archive.write(snapshot_path, DB_MEMBER, compress_type=zipfile.ZIP_DEFLATED)

            for dir_name in MEDIA_DIRS:
                folder = data_dir / dir_name
                if not folder.is_dir():
                    continue
                for f in sorted(folder.iterdir()):
                    if f.is_file() and _SAFE_FILE_NAME.match(f.name):
                        # Le immagini sono già compresse: ricomprimerle
                        # costa tempo e non fa guadagnare spazio.
                        archive.write(f, f"{dir_name}/{f.name}", compress_type=zipfile.ZIP_STORED)
                        counts[dir_name] += 1

            catalog = data_dir / CATALOG_MEMBER
            if catalog.is_file():
                archive.write(catalog, CATALOG_MEMBER, compress_type=zipfile.ZIP_DEFLATED)

            manifest = {
                "applicazione": "Valigia",
                "versione_app": app_version,
                "creato_il": datetime.now().isoformat(timespec="seconds"),
                "contenuto": {
                    "database": DB_MEMBER,
                    "foto_oggetti": counts["item-photos"],
                    "copertine_caricate": counts["cover-uploads"],
                    "catalogo_base_personalizzato": catalog.is_file(),
                },
            }
            archive.writestr(MANIFEST_MEMBER, json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest


def create_backup_file(target_dir: Path, db_path: Path, data_dir: Path, app_version: str = "") -> Path:
    """
    Crea `valigia-backup-<data>-<ora>.zip` dentro `target_dir` e ne
    restituisce il percorso. Scrive prima su un file provvisorio e lo
    rinomina solo a lavoro finito: nella cartella dei backup non resta
    mai un archivio a metà scambiabile per uno buono.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    final_path = target_dir / f"valigia-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
    partial_path = final_path.with_suffix(".zip.parziale")
    try:
        with open(partial_path, "wb") as f:
            write_backup_archive(f, db_path, data_dir, app_version)
        partial_path.replace(final_path)
    finally:
        partial_path.unlink(missing_ok=True)
    return final_path


def extract_backup_archive(zip_path: Path, staging_dir: Path) -> dict:
    """
    Estrae in `staging_dir` SOLO ciò che un backup di Valigia può
    contenere (database, foto, copertine, catalogo di base), ignorando
    qualunque altra voce. Restituisce cosa ha trovato:

        {"db": Path, "media": {"item-photos": Path|None, ...}, "catalog": Path|None}

    Solleva BackupError se l'archivio non contiene un database valido.
    """
    found = {"db": None, "media": {name: None for name in MEDIA_DIRS}, "catalog": None}
    extracted_bytes = 0

    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise BackupError("Il file caricato non è un archivio .zip leggibile.")

    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = info.filename

            if name in (DB_MEMBER, CATALOG_MEMBER):
                target = staging_dir / name
            else:
                folder, _, file_name = name.partition("/")
                if folder not in MEDIA_DIRS or not _SAFE_FILE_NAME.match(file_name):
                    continue  # voce sconosciuta o con un percorso sospetto: ignorata
                (staging_dir / folder).mkdir(exist_ok=True)
                target = staging_dir / folder / file_name
                found["media"][folder] = staging_dir / folder

            extracted_bytes += info.file_size
            if extracted_bytes > MAX_EXTRACTED_BYTES:
                raise BackupError("L'archivio contiene troppi dati per essere un backup di Valigia.")

            with archive.open(info) as source, open(target, "wb") as dest:
                shutil.copyfileobj(source, dest)

            if name == DB_MEMBER:
                found["db"] = target
            elif name == CATALOG_MEMBER:
                found["catalog"] = target

    if found["db"] is None:
        raise BackupError(f"L'archivio non contiene il database ({DB_MEMBER}): non è un backup di Valigia.")
    if not looks_like_valigia_db(found["db"]):
        raise BackupError("Il database dentro l'archivio non è valido o è danneggiato.")
    return found
