"""
tests/test_smoke.py
====================
Test unitari mirati sulle parti più delicate della v2.1: automazioni
quantità, sincronizzazione PERSONALE del catalogo con un viaggio, e
soprattutto l'isolamento tra le liste di due collaboratori sullo stesso
viaggio condiviso (il bug esplicitamente segnalato e corretto in questa
versione: prima un utente modificava e l'altro si ritrovava la stessa
modifica).
"""

import re
import sys
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from app import create_app
from app.extensions import db
from app.models import (
    Category, Item, Trip, TripShare, User, UserRole, QuantityRule,
    Luggage, LuggageType, TripLuggage, TripItemQty, TripLuggageShare, TripItem,
    ItemVariant, TripItemVariantQty, TripItemDayAssignment, TripDayLocation,
)
from app.utils import (
    compute_auto_quantity, sync_trip_items, ensure_default_trip_luggages,
    recompute_automatic_quantities, resync_trip_with_catalog, trip_stats, provision_new_user_defaults,
    accessible_trips_query, trip_shopping_summary, user_trip_luggages,
    luggage_display_labels,
)


@pytest.fixture()
def app():
    return create_app("testing")


def _make_second_user(app, username="familiare") -> User:
    with app.app_context():
        u = User(username=username, role=UserRole.MEMBER, must_change_password=False)
        u.set_password("password123")
        db.session.add(u)
        db.session.commit()
        provision_new_user_defaults(u)
        return User.query.filter_by(username=username).first()


def _ensure_both_luggage_types_active(trip: Trip, owner: User) -> None:
    """
    Garantisce una valigia attiva PER TIPOLOGIA (cabina e stiva) per
    questo utente su questo viaggio — indipendentemente da quali
    valigie siano marcate "predefinita per nuovo viaggio" (un catalogo
    di base curato può marcarne una sola, scelta legittima
    dell'utente, non un bug: vedi CONTEXT.md). Serve ai test che
    verificano un comportamento su PIÙ valigie insieme.
    """
    active_types = {tl.luggage.tipologia for tl in trip.trip_luggages if tl.user_id == owner.id}
    for tipologia in (LuggageType.CABINA, LuggageType.STIVA):
        if tipologia in active_types:
            continue
        lug = Luggage.query.filter_by(owner_id=owner.id, tipologia=tipologia).first()
        if lug is None:
            lug = Luggage(owner_id=owner.id, name=f"Valigia da {tipologia} (test)", tipologia=tipologia)
            db.session.add(lug)
            db.session.commit()
        db.session.add(TripLuggage(trip_id=trip.id, luggage_id=lug.id, user_id=owner.id, sort_order=len(trip.trip_luggages)))
        db.session.commit()


def _make_trip(owner: User, days: int) -> Trip:
    trip = Trip(
        owner_id=owner.id,
        destination="Kyoto",
        start_date=date.today(),
        end_date=date.today() + timedelta(days=days - 1),
    )
    db.session.add(trip)
    db.session.commit()
    ensure_default_trip_luggages(trip, owner)
    _ensure_both_luggage_types_active(trip, owner)
    return trip


def test_admin_created_with_luggage_and_base_catalog(app):
    with app.app_context():
        admin = User.query.first()
        assert admin.is_admin
        assert Item.query.filter_by(owner_id=admin.id).count() > 10
        luggages = Luggage.query.filter_by(owner_id=admin.id).all()
        assert len(luggages) == 2
        assert {l.tipologia for l in luggages} == {LuggageType.STIVA, LuggageType.CABINA}


def test_per_day_and_fixed_quantity_rules(app):
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        calzini = Item(owner_id=admin.id, name="Calzini test", category_id=cat.id,
                        quantity_rule=QuantityRule.PER_DAY, per_day_extra=1)
        iphone = Item(owner_id=admin.id, name="iPhone test", category_id=cat.id,
                       quantity_rule=QuantityRule.FIXED, fixed_qty=1)
        db.session.add_all([calzini, iphone])
        db.session.commit()

        trip = _make_trip(admin, days=10)
        assert trip.days == 10
        assert compute_auto_quantity(calzini, trip) == 11
        assert compute_auto_quantity(iphone, trip) == 1


def test_sync_creates_personal_trip_items_with_target_qty(app):
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Mutande test", category_id=cat.id,
                    quantity_rule=QuantityRule.PER_DAY, per_day_extra=1,
                    default_luggage_type=LuggageType.STIVA)
        db.session.add(item)
        db.session.commit()

        trip = _make_trip(admin, days=5)
        sync_trip_items(trip, admin)

        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        assert ti.user_id == admin.id
        assert ti.target_qty == 6  # 5 + 1
        # La distribuzione nelle valigie resta SEMPRE a zero: mai
        # pre-compilata dall'automazione, va scelta a mano dall'utente
        # (bug reale corretto: prima finiva tutta nella valigia della
        # tipologia predefinita anche se l'utente non l'aveva scelto).
        assert ti.total_qty == 0


def test_missing_qty_drives_status_and_owned_qty(app):
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto test", category_id=cat.id)
        db.session.add(item)
        db.session.commit()

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)

        assert ti.status == "non_necessario"

        ti.missing_qty = 2
        db.session.commit()
        assert ti.status == "da_comprare"
        assert ti.owned_qty == 0  # total_qty è 0, quindi owned = max(0-2, 0)


# ---------------------------------------------------------------------------
# IL TEST CHE CONTA DI PIÙ: isolamento tra collaboratori di un viaggio condiviso
# ---------------------------------------------------------------------------
def test_shared_trip_gives_each_collaborator_an_independent_packing_list(app):
    with app.app_context():
        admin = User.query.first()
        second = _make_second_user(app)

        trip = _make_trip(admin, days=4)
        db.session.add(TripShare(trip_id=trip.id, user_id=second.id))
        db.session.commit()

        # Entrambi sincronizzano la LORO lista personale sullo stesso viaggio.
        sync_trip_items(trip, admin)
        ensure_default_trip_luggages(trip, second)
        _ensure_both_luggage_types_active(trip, second)
        sync_trip_items(trip, second)

        admin_items = {ti.item_id for ti in trip.trip_items if ti.user_id == admin.id}
        second_items = {ti.item_id for ti in trip.trip_items if ti.user_id == second.id}

        # Le liste sono fatte di Item DIVERSI (ognuno il proprio catalogo):
        # nessuna sovrapposizione possibile per costruzione.
        assert admin_items.isdisjoint(second_items)
        assert len(admin_items) > 10
        assert len(second_items) > 10

        # L'admin spunta "conservato" su un suo oggetto...
        admin_ti = next(ti for ti in trip.trip_items if ti.user_id == admin.id)
        admin_ti.conservato = True
        admin_ti.missing_qty = 3
        db.session.commit()

        # ...e questo NON deve influenzare in alcun modo la riga corrispondente
        # (stesso nome oggetto) dell'altro collaboratore.
        second_ti_same_name = next(
            (ti for ti in trip.trip_items if ti.user_id == second.id and ti.item.name == admin_ti.item.name),
            None,
        )
        assert second_ti_same_name is not None
        assert second_ti_same_name.id != admin_ti.id
        assert second_ti_same_name.conservato is False
        assert second_ti_same_name.missing_qty == 0

        # Anche le valigie attive sono indipendenti: rimuoverne una all'admin
        # non deve toccare quelle del collaboratore.
        admin_luggages = [tl for tl in trip.trip_luggages if tl.user_id == admin.id]
        second_luggages = [tl for tl in trip.trip_luggages if tl.user_id == second.id]
        assert len(admin_luggages) == 2
        assert len(second_luggages) == 2
        assert {tl.id for tl in admin_luggages}.isdisjoint({tl.id for tl in second_luggages})


def test_deleting_item_only_affects_owner_not_shared_trip_collaborators(app):
    """
    Verifica esplicita richiesta dall'utente: eliminare un oggetto dal
    proprio catalogo elimina SOLO per chi lo elimina, non per tutti —
    nemmeno per un collaboratore dello STESSO viaggio condiviso, che ha
    un proprio oggetto (con lo stesso nome) completamente indipendente
    (per costruzione: vedi TripItem, ogni collaboratore fa sempre
    riferimento a un Item diverso, mai condiviso). Copre sia
    l'archiviazione (che non tocca comunque il DB di nessuno) sia
    l'eliminazione DEFINITIVA (che invece cancella righe dal DB — è lì
    che un bug di isolamento sarebbe più pericoloso).
    """
    with app.app_context():
        admin = User.query.first()
        second = _make_second_user(app)
        trip = _make_trip(admin, days=4)
        db.session.add(TripShare(trip_id=trip.id, user_id=second.id))
        db.session.commit()

        sync_trip_items(trip, admin)
        ensure_default_trip_luggages(trip, second)
        sync_trip_items(trip, second)

        admin_ti = next(ti for ti in trip.trip_items if ti.user_id == admin.id)
        shared_name = admin_ti.item.name
        admin_item_id = admin_ti.item_id
        second_ti = next(
            ti for ti in trip.trip_items if ti.user_id == second.id and ti.item.name == shared_name
        )
        second_item_id = second_ti.item_id
        assert admin_item_id != second_item_id  # oggetti diversi, per costruzione

        admin_id, second_id = admin.id, second.id
        trip_id = trip.id

    # L'admin elimina DEFINITIVAMENTE il proprio oggetto (deve prima
    # archiviarlo: vedi catalog.delete_item).
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    client.post(f"/catalogo/oggetti/{admin_item_id}/archivia", follow_redirects=True)
    resp = client.post(f"/catalogo/oggetti/{admin_item_id}/elimina", follow_redirects=True)
    assert "eliminato definitivamente" in resp.data.decode("utf-8")

    with app.app_context():
        # L'oggetto dell'admin (e la sua riga in questo viaggio) è sparito...
        assert Item.query.get(admin_item_id) is None
        assert TripItem.query.filter_by(item_id=admin_item_id).first() is None

        # ...ma l'oggetto OMONIMO del collaboratore, e la sua riga nello
        # STESSO viaggio, restano intatti: l'eliminazione non ha
        # attraversato l'isolamento per-utente.
        second_item_still_there = Item.query.get(second_item_id)
        assert second_item_still_there is not None
        assert second_item_still_there.owner_id == second_id
        second_ti_still_there = TripItem.query.filter_by(item_id=second_item_id, user_id=second_id).first()
        assert second_ti_still_there is not None
        assert second_ti_still_there.trip_id == trip_id


def test_trip_share_grants_access_but_not_ownership(app):
    with app.app_context():
        admin = User.query.first()
        second = _make_second_user(app)
        trip = _make_trip(admin, days=5)

        assert trip.is_accessible_by(second) is False
        db.session.add(TripShare(trip_id=trip.id, user_id=second.id))
        db.session.commit()

        assert trip.is_accessible_by(second) is True
        assert trip.owner_id == admin.id  # la proprietà non cambia
        ids = {t.id for t in accessible_trips_query(second).all()}
        assert trip.id in ids


def test_shopping_summary_groups_by_assigned_buyer(app):
    with app.app_context():
        admin = User.query.first()
        second = _make_second_user(app)
        trip = _make_trip(admin, days=4)
        db.session.add(TripShare(trip_id=trip.id, user_id=second.id))
        db.session.commit()
        sync_trip_items(trip, admin)

        ti = trip.trip_items[0]
        ti.missing_qty = 2
        db.session.commit()

        summary = trip_shopping_summary(trip)
        buyers = {g["user"].id: len(g["missing_items"]) for g in summary}
        assert buyers[admin.id] == 1  # non riassegnato: resta a chi l'ha segnalato
        assert buyers[second.id] == 0

        # Riassegna l'acquisto al secondo utente.
        ti.assigned_buyer_id = second.id
        db.session.commit()
        summary2 = trip_shopping_summary(trip)
        buyers2 = {g["user"].id: len(g["missing_items"]) for g in summary2}
        assert buyers2[admin.id] == 0
        assert buyers2[second.id] == 1


def test_recompute_updates_target_only_never_luggage_quantity(app):
    """recompute_automatic_quantities aggiorna SOLO target_qty: la distribuzione
    nelle valigie resta quella scelta a mano dall'utente, mai toccata."""
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Calze test", category_id=cat.id,
                    quantity_rule=QuantityRule.PER_DAY, per_day_extra=1,
                    default_luggage_type=LuggageType.STIVA)
        db.session.add(item)
        db.session.commit()

        trip = _make_trip(admin, days=5)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        assert ti.target_qty == 6
        assert ti.total_qty == 0

        # L'utente mette a mano 2 calze in una valigia (scelta sua, non
        # legata alla tipologia predefinita dell'oggetto).
        tl = trip.trip_luggages[0]
        qty_row = next(q for q in ti.quantities if q.trip_luggage_id == tl.id)
        qty_row.quantity = 2
        db.session.commit()

        trip.end_date = trip.end_date + timedelta(days=5)  # ora 10 giorni
        db.session.commit()
        updated = recompute_automatic_quantities(trip, admin)

        db.session.refresh(ti)
        assert updated >= 1
        assert ti.target_qty == 11  # ricalcolato
        assert ti.total_qty == 2    # INVARIATO: mai toccato dal ricalcolo


def test_resync_trip_with_catalog_adds_and_removes_archived(app):
    """
    Richiesta esplicita: il pulsante "Ricalcola" deve, oltre al
    ricalcolo delle quantità (già coperto dal test precedente),
    aggiungere gli oggetti nuovi del catalogo, rimuovere quelli nel
    frattempo archiviati, e riallineare l'ordine di TUTTI gli oggetti
    del viaggio a quello attuale del catalogo.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        a = Item(owner_id=admin.id, name="Ricalcola A", category_id=cat.id, sort_order=0)
        b = Item(owner_id=admin.id, name="Ricalcola B", category_id=cat.id, sort_order=1)
        db.session.add_all([a, b])
        db.session.commit()
        a_id, b_id = a.id, b.id

        trip = _make_trip(admin, days=3)
        # Viaggio in programma (da domani): dalla v3.28.0 un oggetto archiviato
        # lascia solo i viaggi non ancora iniziati.
        trip.start_date = date.today() + timedelta(days=1)
        trip.end_date = date.today() + timedelta(days=3)
        db.session.commit()
        sync_trip_items(trip, admin)
        ti_a = TripItem.query.filter_by(trip_id=trip.id, item_id=a_id).first()
        ti_b = TripItem.query.filter_by(trip_id=trip.id, item_id=b_id).first()
        assert ti_a is not None and ti_b is not None
        assert ti_a.sort_order == 0 and ti_b.sort_order == 1

        # Un terzo oggetto viene aggiunto al catalogo DOPO la sincronizzazione
        # del viaggio: non c'è ancora nessuna riga per lui in questo viaggio.
        c = Item(owner_id=admin.id, name="Ricalcola C (nuovo)", category_id=cat.id, sort_order=2)
        db.session.add(c)
        db.session.commit()
        c_id = c.id
        assert TripItem.query.filter_by(trip_id=trip.id, item_id=c_id).first() is None

        # B viene archiviato dal catalogo DOPO essere già stato aggiunto al viaggio.
        b_obj = Item.query.get(b_id)
        b_obj.archived = True
        # A viene spostato dopo C nell'ordine del catalogo.
        a_obj = Item.query.get(a_id)
        a_obj.sort_order = 5
        c_obj = Item.query.get(c_id)
        c_obj.sort_order = 1
        db.session.commit()

        result = resync_trip_with_catalog(trip, admin)
        assert result == {"added": 1, "removed": 1}

        assert TripItem.query.filter_by(trip_id=trip.id, item_id=b_id).first() is None  # rimosso
        ti_c = TripItem.query.filter_by(trip_id=trip.id, item_id=c_id).first()
        assert ti_c is not None and ti_c.sort_order == 1  # aggiunto, ordine del catalogo
        # v3.29.0: "Ricalcola" non tocca più l'ordine (quello scelto per il
        # viaggio resta; il catalogo lo porta già da sé quando lo si riordina).
        ti_a_refreshed = TripItem.query.filter_by(trip_id=trip.id, item_id=a_id).first()
        assert ti_a_refreshed.sort_order == 0

        # Richiamarlo di nuovo non cambia più nulla (idempotente).
        assert resync_trip_with_catalog(trip, admin) == {"added": 0, "removed": 0}


def test_resync_trip_with_catalog_only_touches_own_trip_items(app):
    """Su un viaggio condiviso, resync_trip_with_catalog per un utente non deve mai toccare le righe dell'altro."""
    with app.app_context():
        admin = User.query.first()
        second = _make_second_user(app)
        trip = _make_trip(admin, days=3)
        db.session.add(TripShare(trip_id=trip.id, user_id=second.id))
        db.session.commit()

        sync_trip_items(trip, admin)
        ensure_default_trip_luggages(trip, second)
        sync_trip_items(trip, second)

        second_ids_before = {ti.id for ti in trip.trip_items if ti.user_id == second.id}
        second_sort_orders_before = {ti.id: ti.sort_order for ti in trip.trip_items if ti.user_id == second.id}

        # L'admin archivia uno dei SUOI oggetti e richiama il resync.
        admin_item = next(ti.item for ti in trip.trip_items if ti.user_id == admin.id)
        admin_item.archived = True
        db.session.commit()
        resync_trip_with_catalog(trip, admin)

        second_ids_after = {ti.id for ti in trip.trip_items if ti.user_id == second.id}
        second_sort_orders_after = {ti.id: ti.sort_order for ti in trip.trip_items if ti.user_id == second.id}
        assert second_ids_after == second_ids_before
        assert second_sort_orders_after == second_sort_orders_before


def test_ricalcola_route_flash_message_summarizes_all_changes(app):
    """Verifica end-to-end via HTTP: il pulsante Ricalcola nel workspace del viaggio applica tutte le modifiche e lo riporta lì."""
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        stale = Item(owner_id=admin.id, name="Da rimuovere con Ricalcola", category_id=cat.id)
        db.session.add(stale)
        db.session.commit()
        trip = _make_trip(admin, days=3)
        # Viaggio in programma (da domani): dalla v3.28.0 un oggetto archiviato
        # lascia solo i viaggi non ancora iniziati.
        trip.start_date = date.today() + timedelta(days=1)
        trip.end_date = date.today() + timedelta(days=3)
        db.session.commit()
        trip_id = trip.id
        sync_trip_items(trip, admin)
        stale.archived = True
        fresh = Item(owner_id=admin.id, name="Da aggiungere con Ricalcola", category_id=cat.id)
        db.session.add(fresh)
        db.session.commit()

    resp = client.post(f"/viaggi/{trip_id}/ricalcola", follow_redirects=True)
    body = resp.data.decode("utf-8")
    assert "oggetti aggiunti dal catalogo" in body
    assert "oggetti rimossi" in body

    with app.app_context():
        assert "Da aggiungere con Ricalcola" in [ti.item.name for ti in TripItem.query.filter_by(trip_id=trip_id).all()]
        assert "Da rimuovere con Ricalcola" not in [ti.item.name for ti in TripItem.query.filter_by(trip_id=trip_id).all()]


def test_trip_stats_includes_weight_per_luggage(app):
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Libro test", category_id=cat.id, weight_grams=400)
        db.session.add(item)
        db.session.commit()

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        stiva_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.STIVA)
        qty_row = next(q for q in ti.quantities if q.trip_luggage_id == stiva_tl.id)
        qty_row.quantity = 3
        db.session.commit()

        stats = trip_stats(trip, admin)
        stiva_stats = next(l for l in stats["luggages"] if l["trip_luggage_id"] == stiva_tl.id)
        assert stiva_stats["content_weight_grams"] == 1200  # 400g * 3


def test_decimal_comma_float_field_follows_italian_convention(app):
    """
    Bug reale segnalato dall'utente: modificare una valigia (es. rinominare
    "Bagaglio a mano") falliva SENZA alcun errore visibile se il campo
    peso/capacità veniva scritto con la virgola come separatore decimale
    (abitudine naturale in italiano), perché WTForms si aspettava il
    punto. Il salvataggio dell'intero form falliva silenziosamente, dando
    l'impressione che "non si salvi il nome".

    La correzione segue la convenzione italiana/internazionale ESATTA
    (non una semplice tolleranza punto-o-virgola): il PUNTO è SEMPRE il
    separatore delle migliaia, la VIRGOLA è SEMPRE quello decimale.
    Vedi app/forms.py::DecimalCommaFloatField e app/utils.py::parse_number_it.
    """
    from app.forms import LuggageForm

    # Virgola come decimale: il caso del bug originale.
    with app.test_request_context(
        method="POST",
        data={
            "name": "Bagaglio a mano RINOMINATO", "brand": "", "tipologia": "cabina",
            "weight_kg": "2,5", "capacity_liters": "40,0", "notes": "",
        },
    ):
        form = LuggageForm(meta={"csrf": False})
        assert form.validate() is True, form.errors
        assert form.weight_kg.data == 2.5
        assert form.capacity_liters.data == 40.0

    # Punto come separatore delle MIGLIAIA (non decimale!): "1.500" -> 1500,
    # non 1.5 (usiamo il peso in grammi di un oggetto, dove 1500 è plausibile;
    # il peso di una valigia in kg ha un massimo di 200, quindi non si presta).
    from app.forms import ItemForm
    with app.app_context():
        from app.models import Category, User
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
    with app.test_request_context(
        method="POST",
        data={
            "item_title": "Laptop", "category_id": str(cat.id), "quantity_rule": "manual",
            "fixed_qty": "1", "per_day_extra": "1", "default_luggage_type": "",
            "weight_grams": "1.500", "notes": "",
        },
    ):
        item_form = ItemForm(meta={"csrf": False})
        item_form.category_id.choices = [(cat.id, cat.name)]
        item_form.default_luggage_type.choices = [("", "—")]
        assert item_form.validate() is True, item_form.errors
        assert item_form.weight_grams.data == 1500.0

    # Punto E virgola insieme: "1.500,25" -> 1500.25 (caso non ambiguo).
    with app.test_request_context(
        method="POST",
        data={
            "name": "Baule", "brand": "", "tipologia": "stiva",
            "weight_kg": "150,25", "capacity_liters": "", "notes": "",
        },
    ):
        form = LuggageForm(meta={"csrf": False})
        assert form.validate() is True, form.errors
        assert form.weight_kg.data == 150.25


