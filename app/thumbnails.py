"""
app/thumbnails.py
=================
Miniature di foto e copertine (v3.21.0).

Perché esiste: le foto degli oggetti si vedono quasi sempre in un
riquadro di 36 pixel, ma al browser arrivava il file originale del
telefono (anche diversi megabyte l'uno). Una lista con cinquanta oggetti
fotografati voleva dire scaricare e ridimensionare cinquanta foto intere:
bug reale segnalato ("noto molta lentezza"), soprattutto da telefono.

Come funziona: la miniatura viene creata alla PRIMA richiesta e messa in
`data/thumb-cache/`, poi riusata. Nessuna migrazione e nessun passaggio
da fare sulle foto già caricate.

  - Il nome del file contiene data di modifica e dimensione
    dell'originale: sostituire una foto rende da sola superata la
    vecchia miniatura, senza doverla cercare e cancellare in ogni punto
    in cui una foto viene cambiata.
  - `thumb-cache/` NON è tra le cartelle del backup
    (backup/archive.py::MEDIA_DIRS): si ricostruisce da sola, e la si
    può cancellare a mano in qualunque momento.
  - Se la miniatura non si riesce a creare (file rovinato, formato non
    leggibile) si torna all'originale: più lento, ma la foto si vede —
    come prima di questa versione.

Le miniature sono sempre JPEG: così anche le foto HEIC dell'iPhone, che
fuori da Safari non si vedevano affatto, hanno un'anteprima ovunque.
"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)

# Lato lungo, in pixel. Il riquadro di una foto è 36 px (fino a 3x sugli
# schermi dei telefoni); una copertina in elenco è larga al più quanto la
# scheda del viaggio.
PHOTO_THUMB_PX = 200
COVER_THUMB_PX = 900

# Oltre questo numero di pixel l'immagine non viene nemmeno aperta: una
# foto "bomba" (pochi KB che si espandono in gigabyte di memoria)
# bloccherebbe il container. 60 megapixel coprono qualunque telefono.
_MAX_SOURCE_PIXELS = 60_000_000

_heif_registered = False


def _register_heif() -> None:
    """Abilita la lettura dei file HEIC, se la libreria è installata (altrimenti quelle foto restano senza miniatura)."""
    global _heif_registered
    if _heif_registered:
        return
    _heif_registered = True
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except Exception:  # libreria assente o non caricabile su questa piattaforma
        log.info("pillow-heif non disponibile: le foto HEIC verranno servite senza miniatura.")


def cache_dir() -> Path:
    from app.config import DATA_DIR
    return DATA_DIR / "thumb-cache"


def thumbnail_for(source: Path, max_px: int) -> Path | None:
    """
    Ritorna il percorso della miniatura di `source` (lato lungo al più
    `max_px`), creandola se non c'è ancora. None se non è stato possibile:
    il chiamante serve allora l'originale.
    """
    try:
        stat = source.stat()
    except OSError:
        return None

    folder = cache_dir() / source.parent.name
    prefix = f"{source.stem}-{max_px}-"
    target = folder / f"{prefix}{stat.st_mtime_ns}-{stat.st_size}.jpg"
    if target.exists():
        return target

    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None
    _register_heif()

    tmp_name = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with Image.open(source) as img:
            if img.width * img.height > _MAX_SOURCE_PIXELS:
                log.warning("Miniatura non creata, immagine troppo grande: %s (%sx%s)", source.name, img.width, img.height)
                return None
            # Per i JPEG fa decodificare direttamente a risoluzione ridotta:
            # molto più veloce e con molta meno memoria su una foto da 12 MP.
            img.draft("RGB", (max_px * 2, max_px * 2))
            # Le foto del telefono sono spesso salvate "sdraiate" con
            # un'indicazione di rotazione: senza questo la miniatura
            # uscirebbe ruotata rispetto all'originale.
            img = ImageOps.exif_transpose(img)
            img.thumbnail((max_px, max_px), Image.LANCZOS)
            if img.mode in ("RGBA", "LA", "P"):
                # JPEG non ha trasparenza: sfondo bianco invece che nero.
                rgba = img.convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))
                flat.paste(rgba, mask=rgba.split()[-1])
                img = flat
            elif img.mode != "RGB":
                img = img.convert("RGB")

            # File temporaneo + rinomina: i due processi di gunicorn
            # possono ricevere la stessa richiesta insieme, e nessuno dei
            # due deve mai servire un file scritto a metà.
            fd, tmp_name = tempfile.mkstemp(dir=folder, suffix=".tmp")
            with os.fdopen(fd, "wb") as fh:
                img.save(fh, "JPEG", quality=82, optimize=True, progressive=True)
        os.replace(tmp_name, target)
        tmp_name = None
    except Exception as exc:  # file rovinato, formato non leggibile, disco pieno…
        log.warning("Miniatura non creata per %s: %s", source.name, exc)
        return None
    finally:
        if tmp_name:
            Path(tmp_name).unlink(missing_ok=True)

    # Le miniature di una versione precedente della stessa foto non
    # servono più a nessuno.
    for old in folder.glob(f"{prefix}*.jpg"):
        if old != target:
            old.unlink(missing_ok=True)
    return target
