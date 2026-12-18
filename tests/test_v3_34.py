"""
tests/test_v3_34.py
===================
v3.34.0:
- riquadro "Ogni giorno" del Calendario: si spuntano gli oggetti che si
  mettono tutti i giorni (boxer, calzini) e vanno in ogni giorno in un
  tocco, alternando i modelli; la scelta resta per i viaggi seguenti;
- campi data che non escono dal riquadro su iPhone.
"""

from app.extensions import db
from app.models import (
    Category, Item, ItemVariant, LuggageType, QuantityRule, TripItem, TripItemDayAssignment,
    TripItemVariantQty, User,
)
from app.utils import sync_trip_items
from tests.test_v3_19 import app, data_dir, _login_admin, _make_trip  # noqa: F401 (fixture)


def _setup(app, days=4, boxer_units=(1, 1, 1), socks=2):
    """Viaggio di `days` giorni: boxer con un modello per unità indicata, calzini senza modelli."""
    with app.app_context():
        admin = User.query.filter_by(username="admin").first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        cat.is_clothing = True
        altro = Category(owner_id=admin.id, name="Bagno prova", is_clothing=False)
        db.session.add(altro)
        db.session.flush()
        spazzolino = Item(owner_id=admin.id, name="Spazzolino", category_id=altro.id, quantity_rule=QuantityRule.PER_DAY)
        db.session.add(spazzolino)
        boxer = Item(owner_id=admin.id, name="Boxer", category_id=cat.id, quantity_rule=QuantityRule.PER_DAY)
        calzini = Item(owner_id=admin.id, name="Calzini", category_id=cat.id, quantity_rule=QuantityRule.PER_DAY)
        giacca = Item(owner_id=admin.id, name="Giacca", category_id=cat.id, quantity_rule=QuantityRule.MANUAL)
        db.session.add_all([boxer, calzini, giacca])
        db.session.commit()
        variants = [ItemVariant(item_id=boxer.id, description=f"Modello {i}", owned_qty=n)
                    for i, n in enumerate(boxer_units, start=1)]
        db.session.add_all(variants)
        db.session.commit()
        trip = _make_trip(admin, start_offset=5, days=days)
        sync_trip_items(trip, admin)
        cabina = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        ti_boxer = TripItem.query.filter_by(trip_id=trip.id, item_id=boxer.id).one()
        for v, n in zip(variants, boxer_units):
            db.session.add(TripItemVariantQty(trip_item_id=ti_boxer.id, item_variant_id=v.id,
                                              trip_luggage_id=cabina.id, quantity=n))
        for item, n in ((calzini, socks), (giacca, 1), (spazzolino, 1)):
            ti = TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).one()
            next(q for q in ti.quantities if q.trip_luggage_id == cabina.id).quantity = n
        db.session.commit()
        ids = {name: TripItem.query.filter_by(trip_id=trip.id, item_id=it.id).one().id
               for name, it in (("boxer", boxer), ("calzini", calzini), ("giacca", giacca), ("spazzolino", spazzolino))}
        return trip.id, ids, [v.id for v in variants]


def _client(app):
    c = app.test_client()
    _login_admin(c)
    return c


def test_every_day_card_suggests_per_day_items_until_a_choice_is_saved(app):
    trip_id, ids, _ = _setup(app)
    html = _client(app).get(f"/viaggi/{trip_id}/calendario").data.decode()
    card = html.split("data-calendar-everyday")[1].split("</details>")[0]
    assert "Ogni giorno" in html and " open " in html.split("data-calendar-everyday")[0][-40:]
    assert f'value="{ids["boxer"]}" checked' in card and f'value="{ids["calzini"]}" checked' in card
    assert f'value="{ids["giacca"]}" >' in card               # "A mano": non proposto
    assert "0/4 giorni · 3 in valigia" in card and "is-short" in card


