"""
tests/test_v3_32.py
===================
v3.32.0: sul telefono l'avviso "valigia diversa" si apre solo dal
segnale accanto al carrello (il triangolino sul contatore copriva il
+); i nomi delle colonne non restano più fermi in cima; trascinando non
si seleziona il testo.
"""

from app.extensions import db
from app.models import TripItem, TripItemQty, TripLuggage, User
from tests.test_v3_19 import (  # noqa: F401 (app e data_dir sono fixture)
    app, data_dir, _login_admin, _make_trip, _new_item,
)


def _row_attrs(app, wrong_bag: bool):
    with app.app_context():
        admin = User.query.filter_by(username="admin").first()
        item = _new_item(admin, "Felpa")
        item.default_luggage_type = "zaino"
        trip = _make_trip(admin, start_offset=3)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).first()
        tl = TripLuggage.query.filter_by(trip_id=trip.id, user_id=admin.id).first()
        ti.target_qty = 1
        if wrong_bag:
            q = TripItemQty.query.filter_by(trip_item_id=ti.id, trip_luggage_id=tl.id).first()
            if q is None:
                q = TripItemQty(trip_item_id=ti.id, trip_luggage_id=tl.id, quantity=0)
                db.session.add(q)
            q.quantity = 1
        db.session.commit()
        trip_id, ti_id = trip.id, ti.id
    client = app.test_client()
    _login_admin(client)
    html = client.get(f"/viaggi/{trip_id}").data.decode()
    start = html.index('<div class="item-row"', html.index(f'data-trip-item-id="{ti_id}" data-item-id=') - 900)
    return html[start:html.index(">", start)]


def test_row_says_when_a_bag_is_the_wrong_one(app):
    assert 'data-mismatch="true"' in _row_attrs(app, wrong_bag=True)


def test_row_without_wrong_bag(app):
    assert 'data-mismatch="false"' in _row_attrs(app, wrong_bag=False)


def test_phone_css_warning_only_next_to_cart_and_no_sticky_head():
    css = open("app/static/css/style.css", encoding="utf-8").read()
    assert ".qty-groups .qty-stepper .mismatch-flag { display: none; }" in css
    assert '.item-row[data-mismatch="true"] .qty-overflow-warning { display: flex; }' in css
    head = css[css.index("  .qty-columns-head {"):]
    head = head[:head.index("}")]
    assert "sticky" not in head
    assert "body.is-reordering" in css and "-webkit-touch-callout: none" in css


def test_drag_blocks_ios_selection():
    js = open("app/static/js/dashboard.js", encoding="utf-8").read()
    assert 'addEventListener("touchstart"' in js and "passive: false" in js
    assert 'classList.add("is-reordering")' in js and 'classList.remove("is-reordering")' in js


# ---------------------------------------------------------------------------
# Pannello (i) del viaggio: tutto l'oggetto in una schermata, un "Salva"
# ---------------------------------------------------------------------------
import io  # noqa: E402

from PIL import Image  # noqa: E402

from app.models import Item, ItemVariant  # noqa: E402
from tests.item_page import item_page_data  # noqa: E402
from tests.test_v3_19 import _conclude, _login, _make_user  # noqa: E402,F401


def _panel_setup(app):
    with app.app_context():
        admin = User.query.filter_by(username="admin").first()
        item = _new_item(admin, "Camicie")
        db.session.add(ItemVariant(item_id=item.id, description="Bianca", owned_qty=1, sort_order=0))
        trip = _make_trip(admin, start_offset=3)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).first()
        db.session.commit()
        variant_id = item.variants[0].id
        return trip.id, ti.id, item.id, variant_id


def _client(app):
    client = app.test_client()
    _login_admin(client)
    return client


def test_panel_shows_the_whole_item_editor(app):
    trip_id, ti_id, item_id, _ = _panel_setup(app)
    html = _client(app).get(f"/viaggi/{trip_id}/dettaglio/{ti_id}").data.decode()
    assert "data-item-editor" in html and "data-panel-item-form" in html
    assert 'name="item_title"' in html and 'name="nota_viaggio"' in html
    assert 'value="Bianca"' in html                       # i modelli, modificabili sul posto
    assert "data-photo-slot" in html                      # la foto, anche da qui
    assert "Vai alle impostazioni dell'oggetto" not in html
    assert 'data-save-note' not in html                   # niente più "Salva nota" a parte
    assert html.count("data-panel-save") == 1             # un solo Salva


def test_panel_saves_trip_note_and_item_together(app):
    trip_id, ti_id, item_id, variant_id = _panel_setup(app)
    client = _client(app)
    out = io.BytesIO()
    Image.new("RGB", (4, 3), "blue").save(out, "PNG")
    data = item_page_data(app, item_id, fields={"item_title": "Camicie lino", "weight_grams": "210,5",
                                                "nota_viaggio": "Solo se fa caldo",
                                                "photo_file": (io.BytesIO(out.getvalue()), "c.png")},
                          variants={variant_id: {"descrizione": "Bianca lino"}},
                          new_variants=[{"descrizione": "Azzurra", "peso": "200", "posseduti": "2"}])
    resp = client.post(f"/viaggi/{trip_id}/dettaglio/{ti_id}", data=data,
                       content_type="multipart/form-data", headers={"Accept": "application/json"})
    assert resp.status_code == 200 and resp.get_json() == {"ok": True}
    with app.app_context():
        item = db.session.get(Item, item_id)
        assert item.name == "Camicie lino" and item.weight_grams == 210.5 and item.has_photo
        assert [v.description for v in item.variants] == ["Bianca lino", "Azzurra"]
        assert db.session.get(TripItem, ti_id).note == "Solo se fa caldo"
    # Il messaggio "salvato" arriva con la pagina ricaricata.
    assert "Camicie lino&#34; salvato" in client.get(f"/viaggi/{trip_id}").data.decode() or \
        '"Camicie lino" salvato' in client.get(f"/viaggi/{trip_id}").data.decode()