def test_decimal_comma_float_field_round_trips_existing_values(app):
    """
    Un valore già salvato (es. 2.5) deve ripresentarsi nel campo in
    formato italiano ("2,5") e, se ripresentato SENZA modifiche, deve
    tornare a salvarsi come lo stesso identico numero — non deve MAI
    corrompersi in un valore diverso solo perché si riapre il modulo e
    si preme "Salva" senza toccare quel campo.
    """
    from app.forms import DecimalCommaFloatField
    from wtforms import Form as BaseForm

    class _F(BaseForm):
        peso = DecimalCommaFloatField()

    # Valore piccolo, sotto le migliaia.
    f = _F(data={"peso": 2.5})
    assert f.peso._value() == "2,5"

    # Valore sopra le migliaia: deve ripresentarsi con il punto raggruppante.
    f2 = _F(data={"peso": 1500.0})
    assert f2.peso._value() == "1.500"


def test_deleting_luggage_cascades_to_trip_luggage(app):
    """
    Bug reale segnalato dall'utente: eliminare una valigia ancora attiva
    in un viaggio lasciava un riferimento "orfano" in TripLuggage
    (SQLite non applica di default i vincoli di integrità referenziale),
    causando un crash su Home/Viaggi ("AttributeError: 'NoneType' object
    has no attribute 'tipologia'"). Ora l'eliminazione di una Luggage
    deve rimuovere automaticamente anche le TripLuggage (e le relative
    TripItemQty) che la usano — vedi models.py, cascade su Luggage.trip_luggages.
    """
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=5)

        extra = Luggage(owner_id=admin.id, name="Zaino da eliminare", tipologia=LuggageType.ZAINO)
        db.session.add(extra)
        db.session.commit()

        tl = TripLuggage(trip_id=trip.id, luggage_id=extra.id, user_id=admin.id, sort_order=99)
        db.session.add(tl)
        db.session.commit()
        tl_id = tl.id

        sync_trip_items(trip, admin)
        # Aggiunge una quantità su questa valigia, per verificare che anche
        # TripItemQty venga ripulita a cascata (sync_trip_items ha già
        # creato la riga per ogni valigia attiva: la aggiorniamo).
        ti = trip.trip_items[0]
        qty_row = next(q for q in ti.quantities if q.trip_luggage_id == tl_id)
        qty_row.quantity = 2
        db.session.commit()

        db.session.delete(extra)
        db.session.commit()

        assert TripLuggage.query.get(tl_id) is None
        assert TripItemQty.query.filter_by(trip_luggage_id=tl_id).count() == 0

        # E soprattutto: la pagina che prima andava in errore ora funziona.
        stats = trip_stats(trip, admin)
        assert all(lug["trip_luggage_id"] != tl_id for lug in stats["luggages"])


def test_status_is_fully_automatic_from_target_vs_quantities(app):
    """
    Nuova logica di stato (v2.2): niente più check manuale "conservato".
    - obiettivo 0/non impostato -> non_necessario (grigio)
    - obiettivo > 0 ma somma nelle valigie < obiettivo -> da_preparare (giallo)
    - somma nelle valigie >= obiettivo -> conservato (verde)
    - missing_qty > 0 ha sempre la priorità più alta -> da_comprare (rosso)
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Test stato", category_id=cat.id)
        db.session.add(item)
        db.session.commit()

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        tl = trip.trip_luggages[0]

        # Nessun obiettivo impostato -> grigio, anche a costo zero.
        assert ti.target_qty in (None, 0)
        assert ti.status == "non_necessario"

        # Obiettivo impostato, ancora nulla nelle valigie -> giallo.
        ti.target_qty = 5
        db.session.commit()
        assert ti.status == "da_preparare"

        # Parzialmente riempito, sotto l'obiettivo -> ancora giallo.
        qty_row = next(q for q in ti.quantities if q.trip_luggage_id == tl.id)
        qty_row.quantity = 3
        db.session.commit()
        assert ti.total_qty == 3
        assert ti.status == "da_preparare"
        assert ti.is_overflowing is False

        # Raggiunto l'obiettivo esatto -> verde.
        qty_row.quantity = 5
        db.session.commit()
        assert ti.status == "conservato"
        assert ti.is_overflowing is False

        # Superato l'obiettivo -> resta verde, ma segnalato come "in eccesso".
        qty_row.quantity = 7
        db.session.commit()
        assert ti.status == "conservato"
        assert ti.is_overflowing is True

        # Qualcosa da comprare ha SEMPRE la priorità, anche se l'obiettivo è già raggiunto.
        ti.missing_qty = 1
        db.session.commit()
        assert ti.status == "da_comprare"


def test_reorder_items_persists_within_category(app):
    """Il riordino manuale (trascinamento) aggiorna sort_order e non tocca la categoria."""
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        i1 = Item(owner_id=admin.id, name="Uno", category_id=cat.id, sort_order=0)
        i2 = Item(owner_id=admin.id, name="Due", category_id=cat.id, sort_order=1)
        i3 = Item(owner_id=admin.id, name="Tre", category_id=cat.id, sort_order=2)
        db.session.add_all([i1, i2, i3])
        db.session.commit()

        client = app.test_client()
        client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
        client.post(
            "/account/password",
            data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
            follow_redirects=True,
        )

        resp = client.post("/api/riordina-oggetti", json={"item_ids": [i3.id, i1.id, i2.id]})
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True

        db.session.refresh(i1)
        db.session.refresh(i2)
        db.session.refresh(i3)
        # Posti relativi: nella categoria ci sono anche altri oggetti, che
        # restano dove sono (v3.29.0).
        assert i3.sort_order < i1.sort_order < i2.sort_order


def test_reorder_items_rejects_mixed_categories(app):
    """Non si può riordinare mischiando oggetti di categorie diverse (si sposta solo dal Catalogo)."""
    with app.app_context():
        admin = User.query.first()
        cats = Category.query.filter_by(owner_id=admin.id).all()[:2]
        i1 = Item(owner_id=admin.id, name="Uno", category_id=cats[0].id)
        i2 = Item(owner_id=admin.id, name="Due", category_id=cats[1].id)
        db.session.add_all([i1, i2])
        db.session.commit()

        client = app.test_client()
        client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
        client.post(
            "/account/password",
            data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
            follow_redirects=True,
        )

        resp = client.post("/api/riordina-oggetti", json={"item_ids": [i1.id, i2.id]})
        assert resp.status_code == 400
        assert resp.get_json()["ok"] is False


def test_shopping_panel_fragment_reflects_live_state(app):
    """La route del frammento lista spesa riflette subito lo stato (per l'aggiornamento senza reload)."""
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = trip.trip_items[0]

        client = app.test_client()
        client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
        client.post(
            "/account/password",
            data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
            follow_redirects=True,
        )

        resp = client.get(f"/viaggi/{trip.id}/spesa-frammento")
        assert resp.status_code == 200
        assert "Niente da comprare" in resp.data.decode("utf-8")

        # missing_qty è limitato al totale nelle valigie (0, qui): impostiamo
        # prima una quantità in una valigia per poter segnare "ne mancano 3"
        # (sync_trip_items ha già creato la riga per ogni valigia attiva).
        tl = trip.trip_luggages[0]
        qty_row = next(q for q in ti.quantities if q.trip_luggage_id == tl.id)
        qty_row.quantity = 3
        db.session.commit()

        client.post("/api/mancante", json={"trip_item_id": ti.id, "missing_qty": 3})
        resp = client.get(f"/viaggi/{trip.id}/spesa-frammento")
        assert "manca 3" in resp.data.decode("utf-8")
        assert f'data-mark-purchased="{ti.id}"' in resp.data.decode("utf-8")


def test_worn_item_counts_toward_target_with_correct_label(app):
    """
    "Indossato" è una QUANTITÀ (non un semplice sì/no) e conta insieme
    alle quantità nelle valigie per raggiungere l'obiettivo. Uno stato
    a parte, "da_indossare" (azzurro), distingue il caso "pronto SOLO
    indossando" da "conservato" (verde, richiede qualcosa nella
    valigia) — richiesta esplicita: un oggetto così non va incluso
    nella ricerca "In valigia". "Da comprare" mantiene comunque la
    priorità più alta.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Giacca pesante", category_id=cat.id)
        db.session.add(item)
        db.session.commit()

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)

        # Senza obiettivo impostato, indossato da solo non basta: resta grigio
        # (l'obiettivo è sempre ciò che decide se l'oggetto serve o no).
        ti.indossato_qty = 1
        db.session.commit()
        assert ti.status == "non_necessario"

        # Obiettivo 1, tutto indossato, niente in valigia -> stato dedicato "da_indossare".
        ti.target_qty = 1
        db.session.commit()
        assert ti.status == "da_indossare"
        assert ti.status_label == "Da indossare"
        assert ti.is_overflowing is False

        # Obiettivo 2: 1 indossato + 1 in valigia -> resta "conservato" (misto), con etichetta esplicita.
        ti.target_qty = 2
        tl = trip.trip_luggages[0]
        qty_row = next(q for q in ti.quantities if q.trip_luggage_id == tl.id)
        qty_row.quantity = 1
        db.session.commit()
        assert ti.status == "conservato"
        assert ti.status_label == "In valigia / da indossare"

        # Solo in valigia, niente indossato -> l'etichetta torna quella normale.
        ti.indossato_qty = 0
        db.session.commit()
        assert ti.status == "da_preparare"  # 1 in valigia < obiettivo 2
        assert ti.status_label == "Da preparare"

        # "Da comprare" mantiene comunque la priorità più alta.
        ti.missing_qty = 1
        db.session.commit()
        assert ti.status == "da_comprare"


def test_set_indossato_qty_via_api(app):
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = trip.trip_items[0]
        ti.target_qty = 2
        db.session.commit()

        client = app.test_client()
        client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
        client.post(
            "/account/password",
            data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
            follow_redirects=True,
        )

        resp = client.post("/api/indossato", json={"trip_item_id": ti.id, "quantity": 2})
        payload = resp.get_json()
        assert payload["ok"] is True
        assert payload["indossato_qty"] == 2
        assert payload["status"] == "da_indossare"

        resp = client.post("/api/indossato", json={"trip_item_id": ti.id, "quantity": 0})
        assert resp.get_json()["indossato_qty"] == 0


def test_luggage_display_labels_disambiguates_same_tipologia(app):
    """
    Bug reale: con due valigie della stessa tipologia (es. due da cabina)
    lo stepper mostrava la stessa etichetta breve per entrambe, senza modo
    di distinguerle. Ora, solo quando serve, si aggiunge un riferimento
    alla valigia specifica.
    """
    with app.app_context():
        admin = User.query.first()
        cabina1 = Luggage(owner_id=admin.id, brand="Rimowa", name="Classic Cabin", tipologia=LuggageType.CABINA)
        cabina2 = Luggage(owner_id=admin.id, brand="Samsonite", name="Cosmolite Cabin", tipologia=LuggageType.CABINA)
        zaino = Luggage(owner_id=admin.id, brand="Osprey", name="Farpoint", tipologia=LuggageType.ZAINO)
        db.session.add_all([cabina1, cabina2, zaino])
        db.session.commit()

        # Viaggio costruito SENZA le valigie di default (niente
        # ensure_default_trip_luggages), per avere il pieno controllo su
        # quali valigie sono attive in questo test.
        trip = Trip(owner_id=admin.id, destination="Kyoto", start_date=date.today(), end_date=date.today() + timedelta(days=2))
        db.session.add(trip)
        db.session.commit()
        db.session.add_all([
            TripLuggage(trip_id=trip.id, luggage_id=cabina1.id, user_id=admin.id, sort_order=0),
            TripLuggage(trip_id=trip.id, luggage_id=cabina2.id, user_id=admin.id, sort_order=1),
            TripLuggage(trip_id=trip.id, luggage_id=zaino.id, user_id=admin.id, sort_order=2),
        ])
        db.session.commit()

        my_luggages = user_trip_luggages(trip, admin)
        labels = luggage_display_labels(my_luggages)

        tl_cabina1 = next(tl for tl in my_luggages if tl.luggage_id == cabina1.id)
        tl_cabina2 = next(tl for tl in my_luggages if tl.luggage_id == cabina2.id)
        tl_zaino = next(tl for tl in my_luggages if tl.luggage_id == zaino.id)

        # Le due "Cabina" sono distinguibili...
        assert labels[tl_cabina1.id] != labels[tl_cabina2.id]
        assert "Rimowa" in labels[tl_cabina1.id]
        assert "Samsonite" in labels[tl_cabina2.id]
        # ...ma lo Zaino, unico del suo tipo, resta semplice.
        assert labels[tl_zaino.id] == "Zaino"


def test_mismatch_info_included_in_quantity_payload(app):
    """
    Bug reale: l'avviso "valigia sbagliata" era calcolato solo lato
    server nel template, quindi compariva solo dopo un ricaricamento
    completo della pagina, mai dopo una modifica dal vivo dello stepper.
    Ora la risposta di /api/quantita include l'informazione, così il
    JS può mostrarlo/nasconderlo all'istante.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Cappello", category_id=cat.id, default_luggage_type=LuggageType.STIVA)
        db.session.add(item)
        db.session.commit()

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)

        client = app.test_client()
        client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
        client.post(
            "/account/password",
            data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
            follow_redirects=True,
        )

        resp = client.post("/api/quantita", json={
            "trip_item_id": ti.id, "trip_luggage_id": cabina_tl.id, "quantity": 1,
        })
        payload = resp.get_json()
        assert payload["mismatches"][str(cabina_tl.id)] is True
        assert "stiva" in payload["mismatch_message"].lower()


def test_indossa_is_a_position_choice_not_a_real_luggage_type(app):
    """
    Richiesta esplicita: "Indossa" va aggiunto SOLO alle scelte di
    posizione predefinita di un oggetto (Item.default_luggage_type) —
    non esiste una valigia reale "Indossa" da poter possedere, quindi
    NON deve comparire tra le scelte del form per creare/modificare una
    valigia (LuggageForm.tipologia, che usa LuggageType.CHOICES).
    """
    assert LuggageType.INDOSSA == "indossa"
    assert LuggageType.INDOSSA not in dict(LuggageType.CHOICES)
    assert LuggageType.INDOSSA in dict(LuggageType.POSITION_CHOICES)
    assert LuggageType.LABELS[LuggageType.INDOSSA] == "Indossa"

    with app.app_context():
        from app.forms import LuggageForm, ItemForm
        assert "indossa" not in dict(LuggageForm().tipologia.choices)
        assert "indossa" in dict(ItemForm().default_luggage_type.choices)


def test_item_mismatch_hint_grammatically_correct_for_indossa_and_real_luggage(app):
    """
    Bug reale potenziale, corretto preventivamente: la frase per
    l'avviso "posizione sbagliata" era costruita a mano in DUE punti
    (tooltip del workspace e messaggio di /api/quantita) come "andrebbe
    messo nella valigia da {label}" — con "Indossa" come label
    diventerebbe "andrebbe messo nella valigia da indossa", che non ha
    senso. Item.mismatch_hint centralizza la frase giusta per entrambi
    i casi, usata da entrambi i punti.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        real = Item(owner_id=admin.id, name="Cappello", category_id=cat.id, default_luggage_type=LuggageType.STIVA)
        indossa = Item(owner_id=admin.id, name="Giacca pesante", category_id=cat.id, default_luggage_type=LuggageType.INDOSSA)
        db.session.add_all([real, indossa])
        db.session.commit()

        assert real.mismatch_hint == "andrebbe messo nella valigia da stiva"
        assert indossa.mismatch_hint == "andrebbe indossato, non messo in valigia"
        assert "valigia da indossa" not in indossa.mismatch_hint


def test_indossa_position_warns_only_if_packed_not_if_worn(app):
    """
    "Va conteggiato nella schermata del viaggio come oggetto da
    indossare": un oggetto con posizione predefinita "Indossa" sfrutta
    il meccanismo già esistente di TripItem.indossato_qty (che conta
    già a tutti gli effetti come "pronto", vedi total_ready_qty) — se
    lo segni come indossato NON scatta alcun avviso, ma se lo metti
    comunque in una valigia vera sì (has_luggage_mismatch), esattamente
    come per qualunque altra posizione predefinita.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Giacca pesante", category_id=cat.id, default_luggage_type=LuggageType.INDOSSA)
        db.session.add(item)
        db.session.commit()

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)

        # Segnato come indossato: nessun avviso, e conta come pronto.
        ti.indossato_qty = 1
        db.session.commit()
        assert ti.has_luggage_mismatch(cabina_tl.id) is False
        assert ti.total_ready_qty == 1

        # Messo (anche) in una valigia vera: avviso.
        qty_row = next(q for q in ti.quantities if q.trip_luggage_id == cabina_tl.id)
        qty_row.quantity = 1
        db.session.commit()
        assert ti.has_luggage_mismatch(cabina_tl.id) is True


def test_shared_luggage_lets_other_collaborator_add_own_items_and_sums_weight(app):
    """
    Nuova funzione: il proprietario di una valigia la condivide con un
    altro collaboratore del viaggio, che può metterci dentro le PROPRIE
    cose (anche oggetti che il proprietario non ha nel suo catalogo). Il
    peso della valigia condivisa somma il contributo di entrambi.
    """
    with app.app_context():
        admin = User.query.first()
        anna = User(username="anna", full_name="Anna", must_change_password=False)
        anna.set_password("password123")
        db.session.add(anna)
        db.session.commit()
        provision_new_user_defaults(anna)

        trip = _make_trip(admin, days=3)
        db.session.add(TripShare(trip_id=trip.id, user_id=anna.id))
        db.session.commit()

        admin_cabina = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)

        # Prima di condividere: Anna non può usare la valigia di admin.
        sync_trip_items(trip, anna)
        assert admin_cabina.id not in {tl.id for tl in user_trip_luggages(trip, anna)}

        # L'admin condivide la valigia con Anna.
        db.session.add(TripLuggageShare(trip_luggage_id=admin_cabina.id, shared_with_user_id=anna.id))
        db.session.commit()

        # Ora Anna la vede tra le proprie valigie utilizzabili...
        assert admin_cabina.id in {tl.id for tl in user_trip_luggages(trip, anna)}

        # ...e ci può mettere un SUO oggetto (che admin non ha nel catalogo).
        cat_anna = Category.query.filter_by(owner_id=anna.id).first()
        anna_item = Item(owner_id=anna.id, name="Solo di Anna", category_id=cat_anna.id, weight_grams=500)
        db.session.add(anna_item)
        db.session.commit()
        sync_trip_items(trip, anna)
        anna_ti = next(t for t in trip.trip_items if t.item_id == anna_item.id and t.user_id == anna.id)

        client = app.test_client()
        client.post("/login", data={"username": "anna", "password": "password123"}, follow_redirects=True)
        client.post(
            "/account/password",
            data={"current_password": "password123", "new_password": "nuova123", "confirm_password": "nuova123"},
            follow_redirects=True,
        )
        resp = client.post("/api/quantita", json={
            "trip_item_id": anna_ti.id, "trip_luggage_id": admin_cabina.id, "quantity": 2,
        })
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True

        # Il peso nella valigia condivisa somma il contributo di Anna
        # (vista dal PROPRIETARIO admin, non solo da Anna stessa).
        stats = trip_stats(trip, admin)
        lug_stats = next(l for l in stats["luggages"] if l["trip_luggage_id"] == admin_cabina.id)
        assert lug_stats["is_shared"] is True
        assert lug_stats["content_weight_grams"] == 1000  # 500g * 2


