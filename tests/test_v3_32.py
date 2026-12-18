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