def test_panel_with_errors_saves_nothing_and_shows_them(app):
    trip_id, ti_id, item_id, _ = _panel_setup(app)
    client = _client(app)
    data = item_page_data(app, item_id, fields={"item_title": "", "nota_viaggio": "non deve restare"})
    payload = client.post(f"/viaggi/{trip_id}/dettaglio/{ti_id}", data=data,
                          content_type="multipart/form-data").get_json()
    assert payload["ok"] is False and "data-item-editor" in payload["html"]
    assert "form-errors" in payload["html"]
    assert "non deve restare" in payload["html"]           # quello scritto resta nel pannello
    with app.app_context():
        assert db.session.get(Item, item_id).name == "Camicie"
        assert not db.session.get(TripItem, ti_id).note


def test_panel_rejects_a_buyer_outside_the_trip(app):
    trip_id, ti_id, item_id, _ = _panel_setup(app)
    client = _client(app)
    data = item_page_data(app, item_id, fields={"acquirente": "999"})
    payload = client.post(f"/viaggi/{trip_id}/dettaglio/{ti_id}", data=data,
                          content_type="multipart/form-data").get_json()
    assert payload["ok"] is False and "Chi compra" in payload["error"]


def test_panel_of_finished_trip_is_read_only(app):
    trip_id, ti_id, item_id, _ = _panel_setup(app)
    with app.app_context():
        from app.models import Trip
        _conclude(db.session.get(Trip, trip_id))
    client = _client(app)
    html = client.get(f"/viaggi/{trip_id}/dettaglio/{ti_id}").data.decode()
    assert "data-item-editor" not in html and "Viaggio concluso" in html
    resp = client.post(f"/viaggi/{trip_id}/dettaglio/{ti_id}", data=item_page_data(app, item_id),
                       content_type="multipart/form-data")
    assert resp.status_code == 403 and resp.get_json()["ok"] is False


def test_session_errors_answer_in_json_to_apifetch_forms(app):
    """Un modulo mandato da apiFetch (Accept: application/json) a sessione scaduta: JSON, non la pagina di accesso."""
    trip_id, ti_id, _, _ = _panel_setup(app)
    resp = app.test_client().post(f"/viaggi/{trip_id}/dettaglio/{ti_id}", data={},
                                  headers={"Accept": "application/json"})
    assert resp.status_code == 401 and resp.get_json()["auth"] is True


# ---------------------------------------------------------------------------
# Elenchi compatti sul telefono: catalogo, valigie, categorie su due righe
# (prima ogni colonna andava a capo e un oggetto occupava ~190px).
# ---------------------------------------------------------------------------

def _lists_html(app):
    from app.models import Luggage
    with app.app_context():
        admin = User.query.filter_by(username="admin").first()
        felpa = _new_item(admin, "Felpa").id               # senza peso né valigia
        scarpe = _new_item(admin, "Scarpe", weight=800).id
        db.session.add(Luggage(owner_id=admin.id, brand="", name="Grande"))
        db.session.commit()
    client = _client(app)
    pages = {path: client.get(path).data.decode()
             for path in ("/catalogo/oggetti", "/valigie/", "/catalogo/categorie")}
    pages["ids"] = (felpa, scarpe)
    return pages


def _catalog_row(html, item_id):
    row = html[html.index(f'id="item-{item_id}"'):]
    return row[:row.index("</tr>")]


def test_lists_have_compact_rows_with_named_cells(app):
    pages = _lists_html(app)
    catalog, luggage, categories = (pages[p] for p in ("/catalogo/oggetti", "/valigie/", "/catalogo/categorie"))
    assert "catalog-items-table responsive-stack compact-rows" in catalog
    for cls in ("cell-grip", "cell-name", "cell-rule", "cell-lug", "cell-weight", "cell-act"):
        assert f'class="{cls}' in catalog or f' {cls}' in catalog, cls
    assert "luggage-table responsive-stack compact-rows" in luggage
    for cls in ("cell-brand", "cell-name", "cell-type", "cell-weight", "cell-cap", "cell-act"):
        assert cls in luggage, cls
    assert "categories-table responsive-stack compact-rows" in categories
    for cls in ("cell-color", "cell-name", "cell-icon", "cell-count", "cell-cloth", "cell-act"):
        assert cls in categories, cls


def test_missing_values_are_marked_empty_not_dashed(app):
    pages = _lists_html(app)
    felpa_id, scarpe_id = pages["ids"]
    felpa = _catalog_row(pages["/catalogo/oggetti"], felpa_id)
    assert "cell-lug is-empty" in felpa and "cell-weight is-empty" in felpa
    scarpe = _catalog_row(pages["/catalogo/oggetti"], scarpe_id)
    assert "cell-weight is-empty" not in scarpe and "800" in scarpe
    luggage = pages["/valigie/"]
    assert "cell-brand is-empty" in luggage and "cell-cap is-empty" in luggage


def test_phone_css_for_compact_lists():
    css = open("app/static/css/style.css", encoding="utf-8").read()
    block = css[css.index("Elenchi compatti sul telefono (v3.32.0)"):]
    assert "display: grid" in block and "grid-template-areas" in block
    assert "td.is-empty { display: none; }" in block
    # Solo sul telefono: sul computer resta la tabella.
    assert block.index("@media (max-width: 680px)") < block.index("grid-template-areas")