def test_cover_upload_and_position(app, tmp_path):
    """Caricamento manuale della copertina + posizionamento trascinabile salvato."""
    import io

    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=3)
        trip_id = trip.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    fake_jpeg = io.BytesIO(b"\xff\xd8\xff\xe0" + b"0" * 100)  # intestazione JPEG minima, basta per il test
    resp = client.post(
        f"/viaggi/{trip_id}/copertina/carica",
        data={"cover_file": (fake_jpeg, "cover.jpg")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "Immagine caricata" in resp.data.decode("utf-8")

    with app.app_context():
        refreshed = Trip.query.get(trip_id)
        assert refreshed.cover_image_is_upload is True
        assert refreshed.cover_image_url == f"/viaggi/{trip_id}/copertina/file"

    resp = client.get(f"/viaggi/{trip_id}/copertina/file")
    assert resp.status_code == 200

    resp = client.post(f"/viaggi/{trip_id}/copertina/posizione", json={"x": 20, "y": 80})
    assert resp.status_code == 200
    assert resp.get_json()["position"] == "20.0% 80.0%"

    with app.app_context():
        refreshed = Trip.query.get(trip_id)
        assert refreshed.cover_image_position == "20.0% 80.0%"


def test_cover_search_uses_custom_terms(app, monkeypatch):
    """I termini di ricerca personalizzati, se impostati, sostituiscono la destinazione nella ricerca."""
    captured = {}

    def fake_search_title(candidate, lang):
        captured["candidate"] = candidate
        return None  # non serve trovare nulla, solo verificare COSA viene cercato

    monkeypatch.setattr("app.utils._wiki_search_title", fake_search_title)

    from app.utils import fetch_trip_cover_image
    fetch_trip_cover_image("Parigi", search_terms="Torre Eiffel")
    assert captured["candidate"] == "Torre Eiffel"

    captured.clear()
    fetch_trip_cover_image("Parigi", search_terms=None)
    assert captured["candidate"] != "Torre Eiffel"


def test_item_edit_prev_next_navigation(app):
    """
    Precedente/successivo naviga tra oggetti della STESSA categoria,
    nascosti agli estremi. "Salva oggetto" torna SEMPRE al catalogo
    (mai un Referer/una cronologia da indovinare), ancorato alla riga
    esatta dell'oggetto — vedi catalog.item_detail per il
    comportamento completo.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category(owner_id=admin.id, name="Categoria di prova", sort_order=999)
        db.session.add(cat)
        db.session.commit()
        a = Item(owner_id=admin.id, name="Alfa", category_id=cat.id, sort_order=0)
        b = Item(owner_id=admin.id, name="Beta", category_id=cat.id, sort_order=1)
        c = Item(owner_id=admin.id, name="Gamma", category_id=cat.id, sort_order=2)
        db.session.add_all([a, b, c])
        db.session.commit()
        a_id, b_id, c_id, cat_id = a.id, b.id, c.id, cat.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    # Il primo non ha "precedente", ha "successivo".
    resp = client.get(f"/catalogo/oggetti/{a_id}")
    html = resp.data.decode("utf-8")
    assert f"/catalogo/oggetti/{b_id}" in html
    assert "Precedente" not in html

    # Quello di mezzo ha entrambi.
    resp = client.get(f"/catalogo/oggetti/{b_id}")
    html = resp.data.decode("utf-8")
    assert f"/catalogo/oggetti/{a_id}" in html
    assert f"/catalogo/oggetti/{c_id}" in html

    # L'ultimo ha "precedente" ma non "successivo".
    resp = client.get(f"/catalogo/oggetti/{c_id}")
    html = resp.data.decode("utf-8")
    assert f"/catalogo/oggetti/{b_id}" in html
    assert "Successivo" not in html

    # "Salva oggetto" (senza un contesto di viaggio esplicito) torna al
    # catalogo, ancorato esattamente alla riga di QUESTO oggetto — un
    # link fisso, non più una supposizione basata sul Referer/sulla
    # cronologia (bug reale segnalato: "si comporta come il pulsante
    # Indietro del browser") — non più bloccato sulla pagina di
    # modifica stessa.
    resp = client.post(
        f"/catalogo/oggetti/{b_id}",
        data={"item_title": "Beta modificato", "category_id": str(cat_id), "quantity_rule": "manual",
              "fixed_qty": "1", "per_day_extra": "1", "default_luggage_type": "", "weight_grams": "", "notes": ""},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == f"/catalogo/oggetti#item-{b_id}"


def test_item_detail_shows_back_to_trip_button_only_with_valid_param(app):
    """Il pulsante 'torna al viaggio' compare solo se si arriva da un viaggio realmente accessibile."""
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=3)
        trip_id = trip.id
        item = Item.query.filter_by(owner_id=admin.id).first()
        item_id = item.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    resp = client.get(f"/catalogo/oggetti/{item_id}")
    assert "Torna al viaggio" not in resp.data.decode("utf-8")

    resp = client.get(f"/catalogo/oggetti/{item_id}?da_viaggio={trip_id}")
    assert "Torna al viaggio" in resp.data.decode("utf-8")

    resp = client.get(f"/catalogo/oggetti/{item_id}?da_viaggio=999999")
    assert "Torna al viaggio" not in resp.data.decode("utf-8")


def test_shopping_badge_always_in_dom_for_live_update(app):
    """
    Bug reale: il badge del numero da comprare esisteva nell'HTML SOLO
    se il conteggio era già > 0 al caricamento della pagina — se all'
    apertura non c'era nulla da comprare, il JS non trovava alcun
    elemento da aggiornare quando si aggiungeva il primo oggetto, e il
    badge non appariva mai senza ricaricare. Ora l'elemento esiste
    sempre nel DOM (nascosto via display:none quando il conteggio è 0).
    """
    with app.app_context():
        admin = User.query.first()

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    resp = client.get("/")
    html = resp.data.decode("utf-8")
    assert 'data-nav-shopping-badge' in html
    assert 'display:none;' in html  # nessun oggetto da comprare ancora


def test_stats_live_endpoint_reflects_shared_luggage_from_other_user(app):
    """
    L'endpoint di polling (/stats-live) permette al browser del
    proprietario di una valigia condivisa di scoprire, senza ricaricare
    la pagina, che un altro collaboratore ci ha aggiunto qualcosa.
    """
    with app.app_context():
        admin = User.query.first()
        anna = User(username="anna2", full_name="Anna Due", must_change_password=False)
        anna.set_password("password123")
        db.session.add(anna)
        db.session.commit()
        provision_new_user_defaults(anna)

        trip = _make_trip(admin, days=3)
        db.session.add(TripShare(trip_id=trip.id, user_id=anna.id))
        db.session.commit()
        trip_id = trip.id

        cabina = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        cabina_id = cabina.id
        db.session.add(TripLuggageShare(trip_luggage_id=cabina.id, shared_with_user_id=anna.id))
        db.session.commit()

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    resp = client.get(f"/viaggi/{trip_id}/stats-live")
    lug = next(l for l in resp.get_json()["stats"]["luggages"] if l["trip_luggage_id"] == cabina_id)
    assert lug["packed_qty"] == 0

    # Anna (un'altra sessione) aggiunge qualcosa alla valigia condivisa.
    with app.app_context():
        anna_client_id = User.query.filter_by(username="anna2").first().id
        sync_trip_items(Trip.query.get(trip_id), User.query.get(anna_client_id))
        anna_ti = TripItem.query.filter_by(trip_id=trip_id, user_id=anna_client_id).first()
        qty_row = next(q for q in anna_ti.quantities if q.trip_luggage_id == cabina_id)
        qty_row.quantity = 3
        db.session.commit()

    # L'admin, SENZA fare nulla lui stesso, la vede tramite il polling.
    resp = client.get(f"/viaggi/{trip_id}/stats-live")
    lug = next(l for l in resp.get_json()["stats"]["luggages"] if l["trip_luggage_id"] == cabina_id)
    assert lug["packed_qty"] == 3


def test_workspace_shopping_tab_badge_always_in_dom(app):
    """
    Bug reale (stesso già corretto per il pallino nel menu in alto, ma
    non applicato qui): il pallino sulla scheda "Lista della spesa"
    dentro il viaggio esisteva nell'HTML SOLO se il conteggio era già
    > 0 al caricamento — altrimenti il JS non aveva nulla da aggiornare
    quando si aggiungeva il primo oggetto, e restava invisibile senza
    ricaricare la pagina a mano.
    """
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=3)
        trip_id = trip.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    resp = client.get(f"/viaggi/{trip_id}")
    html = resp.data.decode("utf-8")
    assert 'data-main-tab-shopping-badge' in html
    assert 'display:none;' in html  # nessun oggetto da comprare ancora


def test_export_and_reset_custom_base_catalog(app, tmp_path, monkeypatch):
    """
    L'admin può promuovere gli oggetti/categorie/valigie SPUNTATI COME
    PUBBLICI (Item/Category/Luggage.is_public) a nuovo catalogo di base
    (con tutte le impostazioni, non solo nome/categoria, e ora anche
    modelli e valigie) — usato da quel momento per i nuovi utenti e per
    "Importa catalogo di base". Ciò che NON è spuntato resta privato: non
    deve MAI comparire nel file esportato, nemmeno se è nel catalogo
    attivo dell'admin. Isolato in una cartella temporanea per non
    scrivere nella vera cartella dati del progetto durante il test.
    """
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)

    with app.app_context():
        from app.importer import (
            export_catalog_as_base, has_custom_base_catalog,
            reset_base_catalog_to_default, import_base_catalog_for_user,
        )

        assert has_custom_base_catalog() is False

        admin = User.query.first()
        cat = Category(owner_id=admin.id, name="CategoriaPersonalizzata", sort_order=999, is_public=True)
        db.session.add(cat)
        db.session.commit()
        item = Item(
            owner_id=admin.id, name="OggettoSuMisura", category_id=cat.id,
            quantity_rule=QuantityRule.PER_DAY, per_day_extra=2, weight_grams=250.0,
            default_luggage_type=LuggageType.ZAINO, is_public=True,
        )
        db.session.add(item)
        db.session.commit()
        db.session.add(ItemVariant(item_id=item.id, description="Modello pubblico", weight_grams=100, owned_qty=2))
        db.session.commit()
        lug = Luggage(owner_id=admin.id, name="Valigia pubblica test", tipologia=LuggageType.CABINA, is_public=True)
        db.session.add(lug)
        db.session.commit()

        # Un oggetto NON spuntato come pubblico: non deve mai comparire nell'export.
        item_privato = Item(owner_id=admin.id, name="OggettoPrivatoDaNonEsportare", category_id=cat.id, is_public=False)
        db.session.add(item_privato)
        db.session.commit()

        count = export_catalog_as_base(admin)
        assert count == 1  # solo l'oggetto pubblico, non quello privato
        assert has_custom_base_catalog() is True
        assert (tmp_path / "catalogo_base.json").exists()

        import json
        exported = json.loads((tmp_path / "catalogo_base.json").read_text(encoding="utf-8"))
        exported_names = {i["name"] for i in exported["items"]}
        assert "OggettoSuMisura" in exported_names
        assert "OggettoPrivatoDaNonEsportare" not in exported_names
        assert exported["items"][0]["variants"][0]["description"] == "Modello pubblico"
        assert exported["luggage"][0]["name"] == "Valigia pubblica test"

        # Un nuovo utente importa il catalogo PERSONALIZZATO, con tutte le
        # impostazioni preservate (non solo nome/categoria) — inclusi
        # modelli e valigie, ma SOLO quanto era pubblico.
        nuovo = User(username="nuovoutente", full_name="Nuovo Utente", must_change_password=False)
        nuovo.set_password("password123")
        db.session.add(nuovo)
        db.session.commit()

        summary = import_base_catalog_for_user(nuovo)
        assert summary.items_created > 0

        imported_item = Item.query.filter_by(owner_id=nuovo.id, name="OggettoSuMisura").first()
        assert imported_item is not None
        assert imported_item.quantity_rule == QuantityRule.PER_DAY
        assert imported_item.per_day_extra == 2
        assert imported_item.weight_grams == 250.0
        assert imported_item.default_luggage_type == LuggageType.ZAINO
        assert len(imported_item.variants) == 1
        assert imported_item.variants[0].description == "Modello pubblico"
        assert Item.query.filter_by(owner_id=nuovo.id, name="OggettoPrivatoDaNonEsportare").first() is None
        assert Luggage.query.filter_by(owner_id=nuovo.id, name="Valigia pubblica test").first() is not None

        reset_base_catalog_to_default()
        assert has_custom_base_catalog() is False


def test_service_worker_served_from_root_with_version(app):
    """
    Il service worker per la consultazione offline dev'essere servito
    dalla RADICE del sito (non da /static/), altrimenti il suo controllo
    ("scope") non coprirebbe il resto dell'app — e la sua cache dev'essere
    legata alla versione dell'app, per invalidarsi da sola ad ogni
    aggiornamento.
    """
    client = app.test_client()
    resp = client.get("/sw.js")
    assert resp.status_code == 200
    assert "javascript" in resp.content_type
    body = resp.data.decode("utf-8")
    assert app.config["APP_VERSION"] in body
    assert "caches.open" in body
    # Non deve MAI intercettare le scritture: solo apiFetch + la coda
    # offline gestiscono quelle (vedi static/js/offline.js).
    assert 'req.method !== "GET"' in body
    # Bug reale corretto: una pagina mai visitata offline mostrava
    # silenziosamente la Home (sembrava un link "rotto") invece di una
    # spiegazione chiara.
    assert "/offline-non-disponibile" in body
    assert "caches.match(OFFLINE_URL)" in body


def test_offline_fallback_page_accessible_without_login(app):
    """La pagina di spiegazione offline dev'essere raggiungibile SEMPRE (viene messa in cache all'installazione del service worker, prima di qualunque login)."""
    client = app.test_client()
    resp = client.get("/offline-non-disponibile")
    assert resp.status_code == 200
    assert "non è ancora disponibile offline" in resp.data.decode("utf-8")


def test_item_variants_weight_and_status(app):
    """
    Nuova funzione: un oggetto con "modelli" (es. camicie di taglio
    diverso) traccia quante unità di CIASCUN modello si portano in un
    viaggio, con peso specifico per modello, invece del generico
    conteggio per valigia.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Camicie eleganti", category_id=cat.id)
        db.session.add(item)
        db.session.commit()

        bianca = ItemVariant(item_id=item.id, description="Bianca elegante", weight_grams=200, owned_qty=2)
        blu = ItemVariant(item_id=item.id, description="Blu a righe", weight_grams=220, owned_qty=1)
        db.session.add_all([bianca, blu])
        db.session.commit()

        assert item.has_variants is True

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        ti.target_qty = 3
        db.session.commit()
        trip_luggage_id = trip.trip_luggages[0].id

        client = app.test_client()
        client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
        client.post(
            "/account/password",
            data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
            follow_redirects=True,
        )

        resp = client.post("/api/variante", json={
            "trip_item_id": ti.id, "item_variant_id": bianca.id, "trip_luggage_id": trip_luggage_id, "quantity": 2,
        })
        assert resp.status_code == 200
        payload = resp.get_json()
        assert payload["ok"] is True
        assert payload["variants_total_qty"] == 2

        resp = client.post("/api/variante", json={
            "trip_item_id": ti.id, "item_variant_id": blu.id, "trip_luggage_id": trip_luggage_id, "quantity": 1,
        })
        payload = resp.get_json()
        assert payload["variants_total_qty"] == 3
        assert payload["status"] == "conservato"  # 2+1 = 3 = obiettivo
        # Il peso finisce nel conteggio per QUELLA valigia (bug reale
        # corretto: prima non c'era alcuna valigia collegata).
        luggage_stats = next(l for l in payload["stats"]["luggages"] if l["trip_luggage_id"] == trip_luggage_id)
        assert luggage_stats["content_weight_grams"] == 2 * 200 + 1 * 220

        db.session.refresh(ti)
        assert ti.qty_for_variant(bianca.id) == 2
        assert ti.qty_for_variant(blu.id) == 1
        assert ti.qty_for_variant_in_luggage(bianca.id, trip_luggage_id) == 2
        assert ti.qty_for_luggage(trip_luggage_id) == 3
        assert ti.total_ready_qty == 3


def test_add_edit_delete_item_variant(app):
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Pantaloni", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        item_id = item.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    # v3.29.0: i modelli si scrivono nella pagina dell'oggetto e si
    # salvano col suo unico pulsante.
    from tests.item_page import save_item_page
    resp = save_item_page(client, app, item_id, new_variants=[{"descrizione": "Jeans blu scuro", "peso": "450", "posseduti": "3"}])
    assert resp.status_code == 200
    assert "Jeans blu scuro" in client.get(f"/catalogo/oggetti/{item_id}").data.decode("utf-8")

    with app.app_context():
        item = Item.query.get(item_id)
        assert item.has_variants is True
        variant = item.variants[0]
        variant_id = variant.id
        assert variant.weight_grams == 450
        assert variant.owned_qty == 3

    save_item_page(client, app, item_id, variants={variant_id: {"descrizione": "Jeans blu scurissimo", "peso": "460", "posseduti": "2"}})
    with app.app_context():
        variant = ItemVariant.query.get(variant_id)
        assert (variant.description, variant.weight_grams, variant.owned_qty) == ("Jeans blu scurissimo", 460, 2)

    resp = save_item_page(client, app, item_id, variants={variant_id: {"elimina": "1"}})
    assert resp.status_code == 200
    with app.app_context():
        assert ItemVariant.query.get(variant_id) is None
        assert Item.query.get(item_id).has_variants is False


def test_variant_quantity_cannot_exceed_owned(app):
    """
    Bug reale corretto: non si può segnare di portare più unità di un
    modello di quante se ne possiedono (impostato nella pagina
    dell'oggetto) — sia lato server sia nel limite dello stepper.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Pantaloni test", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        variant = ItemVariant(item_id=item.id, description="Jeans slim", weight_grams=400, owned_qty=2)
        db.session.add(variant)
        db.session.commit()
        variant_id = variant.id

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        ti_id = ti.id
        luggage_ids = [tl.id for tl in trip.trip_luggages]

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    # Entro nel limite: consentito.
    resp = client.post("/api/variante", json={
        "trip_item_id": ti_id, "item_variant_id": variant_id, "trip_luggage_id": luggage_ids[0], "quantity": 2,
    })
    assert resp.get_json()["ok"] is True

    # Oltre il posseduto, nella STESSA valigia: rifiutato con un messaggio chiaro.
    resp = client.post("/api/variante", json={
        "trip_item_id": ti_id, "item_variant_id": variant_id, "trip_luggage_id": luggage_ids[0], "quantity": 3,
    })
    payload = resp.get_json()
    assert resp.status_code == 400
    assert payload["ok"] is False
    assert "Jeans slim" in payload["error"]

    # Oltre il posseduto SOMMANDO più valigie: rifiutato anche se la
    # singola valigia, presa da sola, sarebbe entro il limite.
    if len(luggage_ids) > 1:
        resp = client.post("/api/variante", json={
            "trip_item_id": ti_id, "item_variant_id": variant_id, "trip_luggage_id": luggage_ids[1], "quantity": 1,
        })
        payload = resp.get_json()
        assert resp.status_code == 400
        assert payload["ok"] is False


def test_catalog_prefs_page_and_icon_helpers(app):
    """Le preferenze icone/testo del catalogo si salvano e si applicano correttamente."""
    with app.app_context():
        admin = User.query.first()
        # Di default, le icone predefinite.
        assert admin.quantity_rule_icon("fixed") == "hash"
        assert admin.luggage_type_icon("cabina") == "briefcase"

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    resp = client.get("/impostazioni/catalogo")
    assert resp.status_code == 200

    resp = client.post("/impostazioni/catalogo", data={
        "column_style": "icons",
        "icon_fixed": "target", "icon_per_day": "repeat", "icon_manual": "hand",
        "icon_cabina": "luggage", "icon_stiva": "box", "icon_zaino": "backpack",
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert "Aspetto salvato" in resp.data.decode("utf-8")

    with app.app_context():
        admin = User.query.filter_by(username="admin").first()
        assert admin.catalog_column_style == "icons"
        assert admin.quantity_rule_icon("fixed") == "target"
        assert admin.luggage_type_icon("cabina") == "luggage"

    # La pagina del catalogo usa ora lo stile scelto e l'icona personalizzata.
    resp = client.get("/catalogo/oggetti")
    html = resp.data.decode("utf-8")
    assert 'data-column-style="icons"' in html
    assert 'data-lucide="target"' in html


def test_offline_pages_endpoint_lists_trips(app):
    """L'endpoint usato dal pulsante 'Prepara per l'uso offline' elenca Home, pagine principali e tutti i viaggi accessibili."""
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=3)
        trip_id = trip.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    resp = client.get("/api/pagine-offline")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["ok"] is True
    assert "/" in payload["urls"]
    assert f"/viaggi/{trip_id}" in payload["urls"]


def test_trip_item_order_independent_from_catalog_order(app):
    """
    Bug reale corretto: riordinare gli oggetti DENTRO un viaggio cambiava
    prima l'ordine anche nel catalogo e in TUTTI gli altri viaggi (un
    unico campo condiviso). Ora un nuovo viaggio eredita l'ordine
    attuale del catalogo come punto di partenza, ma riordinare
    ULTERIORMENTE dentro quel viaggio resta isolato — non tocca né il
    catalogo né altri viaggi.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        a = Item(owner_id=admin.id, name="Oggetto A", category_id=cat.id, sort_order=0)
        b = Item(owner_id=admin.id, name="Oggetto B", category_id=cat.id, sort_order=1)
        db.session.add_all([a, b])
        db.session.commit()

        trip1 = _make_trip(admin, days=2)
        sync_trip_items(trip1, admin)
        ti1_a = TripItem.query.filter_by(trip_id=trip1.id, item_id=a.id).first()
        ti1_b = TripItem.query.filter_by(trip_id=trip1.id, item_id=b.id).first()
        # Il nuovo viaggio eredita l'ordine del catalogo.
        assert ti1_a.sort_order == 0
        assert ti1_b.sort_order == 1
        ti1_a_id, ti1_b_id = ti1_a.id, ti1_b.id
        trip1_id = trip1.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    # Inverto l'ordine SOLO dentro trip1.
    resp = client.post("/api/riordina-oggetti-viaggio", json={"trip_item_ids": [ti1_b_id, ti1_a_id]})
    assert resp.get_json()["ok"] is True

    with app.app_context():
        # Il catalogo NON è cambiato.
        a2 = Item.query.filter_by(name="Oggetto A").first()
        b2 = Item.query.filter_by(name="Oggetto B").first()
        assert a2.sort_order == 0
        assert b2.sort_order == 1

        # Un SECONDO viaggio, creato dopo, eredita ancora l'ordine
        # ORIGINALE del catalogo (non quello modificato in trip1).
        admin2 = User.query.filter_by(username="admin").first()
        trip2 = _make_trip(admin2, days=2)
        sync_trip_items(trip2, admin2)
        ti2_a = TripItem.query.filter_by(trip_id=trip2.id, item_id=a2.id).first()
        ti2_b = TripItem.query.filter_by(trip_id=trip2.id, item_id=b2.id).first()
        assert ti2_a.sort_order == 0
        assert ti2_b.sort_order == 1

        # trip1 mantiene il proprio ordine invertito.
        ti1_a_final = TripItem.query.get(ti1_a_id)
        ti1_b_final = TripItem.query.get(ti1_b_id)
        assert ti1_b_final.sort_order == 0
        assert ti1_a_final.sort_order == 1


