"""
tests/test_v3_30.py
===================
v3.30.0: sul telefono ogni oggetto del viaggio sta in due righe (nome,
stato, carrello e dettagli; poi i contatori senza etichetta), con i
nomi delle colonne una volta sola in cima alla categoria. Le righe
"Non necessario" restano su una riga finché non si tocca "Imposta".
"""

import re

from app.extensions import db
from app.models import Luggage, LuggageType, TripItem, TripLuggage, User
from tests.test_v3_19 import (  # noqa: F401 (app e data_dir sono fixture)
    app, data_dir, _login_admin, _make_trip, _new_item, _conclude,
)


def _setup(app, luggages=1):
    with app.app_context():
        admin = User.query.filter_by(username="admin").first()
        item = _new_item(admin, "Calze di spugna")
        trip = _make_trip(admin, start_offset=3)
        for n in range(luggages - TripLuggage.query.filter_by(trip_id=trip.id, user_id=admin.id).count()):
            lug = Luggage(owner_id=admin.id, name=f"Extra {n}", tipologia=LuggageType.STIVA)
            db.session.add(lug)
            db.session.commit()
            db.session.add(TripLuggage(trip_id=trip.id, luggage_id=lug.id, user_id=admin.id, sort_order=10 + n))
        db.session.commit()
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).first()
        return trip.id, ti.id


def _row(html, trip_item_id):
    start = html.index(f'data-trip-item-id="{trip_item_id}" data-item-id=')
    return html[start:html.index('<div class="item-row"', start) if html.find('<div class="item-row"', start) > 0 else len(html)]


def test_row_has_head_and_counters_and_column_names(app):
    trip_id, ti_id = _setup(app, luggages=2)
    client = app.test_client()
    _login_admin(client)
    html = client.get(f"/viaggi/{trip_id}").data.decode()

    head = re.search(r'<div class="qty-columns-head ?"[^>]*style="--qty-cols: (\d+);"[^>]*>(.*?)</div>', html, re.S)
    assert head, "manca l'intestazione delle colonne"
    assert head.group(1) == "4"  # obiettivo, due valigie, indosso
    labels = re.findall(r"<span>(?:<svg.*?</svg>)?([^<]+)</span>", head.group(2), re.S)
    assert labels[0] == "Obiettivo" and labels[-1] == "Indosso" and len(labels) == 4

    row = _row(html, ti_id)
    # Testa: nome, carrello e dettagli prima dei contatori.
    assert row.index('class="item-row-head"') < row.index('class="item-name-btn"') < row.index('class="qty-groups')
    assert row.index('class="missing-stepper"') < row.index('class="qty-groups')
    assert row.index('class="info-btn"') < row.index('class="qty-groups')
    assert 'data-row-expand' in row
    # Gli attributi che il JS degli stepper usa restano dove li cerca.
    assert row.count(f'data-trip-item-id="{ti_id}"') >= 5


def test_many_luggages_keep_their_labels(app):
    trip_id, _ = _setup(app, luggages=4)
    client = app.test_client()
    _login_admin(client)
    html = client.get(f"/viaggi/{trip_id}").data.decode()
    assert "qty-columns-head qty-columns-head--many" in html
    assert "qty-groups qty-groups--many" in html


def test_finished_trip_keeps_the_new_row(app):
    trip_id, ti_id = _setup(app)
    with app.app_context():
        from app.models import Trip
        _conclude(db.session.get(Trip, trip_id))
    client = app.test_client()
    _login_admin(client)
    html = client.get(f"/viaggi/{trip_id}").data.decode()
    row = _row(html, ti_id)
    assert 'class="item-row-head"' in row
    assert 'class="drag-handle"' not in row
    assert "disabled" in row


def test_css_has_phone_layout_and_no_missing_color():
    css = open("app/static/css/style.css", encoding="utf-8").read()
    assert ".qty-columns-head" in css and ".row-expand-btn" in css
    assert 'item-row[data-status="non_necessario"]:not(.is-open) .qty-groups' in css
    # Una variabile di colore inesistente fa ricadere il bordo sul nero.
    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", css))
    used = set(re.findall(r"var\((--[a-z0-9-]+)\)", css))
    assert not (used - defined - {"--cat-color", "--qty-cols"}), used - defined