def test_every_day_spreads_variants_and_stops_when_units_run_out(app):
    trip_id, ids, variant_ids = _setup(app, days=4, boxer_units=(2, 1, 1), socks=2)
    client = _client(app)
    resp = client.post(f"/viaggi/{trip_id}/calendario/ogni-giorno", data={
        "azione": "metti", "trip_item_ids": [ids["boxer"], ids["calzini"]],
        "shown_ids": [ids["boxer"], ids["calzini"], ids["giacca"]],
    }, headers={"X-Requested-With": "XMLHttpRequest"})
    body = resp.data.decode()
    assert "Aggiunti 6 oggetti" in body and "Calzini: 2 giorni scoperti" in body
    with app.app_context():
        boxer_days = sorted(TripItemDayAssignment.query.filter_by(trip_item_id=ids["boxer"]).all(), key=lambda a: a.day)
        # Un boxer al giorno, il modello con più unità libere prima, mai lo stesso due giorni di fila.
        assert [a.item_variant_id for a in boxer_days] == [variant_ids[0], variant_ids[1], variant_ids[0], variant_ids[2]]
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ids["calzini"]).count() == 2
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ids["giacca"]).count() == 0
        # La scelta resta sul catalogo.
        assert Item.query.filter_by(name="Boxer").one().every_day is True
        assert Item.query.filter_by(name="Giacca").one().every_day is False
    # Ripetere non aggiunge doppioni: i giorni coperti restano come sono.
    again = client.post(f"/viaggi/{trip_id}/calendario/ogni-giorno", data={
        "azione": "metti", "trip_item_ids": [ids["boxer"]], "shown_ids": [ids["boxer"]],
    }, follow_redirects=True).data.decode()
    assert "Erano già in tutti i giorni" in again
    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ids["boxer"]).count() == 4


def test_every_day_respects_days_filled_by_hand_and_can_be_undone(app):
    trip_id, ids, variant_ids = _setup(app, days=3, boxer_units=(1, 1, 1))
    client = _client(app)
    with app.app_context():
        from app.models import Trip
        first_day = db.session.get(Trip, trip_id).start_date
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={
        "options": [f'{ids["boxer"]}-{variant_ids[2]}'], "day": first_day.isoformat(),
    })
    client.post(f"/viaggi/{trip_id}/calendario/ogni-giorno", data={
        "azione": "metti", "trip_item_ids": [ids["boxer"]], "shown_ids": [ids["boxer"]],
    })
    with app.app_context():
        rows = TripItemDayAssignment.query.filter_by(trip_item_id=ids["boxer"]).all()
        assert len(rows) == 3 and len({a.day for a in rows}) == 3
        assert sorted(a.item_variant_id for a in rows) == sorted(variant_ids)
    # La prossima apertura ricorda la scelta: boxer spuntato, calzini no.
    card = client.get(f"/viaggi/{trip_id}/calendario").data.decode().split("data-calendar-everyday")[1]
    assert f'value="{ids["boxer"]}" checked' in card and f'value="{ids["calzini"]}" >' in card
    resp = client.post(f"/viaggi/{trip_id}/calendario/ogni-giorno", data={
        "azione": "togli", "trip_item_ids": [ids["boxer"]], "shown_ids": [ids["boxer"]],
    }, follow_redirects=True)
    assert "Tolti da tutti i giorni: Boxer" in resp.data.decode()
    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ids["boxer"]).count() == 0
        assert Item.query.filter_by(name="Boxer").one().every_day is True    # togliere non cambia la scelta


