"""
backup/routes.py
=================
Esportazione e ripristino di TUTTI i dati dell'installazione. Riservato
all'amministratore.

Il backup completo è un file .zip (vedi backup/archive.py) con dentro
il database — utenti, cataloghi, viaggi, valigie — e i file che vivono
accanto a lui nella cartella dati: foto degli oggetti, copertine
caricate a mano, catalogo di base personalizzato. Resta disponibile
anche l'esportazione del solo database (.db), e il ripristino accetta
entrambi i formati (compresi i .db esportati dalle versioni precedenti).

Il ripristino sostituisce il file del database mentre l'app è in
esecuzione: per un'app a singolo processo va bene così, ma se il
container gira con più worker (vedi entrypoint.sh, --workers 2) i worker
diversi da quello che ha eseguito il ripristino potrebbero continuare a
usare connessioni già aperte verso il vecchio file finché non vengono
riavviati. Per questo, dopo un ripristino, in interfaccia consigliamo
esplicitamente `docker compose restart`.
"""

import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from flask import (
    Blueprint, render_template, redirect, url_for, flash, request,
    send_file, current_app,
)
from flask_login import login_required

from app.extensions import db
from app.access import admin_required
from app.config import DATA_DIR
from app.utils import db_file_path
from app.backup.archive import (
    BackupError, MEDIA_DIRS, CATALOG_MEMBER, write_backup_archive, snapshot_database,
    extract_backup_archive, looks_like_valigia_db,
)

backup_bp = Blueprint("backup", __name__, url_prefix="/backup", template_folder="../templates/backup")


def _safety_backups_dir() -> Path:
    """Cartella dove vengono conservate le copie di sicurezza automatiche (prima di un ripristino o di un aggiornamento dello schema)."""
    db_path = db_file_path()
    backups_dir = (db_path.parent if db_path else Path(".")) / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    return backups_dir


def _folder_stats(folder: Path) -> dict:
    files = [f for f in folder.iterdir() if f.is_file()] if folder.is_dir() else []
    return {"count": len(files), "size_mb": round(sum(f.stat().st_size for f in files) / (1024 * 1024), 1)}


@backup_bp.route("/")
@login_required
@admin_required
def index():
    db_path = db_file_path()
    size_mb = round(db_path.stat().st_size / (1024 * 1024), 2) if db_path and db_path.exists() else None

    safety_backups = []
    if db_path:
        backups_dir = _safety_backups_dir()
        candidates = list(backups_dir.glob("valigia-*.db")) + list(backups_dir.glob("valigia-backup-*.zip"))
        for f in sorted(candidates, key=lambda f: f.stat().st_mtime, reverse=True)[:15]:
            safety_backups.append({
                "name": f.name,
                "size_mb": round(f.stat().st_size / (1024 * 1024), 2),
                "created": datetime.fromtimestamp(f.stat().st_mtime),
            })

    return render_template(
        "backup/index.html",
        db_available=db_path is not None,
        size_mb=size_mb,
        photos=_folder_stats(DATA_DIR / "item-photos"),
        covers=_folder_stats(DATA_DIR / "cover-uploads"),
        safety_backups=safety_backups,
    )


@backup_bp.route("/esporta", methods=["POST"])
@login_required
@admin_required
def export_backup():
    db_path = db_file_path()
    if db_path is None or not db_path.exists():
        flash("Nessun database su file da esportare in questo ambiente.", "error")
        return redirect(url_for("backup.index"))

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    only_db = request.form.get("formato") == "db"

    # Il file viene preparato in un file temporaneo "anonimo" (già
    # rimosso dal disco: sparisce da solo appena finito l'invio) nella
    # cartella dei backup, cioè sullo stesso disco dei dati — non in
    # memoria, perché con le foto può pesare centinaia di MB.
    tmp = tempfile.TemporaryFile(dir=_safety_backups_dir())
    try:
        if only_db:
            # Anche il solo database è un'ISTANTANEA coerente (API di
            # backup di SQLite), non il file così com'è mentre l'app ci
            # sta scrivendo.
            with tempfile.TemporaryDirectory(dir=_safety_backups_dir(), prefix="_export_") as work:
                snapshot_path = Path(work) / "valigia.db"
                snapshot_database(db_path, snapshot_path)
                with open(snapshot_path, "rb") as f:
                    shutil.copyfileobj(f, tmp)
            download_name, mimetype = f"valigia-backup-{timestamp}.db", "application/octet-stream"
        else:
            write_backup_archive(tmp, db_path, DATA_DIR, current_app.config.get("APP_VERSION", ""))
            download_name, mimetype = f"valigia-backup-{timestamp}.zip", "application/zip"
    except Exception:
        tmp.close()
        current_app.logger.exception("Esportazione del backup non riuscita.")
        flash("Non è stato possibile preparare il backup: controlla i log del server.", "error")
        return redirect(url_for("backup.index"))

    tmp.seek(0)
    return send_file(tmp, as_attachment=True, download_name=download_name, mimetype=mimetype)