def test_catalog_reorder_endpoint_changes_item_sort_order(app):
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        a = Item(owner_id=admin.id, name="Zaino da riordinare A", category_id=cat.id, sort_order=0)
        b = Item(owner_id=admin.id, name="Zaino da riordinare B", category_id=cat.id, sort_order=1)
        db.session.add_all([a, b])
        db.session.commit()
        a_id, b_id = a.id, b.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    resp = client.post("/api/riordina-oggetti", json={"item_ids": [b_id, a_id]})
    assert resp.get_json()["ok"] is True

    with app.app_context():
        assert Item.query.get(b_id).sort_order < Item.query.get(a_id).sort_order


def test_category_reorder_endpoint_changes_sort_order_and_is_reflected_everywhere(app):
    """
    Bug reale segnalato: non c'era alcun modo di riordinare le
    categorie a mano (a differenza degli oggetti). Verifica l'endpoint
    di trascinamento (Category.sort_order) e che il nuovo ordine sia
    rispettato SIA dal catalogo SIA dal workspace di un viaggio — le
    due schermate ordinano già entrambe per questo stesso campo, quindi
    un solo cambiamento qui basta per entrambe.
    """
    with app.app_context():
        admin = User.query.first()
        cat_a = Category(owner_id=admin.id, name="Categoria Alfa", sort_order=100)
        cat_b = Category(owner_id=admin.id, name="Categoria Beta", sort_order=101)
        db.session.add_all([cat_a, cat_b])
        db.session.commit()
        cat_a_id, cat_b_id = cat_a.id, cat_b.id
        item_a = Item(owner_id=admin.id, name="Oggetto in Alfa", category_id=cat_a_id)
        item_b = Item(owner_id=admin.id, name="Oggetto in Beta", category_id=cat_b_id)
        db.session.add_all([item_a, item_b])
        db.session.commit()
        trip = _make_trip(admin, days=2)
        trip_id = trip.id
        sync_trip_items(trip, admin)

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    # Prima di riordinare: Alfa (100) viene prima di Beta (101) ovunque.
    catalog_before = client.get("/catalogo/oggetti").data.decode("utf-8")
    assert catalog_before.index("Categoria Alfa") < catalog_before.index("Categoria Beta")
    workspace_before = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    assert workspace_before.index("Categoria Alfa") < workspace_before.index("Categoria Beta")

    # Si trascina Beta prima di Alfa.
    resp = client.post("/api/riordina-categorie", json={"category_ids": [cat_b_id, cat_a_id]})
    assert resp.get_json()["ok"] is True

    with app.app_context():
        assert Category.query.get(cat_b_id).sort_order == 0
        assert Category.query.get(cat_a_id).sort_order == 1

    catalog_after = client.get("/catalogo/oggetti").data.decode("utf-8")
    assert catalog_after.index("Categoria Beta") < catalog_after.index("Categoria Alfa")
    workspace_after = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    assert workspace_after.index("Categoria Beta") < workspace_after.index("Categoria Alfa")


def test_category_reorder_endpoint_rejects_other_users_categories(app):
    """Non si può riordinare una categoria altrui passandone l'id all'endpoint."""
    with app.app_context():
        admin = User.query.first()
        second = _make_second_user(app)
        foreign_cat = Category(owner_id=second.id, name="Categoria altrui", sort_order=0)
        db.session.add(foreign_cat)
        db.session.commit()
        foreign_cat_id = foreign_cat.id
        own_cat = Category.query.filter_by(owner_id=admin.id).first()
        own_cat_id = own_cat.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    resp = client.post("/api/riordina-categorie", json={"category_ids": [foreign_cat_id, own_cat_id]})
    assert resp.status_code == 400
    assert resp.get_json()["ok"] is False


def test_nav_order_saved_and_reflected_in_page(app):
    """L'ordine (puramente visivo) delle voci del menu si salva e si riflette nell'ordine di comparsa nell'HTML."""
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    with app.app_context():
        admin = User.query.filter_by(username="admin").first()
        # Di default, l'ordine standard (Impostazioni non è più una voce
        # del menu principale: vive nel menu utente, non è riordinabile qui).
        # Dalla v3.33.0 niente "home": Viaggi è la Home.
        assert admin.nav_order == ["viaggi", "catalogo", "spesa"]
        # Un ordine salvato prima, con "home", la perde da solo.
        admin.set_nav_order(["home", "spesa", "catalogo", "viaggi"], ["oggetti", "categorie", "valigie"])
        assert admin.nav_order == ["spesa", "catalogo", "viaggi"]

    resp = client.post("/impostazioni/menu", data={
        "top_order": ["catalogo", "viaggi", "spesa"],
        "sub_order": ["valigie", "oggetti", "categorie"],
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert "Ordine del menu salvato" in resp.data.decode("utf-8")

    with app.app_context():
        admin = User.query.filter_by(username="admin").first()
        assert admin.nav_order[0] == "catalogo"
        assert admin.catalog_submenu_order[0] == "valigie"

    home_html = client.get("/").data.decode("utf-8")
    # Solo il menu: anche il logo in alto usa l'aereo.
    nav_html = home_html.split("data-topnav")[1].split("</nav>")[0]
    # Dalla v3.28.0 l'HTML arriva senza rientri (vedi compact_html).
    idx_catalogo = nav_html.find(">\n<i data-lucide=\"library-big\"")
    idx_viaggi = nav_html.find(">\n<i data-lucide=\"plane\"")
    assert 0 < idx_catalogo < idx_viaggi
    assert 'data-lucide="layout-grid" class="icon"></i> Home' not in home_html

    # Stesso ordine salvato dalla pagina "Aspetto", insieme alle icone.
    resp = client.post("/impostazioni/catalogo", data={
        "column_style": "auto", "icon_fixed": "hash", "icon_per_day": "repeat", "icon_manual": "hand",
        "icon_cabina": "briefcase", "icon_stiva": "package", "icon_zaino": "backpack",
        "top_order": ["spesa", "viaggi", "catalogo"], "sub_order": ["oggetti", "categorie", "valigie"],
    }, follow_redirects=True)
    assert "Aspetto salvato" in resp.data.decode("utf-8")
    with app.app_context():
        assert User.query.filter_by(username="admin").first().nav_order[0] == "spesa"

    # Un ordine manomesso (voce mancante) viene rifiutato.
    resp = client.post("/impostazioni/menu", data={
        "top_order": ["viaggi", "catalogo"],
        "sub_order": ["valigie", "oggetti", "categorie"],
    }, follow_redirects=True)
    assert "Ordine non valido" in resp.data.decode("utf-8")


def test_variant_quantity_response_includes_fresh_data_for_all_luggages(app):
    """
    Bug reale corretto: il client mostrava "massimo qui" calcolato UNA
    SOLA volta al caricamento della pagina, senza aggiornarsi se la
    quantità cambiava in un'ALTRA valigia dello stesso oggetto nella
    stessa visita. La risposta dell'API deve sempre contenere i dati
    freschi per TUTTE le valigie (variant_quantities), non solo quella
    appena modificata, così il client può tenere sincronizzati anche
    gli altri stepper senza ricaricare la pagina.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto due valigie", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        variant = ItemVariant(item_id=item.id, description="Modello raro", weight_grams=300, owned_qty=2)
        db.session.add(variant)
        db.session.commit()
        variant_id = variant.id

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        ti_id = ti.id
        luggage_ids = [tl.id for tl in trip.trip_luggages]
        assert len(luggage_ids) >= 2, "il test richiede almeno 2 valigie di base"

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    # Metto TUTTO il posseduto (2) nella PRIMA valigia.
    resp = client.post("/api/variante", json={
        "trip_item_id": ti_id, "item_variant_id": variant_id, "trip_luggage_id": luggage_ids[0], "quantity": 2,
    })
    payload = resp.get_json()
    assert payload["ok"] is True
    # La risposta include i dati per QUESTA valigia...
    assert payload["variant_quantities"][str(variant_id)][str(luggage_ids[0])] == 2

    # ...quindi il client può calcolare correttamente che nella SECONDA
    # valigia non resta più nulla di disponibile, SENZA dover
    # ricaricare la pagina o indovinare: un tentativo di mettercene
    # anche solo 1 dev'essere rifiutato dal server.
    resp = client.post("/api/variante", json={
        "trip_item_id": ti_id, "item_variant_id": variant_id, "trip_luggage_id": luggage_ids[1], "quantity": 1,
    })
    payload = resp.get_json()
    assert payload["ok"] is False
    assert "Modello raro" in payload["error"]


def test_variante_endpoint_not_eligible_for_offline_queue():
    """
    Bug reale corretto: /api/variante finiva nella coda offline, ma la
    finestra di scelta del modello ha bisogno di una risposta COMPLETA
    e immediata dal server (per il limite tra più valigie) — una
    risposta "in coda" (solo {ok:true, queued:true}, senza i dati
    necessari) lasciava la finestra in uno stato incoerente senza un
    errore chiaro. Va sempre fallito con un errore di rete esplicito,
    mai messo in coda silenziosamente.
    """
    content = open("app/static/js/offline.js", encoding="utf-8").read()
    idx = content.find("const ELIGIBLE_PATHS")
    line = content[idx:content.find("\n", idx)]
    assert "/api/variante" not in line


def test_deleting_luggage_cascades_variant_quantities(app):
    """
    Bug reale corretto: eliminare una valigia lasciava "appese" le
    quantità dei modelli portati in quella valigia (nessun cascade di
    eliminazione, a differenza delle quantità normali) — invisibili in
    qualunque stepper, ma CONTATE UGUALMENTE nel totale dell'oggetto,
    gonfiando lo stato mostrato (es. "in valigia" nonostante gli
    stepper visibili sommassero molto meno del necessario).
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Camicie test cascade", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        variant = ItemVariant(item_id=item.id, description="Modello test", weight_grams=200, owned_qty=10)
        db.session.add(variant)
        db.session.commit()

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        ti.target_qty = 5
        db.session.commit()

        extra_luggage = Luggage(owner_id=admin.id, name="Zaino da eliminare", tipologia=LuggageType.ZAINO)
        db.session.add(extra_luggage)
        db.session.commit()
        extra_tl = TripLuggage(trip_id=trip.id, luggage_id=extra_luggage.id, user_id=admin.id, sort_order=99)
        db.session.add(extra_tl)
        db.session.commit()
        extra_tl_id = extra_tl.id

        # Metto TUTTO l'obiettivo (5) in questa valigia "temporanea".
        vq = TripItemVariantQty(trip_item_id=ti.id, item_variant_id=variant.id, trip_luggage_id=extra_tl_id, quantity=5)
        db.session.add(vq)
        db.session.commit()
        assert ti.status == "conservato"  # 5/5 raggiunto

        # Elimino la valigia: PRIMA di questa correzione, la riga sopra
        # sarebbe rimasta orfana, continuando a contare nel totale.
        db.session.delete(extra_tl)
        db.session.commit()

        db.session.refresh(ti)
        assert TripItemVariantQty.query.filter_by(trip_luggage_id=extra_tl_id).count() == 0
        assert ti.variants_total_qty == 0
        assert ti.status == "da_preparare"  # non più "conservato": l'obiettivo non è più coperto da nulla di visibile


def test_migration_v15_removes_orphaned_variant_quantities(app):
    """Righe già orfane (create prima di questa correzione) vengono ripulite da una migrazione, non solo prevenute in futuro."""
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Camicie test migrazione orfane", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        variant = ItemVariant(item_id=item.id, description="Modello orfano", weight_grams=100, owned_qty=5)
        db.session.add(variant)
        db.session.commit()

        trip = _make_trip(admin, days=2)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)

        # Una riga che punta a un trip_luggage_id INESISTENTE (simula lo
        # stato lasciato da un'eliminazione avvenuta prima della
        # correzione, quando non esisteva ancora il cascade).
        from app.extensions import db as _db
        # Dalla v3.23.0 il database rifiuta una riga così: per ricreare
        # lo stato di allora va spento il controllo dei riferimenti.
        from flask import current_app as _app
        _app.config["SQLITE_FOREIGN_KEYS"] = False
        ids = {"ti": ti.id, "v": variant.id}
        _db.session.remove()
        _db.session.execute(_db.text(
            "INSERT INTO trip_item_variant_qty (trip_item_id, item_variant_id, trip_luggage_id, quantity) "
            "VALUES (:ti, :v, 999999, 3)"
        ), ids)
        _db.session.commit()
        assert TripItemVariantQty.query.filter_by(trip_luggage_id=999999).count() == 1

        # Il database di test è già alla versione più recente (creato da
        # zero con gli schemi correnti): per far RIESEGUIRE la
        # migrazione v15 (che altrimenti verrebbe saltata, pensando sia
        # già stata applicata), si riporta indietro il numero di
        # versione registrato — non serve altro, la v15 è scritta per
        # essere idempotente e sicura da rilanciare.
        _db.session.execute(_db.text("UPDATE schema_meta SET schema_version = 14"))
        _db.session.commit()

        from app.migrations import run_migrations
        from flask import current_app
        run_migrations(current_app)

        assert TripItemVariantQty.query.filter_by(trip_luggage_id=999999).count() == 0


def test_deleting_item_variant_cascades_trip_quantities(app):
    """
    Bug reale corretto (lo stesso problema del cascade mancante, ma
    sull'altro lato della riga): eliminare un modello dal catalogo
    lasciava "appese" le quantità già portate in viaggio per quel
    modello — invisibili in qualunque finestra di scelta modello (che
    elenca solo i modelli ancora esistenti), ma CONTATE UGUALMENTE nel
    totale. Sintomo esatto segnalato: uno stepper mostrava un numero
    (es. 5) mentre la finestra elencava ogni modello a 0, e l'obiettivo
    risultava "superato" anche quando la somma visibile era ben sotto
    il limite.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Pantaloni test cascade modello", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        variant = ItemVariant(item_id=item.id, description="Modello da eliminare", weight_grams=300, owned_qty=5)
        db.session.add(variant)
        db.session.commit()

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        ti.target_qty = 4
        db.session.commit()

        tl = trip.trip_luggages[0]
        vq = TripItemVariantQty(trip_item_id=ti.id, item_variant_id=variant.id, trip_luggage_id=tl.id, quantity=2)
        db.session.add(vq)
        db.session.commit()
        assert ti.variants_total_qty == 2
        assert ti.is_overflowing is False

        # Elimino il modello (es. per sostituirlo con uno nuovo):
        # PRIMA di questa correzione, la riga sopra sarebbe rimasta
        # orfana, continuando a contare nel totale nonostante il
        # modello non esista più in nessuna finestra.
        db.session.delete(variant)
        db.session.commit()

        db.session.refresh(ti)
        assert TripItemVariantQty.query.filter_by(item_variant_id=variant.id).count() == 0
        assert ti.variants_total_qty == 0
        assert ti.is_overflowing is False


def test_migration_v16_removes_orphaned_variant_quantities_by_deleted_variant(app):
    """Righe orfane per un MODELLO eliminato (non solo per una valigia eliminata) vengono ripulite da una migrazione dedicata."""
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Camicie test migrazione v16", category_id=cat.id)
        db.session.add(item)
        db.session.commit()

        trip = _make_trip(admin, days=2)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        tl = trip.trip_luggages[0]

        from app.extensions import db as _db
        # Dalla v3.23.0 il database rifiuta una riga così: per ricreare
        # lo stato di allora va spento il controllo dei riferimenti.
        from flask import current_app as _app
        _app.config["SQLITE_FOREIGN_KEYS"] = False
        _db.session.remove()
        _db.session.execute(_db.text(
            "INSERT INTO trip_item_variant_qty (trip_item_id, item_variant_id, trip_luggage_id, quantity) "
            "VALUES (:ti, 999999, :tl, 5)"
        ), {"ti": ti.id, "tl": tl.id})
        _db.session.commit()
        assert TripItemVariantQty.query.filter_by(item_variant_id=999999).count() == 1

        _db.session.execute(_db.text("UPDATE schema_meta SET schema_version = 15"))
        _db.session.commit()

        from app.migrations import run_migrations
        from flask import current_app
        run_migrations(current_app)

        assert TripItemVariantQty.query.filter_by(item_variant_id=999999).count() == 0


def test_variant_luggage_stepper_excluded_from_generic_quantity_handler():
    """
    Bug reale corretto: lo stepper per valigia di un oggetto CON modelli
    condivide la stessa classe base (".qty-stepper") e lo stesso
    attributo ("data-trip-luggage-id") dello stepper di un oggetto
    SENZA modelli — senza un'esclusione esplicita, il gestore generico
    (pensato per /api/quantita) si attaccava AGLI STESSI pulsanti +/-
    della finestra di scelta modello, aggiornando il numero mostrato
    tramite l'endpoint sbagliato mentre i modelli veri restavano
    invariati (segnalato: "il conteggio si aggiorna ma i modelli
    restano al numero originario").
    """
    content = open("app/static/js/dashboard.js", encoding="utf-8").read()
    assert '.qty-stepper[data-trip-luggage-id]:not(.qty-stepper--variant-luggage)' in content

    # I pulsanti della finestra di scelta modello non devono avere
    # "data-step": è l'attributo che initRobustStepper cerca per
    # agganciarsi — tenerlo lì, anche con l'esclusione sopra a posto,
    # sarebbe un'esca per il prossimo refactor.
    workspace_html = open("app/templates/trips/workspace.html", encoding="utf-8").read()
    idx = workspace_html.find("qty-stepper--variant-luggage")
    block_end = workspace_html.find("</div>", idx)
    block = workspace_html[idx:block_end]
    assert "data-step" not in block


def test_dashboard_js_updates_own_variant_dataset_after_save():
    """
    Bug reale corretto: dopo un salvataggio riuscito, la finestra di
    scelta modello aggiornava il "dataset.variants" di TUTTE le ALTRE
    valigie dello stesso oggetto, ma escludeva esplicitamente se stessa
    (`if (sibling === stepperRef) return;`) — riaprire la finestra per
    la STESSA valigia rileggeva quindi sempre i dati del primo
    caricamento della pagina, mai aggiornati: un salvataggio sembrava
    "non prendere mai" (segnalato: azzerare tutto e riaprire la
    finestra mostrava sempre i numeri vecchi). Il ciclo che propaga i
    dati freschi non deve più escludere l'elemento da cui è partito il
    salvataggio.
    """
    content = open("app/static/js/dashboard.js", encoding="utf-8").read()
    assert "if (sibling === stepperRef) return;" not in content


def test_reset_single_trip_item_clears_quantities_keeps_target(app):
    """Il pulsante "Azzera questo oggetto" rimuove quantità/modelli/indossato, ma NON tocca obiettivo e da comprare."""
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto da azzerare", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        variant = ItemVariant(item_id=item.id, description="Modello da azzerare", weight_grams=100, owned_qty=5)
        db.session.add(variant)
        db.session.commit()

        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = next(t for t in trip.trip_items if t.item_id == item.id)
        ti.target_qty = 4
        ti.missing_qty = 2
        ti.indossato_qty = 1
        db.session.commit()
        tl = trip.trip_luggages[0]
        existing_qty = TripItemQty.query.filter_by(trip_item_id=ti.id, trip_luggage_id=tl.id).first()
        if existing_qty:
            existing_qty.quantity = 3
        else:
            db.session.add(TripItemQty(trip_item_id=ti.id, trip_luggage_id=tl.id, quantity=3))
        db.session.add(TripItemVariantQty(trip_item_id=ti.id, item_variant_id=variant.id, trip_luggage_id=tl.id, quantity=2))
        db.session.commit()
        ti_id, trip_id = ti.id, trip.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    resp = client.post(f"/viaggi/{trip_id}/oggetti/{ti_id}/reset", follow_redirects=True)
    assert resp.status_code == 200
    assert "azzerato per questo viaggio" in resp.data.decode("utf-8")

    with app.app_context():
        ti = TripItem.query.get(ti_id)
        assert ti.total_qty == 0
        assert ti.variants_total_qty == 0
        assert ti.indossato_qty == 0
        # Invariati: non sono "dati residui", sono scelte dell'utente.
        assert ti.target_qty == 4
        assert ti.missing_qty == 2


def test_reset_all_trip_items(app):
    """Il pulsante "Azzera tutti gli oggetti" azzera OGNI oggetto del viaggio (solo i propri)."""
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item_a = Item(owner_id=admin.id, name="Oggetto A reset-tutti", category_id=cat.id)
        item_b = Item(owner_id=admin.id, name="Oggetto B reset-tutti", category_id=cat.id)
        db.session.add_all([item_a, item_b])
        db.session.commit()

        trip = _make_trip(admin, days=2)
        sync_trip_items(trip, admin)
        ti_a = next(t for t in trip.trip_items if t.item_id == item_a.id)
        ti_b = next(t for t in trip.trip_items if t.item_id == item_b.id)
        tl = trip.trip_luggages[0]
        qa = TripItemQty.query.filter_by(trip_item_id=ti_a.id, trip_luggage_id=tl.id).first()
        qa.quantity = 2
        qb = TripItemQty.query.filter_by(trip_item_id=ti_b.id, trip_luggage_id=tl.id).first()
        qb.quantity = 1
        db.session.commit()
        ti_a_id, ti_b_id, trip_id = ti_a.id, ti_b.id, trip.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    resp = client.post(f"/viaggi/{trip_id}/reset-tutti-oggetti", follow_redirects=True)
    assert resp.status_code == 200
    assert "oggetti azzerati" in resp.data.decode("utf-8")

    with app.app_context():
        assert TripItem.query.get(ti_a_id).total_qty == 0
        assert TripItem.query.get(ti_b_id).total_qty == 0


def test_toggle_public_api_endpoint(app):
    """L'endpoint /api/pubblico spunta/toglie is_public su oggetto, categoria e valigia."""
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto toggle pubblico", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        lug = Luggage(owner_id=admin.id, name="Valigia toggle pubblico", tipologia=LuggageType.CABINA)
        db.session.add(lug)
        db.session.commit()
        item_id, cat_id, lug_id = item.id, cat.id, lug.id

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    for tipo, obj_id in [("oggetto", item_id), ("categoria", cat_id), ("valigia", lug_id)]:
        resp = client.post("/api/pubblico", json={"tipo": tipo, "id": obj_id, "is_public": True})
        payload = resp.get_json()
        assert resp.status_code == 200, f"{tipo} fallito: {payload}"
        assert payload["ok"] is True
        assert payload["is_public"] is True

    with app.app_context():
        assert Item.query.get(item_id).is_public is True
        assert Category.query.get(cat_id).is_public is True
        assert Luggage.query.get(lug_id).is_public is True

    # Tipo non riconosciuto: rifiutato con un errore chiaro, non un 500.
    resp = client.post("/api/pubblico", json={"tipo": "boh", "id": item_id, "is_public": True})
    assert resp.status_code == 400
    assert resp.get_json()["ok"] is False


def test_column_resize_uses_th_geometry_not_col(app):
    """
    Bug reale corretto: il trascinamento leggeva la larghezza da <col>
    (dentro <colgroup>), che non è mai renderizzato come un riquadro
    normale — getBoundingClientRect() su un <col> torna quasi sempre
    {width:0} in ogni browser, quindi OGNI trascinamento calcolava
    percentuali vicine a zero e il server le rifiutava SEMPRE (non un
    caso limite). Corretto leggendo/scrivendo la geometria sulle <th>
    (che hanno sempre una geometria reale) invece che su <col>.
    """
    content = open("app/static/js/dashboard.js", encoding="utf-8").read()
    assert "querySelector(\"colgroup\")" not in content
    assert "getBoundingClientRect" in content
    # Le maniglie ora leggono dalla riga di intestazione (<th>), non da un colgroup.
    idx = content.find("function initColumnResize")
    section = content[idx:idx + 3000]
    assert "headerRow" in section
    assert "ths[colIndex]" in section

    html = open("app/templates/catalog/items.html", encoding="utf-8").read()
    assert "<colgroup>" not in html


def test_column_widths_persist_across_reload(app):
    """Larghezze salvate tramite /api/colonne-larghezza restano visibili in un caricamento SUCCESSIVO della pagina (bug reale corretto: "cambiare pagina e torna com'era prima")."""
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    resp = client.post("/api/colonne-larghezza", json={
        "table": "catalog-items", "widths": [28, 21, 17, 14, 20],
    })
    assert resp.get_json()["ok"] is True

    resp2 = client.get("/catalogo/oggetti")
    body = resp2.data.decode("utf-8")
    assert "width:28.0%" in body or "width:28%" in body
    assert "width:20.0%" in body or "width:20%" in body


def test_public_catalog_moved_to_dedicated_settings_page(app):
    """La spunta pubblica non compare più nelle pagine principali del catalogo: solo nella pagina dedicata, riservata agli admin."""
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto pagina dedicata", category_id=cat.id)
        db.session.add(item)
        db.session.commit()

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    for url in ["/catalogo/oggetti", "/catalogo/categorie", "/valigie/"]:
        resp = client.get(url)
        assert b"data-public-toggle" not in resp.data, f"{url} non deve mostrare la spunta pubblica"

    resp = client.get("/impostazioni/catalogo-pubblico")
    assert resp.status_code == 200
    assert b"data-public-toggle" in resp.data
    assert "Salva il catalogo da esportare".encode() in resp.data


def test_column_widths_apply_to_all_category_tables(app):
    """
    Bug reale corretto: Catalogo -> Oggetti mostra una tabella per
    categoria, tutte con la stessa chiave ("catalog-items") — dopo un
    salvataggio, OGNI tabella (non solo quella su cui si è trascinato)
    deve mostrare la stessa larghezza, anche senza ricaricare a mano
    (segnalato: "la modifica dev'essere valida per tutte le categorie
    e applicata subito").
    """
    with app.app_context():
        admin = User.query.first()
        cat_a = Category.query.filter_by(owner_id=admin.id).first()
        cat_b = Category(owner_id=admin.id, name="SecondaCategoriaPerTest", sort_order=999)
        db.session.add(cat_b)
        db.session.commit()
        db.session.add(Item(owner_id=admin.id, name="Oggetto in categoria A", category_id=cat_a.id))
        db.session.add(Item(owner_id=admin.id, name="Oggetto in categoria B", category_id=cat_b.id))
        db.session.commit()

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    resp = client.post("/api/colonne-larghezza", json={
        "table": "catalog-items", "widths": [27, 22, 16, 15, 20],
    })
    assert resp.get_json()["ok"] is True

    resp2 = client.get("/catalogo/oggetti")
    body = resp2.data.decode("utf-8")
    total_tables = body.count('data-resizable-table="catalog-items"')
    assert total_tables >= 2, "il test richiede almeno 2 categorie con oggetti"
    matches = body.count("width:27.0%") or body.count("width:27%")
    assert matches == total_tables, "ogni tabella (una per categoria) deve avere la stessa larghezza salvata"

    # E la logica JS che applica lo stesso risultato dal vivo, senza
    # ricaricare, deve esistere ed essere agganciata al salvataggio.
    js = open("app/static/js/dashboard.js", encoding="utf-8").read()
    idx = js.find("function initColumnResize")
    section = js[idx:idx + 6500]
    assert 'data-resizable-table="${tableKey}"' in section


def test_column_edit_mode_toggle(app):
    """
    Le maniglie di trascinamento sono invisibili per default (il
    separatore sempre visibile era segnalato come brutto) — compaiono
    solo dopo aver premuto "Modifica tabella". La modalità resta attiva
    finché non si preme ESPLICITAMENTE "Fine modifica": un singolo
    trascinamento salvato NON deve chiuderla da solo (bug reale
    corretto: prima si usciva in automatico dopo ogni trascinamento,
    impedendo di regolare più colonne di fila senza riattivarla ogni
    volta).
    """
    css = open("app/static/css/style.css", encoding="utf-8").read()
    idx = css.find(".col-resize-handle {")
    block = css[idx:css.find("}", idx)]
    assert "display: none" in block
    assert "body.editing-table-columns .col-resize-handle { display: block; }" in css

    js = open("app/static/js/dashboard.js", encoding="utf-8").read()
    assert "function initColumnEditToggle" in js
    assert "function exitColumnEditMode" in js
    # NON deve disattivarsi da sola dentro initColumnResize (finishDrag):
    # l'unica uscita valida è il clic esplicito sul pulsante toggle.
    idx2 = js.find("function initColumnResize")
    end2 = js.find("\nfunction ", idx2 + 10)
    section = js[idx2:end2 if end2 != -1 else idx2 + 8000]
    assert "exitColumnEditMode();" not in section
    # Il pulsante stesso, invece, DEVE poter chiamare l'uscita (clic su "Fine modifica").
    idx3 = js.find("function initColumnEditToggle")
    end3 = js.find("\nfunction exitColumnEditMode")
    toggle_section = js[idx3:end3]
    assert "exitColumnEditMode();" in toggle_section

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    resp = client.get("/catalogo/oggetti")
    assert b"data-column-edit-toggle" in resp.data
    assert "Modifica tabella".encode() in resp.data


def test_public_export_includes_item_variants(app):
    """
    Risposta alla domanda: spuntare un oggetto come pubblico esporta
    AUTOMATICAMENTE anche i suoi modelli, se configurati — non serve
    spuntarli a parte (i modelli non hanno una spunta propria, viaggiano
    sempre con l'oggetto a cui appartengono).
    """
    with app.app_context():
        from app.importer import export_catalog_as_base

        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id, is_public=True).first()
        if cat is None:
            cat = Category.query.filter_by(owner_id=admin.id).first()
            cat.is_public = True
            db.session.commit()
        item = Item(owner_id=admin.id, name="Oggetto con modelli da esportare", category_id=cat.id, is_public=True)
        db.session.add(item)
        db.session.commit()
        db.session.add(ItemVariant(item_id=item.id, description="Modello uno", weight_grams=100, owned_qty=2))
        db.session.add(ItemVariant(item_id=item.id, description="Modello due", weight_grams=150, owned_qty=1))
        db.session.commit()

        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            import app.config as config_module
            original = config_module.DATA_DIR
            config_module.DATA_DIR = Path(tmp)
            try:
                export_catalog_as_base(admin)
                import json
                data = json.loads((Path(tmp) / "catalogo_base.json").read_text(encoding="utf-8"))
            finally:
                config_module.DATA_DIR = original

        exported_item = next(i for i in data["items"] if i["name"] == "Oggetto con modelli da esportare")
        variant_names = {v["description"] for v in exported_item["variants"]}
        assert variant_names == {"Modello uno", "Modello due"}


def test_bundled_json_catalog_takes_precedence_over_csv(app, tmp_path, monkeypatch):
    """
    Se esiste un app/seed_data/catalogo_base.json (imbustato nel
    codice, quindi committabile su GitHub — dalla v3.6.7 esiste
    davvero, è il catalogo curato dell'utente), viene usato al posto
    del vecchio catalogo_base.csv — è il modo per far sì che
    un'installazione fatta da zero da un repository personalizzato
    riceva il catalogo curato, senza bisogno di alcuna conversione. La
    cartella dati personalizzata (data/catalogo_base.json) ha comunque
    la precedenza su ENTRAMBI, se esiste.
    """
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)

    with app.app_context():
        import json
        from app.importer import import_base_catalog_for_user, BASE_CATALOG_JSON_PATH

        # Sostituisco temporaneamente il contenuto del JSON imbustato
        # (qualunque esso sia, ora c'è sempre) con UN oggetto
        # riconoscibile, per verificare che sia DAVVERO questo file ad
        # avere la precedenza sul CSV — senza perdere il contenuto reale.
        original_content = None
        if BASE_CATALOG_JSON_PATH.exists():
            original_content = BASE_CATALOG_JSON_PATH.read_text(encoding="utf-8")
        try:
            BASE_CATALOG_JSON_PATH.write_text(json.dumps({
                "categories": [{"name": "CategoriaImbustata", "color": "#8C6D46", "icon": "shapes", "sort_order": 0}],
                "items": [{"name": "OggettoDalJsonImbustato", "category": "CategoriaImbustata", "quantity_rule": "manual"}],
                "luggage": [],
            }), encoding="utf-8")

            nuovo = User(username="utentejsonimbustato", full_name="Test", must_change_password=False)
            nuovo.set_password("password123")
            db.session.add(nuovo)
            db.session.commit()

            summary = import_base_catalog_for_user(nuovo)
            assert summary.items_created > 0
            imported = Item.query.filter_by(owner_id=nuovo.id, name="OggettoDalJsonImbustato").first()
            assert imported is not None, "il JSON imbustato doveva avere la precedenza sul CSV originale"
        finally:
            if original_content is not None:
                BASE_CATALOG_JSON_PATH.write_text(original_content, encoding="utf-8")
            else:
                BASE_CATALOG_JSON_PATH.unlink(missing_ok=True)


