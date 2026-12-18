"""
tests/test_v3_29.py
===================
v3.29.0: la pagina di un oggetto si salva con un solo pulsante (campi,
foto e modelli insieme), niente più ritorni "alla pagina di prima",
foto con la versione nell'indirizzo, riordino del catalogo che arriva
subito nei viaggi aperti.
"""

import io

from PIL import Image

from app.extensions import db
from app.models import Item, ItemVariant, Trip, TripItem, User
from app.utils import sync_trip_items
from tests.item_page import item_page_data, save_item_page
from tests.test_v3_19 import (  # noqa: F401 (app e data_dir sono fixture)
    app, data_dir, _login_admin, _login, _make_user, _make_trip, _new_item, _conclude,
)


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (4, 3), "red").save(out, "PNG")
    return out.getvalue()


def _admin():
    return User.query.filter_by(username="admin").first()


def _item_with_variants(name="Camicie", descriptions=("Bianca", "Azzurra")):
    item = _new_item(_admin(), name)
    for n, d in enumerate(descriptions):
        db.session.add(ItemVariant(item_id=item.id, description=d, owned_qty=1, sort_order=n))
    db.session.commit()
    return item.id, [v.id for v in item.variants]


# ---------------------------------------------------------------------------
# Un solo "Salva oggetto"
# ---------------------------------------------------------------------------
def test_un_salvataggio_cambia_campi_modelli_e_ne_aggiunge_e_toglie(app, data_dir):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        item_id, (bianca, azzurra) = _item_with_variants()

    resp = save_item_page(
        client, app, item_id, follow_redirects=False,
        fields={"notes": "Stirate"},
        variants={bianca: {"descrizione": "Bianca elegante", "peso": "210,5"}, azzurra: {"elimina": "1"}},
        new_variants=[{"descrizione": "Righe", "peso": "190", "posseduti": "2"}, {"descrizione": ""}],
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == f"/catalogo/oggetti#item-{item_id}"

    with app.app_context():
        item = db.session.get(Item, item_id)
        assert item.notes == "Stirate"
        assert [(v.description, v.weight_grams, v.owned_qty) for v in item.variants] == [
            ("Bianca elegante", 210.5, 1), ("Righe", 190, 2),
        ]
        assert db.session.get(ItemVariant, azzurra) is None


def test_salvare_non_torna_mai_sulla_pagina_stessa(app, data_dir):
    """
    Bug segnalato: dalla pagina "Modifica modello" il salvataggio tornava
    alla "pagina di prima", cioè a se stessa. Ora il Referer non conta:
    anche se dice la pagina dell'oggetto, si torna al catalogo.
    """
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        item_id, _ = _item_with_variants()
    data = item_page_data(app, item_id)
    resp = client.post(f"/catalogo/oggetti/{item_id}", data=data, content_type="multipart/form-data",
                       headers={"Referer": f"http://localhost/catalogo/oggetti/{item_id}"})
    assert resp.headers["Location"] == f"/catalogo/oggetti#item-{item_id}"


def test_dal_viaggio_si_torna_al_viaggio(app, data_dir):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        item_id, _ = _item_with_variants()
        trip_id = _make_trip(_admin()).id
    page = client.get(f"/catalogo/oggetti/{item_id}?da_viaggio={trip_id}").data.decode()
    assert f'href="/viaggi/{trip_id}"' in page and "Torna al viaggio" in page
    resp = save_item_page(client, app, item_id, follow_redirects=False, fields={"da_viaggio": str(trip_id)})
    assert resp.headers["Location"] == f"/viaggi/{trip_id}"


def test_modello_senza_nome_non_salva_niente_e_ripresenta_le_righe(app, data_dir):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        item_id, (bianca, _) = _item_with_variants()
    resp = save_item_page(client, app, item_id, fields={"notes": "non deve restare"},
                          variants={bianca: {"descrizione": ""}},
                          new_variants=[{"descrizione": "Nuova riga scritta"}])
    html = resp.data.decode()
    assert "Ogni modello ha bisogno di un nome" in html
    assert 'value="Nuova riga scritta"' in html  # quello che si era scritto resta nella pagina
    with app.app_context():
        assert db.session.get(Item, item_id).notes != "non deve restare"
        assert db.session.get(ItemVariant, bianca).description == "Bianca"


def test_un_modello_di_un_altro_oggetto_non_si_tocca(app, data_dir):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        item_id, _ = _item_with_variants("Camicie")
        _, (altrui,) = _item_with_variants("Pantaloni", ("Jeans",))
    save_item_page(client, app, item_id, variants={altrui: {"elimina": "1", "descrizione": "Rubato"}})
    with app.app_context():
        jeans = db.session.get(ItemVariant, altrui)
        assert jeans is not None and jeans.description == "Jeans"


def test_la_pagina_mostra_i_modelli_come_campi_modificabili(app, data_dir):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        item_id, (bianca, _) = _item_with_variants()
    html = client.get(f"/catalogo/oggetti/{item_id}").data.decode()
    assert f'name="modelli-{bianca}-descrizione" form="item-edit-form" value="Bianca"' in html
    assert f'name="modelli-{bianca}-elimina"' in html
    assert "data-new-variant-template" in html
    # Niente più moduli separati per modelli e foto.
    assert "/modelli\"" not in html and "/foto/carica" not in html and "/modelli/" + str(bianca) + "/elimina" not in html


def test_vecchi_indirizzi_portano_alla_pagina_dell_oggetto(app, data_dir):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        item_id, (bianca, _) = _item_with_variants()
    resp = client.get(f"/catalogo/oggetti/{item_id}/modelli/{bianca}/modifica")
    assert resp.status_code == 302 and resp.headers["Location"] == f"/catalogo/oggetti/{item_id}#modelli"
    assert client.post(f"/catalogo/oggetti/{item_id}/modelli", data={"description": "x"}).status_code in (404, 405)


# ---------------------------------------------------------------------------
# Foto: versione nell'indirizzo, togliere la foto
# ---------------------------------------------------------------------------
def test_cambiando_foto_cambia_l_indirizzo(app, data_dir):
    """Il telefono tiene le foto in cache: senza un indirizzo nuovo si vedeva la vecchia."""
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        item_id, (bianca, _) = _item_with_variants()
    save_item_page(client, app, item_id, files={"photo_file": (io.BytesIO(_png()), "a.png")},
                   variants={bianca: {"foto": (io.BytesIO(_png()), "b.png")}})
    html = client.get("/catalogo/oggetti").data.decode()
    assert f"/catalogo/oggetti/{item_id}/foto?v=1&amp;mini=1" in html
    save_item_page(client, app, item_id, files={"photo_file": (io.BytesIO(_png()), "c.png")})
    html = client.get("/catalogo/oggetti").data.decode()
    assert f"/catalogo/oggetti/{item_id}/foto?v=2&amp;mini=1" in html
    with app.app_context():
        assert db.session.get(ItemVariant, bianca).photo_rev == 1

    save_item_page(client, app, item_id, fields={"togli_foto": "1"}, variants={bianca: {"togli_foto": "1"}})
    with app.app_context():
        item = db.session.get(Item, item_id)
        assert not item.has_photo and item.photo_rev == 3
        assert not db.session.get(ItemVariant, bianca).has_photo
    assert not list((data_dir / "item-photos").glob(f"item_{item_id}.*"))
    assert not list((data_dir / "item-photos").glob(f"variant_{bianca}.*"))


# ---------------------------------------------------------------------------
# Archiviare: si torna dove dice la pagina, mai fuori dall'app
# ---------------------------------------------------------------------------
def test_archiviare_torna_dove_dice_la_pagina(app, data_dir):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        item_id = _new_item(_admin(), "Vecchio telefono").id
    resp = client.post(f"/catalogo/oggetti/{item_id}/archivia", data={"ritorno": "/catalogo/oggetti"})
    assert resp.headers["Location"] == "/catalogo/oggetti"
    resp = client.post(f"/catalogo/oggetti/{item_id}/archivia", data={"ritorno": "https://altro.example/"})
    assert resp.headers["Location"] == f"/catalogo/oggetti/{item_id}"
    resp = client.post(f"/catalogo/oggetti/{item_id}/archivia", headers={"Referer": "http://localhost/viaggi"})
    assert resp.headers["Location"] == f"/catalogo/oggetti/{item_id}"  # il Referer non conta più


# ---------------------------------------------------------------------------
# Ordine: il catalogo arriva subito nei viaggi aperti
# ---------------------------------------------------------------------------
def _three_items_and_trips(app):
    with app.app_context():
        admin = _admin()
        ids = [_new_item(admin, n).id for n in ("Ordine A", "Ordine B", "Ordine C")]
        open_trip = _make_trip(admin, start_offset=5, destination="Aperto")
        done_trip = _make_trip(admin, start_offset=1, destination="Concluso")
        for t in (open_trip, done_trip):
            sync_trip_items(t, admin)
        _conclude(done_trip)
        return ids, open_trip.id, done_trip.id


def _trip_order(trip_id, ids):
    rows = TripItem.query.filter(TripItem.trip_id == trip_id, TripItem.item_id.in_(ids)).all()
    return [ti.item_id for ti in sorted(rows, key=lambda ti: ti.sort_order)]


def test_riordinare_il_catalogo_aggiorna_i_viaggi_aperti_non_quelli_conclusi(app, data_dir):
    client = app.test_client()
    _login_admin(client)
    (a, b, c), open_id, done_id = _three_items_and_trips(app)
    with app.app_context():
        before_done = _trip_order(done_id, [a, b, c])

    resp = client.post("/api/riordina-oggetti", json={"item_ids": [c, a, b]})
    assert resp.get_json()["ok"] is True
    with app.app_context():
        assert _trip_order(open_id, [a, b, c]) == [c, a, b]
        assert _trip_order(done_id, [a, b, c]) == before_done

    # Riordinare dentro il viaggio resta una cosa di quel viaggio.
    with app.app_context():
        ti = {t.item_id: t.id for t in TripItem.query.filter_by(trip_id=open_id).filter(TripItem.item_id.in_([a, b, c]))}
    client.post("/api/riordina-oggetti-viaggio", json={"trip_item_ids": [ti[b], ti[c], ti[a]]})
    with app.app_context():
        assert _trip_order(open_id, [a, b, c]) == [b, c, a]
        catalog = sorted(db.session.query(Item).filter(Item.id.in_([a, b, c])), key=lambda i: i.sort_order)
        assert [i.id for i in catalog] == [c, a, b]


def test_riordinare_una_parte_della_categoria_lascia_gli_altri_al_loro_posto(app, data_dir):
    """Lista degli archiviati: gli oggetti attivi della stessa categoria non si spostano."""
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = _admin()
        ids = [_new_item(admin, n).id for n in ("P1", "P2", "P3", "P4")]
        whole = Item.query.filter_by(owner_id=admin.id, category_id=db.session.get(Item, ids[0]).category_id)
        for pos, item in enumerate(whole.order_by(Item.sort_order, Item.id)):
            item.sort_order = pos
        db.session.commit()
        before = {i.id: i.sort_order for i in whole}
    client.post("/api/riordina-oggetti", json={"item_ids": [ids[3], ids[1]]})
    with app.app_context():
        after = {i.id: i.sort_order for i in Item.query.filter(Item.id.in_(list(before)))}
        assert after[ids[3]] == before[ids[1]] and after[ids[1]] == before[ids[3]]
        for other in set(before) - {ids[1], ids[3]}:
            assert after[other] == before[other]
