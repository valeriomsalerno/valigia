"""
tests/test_v3_28.py
===================
v3.28.0: pagina del viaggio più leggera, caratteri serviti dall'app,
oggetto completo già alla creazione, duplicazione, foto da internet,
archiviazione che tocca solo i viaggi in programma.
"""

import io
from datetime import date, timedelta

import pytest
from PIL import Image

from app import compact_html
from app.extensions import db
from app.models import Category, Item, ItemVariant, Trip, TripItem, User
from app.utils import freeze_due_trips, resync_trip_with_catalog
from tests.test_v3_19 import (  # noqa: F401 (app e data_dir sono fixture)
    app, data_dir, _login_admin, _login, _make_user, _make_trip, _new_item,
)


def _png_bytes(size=(4, 3), mode="RGB", fmt="PNG") -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, "red").save(out, fmt)
    return out.getvalue()


def _admin():
    return User.query.filter_by(username="admin").first()


def _category_id():
    return Category.query.filter_by(owner_id=_admin().id).order_by(Category.sort_order).first().id


def _new_item_form(category_id, **extra):
    data = {
        "item_title": "Camicie", "category_id": str(category_id), "quantity_rule": "manual",
        "fixed_qty": "1", "per_day_extra": "1", "default_luggage_type": "", "weight_grams": "", "notes": "",
    }
    data.update(extra)
    return data


# ---------------------------------------------------------------------------
# Pagina del viaggio più leggera
# ---------------------------------------------------------------------------
def test_html_compattato_ma_testi_scritti_intatti():
    html = "<div>\n    <p>Ciao</p>\n\n    <textarea>  riga 1\n    riga 2</textarea>\n  <pre>  a\n  b</pre>\n<script>\n  if (x) {\n    y();\n  }\n</script>\n</div>"
    out = compact_html(html)
    assert "<div>\n<p>Ciao</p>\n<textarea>  riga 1\n    riga 2</textarea>" in out
    assert "<pre>  a\n  b</pre>" in out
    assert "<script>\n  if (x) {\n    y();\n  }\n</script>" in out