def test_bundled_catalog_json_is_the_curated_one(app):
    """
    Dalla v3.6.7, app/seed_data/catalogo_base.json esiste DAVVERO (non
    è più solo un meccanismo pronto ma inutilizzato): contiene il
    catalogo curato fornito dall'utente (Vestiti, Bagno, Elettronica,
    Documento, Medicine — coi modelli dei Pantaloni, tra gli altri).
    """
    import json
    from app.importer import BASE_CATALOG_JSON_PATH

    assert BASE_CATALOG_JSON_PATH.exists()
    data = json.loads(BASE_CATALOG_JSON_PATH.read_text(encoding="utf-8"))
    category_names = {c["name"] for c in data["categories"]}
    assert category_names == {"Vestiti", "Bagno", "Elettronica", "Documento", "Medicine"}
    item_names = {i["name"] for i in data["items"]}
    assert "Pantaloni" in item_names
    assert "Calze" in item_names
    pantaloni = next(i for i in data["items"] if i["name"] == "Pantaloni")
    assert len(pantaloni["variants"]) == 6
    luggage_names = {l["name"] for l in data["luggage"]}
    assert luggage_names == {"Classic Cabin", "Hybrid Check-in"}


def test_dashboard_js_loaded_on_luggage_and_categories_pages(app):
    """
    Bug reale corretto: il pulsante "Modifica tabella" era stato
    aggiunto a Valigie e Categorie, ma dashboard.js (dove vive TUTTA la
    logica del trascinamento) non era incluso in quelle pagine — il
    pulsante c'era ma nessun ascoltatore di eventi era mai stato
    agganciato, quindi premerlo non faceva assolutamente nulla
    (segnalato: "non appaiono i separatori e non posso modificare").
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    for url in ["/valigie/", "/catalogo/categorie"]:
        resp = client.get(url)
        assert b"js/dashboard.js" in resp.data, f"{url} deve includere dashboard.js perché 'Modifica tabella' funzioni"


def test_peso_column_left_aligned_header_and_rows(app):
    """Sia l'intestazione "Peso" sia i valori nelle righe restano allineati a sinistra come le altre colonne, SENZA alcun trattamento speciale (bug reale corretto tre volte: prima solo l'etichetta, poi anche i valori, poi un padding extra che dava l'illusione di un centraggio)."""
    css = open("app/static/css/style.css", encoding="utf-8").read()
    idx = css.find("table.catalog-items-table td:nth-child(5)")
    block = css[idx:css.find("}", idx)]
    assert "text-align" not in block  # nessun allineamento esplicito = eredita quello naturale (sinistra)
    assert "padding-left" not in block  # nessun rientro extra: si comporta ESATTAMENTE come le altre colonne

    html = open("app/templates/catalog/items.html", encoding="utf-8").read()
    idx2 = html.find('title="Peso"')
    header_start = html.rfind("<th", 0, idx2)
    header_tag = html[header_start:html.find(">", header_start)]
    assert "text-align" not in header_tag


def test_categories_oggetti_column_left_aligned(app):
    """La colonna "Oggetti" nella pagina Categorie è allineata a sinistra come le altre (bug reale corretto)."""
    html = open("app/templates/catalog/categories.html", encoding="utf-8").read()
    idx = html.find(">Oggetti<")
    header_start = html.rfind("<th", 0, idx)
    header_tag = html[header_start:idx]
    assert "text-align:right" not in header_tag

    idx2 = html.find('data-label="Oggetti"')
    row_start = html.rfind("<td", 0, idx2)
    row_tag = html[row_start:idx2]
    assert "text-align:right" not in row_tag


def test_toolbar_has_bottom_spacing(app):
    """Spazio adeguato tra un blocco .toolbar (es. il pulsante "Modifica tabella") e ciò che segue (bug reale segnalato: troppo poco spazio)."""
    css = open("app/static/css/style.css", encoding="utf-8").read()
    idx = css.find(".toolbar {")
    block = css[idx:css.find("}", idx)]
    assert "margin-bottom" in block


