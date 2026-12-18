"""
app/catalog/photos.py
=====================
Foto degli oggetti e dei modelli: dove stanno, come si salvano, chi le
può vedere (v3.29.0, prima sparse in catalog/routes.py tra una vista e
l'altra).

Ogni foto è un file in data/item-photos chiamato col suo "prefisso":
`item_<id>` per un oggetto, `variant_<id>` per un modello, con
l'estensione originale. Il campo `has_photo` sul modello dice se c'è,
così un elenco non deve guardare il disco riga per riga.
"""

from __future__ import annotations

from flask import request, send_file
from flask_login import current_user

from app.extensions import db
from app.models import Trip

_ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "webp", "heic"}
MAX_PHOTO_BYTES = 10 * 1024 * 1024


def item_prefix(item) -> str:
    return f"item_{item.id}"


def variant_prefix(variant) -> str:
    return f"variant_{variant.id}"


def photos_dir():
    from app.config import DATA_DIR
    d = DATA_DIR / "item-photos"
    d.mkdir(parents=True, exist_ok=True)
    return d


def existing_photo_path(prefix: str):
    """Il file già salvato per questo prefisso, qualunque sia l'estensione (o None)."""
    for f in photos_dir().glob(f"{prefix}.*"):
        return f
    return None


def remove_photo(prefix: str) -> None:
    old = existing_photo_path(prefix)
    if old:
        old.unlink(missing_ok=True)


def check_upload(uploaded) -> str | None:
    """None se il file va bene, altrimenti il motivo (frase da mostrare)."""
    if not uploaded or not uploaded.filename:
        return "Seleziona una foto da caricare."
    ext = uploaded.filename.rsplit(".", 1)[-1].lower() if "." in uploaded.filename else ""
    if ext not in _ALLOWED_EXTENSIONS:
        return "Formato non supportato: usa JPG, PNG, WEBP o HEIC."
    uploaded.seek(0, 2)
    size = uploaded.tell()
    uploaded.seek(0)
    if size > MAX_PHOTO_BYTES:
        return "Foto troppo grande (massimo 10 MB)."
    return None


def _store_upload(uploaded, prefix: str) -> None:
    ext = uploaded.filename.rsplit(".", 1)[-1].lower()
    remove_photo(prefix)
    uploaded.save(photos_dir() / f"{prefix}.{ext}")


def _store_bytes(data: bytes, ext: str, prefix: str) -> None:
    remove_photo(prefix)
    (photos_dir() / f"{prefix}.{ext}").write_bytes(data)


def save_chosen_photo(file_storage, url: str, prefix: str) -> tuple[bool, str | None]:
    """
    Salva la foto scelta in un riquadro della pagina oggetto: un file dal
    telefono oppure l'indirizzo di una foto trovata online (la scarica il
    server, sempre e solo con photo_fetch.download_image). Ritorna
    (salvata, problema): (False, None) se non era stato scelto niente.
    """
    from app.photo_fetch import download_image, PhotoFetchError

    if file_storage is not None and file_storage.filename:
        problem = check_upload(file_storage)
        if problem:
            return False, problem
        _store_upload(file_storage, prefix)
        return True, None
    url = (url or "").strip()
    if url:
        try:
            data, ext = download_image(url)
        except PhotoFetchError as exc:
            return False, str(exc)
        _store_bytes(data, ext, prefix)
        return True, None
    return False, None


def can_view_photos_of(owner_id: int) -> bool:
    """
    Chi può vedere le foto del catalogo di `owner_id`: lui stesso, e chi
    condivide con lui almeno un viaggio (nella lista della spesa di un
    viaggio condiviso compaiono gli oggetti di tutti i collaboratori,
    foto comprese). Prima bastava essere loggati: cambiando il numero
    nell'indirizzo si vedevano le foto di chiunque (bug reale).
    """
    if owner_id == current_user.id:
        return True
    from app.models import TripShare

    mine = {t_id for (t_id,) in db.session.query(Trip.id).filter_by(owner_id=current_user.id)}
    mine |= {t_id for (t_id,) in db.session.query(TripShare.trip_id).filter_by(user_id=current_user.id)}
    theirs = {t_id for (t_id,) in db.session.query(Trip.id).filter_by(owner_id=owner_id)}
    theirs |= {t_id for (t_id,) in db.session.query(TripShare.trip_id).filter_by(user_id=owner_id)}
    return bool(mine & theirs)


def send_photo(path):
    """
    Invia una foto lasciando che il browser la tenga in cache privata per
    un giorno (non cambia quasi mai, e prima veniva richiesta di nuovo ad
    ogni pagina). Con ?mini=1 la versione piccola per gli elenchi (vedi
    app/thumbnails.py); se non si riesce a crearla, l'originale.
    """
    if request.args.get("mini"):
        from app.thumbnails import thumbnail_for, PHOTO_THUMB_PX
        path = thumbnail_for(path, PHOTO_THUMB_PX) or path

    response = send_file(path, max_age=86400)
    response.headers["Cache-Control"] = "private, max-age=86400"
    return response