def test_righe_del_viaggio_senza_icone_da_costruire(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = _admin()
        for i in range(3):
            _new_item(admin, f"Oggetto {i}")
        trip_id = _make_trip(admin, start_offset=5).id
    html = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    rows = html.count('class="item-row"')
    assert rows >= 3
    assert html.count('<symbol id="i-info"') == 1               # i disegni una volta sola
    assert html.count('<use href="#i-info">') == rows           # e ogni riga li richiama
    list_html = html.split('class="item-list"', 1)[1].split('class="search-field"')[0]
    assert "data-lucide" not in list_html.split('class="item-name-btn"')[0].split('class="item-row"')[1]
    assert "\n    " not in html.split("<body", 1)[1].split("<script")[0]   # niente rientri


def test_disegno_icone_una_volta_sola(app):
    client = app.test_client()
    _login_admin(client)
    html = client.get("/").data.decode("utf-8")
    assert 'document.querySelectorAll("svg[data-lucide]").forEach((svg) => svg.removeAttribute("data-lucide"))' in html


def test_caratteri_serviti_dall_app(app):
    client = app.test_client()
    _login_admin(client)
    html = client.get("/").data.decode("utf-8")
    assert "googleapis" not in html and "gstatic" not in html
    assert 'rel="preload" href="/static/fonts/vendor/inter-v21-latin.woff2"' in html
    font = client.get("/static/fonts/vendor/fraunces-v39-latin.woff2")
    assert font.status_code == 200 and font.data[:4] == b"wOF2"
    assert "immutable" in font.headers["Cache-Control"]
    css = open(app.static_folder + "/css/style.css", encoding="utf-8").read()
    for name in ("inter-v21-latin", "inter-v21-latin-ext", "fraunces-v39-latin", "fraunces-v39-latin-ext"):
        assert f'url("../fonts/vendor/{name}.woff2")' in css


# ---------------------------------------------------------------------------
# Archiviazione: solo i viaggi in programma
# ---------------------------------------------------------------------------
def test_archiviare_toglie_l_oggetto_solo_dai_viaggi_in_programma(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = _admin()
        phone = _new_item(admin, "iPhone 17")
        past = _make_trip(admin, start_offset=-20, days=5, destination="Passato")
        ongoing = _make_trip(admin, start_offset=-1, days=5, destination="In corso")
        upcoming = _make_trip(admin, start_offset=10, days=5, destination="Futuro")
        freeze_due_trips()
        ids = {"phone": phone.id, "past": past.id, "ongoing": ongoing.id, "upcoming": upcoming.id}

    page = client.get(f"/catalogo/oggetti/{ids['phone']}").data.decode("utf-8")
    assert "verrà tolto\ndal viaggio in programma che lo contiene" in page
    resp = client.post(f"/catalogo/oggetti/{ids['phone']}/archivia", follow_redirects=True)
    assert "tolto da 1 viaggio in programma" in resp.data.decode("utf-8")

    with app.app_context():
        present = {ti.trip_id for ti in TripItem.query.filter_by(item_id=ids["phone"]).all()}
        assert present == {ids["past"], ids["ongoing"]}
        # "Ricalcola" su un viaggio in corso non lo toglie più.
        result = resync_trip_with_catalog(db.session.get(Trip, ids["ongoing"]), _admin())
        assert result["removed"] == 0
        assert TripItem.query.filter_by(item_id=ids["phone"], trip_id=ids["ongoing"]).count() == 1

    # Il viaggio passato lo mostra ancora.
    assert "iPhone 17" in client.get(f"/viaggi/{ids['past']}").data.decode("utf-8")

    # Ripristinato, torna da solo nel viaggio in programma alla prossima apertura.
    client.post(f"/catalogo/oggetti/{ids['phone']}/archivia")
    assert "iPhone 17" in client.get(f"/viaggi/{ids['upcoming']}").data.decode("utf-8")


# ---------------------------------------------------------------------------
# Nuovo oggetto completo, duplicazione
# ---------------------------------------------------------------------------
def test_nuovo_oggetto_con_modelli_e_foto_in_un_colpo(app, data_dir):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        category_id = _category_id()

    page = client.get("/catalogo/oggetti/nuovo").data.decode("utf-8")
    assert 'enctype="multipart/form-data"' in page
    assert 'name="nuovi_modelli-0-descrizione"' in page and "data-new-variant-template" in page
    assert "data-photo-picker-dialog" in page

    data = _new_item_form(category_id,
                          **{"nuovi_modelli-0-descrizione": "Bianca elegante", "nuovi_modelli-0-peso": "1.250,5",
                             "nuovi_modelli-0-posseduti": "2",
                             "nuovi_modelli-3-descrizione": "Azzurra", "nuovi_modelli-3-peso": "",
                             "nuovi_modelli-3-posseduti": "1",
                             "nuovi_modelli-5-descrizione": "", "nuovi_modelli-5-peso": "",
                             "nuovi_modelli-5-posseduti": "1"})
    data["photo_file"] = (io.BytesIO(_png_bytes()), "camicie.png")
    data["nuovi_modelli-3-foto"] = (io.BytesIO(_png_bytes()), "azzurra.png")
    resp = client.post("/catalogo/oggetti/nuovo", data=data, content_type="multipart/form-data")
    assert resp.status_code == 302

    with app.app_context():
        item = Item.query.filter_by(name="Camicie").one()
        assert resp.location.endswith(f"/catalogo/oggetti#item-{item.id}")
        assert item.has_photo
        variants = sorted(item.variants, key=lambda v: v.sort_order)
        assert [(v.description, v.weight_grams, v.owned_qty, v.has_photo) for v in variants] == [
            ("Bianca elegante", 1250.5, 2, False), ("Azzurra", None, 1, True)]
        assert (data_dir / "item-photos" / f"item_{item.id}.png").exists()
        assert (data_dir / "item-photos" / f"variant_{variants[1].id}.png").exists()


def test_nuovo_oggetto_con_errori_ripresenta_i_modelli(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        category_id = _category_id()
    data = _new_item_form(category_id, **{"nuovi_modelli-0-descrizione": "Lino", "nuovi_modelli-0-peso": "tanto",
                                          "nuovi_modelli-0-posseduti": "1"})
    resp = client.post("/catalogo/oggetti/nuovo", data=data)
    html = resp.data.decode("utf-8")
    assert resp.status_code == 200
    assert "Peso non valido per il modello" in html
    assert 'value="Lino"' in html and 'value="tanto"' in html
    with app.app_context():
        assert Item.query.filter_by(name="Camicie").count() == 0


def test_nuovo_oggetto_con_foto_da_internet(app, data_dir, monkeypatch):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        category_id = _category_id()
    asked = []
    monkeypatch.setattr("app.photo_fetch.download_image", lambda url: asked.append(url) or (_png_bytes(), "png"))
    resp = client.post("/catalogo/oggetti/nuovo",
                       data=_new_item_form(category_id, photo_url="https://example.org/camicia.jpg"))
    assert resp.status_code == 302 and asked == ["https://example.org/camicia.jpg"]
    with app.app_context():
        item = Item.query.filter_by(name="Camicie").one()
        assert item.has_photo and (data_dir / "item-photos" / f"item_{item.id}.png").exists()


def test_foto_da_internet_non_riuscita_non_perde_l_oggetto(app, data_dir, monkeypatch):
    from app.photo_fetch import PhotoFetchError

    def fail(url):
        raise PhotoFetchError("Il sito della foto non risponde.")

    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        category_id = _category_id()
    monkeypatch.setattr("app.photo_fetch.download_image", fail)
    resp = client.post("/catalogo/oggetti/nuovo",
                       data=_new_item_form(category_id, photo_url="https://example.org/x.jpg"), follow_redirects=True)
    html = resp.data.decode("utf-8")
    assert "aggiunto al catalogo" in html and "Il sito della foto non risponde" in html
    assert "Modifica &#34;Camicie&#34;" in html or 'Modifica "Camicie"' in html   # resta sull'oggetto per riprovare
    with app.app_context():
        assert Item.query.filter_by(name="Camicie").one().has_photo is False


def test_duplica_oggetto_solo_informazioni(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = _admin()
        source = _new_item(admin, "iPhone 17", weight=177)
        source.quantity_rule = "fixed"
        source.fixed_qty = 1
        source.notes = "Caricatore nello zaino"
        source.has_photo = True
        db.session.add(ItemVariant(item_id=source.id, description="Custodia blu", weight_grams=30.5, owned_qty=2, sort_order=0))
        db.session.commit()
        source_id = source.id
        other_item_id = _new_item(db.session.get(User, _make_user("altro")), "Segreto").id

    detail = client.get(f"/catalogo/oggetti/{source_id}").data.decode("utf-8")
    assert f'href="/catalogo/oggetti/nuovo?duplica={source_id}"' in detail

    page = client.get(f"/catalogo/oggetti/nuovo?duplica={source_id}").data.decode("utf-8")
    assert 'value="iPhone 17 (copia)"' in page
    assert "Caricatore nello zaino" in page and 'value="177"' in page
    assert 'value="Custodia blu"' in page and 'value="30,5"' in page and 'value="2"' in page
    assert 'name="photo_url" value=""' in page                    # la foto non si copia
    with app.app_context():
        assert Item.query.filter(Item.name.like("iPhone 17%")).count() == 1   # niente salvato finché non si preme Salva

    # L'oggetto di un altro utente non si può duplicare: pagina vuota.
    assert "Segreto" not in client.get(f"/catalogo/oggetti/nuovo?duplica={other_item_id}").data.decode("utf-8")


# ---------------------------------------------------------------------------
# Foto da internet su oggetti già salvati, ricerca
# ---------------------------------------------------------------------------
def test_foto_da_internet_per_oggetto_e_modello(app, data_dir, monkeypatch):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        item = _new_item(_admin(), "Borraccia")
        variant = ItemVariant(item_id=item.id, description="Grande", owned_qty=1, sort_order=0)
        db.session.add(variant)
        db.session.commit()
        item_id, variant_id = item.id, variant.id
    monkeypatch.setattr("app.photo_fetch.download_image", lambda url: (_png_bytes(), "png"))

    page = client.get(f"/catalogo/oggetti/{item_id}").data.decode("utf-8")
    assert f'data-picker-action="/catalogo/oggetti/{item_id}/foto/da-internet"' in page
    assert f'data-picker-action="/catalogo/oggetti/{item_id}/modelli/{variant_id}/foto/da-internet"' in page

    resp = client.post(f"/catalogo/oggetti/{item_id}/foto/da-internet", data={"indirizzo": "https://example.org/b.png"},
                       follow_redirects=True)
    assert "Foto scaricata e salvata" in resp.data.decode("utf-8")
    client.post(f"/catalogo/oggetti/{item_id}/modelli/{variant_id}/foto/da-internet", data={"indirizzo": "https://example.org/g.png"})
    with app.app_context():
        assert db.session.get(Item, item_id).has_photo and db.session.get(ItemVariant, variant_id).has_photo
    assert client.get(f"/catalogo/oggetti/{item_id}/foto").status_code == 200

    # L'oggetto di un altro utente: 404.
    with app.app_context():
        other_item_id = _new_item(db.session.get(User, _make_user("altro")), "Altrui").id
    assert client.post(f"/catalogo/oggetti/{other_item_id}/foto/da-internet", data={"indirizzo": "https://x.org/a.png"}).status_code == 404


def test_ricerca_foto_risponde_in_json(app, monkeypatch):
    client = app.test_client()
    _login_admin(client)
    seen = {}

    def fake_search(q, key):
        seen["q"], seen["key"] = q, key
        return {"risultati": [{"anteprima": "https://t/1.jpg", "indirizzo": "https://f/1.jpg", "titolo": "Zaino", "fonte": "Openverse"}],
                "errori": []}

    monkeypatch.setattr("app.photo_fetch.search_images", fake_search)
    data = client.get("/catalogo/foto-online?q=zaino").get_json()
    assert data["risultati"][0]["indirizzo"] == "https://f/1.jpg" and seen == {"q": "zaino", "key": None}
    assert app.test_client().get("/catalogo/foto-online?q=zaino").status_code == 302   # serve l'accesso


# ---------------------------------------------------------------------------
# Scaricamento sicuro (senza rete: indirizzi locali e formati)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("url", [
    "http://127.0.0.1/x.jpg", "http://10.0.0.5/x.jpg", "http://[::1]/x.jpg", "http://169.254.169.254/latest",
    "ftp://example.org/x.jpg", "file:///etc/passwd", "https://example.org:8443/x.jpg", "https://user:pw@example.org/x.jpg", "",
])
def test_indirizzi_non_permessi(url):
    from app.photo_fetch import download_image, PhotoFetchError

    with pytest.raises(PhotoFetchError):
        download_image(url)


def test_reindirizzamento_verso_la_rete_di_casa_bloccato(monkeypatch):
    """Un sito pubblico che rimanda a http://192.168.1.1/ non deve far parlare il server con la rete di casa."""
    import app.photo_fetch as pf

    class FakeResponse:
        status = 302
        def getheader(self, name, default=None):
            return {"Location": "http://192.168.1.1/router.jpg"}.get(name, default)

    class FakeConnection:
        def __init__(self, host, ip, **kwargs):
            pass
        def request(self, *a, **k):
            pass
        def getresponse(self):
            return FakeResponse()
        def close(self):
            pass

    monkeypatch.setattr(pf, "_PinnedHTTPSConnection", FakeConnection)
    monkeypatch.setattr(pf.socket, "getaddrinfo", lambda host, port, **k: [
        (None, None, None, None, ("93.184.216.34" if host == "esempio.it" else "192.168.1.1", port))])
    with pytest.raises(pf.PhotoFetchError, match="siti pubblici"):
        pf.download_image("https://esempio.it/foto.jpg")


def test_formati_foto():
    from app.photo_fetch import normalise_image, PhotoFetchError

    png = _png_bytes()
    assert normalise_image(png) == (png, "png")
    data, ext = normalise_image(_png_bytes(fmt="GIF", mode="P"))
    assert ext == "png" and Image.open(io.BytesIO(data)).format == "PNG"
    data, ext = normalise_image(_png_bytes(fmt="BMP"))
    assert ext == "jpg" and Image.open(io.BytesIO(data)).format == "JPEG"
    with pytest.raises(PhotoFetchError, match="non porta a una foto"):
        normalise_image(b"<html>pagina</html>")


# ---------------------------------------------------------------------------
# v3.28.1: ricerca in italiano (senza rete: servizi finti)
# ---------------------------------------------------------------------------
def _fake_translator(monkeypatch, answer):
    import app.photo_fetch as pf

    pf.translate_to_english.cache_clear()
    calls = []

    def fake_get_json(url, headers=None):
        assert "mymemory" in url
        calls.append(url)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(pf, "_get_json", fake_get_json)
    return pf, calls


def test_ricerca_tradotta_e_poi_allargata(monkeypatch):
    """"calze di spugna" trovava zero foto: Openverse e Commons parlano inglese."""
    pf, calls = _fake_translator(monkeypatch, {"responseStatus": 200, "responseData": {"translatedText": "terry socks"}})
    asked = {"commons": [], "openverse": []}

    def fake(name, found_with):
        def search(q):
            asked[name].append(q)
            return [{"anteprima": f"{name}-{q}.jpg", "indirizzo": f"{name}-{q}", "titolo": q, "fonte": name}] if q == found_with else []
        return search

    monkeypatch.setattr(pf, "_search_commons", fake("commons", "terry socks"))
    monkeypatch.setattr(pf, "_search_openverse", fake("openverse", "socks"))
    result = pf.search_images("calze di spugna")
    assert asked["commons"] == ["terry socks"]
    assert asked["openverse"] == ["terry socks", "calze di spugna", "socks"]
    assert {r["indirizzo"] for r in result["risultati"]} == {"commons-terry socks", "openverse-socks"}
    assert result["errori"] == []
    assert len(calls) == 1  # una sola traduzione per due servizi
    pf.translate_to_english.cache_clear()


@pytest.mark.parametrize("answer", [
    OSError("rete giù"),
    {"responseStatus": 429, "responseData": {"translatedText": "x"}},
    {"responseStatus": 200, "responseData": {"translatedText": "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS"}},
])
def test_senza_traduzione_si_cerca_in_italiano(monkeypatch, answer):
    pf, _ = _fake_translator(monkeypatch, answer)
    assert pf.translate_to_english("calze di spugna") == "calze di spugna"
    assert pf._free_queries("calze di spugna") == ["calze di spugna", "calze"]
    pf.translate_to_english.cache_clear()


def test_traduzione_con_entita_html(monkeypatch):
    pf, _ = _fake_translator(monkeypatch, {"responseStatus": "200", "responseData": {"translatedText": "men&#39;s socks."}})
    assert pf.translate_to_english("calze da uomo") == "men's socks"
    pf.translate_to_english.cache_clear()