def test_new_item_redirects_to_edit_page_not_list(app):
    """
    Bug reale corretto: creare un nuovo oggetto portava alla LISTA del
    catalogo, senza alcun modo di aggiungere modelli finché non lo si
    riapriva in modifica — un giro inutile ("Modelli e dettagli"
    compare SOLO quando l'oggetto esiste già). Ora l'oggetto appena
    creato riporta DIRETTAMENTE alla propria pagina di modifica, dove
    "Modelli e dettagli" è già disponibile.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        cat = Category.query.first()
        cat_id = cat.id

    resp = client.post("/catalogo/oggetti/nuovo", data={
        "item_title": "Oggetto redirect test", "category_id": cat_id, "quantity_rule": "manual",
        "fixed_qty": 1, "per_day_extra": 1, "default_luggage_type": "", "weight_grams": "", "notes": "",
    }, follow_redirects=False)
    assert resp.status_code == 302
    with app.app_context():
        new_item = Item.query.filter_by(name="Oggetto redirect test").first()
        assert new_item is not None
    # Dalla v3.28.0 foto e modelli si scelgono già nella pagina "Nuovo
    # oggetto": dopo il salvataggio si torna al catalogo, sulla riga del
    # nuovo oggetto (prima si atterrava sulla sua pagina per aggiungerli).
    from urllib.parse import urlparse
    assert urlparse(resp.location).path == "/catalogo/oggetti"
    assert resp.location.endswith(f"#item-{new_item.id}")


def test_item_photo_upload_serve_and_delete(app, tmp_path, monkeypatch):
    """Caricare, servire e rimuovere la foto di un oggetto — vedi anche la verifica dal vivo (byte-per-byte) fatta separatamente."""
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto con foto", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        item_id = item.id

    import io
    fake_image = io.BytesIO(b"\xff\xd8\xff\xe0" + b"0" * 100)  # intestazione JPEG minima + riempimento

    from tests.item_page import save_item_page
    resp = save_item_page(client, app, item_id, files={"photo_file": (fake_image, "foto.jpg")})
    assert resp.status_code == 200

    with app.app_context():
        assert Item.query.get(item_id).has_photo is True

    resp2 = client.get(f"/catalogo/oggetti/{item_id}/foto")
    assert resp2.status_code == 200
    assert resp2.data.startswith(b"\xff\xd8\xff\xe0")

    # Un formato non consentito viene rifiutato con un messaggio chiaro, non un errore del server.
    resp3 = save_item_page(client, app, item_id, files={"photo_file": (io.BytesIO(b"contenuto qualsiasi"), "documento.pdf")})
    assert "Formato non supportato" in resp3.data.decode("utf-8")
    with app.app_context():
        assert Item.query.get(item_id).has_photo is True  # la foto di prima resta

    save_item_page(client, app, item_id, fields={"togli_foto": "1"})
    with app.app_context():
        assert Item.query.get(item_id).has_photo is False
    assert client.get(f"/catalogo/oggetti/{item_id}/foto").status_code == 404


def test_variant_photo_upload_and_cleanup_on_delete(app, tmp_path, monkeypatch):
    """Caricare la foto di un modello, e verificare che eliminare il modello (o l'oggetto) rimuova anche il file dal disco."""
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto con modello fotografato", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        variant = ItemVariant(item_id=item.id, description="Modello fotografato", weight_grams=100, owned_qty=1)
        db.session.add(variant)
        db.session.commit()
        item_id, variant_id = item.id, variant.id

    import io
    fake_image = io.BytesIO(b"\xff\xd8\xff\xe0" + b"0" * 100)
    from tests.item_page import save_item_page
    save_item_page(client, app, item_id, variants={variant_id: {"foto": (fake_image, "modello.jpg")}})

    photo_dir = tmp_path / "item-photos"
    assert len(list(photo_dir.glob(f"variant_{variant_id}.*"))) == 1

    # Eliminando il MODELLO, il file sparisce dal disco (non solo dal database).
    resp2 = save_item_page(client, app, item_id, variants={variant_id: {"elimina": "1"}})
    assert resp2.status_code == 200
    assert len(list(photo_dir.glob(f"variant_{variant_id}.*"))) == 0


def test_variant_photo_appears_in_trip_workspace_modal_data(app, tmp_path, monkeypatch):
    """
    Bug reale segnalato: l'anteprima/zoom della foto funzionava per un
    oggetto senza modelli, ma non per un oggetto CON modelli, quando lo
    si guardava dalla schermata di un viaggio — perché il filtro Jinja
    `get_variant_modal_data` (che alimenta la finestra di scelta del
    modello via l'attributo `data-variants`) non includeva alcuna
    informazione sulla foto. Verifica end-to-end via HTTP reale (non
    solo la funzione del filtro isolata): carica una foto per un
    modello, apre il workspace del viaggio, e controlla che il JSON in
    `data-variants` per quell'oggetto riporti `has_photo: true` e un
    `photo_url` valido, raggiungibile.
    """
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    # L'admin appena creato ha must_change_password=True: senza questo
    # passaggio ogni richiesta viene rediretta a "Cambia password" (vedi
    # _register_password_change_guard) e la pagina del viaggio non
    # verrebbe mai renderizzata per davvero.
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto con modello fotografato nel viaggio", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        variant = ItemVariant(item_id=item.id, description="Modello fotografato nel viaggio", weight_grams=100, owned_qty=1)
        db.session.add(variant)
        db.session.commit()
        item_id, variant_id = item.id, variant.id
        trip = _make_trip(admin, days=3)
        trip_id = trip.id

    import io
    fake_image = io.BytesIO(b"\xff\xd8\xff\xe0" + b"0" * 100)
    from tests.item_page import save_item_page
    save_item_page(client, app, item_id, variants={variant_id: {"foto": (fake_image, "modello.jpg")}})

    workspace_resp = client.get(f"/viaggi/{trip_id}")
    assert workspace_resp.status_code == 200
    html = workspace_resp.data.decode("utf-8")

    idx = html.find("Oggetto con modello fotografato nel viaggio")
    assert idx != -1
    import re
    match = re.search(r"data-variants='([^']*)'", html[idx:idx + 3000])
    assert match is not None
    variants_json = match.group(1)
    assert '"has_photo": true' in variants_json
    photo_url_match = re.search(r'"photo_url": "([^"]+)"', variants_json)
    assert photo_url_match is not None

    photo_resp = client.get(photo_url_match.group(1))
    assert photo_resp.status_code == 200
    assert photo_resp.data.startswith(b"\xff\xd8\xff\xe0")


def test_workspace_search_no_longer_filters_server_side(app):
    """
    Bug reale segnalato: la ricerca nel workspace di un viaggio non era
    "in tempo reale" — filtrava lato server e richiedeva di premere
    Invio/ricaricare la pagina. Ora è puramente client-side (vedi
    initItemSearch/applyItemSearchFilter in dashboard.js): il server
    deve quindi renderizzare SEMPRE tutti gli oggetti del viaggio,
    indipendentemente dal parametro "q" in query string, che resta
    solo per precompilare il campo di ricerca. Verifica che passare
    "q" nell'URL non faccia più sparire dal markup un oggetto che non
    corrisponde al testo cercato, e che ogni riga porti l'attributo
    dati usato dal filtro JS.
    """
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Ombrello arancione da test", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        item_id = item.id
        trip = _make_trip(admin, days=3)
        trip_id = trip.id
        sync_trip_items(trip, admin)

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    resp = client.get(f"/viaggi/{trip_id}?q=questo+testo+non+corrisponde+a+nulla")
    assert resp.status_code == 200
    html = resp.data.decode("utf-8")
    # L'oggetto resta nel markup nonostante "q" non lo corrisponda affatto:
    # la ricerca non deve più rimuoverlo lato server.
    assert "Ombrello arancione da test" in html
    assert f'data-item-name="Ombrello arancione da test"' in html
    assert f'data-item-id="{item_id}"' in html
    # Il valore digitato resta comunque precompilato nel campo, per
    # sopravvivere alla navigazione tra le pillole di stato.
    assert 'value="questo testo non corrisponde a nulla"' in html


def test_delete_active_item_with_trip_history_still_blocked(app):
    """Un oggetto NON archiviato e presente in dei viaggi resta protetto: va prima archiviato."""
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto attivo con storico", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        item_id = item.id
        trip = _make_trip(admin, days=2)
        sync_trip_items(trip, admin)
        assert TripItem.query.filter_by(item_id=item_id).count() > 0

    resp = client.post(f"/catalogo/oggetti/{item_id}/elimina", follow_redirects=True)
    assert resp.status_code == 200
    assert "Archivialo per poterlo eliminare definitivamente" in resp.data.decode("utf-8")

    with app.app_context():
        assert Item.query.get(item_id) is not None


def test_delete_archived_item_with_trip_history_cascades(app):
    """
    Richiesta esplicita: un oggetto ARCHIVIATO deve poter essere
    eliminato definitivamente anche se compare ancora in viaggi
    passati — a differenza di un oggetto attivo. Le sue righe nei
    viaggi ancora APERTI (come quello di questo test, che parte oggi)
    vengono rimosse insieme a lui, senza errori di integrità
    referenziale. Dalla v3.19.0 quelle nei viaggi CONCLUSI invece
    restano, con la loro istantanea — vedi models.py::
    _protect_frozen_history e tests/test_v3_19.py.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto archiviato con storico", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        item_id = item.id
        trip = _make_trip(admin, days=2)
        sync_trip_items(trip, admin)
        assert TripItem.query.filter_by(item_id=item_id).count() > 0
        item.archived = True
        db.session.commit()

    resp = client.post(f"/catalogo/oggetti/{item_id}/elimina", follow_redirects=True)
    assert resp.status_code == 200
    assert "eliminato definitivamente" in resp.data.decode("utf-8")

    with app.app_context():
        assert Item.query.get(item_id) is None
        assert TripItem.query.filter_by(item_id=item_id).count() == 0


def test_delete_button_visible_only_in_archived_catalog_list(app):
    """Il pulsante di eliminazione definitiva compare nella lista del
    catalogo SOLO nella vista "Archiviati", non in quella attiva."""
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )

    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto archiviato per lista", category_id=cat.id, archived=True)
        db.session.add(item)
        db.session.commit()
        item_id = item.id

    active_resp = client.get("/catalogo/oggetti")
    assert "Oggetto archiviato per lista" not in active_resp.data.decode("utf-8")

    archived_resp = client.get("/catalogo/oggetti?archiviati=1")
    html = archived_resp.data.decode("utf-8")
    assert "Oggetto archiviato per lista" in html
    assert f"/catalogo/oggetti/{item_id}/elimina" in html


def test_item_page_save_returns_to_catalog_anchored_to_item_row(app):
    """
    Bug reale segnalato: "Torna al catalogo"/"Salva oggetto" si
    comportava come il pulsante Indietro del browser (dipendeva dal
    Referer/dalla cronologia di navigazione, potendo finire ovunque),
    invece di un link fisso e prevedibile. Ora è SEMPRE un link fisso
    al catalogo vero (rispettando "Archiviati" se l'oggetto lo è),
    ancorato ESATTAMENTE alla riga di questo oggetto (`#item-<id>`,
    vedi items.html): lo scroll fino al punto giusto lo fa il browser
    da solo, nativamente, tramite l'ancora HTML — indipendente da
    Referer, sessionStorage o cronologia.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto ritorno catalogo", category_id=cat.id)
        archived_item = Item(owner_id=admin.id, name="Oggetto archiviato ritorno", category_id=cat.id, archived=True)
        db.session.add_all([item, archived_item])
        db.session.commit()
        item_id, cat_id, archived_item_id = item.id, cat.id, archived_item.id

    # Un Referer completamente estraneo (o assente) non deve avere ALCUNA
    # influenza: il link è sempre lo stesso, calcolato dal server.
    resp = client.get(f"/catalogo/oggetti/{item_id}", headers={"Referer": "http://localhost/viaggi/999?stato=conservato"})
    html = resp.data.decode("utf-8")
    assert f'href="/catalogo/oggetti#item-{item_id}"' in html
    assert "Torna al catalogo" in html
    assert "Torna al viaggio" not in html
    # Il vecchio "ritorno" portato a mano non esiste più: resta solo quello
    # di "Archivia" (v3.29.0), che riporta su questa stessa pagina.
    assert html.count('name="ritorno"') == 1
    assert f'name="ritorno" value="/catalogo/oggetti/{item_id}"' in html

    resp2 = client.post(f"/catalogo/oggetti/{item_id}", data={
        "item_title": "Oggetto ritorno catalogo", "category_id": str(cat_id), "quantity_rule": "manual",
        "fixed_qty": "1", "per_day_extra": "1", "default_luggage_type": "", "weight_grams": "", "notes": "",
    }, follow_redirects=False)
    assert resp2.status_code == 302
    assert resp2.headers["Location"] == f"/catalogo/oggetti#item-{item_id}"

    # Un oggetto ARCHIVIATO torna alla vista "Archiviati", sempre ancorato.
    resp3 = client.get(f"/catalogo/oggetti/{archived_item_id}")
    html3 = resp3.data.decode("utf-8")
    assert f'href="/catalogo/oggetti?archiviati=1#item-{archived_item_id}"' in html3


def test_catalog_item_row_has_matching_anchor_id(app):
    """La riga di un oggetto nella tabella del catalogo porta l'id `item-<id>` a cui puntano i link di ritorno."""
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto con ancora", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        item_id = item.id

    html = client.get("/catalogo/oggetti").data.decode("utf-8")
    assert f'id="item-{item_id}"' in html


def test_item_page_save_returns_to_trip_workspace_when_from_trip(app):
    """
    Come sopra, ma quando si arriva dalle impostazioni di un oggetto
    dentro un viaggio (`da_viaggio`): "Salva oggetto" deve riportare
    ESATTAMENTE al workspace di quel viaggio (che ha il proprio
    meccanismo di ripristino scroll, per-viaggio — v3.7.1), con
    priorità sempre su un eventuale Referer diverso.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto ritorno viaggio", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        item_id, cat_id = item.id, cat.id
        trip = _make_trip(admin, days=3)
        trip_id = trip.id
        sync_trip_items(trip, admin)

    resp = client.get(f"/catalogo/oggetti/{item_id}?da_viaggio={trip_id}")
    html = resp.data.decode("utf-8")
    assert f'name="da_viaggio" value="{trip_id}"' in html
    assert "Torna al viaggio" in html

    resp2 = client.post(f"/catalogo/oggetti/{item_id}", data={
        "item_title": "Oggetto ritorno viaggio", "category_id": str(cat_id), "quantity_rule": "manual",
        "fixed_qty": "1", "per_day_extra": "1", "default_luggage_type": "", "weight_grams": "", "notes": "",
        "da_viaggio": str(trip_id),
    }, follow_redirects=False)
    assert resp2.status_code == 302
    assert resp2.headers["Location"] == f"/viaggi/{trip_id}"


def test_item_page_two_column_layout_only_for_existing_item(app):
    """
    Bug reale corretto: le pagine "dettaglio" e "modifica" di un
    oggetto erano due pagine separate, con troppi rimandi avanti e
    indietro. Ora sono un'unica pagina: layout a due colonne (modulo +
    dettagli) per un oggetto esistente, una sola colonna per "Nuovo
    oggetto" (i dettagli — zona pericolosa, modelli, storico —
    richiedono che l'oggetto esista già). La card "Automazione
    quantità" non compare più: ripeteva in sola lettura campi già
    editabili proprio accanto, nel modulo, ora che sono sulla stessa pagina.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto layout unico", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        item_id = item.id

    # Dalla v3.32.0 una sola colonna: l'editor (catalog/_item_editor.html)
    # e sotto il riquadro "Altro" (archivia, elimina, storico).
    existing = client.get(f"/catalogo/oggetti/{item_id}").data.decode("utf-8")
    assert "data-item-editor" in existing
    assert 'class="card item-page-more"' in existing
    assert "Automazione quantità" not in existing

    # "Nuovo oggetto": stesso editor con foto e modelli già pronti;
    # niente "Altro" né storico, ovviamente.
    new = client.get("/catalogo/oggetti/nuovo").data.decode("utf-8")
    assert "data-item-editor" in new
    assert "data-new-variant-list" in new and "data-photo-slot" in new
    assert "item-page-more" not in new and "Storico nei viaggi" not in new


def test_legacy_edit_url_redirects_to_unified_item_page(app):
    """Il vecchio URL separato /modifica non esiste più: reindirizza alla pagina unica, preservando i parametri di navigazione."""
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto url legacy", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        item_id = item.id
        trip = _make_trip(admin, days=2)
        trip_id = trip.id

    resp = client.get(f"/catalogo/oggetti/{item_id}/modifica?da_viaggio={trip_id}", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["Location"] == f"/catalogo/oggetti/{item_id}?da_viaggio={trip_id}"


def test_item_page_save_buttons_duplicated_at_top_and_name_field_not_autofillable(app):
    """
    Due rifiniture richieste esplicitamente sulla pagina di un
    oggetto: (1) i pulsanti "Salva oggetto"/"Salva e vai al
    successivo"/"Annulla" compaiono anche in alto, non solo in fondo al
    modulo (un modulo lungo altrimenti costringe a scorrere fino in
    fondo solo per salvare) — realizzato con `form="item-edit-form"`,
    che li lega al modulo pur stando fuori dal suo markup; (2) il campo
    "Nome oggetto" non deve essere suggerito dal browser come un campo
    anagrafico/password (bug reale segnalato, con screenshot, anche
    dopo un primo tentativo che cambiava solo `id`): l'attributo HTML
    "name" del campo è "item_title", non più "name" letterale — vedi
    `ItemForm.name` in forms.py, dove il parametro `name=` del campo
    WTForms sovrascrive SOLO l'attributo HTML reso, non l'attributo
    Python (`form.name.data` continua a funzionare invariato).
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        a = Item(owner_id=admin.id, name="Calze in filo di Scozia", category_id=cat.id, sort_order=0)
        b = Item(owner_id=admin.id, name="Secondo oggetto", category_id=cat.id, sort_order=1)
        db.session.add_all([a, b])
        db.session.commit()
        item_id = a.id

    html = client.get(f"/catalogo/oggetti/{item_id}").data.decode("utf-8")

    # (1) il "Salva" si raggiunge senza scorrere fino in fondo: dalla
    # v3.32.0 una sola barra (Salva, Salva e successivo, Annulla) che
    # resta attaccata al fondo dello schermo (.item-save-bar, sticky),
    # al posto delle due file di pulsanti uguali in alto e in fondo.
    bar = html.split('class="item-save-bar"')[1].split("</div>")[0]
    assert bar.count('type="submit" form="item-edit-form"') == 2  # Salva + Salva e successivo
    assert ">Annulla<" in bar
    assert html.count('type="submit" form="item-edit-form"') == 2
    css = open("app/static/css/style.css", encoding="utf-8").read()
    assert ".item-save-bar {\n  position: sticky;\n  bottom: 0;" in css

    # (2) niente id="name" NÉ name="name" (il secondo è il segnale più
    # forte per l'euristica "questo è il nome di una persona" — Safari
    # in particolare continuava a suggerire "Compilazione automatica"
    # anche con il solo id cambiato, bug reale segnalato: bisognava
    # cambiare anche l'attributo HTML "name", non solo "id").
    assert 'id="item_title"' in html
    assert 'name="item_title"' in html
    assert 'id="name"' not in html
    assert 'name="name"' not in html
    assert html.count('autocomplete="off"') >= 8
    assert 'autocorrect="off"' in html
    assert 'autocapitalize="off"' in html
    assert 'spellcheck="false"' in html



def test_item_photo_uses_object_fit_contain_not_cover(app):
    """
    Bug reale segnalato: la foto di un oggetto/modello riempiva
    (ritagliandolo) lo spazio dedicato invece di adattarsi per intero
    — puro CSS (object-fit), quindi si applica retroattivamente anche
    alle foto già caricate, senza bisogno di rielaborarle.
    """
    css = open("app/static/css/style.css", encoding="utf-8").read()
    assert "object-fit: contain; cursor: zoom-in;" in css
    assert ".item-photo-preview img" in css
    assert ".item-photo-thumb img" in css
    # Nessuna foto di oggetto/modello deve più usare "cover" (ritaglia).
    thumb_start = css.index(".item-photo-thumb img")
    thumb_line_end = css.index("\n", thumb_start)
    preview_start = css.index(".item-photo-preview img")
    preview_block_end = css.index("}", preview_start)
    assert "object-fit: cover" not in css[preview_start:preview_block_end]
    assert "object-fit: cover" not in css[thumb_start:thumb_line_end]


def test_item_icon_shown_when_no_photo_in_catalog_and_trip_workspace(app):
    """
    Richiesta esplicita: quando un oggetto non ha una foto caricata,
    si può assegnargli un'icona Lucide (lucide.dev) a scelta libera —
    mostrata al posto della foto sia nel catalogo sia nella schermata
    di un viaggio. La foto, se presente, ha sempre la precedenza
    sull'icona (sono alternative, non sovrapposte).
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Occhiali da sole", category_id=cat.id, icon="glasses")
        db.session.add(item)
        db.session.commit()
        item_id, cat_id = item.id, cat.id
        trip = _make_trip(admin, days=2)
        trip_id = trip.id
        sync_trip_items(trip, admin)

    catalog_html = client.get("/catalogo/oggetti").data.decode("utf-8")
    assert 'data-lucide="glasses"' in catalog_html

    workspace_html = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    assert 'data-lucide="glasses"' in workspace_html

    item_page_html = client.get(f"/catalogo/oggetti/{item_id}").data.decode("utf-8")
    assert 'data-lucide="glasses"' in item_page_html
    assert 'value="glasses"' in item_page_html

    # Salvare una nuova icona dal modulo la aggiorna.
    resp = client.post(f"/catalogo/oggetti/{item_id}", data={
        "item_title": "Occhiali da sole", "category_id": str(cat_id), "quantity_rule": "manual",
        "fixed_qty": "1", "per_day_extra": "1", "default_luggage_type": "", "weight_grams": "", "notes": "",
        "icon": "sun",
    })
    assert resp.status_code == 302
    with app.app_context():
        assert Item.query.get(item_id).icon == "sun"

    # La foto, se caricata, ha sempre la precedenza sull'icona.
    with app.app_context():
        item2 = Item.query.get(item_id)
        item2.has_photo = True
        db.session.commit()
    html_with_photo = client.get("/catalogo/oggetti").data.decode("utf-8")
    idx = html_with_photo.index(f'id="item-{item_id}"')
    row_end = html_with_photo.index("</tr>", idx)
    row_html = html_with_photo[idx:row_end]
    assert "data-lucide=\"sun\"" not in row_html
    assert f'src="/catalogo/oggetti/{item_id}/foto?v=0&amp;mini=1"' in row_html


def test_lucide_icon_name_test_distinguishes_icon_names_from_emoji(app):
    """
    Richiesta esplicita: il campo Icona deve gestire sia i nomi icona
    Lucide/Lucide-lab (es. "shorts-boxer") sia le emoji digitate da
    tastiera. Il test Jinja `lucide_icon_name` è quello che decide come
    renderizzare ciascun valore — verificato qui direttamente, a
    livello di unità, prima ancora di controllarne l'uso nelle pagine.
    """
    with app.app_context():
        test_fn = app.jinja_env.tests["lucide_icon_name"]
        assert test_fn("shirt") is True
        assert test_fn("shorts-boxer") is True
        assert test_fn("chevron-right-2") is True
        assert test_fn("👕") is False
        assert test_fn("🎉") is False
        assert test_fn("") is False
        assert test_fn(None) is False
        assert test_fn("Shirt") is False  # maiuscole: mai un vero nome icona Lucide


def test_item_icon_field_supports_lucide_lab_and_emoji_in_pages(app):
    """
    Verifica end-to-end (non solo il test Jinja isolato): un'icona
    "Lab" (fuori dal set Lucide principale) e un'emoji, impostate come
    Item.icon, vengono mostrate correttamente — la prima come
    <i data-lucide="...">, la seconda come testo letterale — sia nel
    catalogo sia nella pagina dell'oggetto. Un'emoji dentro
    data-lucide non produrrebbe alcuna icona (lucide.createIcons() la
    cercherebbe invano nel set di icone): per questo le due cose non
    possono condividere lo stesso markup.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        lab_item = Item(owner_id=admin.id, name="Boxer", category_id=cat.id, icon="shorts-boxer")
        emoji_item = Item(owner_id=admin.id, name="Maglietta", category_id=cat.id, icon="👕")
        db.session.add_all([lab_item, emoji_item])
        db.session.commit()
        lab_id, emoji_id = lab_item.id, emoji_item.id
        trip = _make_trip(admin, days=2)
        trip_id = trip.id
        sync_trip_items(trip, admin)

    catalog_html = client.get("/catalogo/oggetti").data.decode("utf-8")
    assert 'data-lucide="shorts-boxer"' in catalog_html
    assert '<span class="emoji-icon">👕</span>' in catalog_html
    assert 'data-lucide="👕"' not in catalog_html

    workspace_html = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    assert 'data-lucide="shorts-boxer"' in workspace_html
    assert '<span class="emoji-icon">👕</span>' in workspace_html

    lab_page_html = client.get(f"/catalogo/oggetti/{lab_id}").data.decode("utf-8")
    assert 'data-lucide="shorts-boxer"' in lab_page_html

    emoji_page_html = client.get(f"/catalogo/oggetti/{emoji_id}").data.decode("utf-8")
    assert '<span class="emoji-icon">👕</span>' in emoji_page_html


def test_lucide_lab_static_bundle_contains_expected_icons(app):
    """
    Il bundle statico delle icone Lab (generato dal pacchetto npm
    @lucide/lab) esiste, è ben formato, e usa chiavi in PascalCase
    (es. "ShortsBoxer", non "shorts-boxer") — bug reale segnalato
    ("le icone lab non appaiono"): lucide.createIcons() converte
    SEMPRE il valore di data-lucide in PascalCase (funzione interna
    toPascalCase) prima di cercarlo nell'oggetto icons passato, quindi
    un file chiavato in kebab-case non veniva mai trovato — verificato
    contro il vero bundle UMD di lucide, non un mock, in
    tests/manual_js_checks/verify_lucide_lab_patch.js.
    """
    path = "app/static/js/lucide-lab.js"
    src = open(path, encoding="utf-8").read()
    assert "window.LUCIDE_LAB_ICONS" in src
    assert "ShortsBoxer" in src
    assert "shorts-boxer" not in src  # mai la vecchia chiave kebab-case, sbagliata
    assert "ISC" in src  # licenza citata

    import json
    icons_json = src.split("window.LUCIDE_LAB_ICONS = ", 1)[1].rstrip("\n; ")
    icons = json.loads(icons_json)
    assert len(icons) == 357
    assert "LuggageCabin" in icons
    # Ogni chiave deve essere PascalCase: comincia con maiuscola, mai un trattino.
    for key in icons:
        assert key[0].isupper(), f"chiave non PascalCase: {key}"
        assert "-" not in key, f"chiave ancora in kebab-case: {key}"


def test_history_table_uses_dd_mm_yyyy_stacked_and_left_aligned_quantity(app):
    """
    Richieste esplicite sulla tabella "Storico nei viaggi": date in
    formato gg/mm/aaaa, quella di fine a capo (senza trattino, per
    risparmiare spazio), e la colonna Quantità allineata a sinistra
    come le altre (non più a destra).
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto con storico", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        item_id = item.id
        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)

    html = client.get(f"/catalogo/oggetti/{item_id}").data.decode("utf-8")
    history_section = html.split("Storico nei viaggi")[1].split("</ul>")[0]
    assert "text-align:right" not in history_section
    assert " — " not in history_section
    assert re.search(r"\d\d/\d\d/\d{4}<br>\d\d/\d\d/\d{4}", history_section)


def test_worn_quantity_stepper_uses_user_icon(app):
    """Richiesta esplicita: l'icona dello stepper "indossato" nel workspace deve essere lucide.dev/icons/user, non "shirt"."""
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=2)
        trip_id = trip.id
        sync_trip_items(trip, admin)

    html = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    # Dalla v3.28.0 un disegno già pronto (trips/_row_icons.html), non più <i data-lucide>.
    assert '<span class="qty-label"><svg class="icon icon-sprite icon-11" aria-hidden="true"><use href="#i-user"></use></svg></span>' in html
    assert '<span class="qty-label"><i data-lucide="shirt" class="icon" style="width:11px;height:11px;"></i></span>' not in html


