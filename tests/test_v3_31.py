"""
tests/test_v3_31.py
===================
v3.31.0: nella lista del viaggio ogni contatore porta il simbolo della
sua colonna (bersaglio, valigia, indosso) e i nomi delle colonne li
ripetono; gli avvisi si spiegano al tocco; la barra colorata della
categoria è il bordo della scheda (l'angolo era tagliato a punta).
"""

import re

from app.extensions import db
from app.models import TripItem, User
from tests.test_v3_19 import (  # noqa: F401 (app e data_dir sono fixture)
    app, data_dir, _login_admin, _make_trip, _new_item,
)


def _page(app):
    with app.app_context():
        admin = User.query.filter_by(username="admin").first()
        admin.set_icon_prefs({}, {"cabina": "luggage-cabin"})
        item = _new_item(admin, "Calze di spugna")
        trip = _make_trip(admin, start_offset=3)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).first()
        ti.target_qty, ti.indossato_qty = 1, 2  # oltre l'obiettivo
        db.session.commit()
        trip_id, ti_id = trip.id, ti.id
    client = app.test_client()
    _login_admin(client)
    return client.get(f"/viaggi/{trip_id}").data.decode(), ti_id


def test_every_counter_has_its_column_symbol(app):
    html, ti_id = _page(app)
    symbols = re.search(r"data-luggage-symbols='([^']*)'", html).group(1)
    assert "luggage-cabin" in symbols  # il simbolo scelto in Impostazioni
    start = html.index(f'data-trip-item-id="{ti_id}" data-item-id=')
    end = html.find('<div class="item-row"', start)
    row = html[start:end if end > 0 else len(html)]
    groups = row[row.index('class="qty-groups'):]
    steppers = groups.count('class="qty-stepper')
    assert steppers >= 3 and groups.count('class="qty-icon"') == steppers
    assert "#i-target" in groups and "#i-user" in groups and "#i-lug-luggage-cabin" in groups
    head = re.search(r'<div class="qty-columns-head[^>]*>(.*?)</div>', html, re.S).group(1)
    assert "#i-target" in head and "#i-lug-luggage-cabin" in head and "#i-user" in head


def test_overflow_warning_is_a_button(app):
    html, ti_id = _page(app)
    start = html.index(f'data-trip-item-id="{ti_id}" data-item-id=')
    row = html[start:start + 6000]
    assert 'data-overflow="true"' in html[start - 200:start + 200]
    assert re.search(r'<button type="button" class="qty-overflow-warning" data-overflow-explain', row)


def test_category_bar_is_the_card_border():
    css = open("app/static/css/style.css", encoding="utf-8").read()
    assert ".category-panel::before" not in css
    assert ".category-panel > .item-list,\n.card.category-panel { border-left: 3px solid var(--cat-color" in css
    # Sul telefono il pannello non deve ritagliare: i nomi delle colonne restano in cima.
    assert ".category-section.category-panel { overflow: visible; }" in css


def test_js_builds_symbols_and_explains_warnings():
    js = open("app/static/js/dashboard.js", encoding="utf-8").read()
    for name in ("initLuggageSymbols();", "initWarningExplain();", "initRowExpand();"):
        assert js.count(name) == 1