@backup_bp.route("/ripristina", methods=["POST"])
@login_required
@admin_required
def restore_backup():
    db_path = db_file_path()
    if db_path is None:
        flash("Nessun database su file in questo ambiente: impossibile ripristinare.", "error")
        return redirect(url_for("backup.index"))

    uploaded = request.files.get("backup_file")
    if not uploaded or not uploaded.filename:
        flash("Seleziona un file di backup (.zip o .db) da ripristinare.", "error")
        return redirect(url_for("backup.index"))

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    # Tutto il lavoro preparatorio avviene in una cartella a parte: i
    # dati attuali non vengono toccati finché il file caricato non è
    # stato estratto e riconosciuto come valido.
    staging = Path(tempfile.mkdtemp(dir=db_path.parent, prefix="_ripristino_"))
    try:
        upload_path = staging / "caricato"
        uploaded.save(upload_path)

        media, catalog, is_archive = {}, None, zipfile.is_zipfile(upload_path)
        if is_archive:
            extract_dir = staging / "estratto"
            extract_dir.mkdir()
            try:
                found = extract_backup_archive(upload_path, extract_dir)
            except BackupError as e:
                flash(f"{e} Ripristino annullato: i dati attuali non sono stati toccati.", "error")
                return redirect(url_for("backup.index"))
            new_db, media, catalog = found["db"], found["media"], found["catalog"]
        else:
            new_db = upload_path
            if not looks_like_valigia_db(new_db):
                flash(
                    "Il file caricato non sembra un database di Valigia valido "
                    "(manca la tabella 'users' attesa, o il file è danneggiato). Ripristino annullato.", "error",
                )
                return redirect(url_for("backup.index"))

        # Copia di sicurezza del database ATTUALE prima di sovrascriverlo
        # (istantanea coerente, comprensiva dei dati ancora nel file
        # -wal), così un ripristino sbagliato è comunque recuperabile.
        if db_path.exists():
            snapshot_database(db_path, _safety_backups_dir() / f"valigia-{stamp}-prima-del-ripristino.db")

        # Nessuna connessione deve restare aperta mentre sostituiamo il
        # file sotto di loro.
        db.session.remove()
        db.engine.dispose()

        shutil.move(str(new_db), str(db_path))

        # Rimuove eventuali file -wal/-shm residui del database PRECEDENTE:
        # appartengono ai dati di prima e, se lasciati lì, SQLite potrebbe
        # provare a riapplicarli al file appena ripristinato, corrompendolo.
        for suffix in ("-wal", "-shm"):
            (db_path.parent / (db_path.name + suffix)).unlink(missing_ok=True)

        if is_archive:
            # Un backup completo porta con sé le SUE foto: quelle attuali
            # appartengono ai dati che stiamo sostituendo (gli stessi
            # numeri di oggetto indicherebbero cose diverse). Non vengono
            # cancellate: si spostano accanto alla copia di sicurezza.
            set_aside = _safety_backups_dir() / f"valigia-{stamp}-prima-del-ripristino-file"
            for dir_name in MEDIA_DIRS:
                current = DATA_DIR / dir_name
                if current.is_dir() and any(current.iterdir()):
                    set_aside.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(current), str(set_aside / dir_name))
                elif current.is_dir():
                    current.rmdir()
                if media.get(dir_name) is not None:
                    shutil.move(str(media[dir_name]), str(current))

            current_catalog = DATA_DIR / CATALOG_MEMBER
            if current_catalog.is_file():
                set_aside.mkdir(parents=True, exist_ok=True)
                shutil.move(str(current_catalog), str(set_aside / CATALOG_MEMBER))
            if catalog is not None:
                shutil.move(str(catalog), str(current_catalog))
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    # Un backup fatto con una versione precedente dell'app ha uno schema
    # più vecchio: lo si aggiorna SUBITO (stesse migrazioni dell'avvio),
    # invece di lasciare l'app in errore fino al prossimo riavvio.
    schema_ok = True
    try:
        db.create_all()
        from app.migrations import run_migrations
        run_migrations(current_app)
    except Exception:
        schema_ok = False
        db.session.rollback()
        current_app.logger.exception("Aggiornamento dello schema dopo il ripristino non riuscito.")

    cosa = "Backup completo ripristinato (database, foto e copertine)." if is_archive else (
        "Database ripristinato. Foto e copertine non erano nel file caricato: sono rimaste quelle attuali."
    )
    flash(
        f"{cosa} Per sicurezza, riavvia il container (docker compose restart) così tutti i "
        "processi ripartono puliti con i dati appena ripristinati.", "success",
    )
    if not schema_ok:
        flash(
            "Attenzione: non è stato possibile aggiornare subito la struttura del database "
            "ripristinato. Riavvia il container: l'aggiornamento viene ritentato all'avvio.", "error",
        )
    return redirect(url_for("backup.index"))