def test_workspace_status_pills_are_client_side_buttons_not_links(app):
    """
    Bug reale segnalato: le pillole di stato (In valigia/Da comprare/
    ecc.) erano link a pagina intera — un giro completo al server ad
    ogni click ("devono precaricarsi senza aggiornare tutta la pagina
    ogni volta che si clicca"). Ora sono pulsanti, il server renderizza
    SEMPRE tutti gli oggetti (indipendentemente da qualunque stato), e
    il filtraggio è puramente client-side (vedi applyItemFilters in
    dashboard.js). Passare "?stato=..." nell'URL non deve più
    nascondere nulla lato server.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto da comprare", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        trip = _make_trip(admin, days=3)
        trip_id = trip.id
        sync_trip_items(trip, admin)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).first()
        ti.target_qty = 1
        ti.missing_qty = 1  # forza lo stato a "da_comprare"
        db.session.commit()
        assert ti.status == "da_comprare"

    # Anche filtrando (con il vecchio parametro, ora ignorato) su uno stato
    html = client.get(f"/viaggi/{trip_id}?stato=conservato").data.decode("utf-8")
    assert "Oggetto da comprare" in html
    assert "<a class=\"status-pill" not in html
    assert 'data-status-filter="conservato"' in html
    assert 'data-status-filter="da_comprare"' in html
    assert 'data-status="da_comprare"' in html  # attributo sulla riga, letto dal filtro JS


def test_workspace_item_row_exposes_packed_luggage_types_for_filter(app):
    """
    Richiesta esplicita: filtro in tempo reale per vedere solo gli
    oggetti nelle valigie da stiva/zaino/cabina. Ogni riga espone
    Item.packed_luggage_types come attributo dati, letto dal filtro
    JS — un oggetto impacchettato in una valigia "cabina" porta
    data-luggage-types="cabina"; uno non ancora impacchettato da
    nessuna parte ha l'attributo vuoto.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Powerbank", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        trip = _make_trip(admin, days=3)
        sync_trip_items(trip, admin)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).first()
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == "cabina")
        qty_row = next(q for q in ti.quantities if q.trip_luggage_id == cabina_tl.id)
        qty_row.quantity = 1
        db.session.commit()

        assert ti.packed_luggage_types == {"cabina"}
        trip_id = trip.id

    html = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    assert 'data-luggage-types="cabina"' in html
    assert 'data-luggage-type-filter="cabina"' in html
    assert 'data-luggage-type-filter="stiva"' in html
    assert 'data-luggage-type-filter="zaino"' in html


def test_luggage_detail_panel_shows_contents_and_who_added_them(app):
    """
    Richiesta esplicita: cliccando su una valigia nel viaggio si deve
    vedere quali oggetti ci sono e CHI li ha inseriti — cruciale per
    una valigia CONDIVISA, dove il contenuto arriva da più
    collaboratori. Verifica il frammento HTML del pannello (stesso
    meccanismo fetch+overlay del dettaglio di un oggetto).
    """
    with app.app_context():
        admin = User.query.first()
        anna = User(username="anna", full_name="Anna", must_change_password=False)
        anna.set_password("password123")
        db.session.add(anna)
        db.session.commit()
        provision_new_user_defaults(anna)

        trip = _make_trip(admin, days=3)
        db.session.add(TripShare(trip_id=trip.id, user_id=anna.id))
        db.session.commit()

        admin_cabina = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        db.session.add(TripLuggageShare(trip_luggage_id=admin_cabina.id, shared_with_user_id=anna.id))
        db.session.commit()

        cat_admin = Category.query.filter_by(owner_id=admin.id).first()
        admin_item = Item(owner_id=admin.id, name="Passaporto admin", category_id=cat_admin.id, weight_grams=50)
        db.session.add(admin_item)
        db.session.commit()
        sync_trip_items(trip, admin)
        admin_ti = next(t for t in trip.trip_items if t.item_id == admin_item.id and t.user_id == admin.id)
        qty_row = next(q for q in admin_ti.quantities if q.trip_luggage_id == admin_cabina.id)
        qty_row.quantity = 1

        cat_anna = Category.query.filter_by(owner_id=anna.id).first()
        anna_item = Item(owner_id=anna.id, name="Solo di Anna", category_id=cat_anna.id, weight_grams=500)
        db.session.add(anna_item)
        db.session.commit()
        sync_trip_items(trip, anna)
        anna_ti = next(t for t in trip.trip_items if t.item_id == anna_item.id and t.user_id == anna.id)
        anna_qty_row = next(q for q in anna_ti.quantities if q.trip_luggage_id == admin_cabina.id)
        anna_qty_row.quantity = 2
        db.session.commit()

        trip_id, luggage_id = trip.id, admin_cabina.id

    # L'admin (proprietario della valigia) vede ENTRAMBI i contributi.
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    html = client.get(f"/viaggi/{trip_id}/valigia/{luggage_id}/dettaglio").data.decode("utf-8")
    assert "Passaporto admin" in html
    assert "Solo di Anna" in html
    assert "Aggiunto da Anna" in html
    assert "× 1" in html
    assert "× 2" in html
    assert "valigia condivisa" in html

    # Anna (collaboratrice con cui è condivisa) vede lo stesso pannello.
    client2 = app.test_client()
    client2.post("/login", data={"username": "anna", "password": "password123"}, follow_redirects=True)
    client2.post(
        "/account/password",
        data={"current_password": "password123", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    html2 = client2.get(f"/viaggi/{trip_id}/valigia/{luggage_id}/dettaglio").data.decode("utf-8")
    assert "Passaporto admin" in html2
    assert "Solo di Anna" in html2

    # Un terzo utente, NON collaboratore di questo viaggio, non può vederlo.
    with app.app_context():
        estraneo = User(username="estraneo", full_name="Estraneo", must_change_password=False)
        estraneo.set_password("password123")
        db.session.add(estraneo)
        db.session.commit()
        provision_new_user_defaults(estraneo)
    client3 = app.test_client()
    client3.post("/login", data={"username": "estraneo", "password": "password123"}, follow_redirects=True)
    client3.post(
        "/account/password",
        data={"current_password": "password123", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    resp3 = client3.get(f"/viaggi/{trip_id}/valigia/{luggage_id}/dettaglio")
    assert resp3.status_code == 403


def test_boarding_pass_luggage_row_is_clickable_with_trip_luggage_id(app):
    """La riga valigia nella carta d'imbarco porta l'attributo dati che il pannello di dettaglio usa per aprirsi."""
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=2)
        trip_id = trip.id
        cabina = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        cabina_id = cabina.id

    html = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    assert "data-luggage-detail-trigger" in html
    assert f'data-trip-luggage-id="{cabina_id}"' in html


def test_calendar_only_lists_packed_items_and_assign_unassign_works(app):
    """
    Richiesta esplicita: sezione "Calendario" per associare gli
    oggetti già nelle valigie ai giorni del viaggio. Un oggetto NON
    ancora impacchettato non compare come assegnabile; uno stesso
    oggetto si può assegnare a PIÙ giorni (non consuma quantità).
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        packed = Item(owner_id=admin.id, name="Jeans impacchettati", category_id=cat.id)
        unpacked = Item(owner_id=admin.id, name="Sciarpa non impacchettata", category_id=cat.id)
        db.session.add_all([packed, unpacked])
        db.session.commit()

        trip = _make_trip(admin, days=3)
        trip_id = trip.id
        sync_trip_items(trip, admin)

        packed_ti = TripItem.query.filter_by(trip_id=trip.id, item_id=packed.id).first()
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        qty_row = next(q for q in packed_ti.quantities if q.trip_luggage_id == cabina_tl.id)
        qty_row.quantity = 2
        db.session.commit()

        packed_ti_id = packed_ti.id
        packed_key = str(packed_ti_id)  # oggetto senza modelli: la chiave è solo l'id del TripItem
        day1 = trip.start_date
        day2 = trip.start_date + (trip.end_date - trip.start_date)
        day1_str, day2_str = day1.isoformat(), day2.isoformat()

    # Solo l'oggetto impacchettato compare tra quelli assegnabili.
    html = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert "Jeans impacchettati" in html
    assert "Sciarpa non impacchettata" not in html

    # Lo si assegna a DUE giorni diversi (non consuma nulla).
    r1 = client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [packed_key], "day": day1_str}, follow_redirects=True)
    assert r1.status_code == 200
    r2 = client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [packed_key], "day": day2_str}, follow_redirects=True)
    assert r2.status_code == 200

    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=packed_ti_id).count() == 2
        # La quantità impacchettata resta invariata: l'assegnazione non la consuma.
        refreshed = TripItem.query.get(packed_ti_id)
        assert refreshed.total_qty == 2

    html2 = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert html2.count("Jeans impacchettati") >= 2  # assegnato, appare in entrambi i giorni

    # Assegnarlo di nuovo allo stesso giorno è idempotente (niente errore, niente doppione).
    r3 = client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [packed_key], "day": day1_str}, follow_redirects=True)
    assert r3.status_code == 200
    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=packed_ti_id).count() == 2

    # Lo si rimuove da un giorno solo.
    r4 = client.post(f"/viaggi/{trip_id}/calendario/rimuovi", data={"trip_item_id": packed_ti_id, "day": day1_str}, follow_redirects=True)
    assert r4.status_code == 200
    with app.app_context():
        remaining = TripItemDayAssignment.query.filter_by(trip_item_id=packed_ti_id).all()
        assert len(remaining) == 1
        assert remaining[0].day.isoformat() == day2_str


def test_calendar_supports_multiple_items_per_day_in_one_submit(app):
    """Richiesta esplicita: "devo poter aggiungere molti elementi per giorno" — un solo invio con più opzioni selezionate."""
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        a = Item(owner_id=admin.id, name="Maglietta A", category_id=cat.id)
        b = Item(owner_id=admin.id, name="Maglietta B", category_id=cat.id)
        db.session.add_all([a, b])
        db.session.commit()
        trip = _make_trip(admin, days=2)
        trip_id = trip.id
        sync_trip_items(trip, admin)
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        ti_a = TripItem.query.filter_by(trip_id=trip.id, item_id=a.id).first()
        ti_b = TripItem.query.filter_by(trip_id=trip.id, item_id=b.id).first()
        next(q for q in ti_a.quantities if q.trip_luggage_id == cabina_tl.id).quantity = 1
        next(q for q in ti_b.quantities if q.trip_luggage_id == cabina_tl.id).quantity = 1
        db.session.commit()
        ti_a_id, ti_b_id = ti_a.id, ti_b.id
        day_str = trip.start_date.isoformat()

    resp = client.post(f"/viaggi/{trip_id}/calendario/assegna", data={
        "options": [str(ti_a_id), str(ti_b_id)], "day": day_str,
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert "2 oggetti aggiunti" in resp.data.decode("utf-8")

    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ti_a_id).count() == 1
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ti_b_id).count() == 1


def test_calendar_item_with_variants_requires_choosing_which_one(app):
    """
    Richiesta esplicita: "ogni elemento, se presenta dei modelli, devo
    specificare quale". Solo i modelli EFFETTIVAMENTE impacchettati
    sono opzioni assegnabili, ciascuno separatamente.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Pantaloni", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        blu = ItemVariant(item_id=item.id, description="Blu scuri", owned_qty=2)
        bianchi = ItemVariant(item_id=item.id, description="Bianchi", owned_qty=2)
        db.session.add_all([blu, bianchi])
        db.session.commit()

        trip = _make_trip(admin, days=2)
        trip_id = trip.id
        sync_trip_items(trip, admin)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).first()
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        from app.models import TripItemVariantQty
        db.session.add(TripItemVariantQty(trip_item_id=ti.id, item_variant_id=blu.id, trip_luggage_id=cabina_tl.id, quantity=1))
        # "Bianchi" resta a quantità zero: NON deve comparire come assegnabile.
        db.session.commit()
        ti_id, blu_id, bianchi_id = ti.id, blu.id, bianchi.id
        day_str = trip.start_date.isoformat()

    html = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert "Pantaloni — Blu scuri" in html
    assert "Pantaloni — Bianchi" not in html  # non impacchettato: non assegnabile
    assert f'value="{ti_id}-{blu_id}"' in html

    resp = client.post(f"/viaggi/{trip_id}/calendario/assegna", data={
        "options": [f"{ti_id}-{blu_id}"], "day": day_str,
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert "Pantaloni — Blu scuri" in resp.data.decode("utf-8")

    with app.app_context():
        a = TripItemDayAssignment.query.filter_by(trip_item_id=ti_id).first()
        assert a.item_variant_id == blu_id

    # Rimozione mirata a quel modello specifico.
    resp2 = client.post(f"/viaggi/{trip_id}/calendario/rimuovi", data={
        "trip_item_id": ti_id, "item_variant_id": blu_id, "day": day_str,
    }, follow_redirects=True)
    assert resp2.status_code == 200
    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ti_id).count() == 0


def test_calendar_rejects_day_outside_trip_range_and_ignores_foreign_trip_item(app):
    """
    Non si può assegnare un oggetto a una data fuori dal viaggio (400).
    Un TripItem che non è proprio, nella lista "options" di un invio
    multiplo, viene semplicemente IGNORATO (non blocca le altre voci
    valide della stessa selezione) invece di far fallire l'intera
    richiesta.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        second = _make_second_user(app)
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Oggetto test range", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        trip = _make_trip(admin, days=3)
        trip_id = trip.id
        sync_trip_items(trip, admin)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).first()
        ti_id = ti.id
        outside_day = (trip.end_date + timedelta(days=5)).isoformat()

        other_trip = _make_trip(second, days=2)
        cat2 = Category.query.filter_by(owner_id=second.id).first()
        other_item = Item(owner_id=second.id, name="Oggetto di un altro utente", category_id=cat2.id)
        db.session.add(other_item)
        db.session.commit()
        sync_trip_items(other_trip, second)
        other_ti = TripItem.query.filter_by(trip_id=other_trip.id, item_id=other_item.id).first()
        other_ti_id = other_ti.id
        valid_day = trip.start_date.isoformat()

    resp = client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [str(ti_id)], "day": outside_day})
    assert resp.status_code == 400

    resp2 = client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [str(other_ti_id)], "day": valid_day})
    assert resp2.status_code == 302  # ignorata silenziosamente, non 404: non blocca il resto della selezione
    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=other_ti_id).count() == 0



def test_luggage_type_pills_use_catalog_icon_preferences(app):
    """Richiesta esplicita: le pillole di filtro per valigia devono usare le icone previste nelle preferenze del catalogo, non icone fisse."""
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=2)
        trip_id = trip.id

    # Icone di default: coincidono con i nomi già cablati in precedenza.
    html_default = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    assert 'data-luggage-type-filter="cabina">\n<i data-lucide="briefcase"' in html_default
    assert '<div class="filters-label">Valigia</div>' in html_default  # dalla v3.26.0 dentro il pannello "Filtri"

    # Personalizzate: la pillola deve riflettere la nuova scelta.
    with app.app_context():
        admin = User.query.first()
        admin.set_icon_prefs(
            quantity_rule_icons={},
            luggage_type_icons={"cabina": "luggage", "stiva": "container", "zaino": "shopping-bag"},
        )
        db.session.commit()

    html_custom = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    assert 'data-luggage-type-filter="cabina">\n<i data-lucide="luggage"' in html_custom
    assert 'data-luggage-type-filter="stiva">\n<i data-lucide="container"' in html_custom
    assert 'data-luggage-type-filter="zaino">\n<i data-lucide="shopping-bag"' in html_custom


def test_calendar_per_day_item_excluded_from_further_days_once_units_used_up(app):
    """
    Richiesta esplicita: "molti oggetti (ma non tutti) vanno usati una
    sola volta al giorno... certamente quelli il cui numero è
    calcolato sui giorni di viaggio" — un oggetto a regola "Per
    giorno" (QuantityRule.PER_DAY) con N unità impacchettate deve
    sparire dai giorni ANCORA LIBERI una volta assegnato a N giorni
    diversi in totale (non serve riassegnarlo di più, non ne hai
    altre). Verificato anche lato server (non solo nel markup): un
    tentativo di assegnarlo a un ULTERIORE giorno oltre la capienza
    viene ignorato.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        calze = Item(owner_id=admin.id, name="Calzini", category_id=cat.id, quantity_rule="per_day")
        db.session.add(calze)
        db.session.commit()
        trip = _make_trip(admin, days=4)  # 4 giorni: day0..day3
        trip_id = trip.id
        sync_trip_items(trip, admin)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=calze.id).first()
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        qty_row = next(q for q in ti.quantities if q.trip_luggage_id == cabina_tl.id)
        qty_row.quantity = 2  # solo 2 paia impacchettate, per 4 giorni
        db.session.commit()
        ti_id = ti.id
        key = str(ti_id)
        days = trip.date_range()
        day0, day1, day2 = days[0].isoformat(), days[1].isoformat(), days[2].isoformat()

    # Inizialmente disponibile su TUTTI i giorni, con "2 disponibili".
    html0 = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert html0.count(f'name="options" value="{key}"') == 4
    assert "2 disponibili" in html0

    # Lo si assegna a due giorni diversi: consuma le 2 unità disponibili.
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [key], "day": day0})
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [key], "day": day1})

    # Ora NON deve più comparire come disponibile sugli altri giorni: esaurito.
    html1 = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert html1.count(f'name="options" value="{key}"') == 0

    # Un tentativo (es. da un'altra scheda) di assegnarlo comunque a un terzo giorno viene ignorato.
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [key], "day": day2})
    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ti_id).count() == 2

    # Rimuovendolo da un giorno, torna disponibile per gli altri.
    client.post(f"/viaggi/{trip_id}/calendario/rimuovi", data={"trip_item_id": ti_id, "day": day0})
    html2 = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert html2.count(f'name="options" value="{key}"') == 3  # tutti i giorni tranne day1, dove resta assegnato
    assert "1 disponibile" in html2


