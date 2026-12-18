"""
tests/test_thumbnails.py
========================
Miniature di foto e copertine (v3.21.0, vedi app/thumbnails.py).
"""

import io

from PIL import Image

from app.extensions import db
from app.models import Item, Trip, User
from tests.test_v3_19 import app, _login, _login_admin, _make_trip, _make_user, _new_item  # noqa: F401 (app è la fixture)


def _photo_bytes(size=(3000, 2000), fmt="JPEG", mode="RGB", color=(200, 30, 30), exif_orientation=None):
    img = Image.new(mode, size, color)
    buf = io.BytesIO()
    if exif_orientation:
        exif = Image.Exif()
        exif[0x0112] = exif_orientation
        img.save(buf, fmt, exif=exif)
    else:
        img.save(buf, fmt)
    return buf.getvalue()


def _upload_item_photo(client, item_id, data, filename="foto.jpg"):
    """La foto si sceglie nella pagina dell'oggetto e parte con "Salva oggetto" (v3.29.0)."""
    from tests.item_page import save_item_page
    return save_item_page(client, client.application, item_id, files={"photo_file": (io.BytesIO(data), filename)})


def _setup(app, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)
    client = app.test_client()
    _login_admin(client)
    return client


def test_la_miniatura_e_piccola_e_l_originale_resta_intatto(app, tmp_path, monkeypatch):
    client = _setup(app, tmp_path, monkeypatch)
    with app.app_context():
        item_id = _new_item(User.query.first(), "Scarponi").id
    original = _photo_bytes()
    _upload_item_photo(client, item_id, original)

    full = client.get(f"/catalogo/oggetti/{item_id}/foto")
    assert full.data == original

    mini = client.get(f"/catalogo/oggetti/{item_id}/foto?mini=1")
    assert mini.status_code == 200 and mini.mimetype == "image/jpeg"
    with Image.open(io.BytesIO(mini.data)) as img:
        assert max(img.size) == 200 and img.size == (200, 133)
    assert len(mini.data) < len(original) / 3

    # Creata una volta sola, fuori dalle cartelle che finiscono nel backup.
    cached = list((tmp_path / "thumb-cache" / "item-photos").glob("*.jpg"))
    assert len(cached) == 1
    client.get(f"/catalogo/oggetti/{item_id}/foto?mini=1")
    assert list((tmp_path / "thumb-cache" / "item-photos").glob("*.jpg")) == cached
    assert not list((tmp_path / "item-photos").glob("*thumb*"))


def test_sostituendo_la_foto_la_miniatura_cambia_e_la_vecchia_sparisce(app, tmp_path, monkeypatch):
    client = _setup(app, tmp_path, monkeypatch)
    with app.app_context():
        item_id = _new_item(User.query.first(), "Zaino").id
    _upload_item_photo(client, item_id, _photo_bytes(color=(200, 30, 30)))
    client.get(f"/catalogo/oggetti/{item_id}/foto?mini=1")
    _upload_item_photo(client, item_id, _photo_bytes(size=(1000, 1000), color=(20, 30, 220)))

    mini = client.get(f"/catalogo/oggetti/{item_id}/foto?mini=1")
    with Image.open(io.BytesIO(mini.data)) as img:
        assert img.size == (200, 200)
        r, g, b = img.convert("RGB").getpixel((100, 100))
        assert b > 150 and r < 80
    assert len(list((tmp_path / "thumb-cache" / "item-photos").glob("*.jpg"))) == 1


def test_la_miniatura_rispetta_la_rotazione_della_foto_del_telefono(app, tmp_path, monkeypatch):
    client = _setup(app, tmp_path, monkeypatch)
    with app.app_context():
        item_id = _new_item(User.query.first(), "Cappello").id
    # Orientamento 6: salvata "sdraiata", va mostrata in verticale.
    _upload_item_photo(client, item_id, _photo_bytes(size=(1200, 800), exif_orientation=6))
    mini = client.get(f"/catalogo/oggetti/{item_id}/foto?mini=1")
    with Image.open(io.BytesIO(mini.data)) as img:
        assert img.height > img.width


def test_png_trasparente_diventa_miniatura_con_sfondo_bianco(app, tmp_path, monkeypatch):
    client = _setup(app, tmp_path, monkeypatch)
    with app.app_context():
        item_id = _new_item(User.query.first(), "Occhiali").id
    _upload_item_photo(client, item_id, _photo_bytes(size=(600, 600), fmt="PNG", mode="RGBA", color=(0, 0, 0, 0)), "foto.png")
    mini = client.get(f"/catalogo/oggetti/{item_id}/foto?mini=1")
    assert mini.mimetype == "image/jpeg"
    with Image.open(io.BytesIO(mini.data)) as img:
        assert min(img.convert("RGB").getpixel((100, 100))) > 240