def test_every_day_ignores_other_users_rows_and_frozen_trips(app):
    trip_id, ids, _ = _setup(app)
    client = _client(app)
    resp = client.post(f"/viaggi/{trip_id}/calendario/ogni-giorno", data={
        "azione": "metti", "trip_item_ids": ["999999"], "shown_ids": ["999999"],
    }, follow_redirects=True)
    assert resp.status_code == 200
    with app.app_context():
        from app.models import Trip
        from datetime import date, timedelta
        trip = db.session.get(Trip, trip_id)
        trip.start_date = date.today() - timedelta(days=10)
        trip.end_date = date.today() - timedelta(days=7)
        db.session.commit()
    html = client.get(f"/viaggi/{trip_id}/calendario").data.decode()
    assert "data-calendar-everyday" not in html
    client.post(f"/viaggi/{trip_id}/calendario/ogni-giorno", data={
        "azione": "metti", "trip_item_ids": [ids["boxer"]], "shown_ids": [ids["boxer"]],
    })
    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ids["boxer"]).count() == 0


def test_date_inputs_cannot_push_the_form_out_of_its_card():
    css = open("app/static/css/style.css", encoding="utf-8").read()
    assert ".form-grid { display: grid; gap: 16px; grid-template-columns: minmax(0, 1fr); }" in css
    block = css[css.index("Campi data su iPhone (v3.34.0)"):]
    assert "-webkit-appearance: none;" in block and "min-width: 0;" in block and "max-width: 100%;" in block


def test_submitter_reaches_the_calendar_form():
    js = open("app/static/js/dashboard.js", encoding="utf-8").read()
    assert "submitCalendarAjaxForm(form, e.submitter)" in js
    assert "body.append(submitter.name, submitter.value)" in js


def test_calendar_notice_is_green_when_everything_went_in(app):
    trip_id, ids, _ = _setup(app, days=2, boxer_units=(1, 1), socks=2)
    client = _client(app)
    ajax = {"X-Requested-With": "XMLHttpRequest"}
    ok = client.post(f"/viaggi/{trip_id}/calendario/ogni-giorno", data={
        "azione": "metti", "trip_item_ids": [ids["calzini"]], "shown_ids": [ids["calzini"]],
    }, headers=ajax).data.decode()
    assert 'data-calendar-toast data-kind="success"' in ok
    with app.app_context():
        from app.models import Trip
        day = db.session.get(Trip, trip_id).start_date.isoformat()
    # Calzini già in tutti e due i giorni (2 unità): una terza assegnazione è rifiutata.
    refused = client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [str(ids["giacca"]), str(ids["calzini"])], "day": day},
                          headers=ajax).data.decode()
    assert 'data-calendar-toast data-kind="error"' in refused



def test_every_day_shows_clothes_and_keeps_other_items_optional(app):
    """v3.34.1: "di default ci vanno i vestiti", "lascia scegliere a me se aggiungere altro"."""
    trip_id, ids, _ = _setup(app)
    client = _client(app)
    card = client.get(f"/viaggi/{trip_id}/calendario").data.decode().split("data-calendar-everyday")[1].split('class="calendar-everyday-actions"')[0]
    clothes, other = card.split("calendar-everyday-other")
    assert "Boxer" in clothes and "Spazzolino" not in clothes
    # Lo spazzolino è "Per giorno" ma non è un vestito: nella tendina chiusa, non spuntato.
    assert "Spazzolino" in other and f'value="{ids["spazzolino"]}" >' in other
    assert 'calendar-everyday-other" >' in card            # tendina chiusa
    # Scelto a mano, va nei giorni e la volta dopo la tendina è aperta.
    client.post(f"/viaggi/{trip_id}/calendario/ogni-giorno", data={
        "azione": "metti", "trip_item_ids": [ids["boxer"], ids["spazzolino"]],
        "shown_ids": [ids["boxer"], ids["calzini"], ids["giacca"], ids["spazzolino"]],
    })
    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ids["spazzolino"]).count() == 1
        assert Item.query.filter_by(name="Spazzolino").one().every_day is True
    card = client.get(f"/viaggi/{trip_id}/calendario").data.decode().split("data-calendar-everyday")[1]
    assert 'calendar-everyday-other" open' in card and f'value="{ids["spazzolino"]}" checked' in card