def test_calendar_capacity_limit_applies_regardless_of_quantity_rule(app):
    """
    Bug reale segnalato (due volte, con tanto di esempio esplicito):
    "se ho 2 modelli di camicia bianca a righe blu, devo poterla usare
    in due giorni, non 3" — la capacità nel Calendario è SEMPRE
    limitata a quante unità sono impacchettate, per QUALUNQUE oggetto,
    indipendentemente dalla regola di quantità (Manuale/Fissa/Per
    giorno): un oggetto "Manuale" con una sola unità impacchettata
    NON deve restare assegnabile a un numero qualunque di giorni.
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        camicia = Item(owner_id=admin.id, name="Camicia bianca a righe blu", category_id=cat.id, quantity_rule="manual")
        db.session.add(camicia)
        db.session.commit()
        trip = _make_trip(admin, days=3)
        trip_id = trip.id
        sync_trip_items(trip, admin)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=camicia.id).first()
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        qty_row = next(q for q in ti.quantities if q.trip_luggage_id == cabina_tl.id)
        qty_row.quantity = 2  # 2 camicie, regola MANUALE (non "Per giorno")
        db.session.commit()
        ti_id = ti.id
        key = str(ti_id)
        days = trip.date_range()
        day0, day1, day2 = days[0].isoformat(), days[1].isoformat(), days[2].isoformat()

    ajax_headers = {"X-Requested-With": "XMLHttpRequest"}
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [key], "day": day0}, headers=ajax_headers)
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [key], "day": day1}, headers=ajax_headers)

    # Le 2 unità sono esaurite: NON deve più comparire come disponibile sul terzo giorno.
    html = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert html.count(f'name="options" value="{key}"') == 0

    # Un tentativo di assegnarla comunque a un terzo giorno viene rifiutato E segnalato.
    resp = client.post(
        f"/viaggi/{trip_id}/calendario/assegna", data={"options": [key], "day": day2}, headers=ajax_headers,
    )
    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ti_id).count() == 2
    toast_html = resp.data.decode("utf-8")
    assert "non aggiunto" in toast_html
    assert "data-calendar-toast" in toast_html


def _login_and_prepare(app, username="admin", password="admin"):
    client = app.test_client()
    client.post("/login", data={"username": username, "password": password}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": password, "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    return client


def test_calendar_assign_and_unassign_respond_with_fragment_when_ajax(app):
    """
    Richiesta esplicita: "non ricaricare la pagina ogni volta che si
    aggiungono gli oggetti selezionati, bisogna fare tutto in tempo
    reale". Quando la richiesta arriva con l'header X-Requested-With
    (impostato da initCalendarAjax in dashboard.js), le route
    rispondono con il solo frammento HTML dei giorni (niente <html>,
    niente redirect) — altrimenti (form normale, senza JavaScript)
    restano un redirect a pagina intera come prima.
    """
    client = _login_and_prepare(app)
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Sciarpa", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        trip = _make_trip(admin, days=2)
        trip_id = trip.id
        sync_trip_items(trip, admin)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).first()
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        next(q for q in ti.quantities if q.trip_luggage_id == cabina_tl.id).quantity = 1
        db.session.commit()
        ti_id = ti.id
        day_str = trip.start_date.isoformat()

    resp = client.post(
        f"/viaggi/{trip_id}/calendario/assegna",
        data={"options": [str(ti_id)], "day": day_str},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert resp.status_code == 200
    html = resp.data.decode("utf-8")
    assert "<html" not in html.lower()
    assert "Sciarpa" in html

    resp2 = client.post(
        f"/viaggi/{trip_id}/calendario/rimuovi",
        data={"trip_item_id": ti_id, "day": day_str},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert resp2.status_code == 200
    assert "<html" not in resp2.data.decode("utf-8").lower()

    # Senza l'header (form normale, no JavaScript): resta un redirect.
    resp3 = client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [str(ti_id)], "day": day_str})
    assert resp3.status_code == 302


def test_calendar_ajax_sequential_assigns_never_exceed_single_use_capacity(app):
    """
    Riverifica mirata, nel contesto del flusso AJAX in tempo reale:
    più richieste di assegnazione in sequenza (come farebbe un utente
    reale cliccando più volte) non devono MAI superare la capienza di
    un oggetto "un uso al giorno", nemmeno tentando di riassegnarlo
    allo stesso giorno più volte o a giorni diversi oltre la capienza.
    """
    client = _login_and_prepare(app)
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        calze = Item(owner_id=admin.id, name="Calzini AJAX", category_id=cat.id, quantity_rule="per_day")
        db.session.add(calze)
        db.session.commit()
        trip = _make_trip(admin, days=5)
        trip_id = trip.id
        sync_trip_items(trip, admin)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=calze.id).first()
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        next(q for q in ti.quantities if q.trip_luggage_id == cabina_tl.id).quantity = 2
        db.session.commit()
        ti_id = ti.id
        key = str(ti_id)
        day_strs = [d.isoformat() for d in trip.date_range()]

    ajax_headers = {"X-Requested-With": "XMLHttpRequest"}
    # Tentativi ripetuti, come un click nervoso dell'utente: stesso giorno due volte...
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [key], "day": day_strs[0]}, headers=ajax_headers)
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [key], "day": day_strs[0]}, headers=ajax_headers)
    # ...poi altri due giorni, oltre la capienza di 2 unità.
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [key], "day": day_strs[1]}, headers=ajax_headers)
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [key], "day": day_strs[2]}, headers=ajax_headers)
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [key], "day": day_strs[3]}, headers=ajax_headers)

    with app.app_context():
        total = TripItemDayAssignment.query.filter_by(trip_item_id=ti_id).count()
        assert total == 2, f"atteso al massimo 2 assegnazioni (capienza), trovate {total}"

    # E il frammento più recente non deve più offrirlo su NESSUN giorno libero.
    final_html = client.post(
        f"/viaggi/{trip_id}/calendario/assegna", data={"options": [], "day": day_strs[4]}, headers=ajax_headers
    ).data.decode("utf-8")
    assert final_html.count(f'name="options" value="{key}"') == 0


def test_calendar_location_search_and_set_use_open_meteo_apis(app):
    """
    Richiesta esplicita: selezionare un luogo per un giorno e vedere
    meteo ora per ora (probabilità di pioggia), indice UV e
    temperatura percepita — tramite Open-Meteo (gratuito, senza
    chiave). Le chiamate HTTP reali sono simulate: qui si verifica
    solo l'integrazione (route, salvataggio, rendering), non la
    disponibilità del servizio esterno vero e proprio.
    """
    client = _login_and_prepare(app)
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        item = Item(owner_id=admin.id, name="Ombrello meteo", category_id=cat.id)
        db.session.add(item)
        db.session.commit()
        trip = _make_trip(admin, days=2)
        trip_id = trip.id
        sync_trip_items(trip, admin)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).first()
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        next(q for q in ti.quantities if q.trip_luggage_id == cabina_tl.id).quantity = 1
        db.session.commit()
        day_str = trip.start_date.isoformat()

    fake_results = [{"name": "Roma", "admin1": "Lazio", "country": "Italia", "latitude": 41.9, "longitude": 12.5}]
    with patch("app.trips.routes.geocode_place", return_value=fake_results):
        resp = client.get(f"/viaggi/{trip_id}/calendario/cerca-luogo?q=Roma")
        assert resp.status_code == 200
        payload = resp.get_json()
        assert payload["results"] == fake_results

    fake_weather = {
        "hourly": [
            {"hour": "08:00", "precipitation_probability": 10, "apparent_temperature": 15.0, "uv_index": 1.0},
            {"hour": "14:00", "precipitation_probability": 70, "apparent_temperature": 25.0, "uv_index": 7.5},
        ],
        "uv_index_max": 7.5,
        "apparent_temperature_min": 15.0,
        "apparent_temperature_max": 25.0,
    }
    with patch("app.utils.fetch_weather_forecast", return_value=fake_weather) as mocked_fetch:
        resp2 = client.post(f"/viaggi/{trip_id}/calendario/{day_str}/luogo", data={
            "place_name": "Roma, Lazio, Italia", "latitude": "41.9", "longitude": "12.5",
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp2.status_code == 200
        mocked_fetch.assert_called_once()
        html = resp2.data.decode("utf-8")
        assert "Roma, Lazio, Italia" in html
        assert "UV 7.5" in html
        assert "15°" in html and "25°" in html
        assert "70%" in html and "10%" in html
        assert "08:00" in html and "14:00" in html

    with app.app_context():
        loc = TripDayLocation.query.filter_by(trip_id=trip_id).first()
        assert loc is not None
        assert loc.weather_fetched_at is not None
        location_id = loc.id

    # Riaprendo il calendario SUBITO dopo, la cache è fresca: NESSUNA nuova chiamata all'API.
    with patch("app.utils.fetch_weather_forecast", return_value=fake_weather) as mocked_fetch2:
        client.get(f"/viaggi/{trip_id}/calendario")
        mocked_fetch2.assert_not_called()

    # Rimuovere il luogo funziona e restituisce di nuovo il modulo di ricerca.
    resp3 = client.post(
        f"/viaggi/{trip_id}/calendario/luogo/{location_id}/rimuovi",
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert resp3.status_code == 200
    assert "data-calendar-location-search" in resp3.data.decode("utf-8")
    with app.app_context():
        assert TripDayLocation.query.filter_by(trip_id=trip_id).count() == 0


def test_calendar_location_is_shared_across_trip_collaborators(app):
    """Il luogo (e il meteo) di un giorno è condiviso a livello di viaggio, non personale: un collaboratore lo vede anche se non l'ha impostato lui."""
    with app.app_context():
        admin = User.query.first()
        anna = User(username="anna_meteo", full_name="Anna", must_change_password=False)
        anna.set_password("password123")
        db.session.add(anna)
        db.session.commit()
        provision_new_user_defaults(anna)
        trip = _make_trip(admin, days=2)
        db.session.add(TripShare(trip_id=trip.id, user_id=anna.id))
        db.session.commit()
        trip_id = trip.id
        day_str = trip.start_date.isoformat()

    admin_client = _login_and_prepare(app, "admin", "admin")
    fake_weather = {"hourly": [], "uv_index_max": 3.0, "apparent_temperature_min": 10.0, "apparent_temperature_max": 12.0}
    with patch("app.utils.fetch_weather_forecast", return_value=fake_weather):
        admin_client.post(f"/viaggi/{trip_id}/calendario/{day_str}/luogo", data={
            "place_name": "Berlino, Germania", "latitude": "52.5", "longitude": "13.4",
        })

    anna_client = _login_and_prepare(app, "anna_meteo", "password123")
    html = anna_client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert "Berlino, Germania" in html


def test_calendar_capacity_is_per_model_not_shared_across_models(app):
    """
    Bug reale segnalato: "sistemare il numero di oggetti disponibili
    nel calendario perché mostra il numero complessivo e non quello
    effettivo dei modelli" — la capacità "un uso al giorno" è PER
    SINGOLO MODELLO (o per l'oggetto, se non ne ha), MAI condivisa con
    gli ALTRI modelli dello stesso oggetto: un pool condiviso
    permetteva di riassegnare la STESSA "Bianca" (1 sola unità) a un
    secondo giorno finché restava capienza aggregata con "Blu", anche
    se "Bianca" specificamente non ne aveva più — ed etichettava
    "Bianca" con la disponibilità TOTALE di tutti i modelli insieme
    invece delle SUE proprie unità.
    """
    client = _login_and_prepare(app)
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        camicia = Item(owner_id=admin.id, name="Camicia bianca a righe blu", category_id=cat.id, quantity_rule="manual")
        db.session.add(camicia)
        db.session.commit()
        bianca = ItemVariant(item_id=camicia.id, description="Bianca", owned_qty=1)
        blu = ItemVariant(item_id=camicia.id, description="Blu", owned_qty=1)
        db.session.add_all([bianca, blu])
        db.session.commit()

        trip = _make_trip(admin, days=5)
        trip_id = trip.id
        sync_trip_items(trip, admin)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=camicia.id).first()
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        from app.models import TripItemVariantQty
        db.session.add(TripItemVariantQty(trip_item_id=ti.id, item_variant_id=bianca.id, trip_luggage_id=cabina_tl.id, quantity=1))
        db.session.add(TripItemVariantQty(trip_item_id=ti.id, item_variant_id=blu.id, trip_luggage_id=cabina_tl.id, quantity=1))
        db.session.commit()
        ti_id, bianca_id, blu_id = ti.id, bianca.id, blu.id
        days = [d.isoformat() for d in trip.date_range()]

    # L'etichetta di ciascun modello riflette la SUA propria quantità (1), non il totale (2).
    html0 = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert "1 disponibile" in html0  # "Bianca" e "Blu", ciascuna per conto proprio
    assert "2 disponibil" not in html0  # mai il totale aggregato

    ajax_headers = {"X-Requested-With": "XMLHttpRequest"}
    # "Bianca" al giorno 1.
    client.post(f"/viaggi/{trip_id}/calendario/assegna", data={"options": [f"{ti_id}-{bianca_id}"], "day": days[0]}, headers=ajax_headers)

    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ti_id, item_variant_id=bianca_id).count() == 1

    # "Bianca" non deve più comparire come disponibile su NESSUN giorno (era 1 sola unità)...
    html1 = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert html1.count(f'name="options" value="{ti_id}-{bianca_id}"') == 0
    # ...ma "Blu" sì, per conto proprio: la capienza NON è condivisa (ancora disponibile su tutti e 5 i giorni).
    assert html1.count(f'name="options" value="{ti_id}-{blu_id}"') == 5

    # Un tentativo di riassegnare "Bianca" a un altro giorno viene rifiutato E segnalato.
    resp = client.post(
        f"/viaggi/{trip_id}/calendario/assegna",
        data={"options": [f"{ti_id}-{bianca_id}"], "day": days[1]},
        headers=ajax_headers,
    )
    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ti_id, item_variant_id=bianca_id).count() == 1
    assert "non aggiunto" in resp.data.decode("utf-8")

    # "Blu" invece si assegna regolarmente a un altro giorno, senza alcun impatto dal consumo di "Bianca".
    resp2 = client.post(
        f"/viaggi/{trip_id}/calendario/assegna",
        data={"options": [f"{ti_id}-{blu_id}"], "day": days[1]},
        headers=ajax_headers,
    )
    assert resp2.status_code == 200
    with app.app_context():
        assert TripItemDayAssignment.query.filter_by(trip_item_id=ti_id, item_variant_id=blu_id).count() == 1


def test_calendar_multiple_locations_per_day_and_clothes_vs_other_split(app):
    """
    Due richieste esplicite insieme: (1) più luoghi nello stesso
    giorno, aggiunti uno ad uno; (2) di default nel Calendario solo i
    vestiti, gli altri oggetti in un elenco a parte.
    """
    client = _login_and_prepare(app)
    with app.app_context():
        admin = User.query.first()
        vestiti_cat = Category.query.filter_by(owner_id=admin.id, name="Vestiti").first()
        altra_cat = Category.query.filter_by(owner_id=admin.id).filter(Category.name != "Vestiti").first()
        maglietta = Item(owner_id=admin.id, name="Maglietta calendario", category_id=vestiti_cat.id)
        powerbank = Item(owner_id=admin.id, name="Powerbank calendario", category_id=altra_cat.id)
        db.session.add_all([maglietta, powerbank])
        db.session.commit()
        trip = _make_trip(admin, days=2)
        trip_id = trip.id
        sync_trip_items(trip, admin)
        cabina_tl = next(tl for tl in trip.trip_luggages if tl.luggage.tipologia == LuggageType.CABINA)
        ti_maglietta = TripItem.query.filter_by(trip_id=trip.id, item_id=maglietta.id).first()
        ti_powerbank = TripItem.query.filter_by(trip_id=trip.id, item_id=powerbank.id).first()
        next(q for q in ti_maglietta.quantities if q.trip_luggage_id == cabina_tl.id).quantity = 1
        next(q for q in ti_powerbank.quantities if q.trip_luggage_id == cabina_tl.id).quantity = 1
        db.session.commit()
        day_str = trip.start_date.isoformat()

    # Split vestiti/altro: la maglietta è subito visibile, il powerbank è nell'elenco a parte.
    html = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    # Solo i giorni: dalla v3.34.0 il riquadro "Ogni giorno" in cima
    # elenca tutti gli oggetti in valigia, vestiti e no.
    html = html[html.index('<div class="calendar-days">'):]
    clothes_idx = html.index("calendar-options-grid")
    # Dalla v3.33.0 anche i vestiti sono in una tendina (calendar-clothes):
    # quella degli altri oggetti è la sola con la classe da sola.
    other_idx = html.index('class="calendar-other-objects"')
    assert "Aggiungi vestiti — 1" in html
    assert "Maglietta calendario" in html[:other_idx]
    assert "Powerbank calendario" not in html[:other_idx]
    assert "Powerbank calendario" in html[other_idx:]
    assert "Altri oggetti (non vestiti) — 1" in html

    # Più luoghi nello stesso giorno, aggiunti uno alla volta.
    fake_weather = {"hourly": [], "uv_index_max": 2.0, "apparent_temperature_min": 10.0, "apparent_temperature_max": 15.0}
    with patch("app.utils.fetch_weather_forecast", return_value=fake_weather):
        r1 = client.post(f"/viaggi/{trip_id}/calendario/{day_str}/luogo", data={
            "place_name": "Milano, Italia", "latitude": "45.46", "longitude": "9.19",
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        r2 = client.post(f"/viaggi/{trip_id}/calendario/{day_str}/luogo", data={
            "place_name": "Torino, Italia", "latitude": "45.07", "longitude": "7.69",
        }, headers={"X-Requested-With": "XMLHttpRequest"})

    html2 = r2.data.decode("utf-8")
    assert "Milano, Italia" in html2
    assert "Torino, Italia" in html2
    with app.app_context():
        assert TripDayLocation.query.filter_by(trip_id=trip_id).count() == 2
        locs = TripDayLocation.query.filter_by(trip_id=trip_id).all()
        assert {l.place_name for l in locs} == {"Milano, Italia", "Torino, Italia"}

    # Rimuoverne UNO lascia l'altro intatto.
    with app.app_context():
        milano_id = TripDayLocation.query.filter_by(trip_id=trip_id, place_name="Milano, Italia").first().id
    resp3 = client.post(f"/viaggi/{trip_id}/calendario/luogo/{milano_id}/rimuovi", headers={"X-Requested-With": "XMLHttpRequest"})
    html3 = resp3.data.decode("utf-8")
    assert "Milano, Italia" not in html3
    assert "Torino, Italia" in html3
    with app.app_context():
        assert TripDayLocation.query.filter_by(trip_id=trip_id).count() == 1


def test_calendar_weather_hours_shown_expanded_with_all_three_metrics(app):
    """Richiesta esplicita: ore aperte di default, con temperatura, UV e pioggia insieme per ogni ora."""
    client = _login_and_prepare(app)
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=1)
        trip_id = trip.id
        day_str = trip.start_date.isoformat()

    fake_weather = {
        "hourly": [{"hour": "09:00", "precipitation_probability": 40, "apparent_temperature": 19.0, "uv_index": 3.2}],
        "uv_index_max": 3.2, "apparent_temperature_min": 19.0, "apparent_temperature_max": 19.0,
    }
    with patch("app.utils.fetch_weather_forecast", return_value=fake_weather):
        client.post(f"/viaggi/{trip_id}/calendario/{day_str}/luogo", data={
            "place_name": "Napoli, Italia", "latitude": "40.85", "longitude": "14.27",
        })
    html = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert "<details" not in html or "calendar-weather-hourly" not in html  # non più dietro un <details> a scomparsa
    idx = html.index("calendar-weather-hour\"")
    block = html[idx:idx + 500]
    assert "09:00" in block
    assert "19°" in block
    assert "40%" in block
    assert "3.2" in block


def test_category_form_and_inline_edit_support_is_clothing_flag(app):
    """Richiesta esplicita: possibilità di marcare/smarcare una categoria come "vestiti" (mostrata di default nel Calendario)."""
    client = _login_and_prepare(app)
    resp = client.post("/catalogo/categorie", data={
        "name": "Sport", "color": "#123456", "icon": "dumbbell", "is_clothing": "y",
    }, follow_redirects=True)
    assert resp.status_code == 200
    with app.app_context():
        admin = User.query.first()
        sport = Category.query.filter_by(owner_id=admin.id, name="Sport").first()
        assert sport is not None
        assert sport.is_clothing is True
        sport_id = sport.id

    # Smarcandola dal modulo inline (checkbox assente = deselezionata).
    client.post(f"/catalogo/categorie/{sport_id}/modifica", data={"name": "Sport", "color": "#123456", "icon": "dumbbell"})
    with app.app_context():
        assert Category.query.get(sport_id).is_clothing is False


def test_base_catalog_import_marks_vestiti_as_clothing_by_default(app):
    """
    Un nuovo utente (provisionato dal catalogo base — vedi
    provision_new_user_defaults/importer.py) deve ritrovarsi la
    categoria "Vestiti" già marcata come vestiti, senza doverlo fare a
    mano: altrimenti, di default, il Calendario del suo primo viaggio
    nasconderebbe TUTTO negli "altri oggetti" fino a quel momento.
    """
    with app.app_context():
        second = _make_second_user(app, username="nuovo_utente_vestiti")
        vestiti = Category.query.filter_by(owner_id=second.id, name="Vestiti").first()
        assert vestiti is not None
        assert vestiti.is_clothing is True


def test_calendar_reorder_locations_persists_new_order(app):
    """Richiesta esplicita: "devo poter ordinare i luoghi nel calendario che visito durante uno specifico giorno se ne ho più di uno"."""
    client = _login_and_prepare(app)
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin, days=2)
        trip_id = trip.id
        day_str = trip.start_date.isoformat()

    fake_weather = {"hourly": [], "uv_index_max": 1.0, "apparent_temperature_min": 1.0, "apparent_temperature_max": 2.0}
    with patch("app.utils.fetch_weather_forecast", return_value=fake_weather):
        client.post(f"/viaggi/{trip_id}/calendario/{day_str}/luogo", data={"place_name": "Prima", "latitude": "1", "longitude": "1"})
        client.post(f"/viaggi/{trip_id}/calendario/{day_str}/luogo", data={"place_name": "Seconda", "latitude": "2", "longitude": "2"})
        client.post(f"/viaggi/{trip_id}/calendario/{day_str}/luogo", data={"place_name": "Terza", "latitude": "3", "longitude": "3"})

    with app.app_context():
        locs = TripDayLocation.query.filter_by(trip_id=trip_id).order_by(TripDayLocation.sort_order).all()
        assert [l.place_name for l in locs] == ["Prima", "Seconda", "Terza"]
        prima_id, seconda_id, terza_id = locs[0].id, locs[1].id, locs[2].id

    # Nuovo ordine: Terza, Prima, Seconda.
    resp = client.post(
        f"/viaggi/{trip_id}/calendario/{day_str}/luoghi/riordina",
        json={"location_ids": [terza_id, prima_id, seconda_id]},
    )
    assert resp.status_code == 200
    assert resp.get_json()["ok"] is True

    with app.app_context():
        locs2 = TripDayLocation.query.filter_by(trip_id=trip_id).order_by(TripDayLocation.sort_order).all()
        assert [l.place_name for l in locs2] == ["Terza", "Prima", "Seconda"]

    # L'ordine nuovo si riflette anche nel rendering della pagina.
    html = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    idx_terza = html.index("Terza")
    idx_prima = html.index("Prima")
    idx_seconda = html.index("Seconda")
    assert idx_terza < idx_prima < idx_seconda


def test_workspace_has_da_indossare_filter_and_section_titles(app):
    """
    Richieste esplicite: (1) un filtro "Da indossare" (azzurro chiaro)
    dopo "In valigia" — gli oggetti "da indossare" hanno ora un vero
    stato a parte (`da_indossare`, mai `conservato`), quindi
    scompaiono automaticamente dalla ricerca "In valigia"; (2) i
    titoli "Filtra per stato" e "Filtra per categoria", con lo stesso
    stile già usato per "Filtra per valigia".
    """
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": "nuova123", "confirm_password": "nuova123"},
        follow_redirects=True,
    )
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        indossato_item = Item(owner_id=admin.id, name="Occhiali da sole indossati", category_id=cat.id)
        non_indossato_item = Item(owner_id=admin.id, name="Sciarpa non indossata", category_id=cat.id)
        db.session.add_all([indossato_item, non_indossato_item])
        db.session.commit()
        trip = _make_trip(admin, days=3)
        trip_id = trip.id
        sync_trip_items(trip, admin)
        ti_indossato = TripItem.query.filter_by(trip_id=trip.id, item_id=indossato_item.id).first()
        ti_indossato.target_qty = 1
        ti_indossato.indossato_qty = 1
        db.session.commit()
        assert ti_indossato.status == "da_indossare"

    html = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")

    # (1) Nuova pillola "Da indossare", subito dopo "In valigia", azzurra.
    status_pills_html = html.split('data-status-pills')[1].split('</div>')[0]
    assert status_pills_html.index('data-status-filter="conservato"') < status_pills_html.index('data-status-filter="da_indossare"')
    assert 'status-pill--azzurro' in status_pills_html
    assert "Da indossare" in status_pills_html

    # Attributo dati corretto sulle righe, letto dal filtro JS — e stato
    # dedicato "da_indossare", MAI "conservato" (bug reale segnalato:
    # comparivano in verde come fossero "in valigia").
    assert 'data-worn="true"' in html  # occhiali da sole
    assert 'data-status="da_indossare"' in html
    idx_occhiali = html.index("Occhiali da sole indossati")
    idx_sciarpa = html.index("Sciarpa non indossata")
    # controllo di coerenza minimo: entrambi gli oggetti compaiono nel markup completo (il filtro è client-side)
    assert idx_occhiali > 0 and idx_sciarpa > 0

    # (2) Titoli di sezione, stesso formato di "Filtra per valigia".
    # Dalla v3.26.0 stato e valigia stanno nel pannello "Filtri", con titoli brevi.
    assert '<div class="filters-label">Stato</div>' in html
    assert '<div class="text-sm text-muted category-tabs-label" style="margin-top:24px; margin-bottom:8px;">Filtra per categoria</div>' in html
    assert '<div class="filters-label">Valigia</div>' in html