def test_un_file_che_non_e_un_immagine_viene_servito_com_era(app, tmp_path, monkeypatch):
    """Se la miniatura non si può creare, la foto si deve vedere comunque (come prima)."""
    client = _setup(app, tmp_path, monkeypatch)
    with app.app_context():
        item_id = _new_item(User.query.first(), "Borraccia").id
    rotto = b"questo non e' un jpeg"
    _upload_item_photo(client, item_id, rotto)
    resp = client.get(f"/catalogo/oggetti/{item_id}/foto?mini=1")
    assert resp.status_code == 200 and resp.data == rotto


def test_la_miniatura_non_aggira_il_controllo_su_chi_puo_vedere_la_foto(app, tmp_path, monkeypatch):
    client = _setup(app, tmp_path, monkeypatch)
    with app.app_context():
        item_id = _new_item(User.query.first(), "Diario").id
        _make_user("estraneo")
    _upload_item_photo(client, item_id, _photo_bytes(size=(400, 400)))
    client.get(f"/catalogo/oggetti/{item_id}/foto?mini=1")  # la miniatura ora esiste in cache

    altro = _login(app, "estraneo")
    assert altro.get(f"/catalogo/oggetti/{item_id}/foto?mini=1").status_code == 404


def test_le_pagine_chiedono_la_miniatura_e_lo_zoom_l_originale(app, tmp_path, monkeypatch):
    client = _setup(app, tmp_path, monkeypatch)
    with app.app_context():
        admin = User.query.first()
        item_id = _new_item(admin, "Maglione").id
    _upload_item_photo(client, item_id, _photo_bytes(size=(400, 400)))
    html = client.get("/catalogo/oggetti").data.decode("utf-8")
    # Con la versione della foto (?v=, v3.29.0): cambiandola cambia l'indirizzo.
    assert f'src="/catalogo/oggetti/{item_id}/foto?v=1&amp;mini=1"' in html
    assert f'data-full-src="/catalogo/oggetti/{item_id}/foto?v=1"' in html


def test_copertina_caricata_ridotta_negli_elenchi(app, tmp_path, monkeypatch):
    client = _setup(app, tmp_path, monkeypatch)
    with app.app_context():
        trip_id = _make_trip(User.query.first()).id
    original = _photo_bytes(size=(4000, 3000))
    client.post(
        f"/viaggi/{trip_id}/copertina/carica",
        data={"cover_file": (io.BytesIO(original), "mare.jpg")},
        content_type="multipart/form-data", follow_redirects=True,
    )
    assert client.get(f"/viaggi/{trip_id}/copertina/file").data == original
    mini = client.get(f"/viaggi/{trip_id}/copertina/file?mini=1")
    with Image.open(io.BytesIO(mini.data)) as img:
        assert img.size == (900, 675)
    assert f"/viaggi/{trip_id}/copertina/file?mini=1" in client.get("/viaggi/").data.decode("utf-8")

    # Una copertina presa da Wikipedia resta l'indirizzo esterno, senza aggiunte.
    with app.app_context():
        trip = db.session.get(Trip, trip_id)
        trip.cover_image_url, trip.cover_image_is_upload = "https://upload.wikimedia.org/x.jpg", False
        assert trip.cover_thumb_url == "https://upload.wikimedia.org/x.jpg"


def test_il_backup_non_contiene_le_miniature(app, tmp_path, monkeypatch):
    import zipfile

    client = _setup(app, tmp_path, monkeypatch)
    with app.app_context():
        item_id = _new_item(User.query.first(), "Torcia").id
    _upload_item_photo(client, item_id, _photo_bytes(size=(400, 400)))
    client.get(f"/catalogo/oggetti/{item_id}/foto?mini=1")
    assert list((tmp_path / "thumb-cache").rglob("*.jpg"))

    from app.backup.archive import write_backup_archive
    from app.utils import db_file_path
    with app.app_context():
        db_path = db_file_path()
    if db_path is None:  # database in memoria: basta verificare la lista delle cartelle
        from app.backup.archive import MEDIA_DIRS
        assert "thumb-cache" not in MEDIA_DIRS
        return
    buf = io.BytesIO()
    write_backup_archive(buf, db_path, tmp_path)
    assert not [n for n in zipfile.ZipFile(buf).namelist() if "thumb-cache" in n]


def test_foto_heic_dell_iphone_ha_una_miniatura_jpeg(app, tmp_path, monkeypatch):
    """Le HEIC fuori da Safari non si vedevano affatto: la miniatura JPEG le rende visibili ovunque."""
    import pytest

    pillow_heif = pytest.importorskip("pillow_heif")
    pillow_heif.register_heif_opener()
    client = _setup(app, tmp_path, monkeypatch)
    with app.app_context():
        item_id = _new_item(User.query.first(), "Sandali").id
    buf = io.BytesIO()
    try:
        Image.new("RGB", (800, 600), (10, 160, 60)).save(buf, "HEIF")
    except Exception:
        pytest.skip("questa installazione non sa scrivere file HEIC di prova")
    _upload_item_photo(client, item_id, buf.getvalue(), "IMG_0001.HEIC")
    mini = client.get(f"/catalogo/oggetti/{item_id}/foto?mini=1")
    assert mini.mimetype == "image/jpeg"
    with Image.open(io.BytesIO(mini.data)) as img:
        assert img.size == (200, 150)
