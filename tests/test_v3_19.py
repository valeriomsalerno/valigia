"""
tests/test_v3_19.py
====================
Un test per ciascuna correzione della v3.19.0 (vedi CHANGELOG.md). Ogni
test riproduce il difetto così com'era stato osservato e verifica il
comportamento nuovo: se uno di questi torna a fallire, è tornato il bug
descritto nel suo nome.

Raggruppati per argomento:
  1. lista della spesa ("da comprare", "Acquistato", pallini)
  2. viaggi conclusi: lista congelata
  3. rimozione di una condivisione: dati conservati ma nascosti
  4. accesso e sicurezza (redirect, foto, CSRF, password, blocco tentativi)
  5. catalogo e copertine
  6. backup completo (.zip)
  7. prestazioni (numero di query)
"""

import io
import sys
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from sqlalchemy import event

from app import create_app
from app.extensions import db
from app.models import (
    Category, Item, ItemVariant, Luggage, LuggageType, Trip, TripItem, TripItemQty,
    TripItemVariantQty, TripLuggage, TripShare, User, UserRole,
)
from app.utils import (
    ensure_default_trip_luggages, freeze_due_trips, provision_new_user_defaults,
    shopping_badge_counts, sync_trip_items, trip_shopping_summary, trip_stats,
    user_trip_luggages, _split_destination_candidates,
)

ADMIN_PASSWORD = "nuovaPass123"


# ---------------------------------------------------------------------------
# Attrezzi comuni
# ---------------------------------------------------------------------------
@pytest.fixture()
def app():
    return create_app("testing")


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    """Cartella dati isolata per i test che scrivono file (foto, copertine, backup)."""
    import app.config as config
    import app.backup.routes as backup_routes

    folder = tmp_path / "dati"
    folder.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", folder)
    monkeypatch.setattr(backup_routes, "DATA_DIR", folder)
    return folder


def _login_admin(client):
    client.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=True)
    client.post(
        "/account/password",
        data={"current_password": "admin", "new_password": ADMIN_PASSWORD, "confirm_password": ADMIN_PASSWORD},
        follow_redirects=True,
    )


def _make_user(username: str) -> int:
    u = User(username=username, role=UserRole.MEMBER, must_change_password=False)
    u.set_password("password123")
    db.session.add(u)
    db.session.commit()
    provision_new_user_defaults(u)
    return u.id


def _login(app, username: str):
    client = app.test_client()
    resp = client.post("/login", data={"username": username, "password": "password123"})
    assert resp.status_code == 302
    return client


def _make_trip(owner: User, start_offset: int = 0, days: int = 5, destination: str = "Kyoto") -> Trip:
    trip = Trip(
        owner_id=owner.id, destination=destination,
        start_date=date.today() + timedelta(days=start_offset),
        end_date=date.today() + timedelta(days=start_offset + days - 1),
    )
    db.session.add(trip)
    db.session.commit()
    ensure_default_trip_luggages(trip, owner)
    if not [tl for tl in trip.trip_luggages if tl.user_id == owner.id]:
        lug = Luggage.query.filter_by(owner_id=owner.id).first()
        if lug is None:
            lug = Luggage(owner_id=owner.id, name="Trolley di prova", tipologia=LuggageType.CABINA)
            db.session.add(lug)
            db.session.commit()
        db.session.add(TripLuggage(trip_id=trip.id, luggage_id=lug.id, user_id=owner.id, sort_order=0))
        db.session.commit()
    sync_trip_items(trip, owner)
    return trip


def _new_item(owner: User, name: str, weight: float | None = None) -> Item:
    cat = Category.query.filter_by(owner_id=owner.id).order_by(Category.sort_order).first()
    item = Item(owner_id=owner.id, name=name, category_id=cat.id, weight_grams=weight)
    db.session.add(item)
    db.session.commit()
    return item


def _trip_item(trip: Trip, item: Item) -> TripItem:
    return TripItem.query.filter_by(trip_id=trip.id, item_id=item.id).one()


def _first_luggage(trip: Trip, user: User) -> TripLuggage:
    return user_trip_luggages(trip, user)[0]


def _set_qty(ti: TripItem, tl: TripLuggage, quantity: int) -> None:
    """Imposta la quantità di una riga in una valigia (la riga a zero la crea già sync_trip_items)."""
    row = TripItemQty.query.filter_by(trip_item_id=ti.id, trip_luggage_id=tl.id).first()
    if row is None:
        db.session.add(TripItemQty(trip_item_id=ti.id, trip_luggage_id=tl.id, quantity=quantity))
    else:
        row.quantity = quantity
    db.session.commit()


def _conclude(trip: Trip) -> None:
    """Sposta il viaggio nel passato e lo congela, come farebbe la prima richiesta dopo il rientro."""
    trip.start_date = date.today() - timedelta(days=10)
    trip.end_date = date.today() - timedelta(days=3)
    db.session.commit()
    assert freeze_due_trips() == 1


# ---------------------------------------------------------------------------
# 1. Lista della spesa
# ---------------------------------------------------------------------------
def test_da_comprare_non_viene_piu_tagliato_da_uno_stepper_di_valigia(app):
    """Segnavi 3 pezzi da comprare, ne mettevi 1 in valigia e ne restava 1; a 0 spariva del tutto."""
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin)
        item = _new_item(admin, "Calze da trekking")
        sync_trip_items(trip, admin)
        ti_id = _trip_item(trip, item).id
        tl_id = _first_luggage(trip, admin).id

    assert client.post("/api/mancante", json={"trip_item_id": ti_id, "missing_qty": 3}).get_json()["missing_qty"] == 3

    payload = client.post("/api/quantita", json={"trip_item_id": ti_id, "trip_luggage_id": tl_id, "quantity": 1}).get_json()
    assert payload["ok"] and payload["missing_qty"] == 3

    payload = client.post("/api/quantita", json={"trip_item_id": ti_id, "trip_luggage_id": tl_id, "quantity": 0}).get_json()
    assert payload["ok"] and payload["missing_qty"] == 3
    assert payload["status"] == "da_comprare"


def test_acquistato_vale_anche_per_le_voci_degli_altri_collaboratori(app):
    """In famiglia si compra spesso per un'altra persona: chi compra deve poter spuntare."""
    with app.app_context():
        admin = User.query.first()
        moglie_id = _make_user("moglie")
        estraneo_id = _make_user("estraneo")
        trip = _make_trip(admin)
        db.session.add(TripShare(trip_id=trip.id, user_id=moglie_id))
        db.session.commit()
        item = _new_item(admin, "Adattatore di corrente")
        sync_trip_items(trip, admin)
        ti = _trip_item(trip, item)
        ti.missing_qty = 2
        db.session.commit()
        ti_id, trip_id = ti.id, trip.id

    # Chi non partecipa al viaggio non può.
    resp = _login(app, "estraneo").post("/api/acquistato", json={"trip_item_id": ti_id})
    assert resp.status_code == 403

    moglie = _login(app, "moglie")
    # La QUANTITÀ da comprare resta di chi ha inserito la voce...
    assert moglie.post("/api/mancante", json={"trip_item_id": ti_id, "missing_qty": 5}).status_code == 403
    # ...ma "Acquistato" lo può premere.
    payload = moglie.post("/api/acquistato", json={"trip_item_id": ti_id}).get_json()
    assert payload["ok"] and payload["is_mine"] is False
    assert payload["stats"]["spesa_viaggio"] == 0

    with app.app_context():
        assert db.session.get(TripItem, ti_id).missing_qty == 0
        assert estraneo_id and trip_id


def test_i_pallini_della_spesa_hanno_lo_stesso_numero_al_caricamento_e_negli_aggiornamenti(app):
    """Il server mostrava un totale; poi il JS lo sovrascriveva con "i miei, in questo viaggio"."""
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        moglie = db.session.get(User, _make_user("moglie"))
        viaggio_a = _make_trip(admin, destination="Lisbona")
        viaggio_b = _make_trip(admin, start_offset=40, destination="Oslo")
        db.session.add(TripShare(trip_id=viaggio_a.id, user_id=moglie.id))
        db.session.commit()
        sync_trip_items(viaggio_a, moglie)

        mio = _new_item(admin, "Crema solare")
        sync_trip_items(viaggio_a, admin)
        sync_trip_items(viaggio_b, admin)
        _trip_item(viaggio_a, mio).missing_qty = 1
        _trip_item(viaggio_b, mio).missing_qty = 1
        suo = TripItem.query.filter_by(trip_id=viaggio_a.id, user_id=moglie.id).first()
        suo.missing_qty = 4
        db.session.commit()
        a_id = viaggio_a.id

    stats = client.get(f"/viaggi/{a_id}/stats-live").get_json()["stats"]
    assert stats["da_comprare"] == 1          # i MIEI oggetti rossi in questo viaggio (carta d'imbarco)
    assert stats["spesa_viaggio"] == 2        # scheda "Lista della spesa": mio + suo
    assert stats["spesa_totale"] == 3         # menu in alto: tutti i viaggi

    html = client.get(f"/viaggi/{a_id}").data.decode("utf-8")
    assert 'data-main-tab-shopping-badge >2</span>' in html
    assert "data-nav-shopping-badge" in html


# ---------------------------------------------------------------------------
# 2. Viaggi conclusi: lista congelata
# ---------------------------------------------------------------------------
def test_un_oggetto_nuovo_non_entra_nei_viaggi_conclusi(app):
    with app.app_context():
        admin = User.query.first()
        concluso = _make_trip(admin, destination="Vienna")
        futuro = _make_trip(admin, start_offset=30, destination="Praga")
        _conclude(concluso)
        prima = TripItem.query.filter_by(trip_id=concluso.id).count()

        nuovo = _new_item(admin, "Borraccia comprata dopo")
        sync_trip_items(concluso, admin)
        sync_trip_items(futuro, admin)

        assert TripItem.query.filter_by(trip_id=concluso.id).count() == prima
        assert TripItem.query.filter_by(trip_id=futuro.id, item_id=nuovo.id).count() == 1


def test_viaggio_concluso_conserva_nome_peso_e_categoria_di_allora(app):
    """Rinominare, ripesare o spostare di categoria un oggetto non riscrive i viaggi già fatti."""
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin)
        item = _new_item(admin, "Giacca blu", weight=800)
        sync_trip_items(trip, admin)
        ti = _trip_item(trip, item)
        tl = _first_luggage(trip, admin)
        ti.target_qty = 1
        _set_qty(ti, tl, 1)
        peso_prima = next(l for l in trip_stats(trip, admin)["luggages"] if l["trip_luggage_id"] == tl.id)["content_weight_grams"]
        vecchia_categoria = item.category.name
        _conclude(trip)

        item.name = "Giacca rossa"
        item.weight_grams = 5000
        item.category.name = "Categoria rinominata"
        db.session.commit()
        db.session.expire_all()

        ti = _trip_item(trip, item)
        assert ti.display_name == "Giacca blu"
        assert ti.display_weight_grams == 800
        assert ti.display_category_name == vecchia_categoria
        peso_dopo = next(l for l in trip_stats(trip, admin)["luggages"] if l["trip_luggage_id"] == tl.id)["content_weight_grams"]
        assert peso_dopo == peso_prima
        trip_id = trip.id

    html = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    assert "Giacca blu" in html and "Giacca rossa" not in html
    assert "lista congelata" in html


def test_eliminare_un_oggetto_lo_toglie_dai_viaggi_aperti_ma_non_da_quelli_conclusi(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        concluso = _make_trip(admin, destination="Vienna")
        aperto = _make_trip(admin, start_offset=30, destination="Praga")
        item = _new_item(admin, "Ombrello vecchio", weight=300)
        sync_trip_items(concluso, admin)
        sync_trip_items(aperto, admin)
        ti = _trip_item(concluso, item)
        ti.target_qty = 1
        _set_qty(ti, _first_luggage(concluso, admin), 1)
        _conclude(concluso)
        item.archived = True
        db.session.commit()
        item_id, ti_id, concluso_id, aperto_id = item.id, ti.id, concluso.id, aperto.id

    resp = client.post(f"/catalogo/oggetti/{item_id}/elimina", follow_redirects=True)
    assert resp.status_code == 200
    assert "storico di 1 viaggio" in resp.data.decode("utf-8")

    with app.app_context():
        assert db.session.get(Item, item_id) is None
        assert TripItem.query.filter_by(trip_id=aperto_id, item_id=item_id).count() == 0
        ti = db.session.get(TripItem, ti_id)
        assert ti is not None and ti.item_id is None
        assert ti.display_name == "Ombrello vecchio"
        assert ti.status == "conservato"

    # Il viaggio concluso si apre ancora, e mostra l'oggetto com'era.
    resp = client.get(f"/viaggi/{concluso_id}")
    assert resp.status_code == 200 and "Ombrello vecchio" in resp.data.decode("utf-8")
    assert client.get(f"/viaggi/{concluso_id}/dettaglio/{ti_id}").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/viaggi/").status_code == 200


def test_eliminare_un_modello_non_cancella_cosa_avevi_portato_in_un_viaggio_concluso(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin)
        item = _new_item(admin, "Camicie")
        variant = ItemVariant(item_id=item.id, description="Lino bianca", weight_grams=210, owned_qty=2)
        db.session.add(variant)
        db.session.commit()
        sync_trip_items(trip, admin)
        ti = _trip_item(trip, item)
        db.session.add(TripItemVariantQty(
            trip_item_id=ti.id, item_variant_id=variant.id,
            trip_luggage_id=_first_luggage(trip, admin).id, quantity=2,
        ))
        db.session.commit()
        _conclude(trip)
        item_id, variant_id, ti_id, trip_id = item.id, variant.id, ti.id, trip.id

    from tests.item_page import save_item_page
    resp = save_item_page(client, app, item_id, variants={variant_id: {"elimina": "1"}})
    assert resp.status_code == 200

    with app.app_context():
        assert db.session.get(ItemVariant, variant_id) is None
        ti = db.session.get(TripItem, ti_id)
        assert ti.variant_summary() == [{"description": "Lino bianca", "weight_grams": 210, "quantity": 2}]
    assert client.get(f"/viaggi/{trip_id}").status_code == 200


def test_viaggio_concluso_in_sola_lettura_tranne_spesa_e_note_e_si_riapre_spostando_il_ritorno(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin)
        item = _new_item(admin, "Costume")
        sync_trip_items(trip, admin)
        ti_id, tl_id, trip_id = _trip_item(trip, item).id, _first_luggage(trip, admin).id, trip.id
        _conclude(trip)

    for url, body in [
        ("/api/quantita", {"trip_item_id": ti_id, "trip_luggage_id": tl_id, "quantity": 2}),
        ("/api/obiettivo", {"trip_item_id": ti_id, "target_qty": 2}),
        ("/api/indossato", {"trip_item_id": ti_id, "quantity": 1}),
    ]:
        resp = client.post(url, json=body)
        assert resp.status_code == 409, url
        assert "congelata" in resp.get_json()["error"]

    # Lista della spesa e note restano utilizzabili.
    assert client.post("/api/mancante", json={"trip_item_id": ti_id, "missing_qty": 1}).get_json()["ok"]
    assert client.post("/api/nota", json={"trip_item_id": ti_id, "note": "da ricomprare"}).get_json()["ok"]

    resp = client.post(f"/viaggi/{trip_id}/ricalcola", follow_redirects=True)
    assert "congelata" in resp.data.decode("utf-8")

    # Spostando il ritorno a oggi o più avanti il viaggio torna modificabile.
    resp = client.post(f"/viaggi/{trip_id}/modifica", data={
        "destination": "Kyoto",
        "start_date": (date.today() - timedelta(days=10)).isoformat(),
        "end_date": (date.today() + timedelta(days=2)).isoformat(),
        "notes": "",
    }, follow_redirects=True)
    assert "di nuovo modificabile" in resp.data.decode("utf-8")
    payload = client.post("/api/quantita", json={"trip_item_id": ti_id, "trip_luggage_id": tl_id, "quantity": 2}).get_json()
    assert payload["ok"]


def test_eliminare_una_valigia_usata_in_un_viaggio_concluso_la_dismette_senza_perderne_lo_storico(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        usata = Luggage(owner_id=admin.id, name="Trolley rosso", tipologia=LuggageType.STIVA, weight_kg=3.0)
        mai_usata = Luggage(owner_id=admin.id, name="Borsone nuovo", tipologia=LuggageType.STIVA)
        db.session.add_all([usata, mai_usata])
        db.session.commit()
        trip = _make_trip(admin)
        db.session.add(TripLuggage(trip_id=trip.id, luggage_id=usata.id, user_id=admin.id, sort_order=9))
        db.session.commit()
        _conclude(trip)
        usata_id, mai_usata_id, trip_id = usata.id, mai_usata.id, trip.id

    client.post(f"/valigie/{usata_id}/elimina", follow_redirects=True)
    client.post(f"/valigie/{mai_usata_id}/elimina", follow_redirects=True)

    with app.app_context():
        assert db.session.get(Luggage, mai_usata_id) is None
        assert db.session.get(Luggage, usata_id).archived is True
        assert TripLuggage.query.filter_by(trip_id=trip_id, luggage_id=usata_id).count() == 1

    assert "Trolley rosso" not in client.get("/valigie/").data.decode("utf-8")
    assert "Trolley rosso" in client.get(f"/viaggi/{trip_id}").data.decode("utf-8")


def test_le_valigie_predefinite_non_vengono_riaggiunte_dopo_averle_tolte(app):
    with app.app_context():
        admin = User.query.first()
        a = Luggage(owner_id=admin.id, name="Predefinita A", tipologia=LuggageType.CABINA, is_default_for_new_trip=True)
        b = Luggage(owner_id=admin.id, name="Predefinita B", tipologia=LuggageType.STIVA, is_default_for_new_trip=True)
        db.session.add_all([a, b])
        db.session.commit()
        trip = _make_trip(admin)
        mine = [tl for tl in trip.trip_luggages if tl.user_id == admin.id]
        assert len(mine) >= 2
        db.session.delete(mine[0])
        db.session.commit()
        quante = TripLuggage.query.filter_by(trip_id=trip.id, user_id=admin.id).count()

        ensure_default_trip_luggages(trip, admin)
        assert TripLuggage.query.filter_by(trip_id=trip.id, user_id=admin.id).count() == quante


# ---------------------------------------------------------------------------
# 3. Rimozione di una condivisione
# ---------------------------------------------------------------------------
def test_togliere_una_condivisione_conserva_i_dati_ma_li_nasconde_e_ricondividendo_tornano(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        ospite = db.session.get(User, _make_user("ospite"))
        trip = _make_trip(admin)
        share = TripShare(trip_id=trip.id, user_id=ospite.id)
        db.session.add(share)
        db.session.commit()
        ensure_default_trip_luggages(trip, ospite)
        sync_trip_items(trip, ospite)
        sua = TripItem.query.filter_by(trip_id=trip.id, user_id=ospite.id).first()
        sua.missing_qty = 2
        db.session.commit()
        righe_ospite = TripItem.query.filter_by(trip_id=trip.id, user_id=ospite.id).count()
        assert righe_ospite > 0
        assert shopping_badge_counts(admin, trip) == {"spesa_totale": 1, "spesa_viaggio": 1}
        trip_id, share_id, ospite_id, sua_id = trip.id, share.id, ospite.id, sua.id

    resp = client.post(f"/viaggi/{trip_id}/condividi/{share_id}/rimuovi", follow_redirects=True)
    assert resp.status_code == 200

    with app.app_context():
        admin = User.query.first()
        trip = db.session.get(Trip, trip_id)
        # Conservati...
        assert TripItem.query.filter_by(trip_id=trip_id, user_id=ospite_id).count() == righe_ospite
        assert db.session.get(TripItem, sua_id).missing_qty == 2
        # ...ma fuori dalla lista e dai conteggi di chi resta.
        assert sum(len(g["missing_items"]) for g in trip_shopping_summary(trip)) == 0
        assert shopping_badge_counts(admin, trip) == {"spesa_totale": 0, "spesa_viaggio": 0}
        assert all(tl.user_id == admin.id for tl in user_trip_luggages(trip, admin))

    # L'ex collaboratore non entra più, e non può più agire sulle sue vecchie righe.
    ospite_client = _login(app, "ospite")
    assert ospite_client.get(f"/viaggi/{trip_id}").status_code == 403
    assert ospite_client.post("/api/mancante", json={"trip_item_id": sua_id, "missing_qty": 0}).status_code == 403
    assert client.post("/api/acquistato", json={"trip_item_id": sua_id}).status_code == 403

    with app.app_context():
        db.session.add(TripShare(trip_id=trip_id, user_id=ospite_id))
        db.session.commit()
        trip = db.session.get(Trip, trip_id)
        assert sum(len(g["missing_items"]) for g in trip_shopping_summary(trip)) == 1


# ---------------------------------------------------------------------------
# 4. Accesso e sicurezza
# ---------------------------------------------------------------------------
def test_destinazioni_di_redirect_accettate_solo_se_interne(app):
    from app.access import safe_redirect_target

    with app.test_request_context("/", base_url="https://valigia.example"):
        assert safe_redirect_target("/viaggi/3?stato=x") == "/viaggi/3?stato=x"
        assert safe_redirect_target("https://valigia.example/catalogo/") == "https://valigia.example/catalogo/"
        for cattivo in (
            "https://altro.example/", "//altro.example/x", "/\\altro.example", "javascript:alert(1)",
            "JaVaScRiPt:alert(1)", "data:text/html,x", "viaggi/3", " ", "", None, "/ok\nSet-Cookie: x",
        ):
            assert safe_redirect_target(cattivo) is None, cattivo


def test_il_login_non_reindirizza_verso_altri_siti(app):
    with app.app_context():
        _make_user("membro")
    client = app.test_client()
    resp = client.post("/login?next=https://sito-malevolo.example/", data={"username": "membro", "password": "password123"})
    assert resp.status_code == 302 and "sito-malevolo" not in resp.headers["Location"]

    client = app.test_client()
    resp = client.post("/login?next=/viaggi/", data={"username": "membro", "password": "password123"})
    assert resp.headers["Location"].endswith("/viaggi/")


def test_il_campo_ritorno_non_finisce_in_un_link_se_non_e_interno(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        item = _new_item(admin, "Maglie")
        variant = ItemVariant(item_id=item.id, description="Blu", owned_qty=1)
        db.session.add(variant)
        db.session.commit()
        url = f"/catalogo/oggetti/{item.id}/modelli/{variant.id}/modifica"

    # v3.29.0: la pagina "Modifica modello" non c'è più, il vecchio
    # indirizzo porta alla pagina dell'oggetto e il "ritorno" non arriva mai in pagina.
    resp = client.get(url + "?ritorno=javascript:alert(document.cookie)")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("#modelli")
    html = client.get(url + "?ritorno=javascript:alert(document.cookie)", follow_redirects=True).data.decode("utf-8")
    assert "javascript:alert" not in html


def test_le_foto_si_vedono_solo_se_si_condivide_un_viaggio_col_proprietario(app, data_dir):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        _make_user("estraneo")
        familiare_id = _make_user("familiare")
        trip = _make_trip(admin)
        db.session.add(TripShare(trip_id=trip.id, user_id=familiare_id))
        db.session.commit()
        item = _new_item(admin, "Macchina fotografica")
        item_id = item.id

    from tests.item_page import save_item_page
    resp = save_item_page(client, app, item_id, files={"photo_file": (io.BytesIO(b"\xff\xd8\xff\xe0finta-jpeg"), "foto.jpg")})
    assert resp.status_code == 200
    assert (data_dir / "item-photos" / f"item_{item_id}.jpg").exists()

    foto = f"/catalogo/oggetti/{item_id}/foto"
    mia = client.get(foto)
    assert mia.status_code == 200 and "private" in mia.headers["Cache-Control"]
    assert _login(app, "familiare").get(foto).status_code == 200
    assert _login(app, "estraneo").get(foto).status_code == 404
    assert app.test_client().get(foto).status_code == 302  # non autenticato: al login


def test_token_csrf_senza_scadenza_propria_e_rinnovabile_dal_javascript(app):
    """Dopo un'ora ogni salvataggio veniva rifiutato; le modifiche fatte offline andavano perse."""
    assert app.config["WTF_CSRF_TIME_LIMIT"] is None

    app.config["WTF_CSRF_ENABLED"] = True
    with app.app_context():
        _make_user("membro")
    client = app.test_client()

    # Non autenticato: una chiamata API riceve JSON con auth=true, non una pagina HTML.
    resp = client.get("/api/csrf-token")
    assert resp.status_code == 401 and resp.get_json()["auth"] is True

    html = client.get("/login").data.decode("utf-8")
    token = html.split('name="csrf_token"')[1].split('value="')[1].split('"')[0]
    assert client.post("/login", data={"username": "membro", "password": "password123", "csrf_token": token}).status_code == 302

    # Token sbagliato su una chiamata API: JSON riconoscibile (csrf=true), non HTML.
    resp = client.post("/api/mancante", json={"trip_item_id": 1, "missing_qty": 0}, headers={"X-CSRFToken": "scaduto"})
    assert resp.status_code == 400 and resp.get_json()["csrf"] is True

    # Il JS ne chiede uno nuovo e la stessa chiamata passa il controllo CSRF.
    fresh = client.get("/api/csrf-token")
    assert fresh.headers["Cache-Control"] == "no-store"
    resp = client.post(
        "/api/mancante", json={"trip_item_id": 999999, "missing_qty": 0},
        headers={"X-CSRFToken": fresh.get_json()["csrf_token"]},
    )
    assert resp.status_code == 403 and "csrf" not in resp.get_json()  # rifiutata per permessi, non per il token


def test_il_service_worker_non_mette_in_cache_le_risposte_delle_api(app):
    js = app.test_client().get("/sw.js").data.decode("utf-8")
    assert 'url.pathname.startsWith("/api/")' in js


def test_lucide_e_servito_dall_app_e_non_da_un_sito_esterno(app):
    client = app.test_client()
    html = client.get("/login").data.decode("utf-8")
    assert "unpkg.com" not in html and "@latest" not in html
    src = html.split("js/vendor/lucide-")[1].split('"')[0]
    assert client.get(f"/static/js/vendor/lucide-{src}").status_code == 200


def test_uscita_solo_con_post(app):
    with app.app_context():
        _make_user("membro")
    client = _login(app, "membro")
    assert client.get("/logout").status_code == 405
    assert client.get("/viaggi/").status_code == 200  # ancora dentro
    assert client.post("/logout").status_code == 302
    assert client.get("/viaggi/").status_code == 302  # ora fuori


def test_password_nuova_almeno_otto_caratteri_e_diversa_dalla_precedente(app):
    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin"})

    def cambia(nuova):
        return client.post("/account/password", data={
            "current_password": "admin", "new_password": nuova, "confirm_password": nuova,
        }, follow_redirects=True).data.decode("utf-8")

    assert "almeno 8 caratteri" in cambia("corta12")
    with app.app_context():
        assert User.query.first().must_change_password is True
    cambia(ADMIN_PASSWORD)
    with app.app_context():
        assert User.query.first().must_change_password is False

    resp = client.post("/utenti/nuovo", data={"username": "nuovo", "password": "1234", "role": UserRole.MEMBER}, follow_redirects=True)
    assert "almeno 8 caratteri" in resp.data.decode("utf-8")
    with app.app_context():
        assert User.query.filter_by(username="nuovo").first() is None
        _make_user("membro")

    # Reinserire la password attuale come "nuova" non vale come cambio.
    membro = _login(app, "membro")
    resp = membro.post("/account/password", data={
        "current_password": "password123", "new_password": "password123", "confirm_password": "password123",
    }, follow_redirects=True)
    assert "deve essere diversa" in resp.data.decode("utf-8")


def test_blocco_temporaneo_dopo_troppi_tentativi_di_accesso_falliti(app):
    with app.app_context():
        user_id = _make_user("membro")
    client = app.test_client()

    for _ in range(User.LOGIN_MAX_FAILURES):
        resp = client.post("/login", data={"username": "membro", "password": "sbagliata"})
        assert "non corretti" in resp.data.decode("utf-8")

    # Ora è bloccato: nemmeno la password giusta entra.
    resp = client.post("/login", data={"username": "membro", "password": "password123"})
    assert resp.status_code == 200 and "Troppi tentativi" in resp.data.decode("utf-8")

    # Passato il tempo di attesa, la password giusta entra e il contatore si azzera.
    with app.app_context():
        u = db.session.get(User, user_id)
        u.last_failed_login_at = datetime.utcnow() - timedelta(minutes=User.LOGIN_LOCK_MAX_MINUTES + 1)
        db.session.commit()
    assert client.post("/login", data={"username": "membro", "password": "password123"}).status_code == 302
    with app.app_context():
        assert db.session.get(User, user_id).failed_login_count == 0


def test_chiave_segreta_mai_quella_di_esempio(tmp_path, monkeypatch):
    import app.config as config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert config.resolve_secret_key("una-chiave-vera-scelta-da-me") == "una-chiave-vera-scelta-da-me"

    generata = config.resolve_secret_key("cambia-questa-chiave-con-una-stringa-lunga-e-casuale")
    assert len(generata) == 64 and generata not in config.INSECURE_SECRET_KEYS
    assert (tmp_path / ".secret_key").read_text() == generata
    # Stessa chiave ai riavvii successivi (e per gli altri worker): le sessioni restano valide.
    assert config.resolve_secret_key(None) == generata
    assert config.resolve_secret_key("dev-chiave-non-sicura-cambiami") == generata


# ---------------------------------------------------------------------------
# 5. Catalogo e copertine
# ---------------------------------------------------------------------------
def test_categoria_doppia_o_non_valida_da_un_messaggio_e_non_un_errore(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        cats = Category.query.filter_by(owner_id=admin.id).order_by(Category.id).all()
        primo, secondo = cats[0], cats[1]
        nome_primo, nome_secondo, secondo_id, colore_secondo = primo.name, secondo.name, secondo.id, secondo.color
        quante = len(cats)

    resp = client.post("/catalogo/categorie", data={"name": nome_primo, "color": "#112233", "icon": "shapes"}, follow_redirects=True)
    assert resp.status_code == 200 and "Hai già una categoria" in resp.data.decode("utf-8")

    modifica = f"/catalogo/categorie/{secondo_id}/modifica"
    for dati, atteso in [
        ({"name": nome_primo, "color": "#112233", "icon": "shapes"}, "Hai già una categoria"),
        ({"name": "   ", "color": "#112233", "icon": "shapes"}, "non può essere vuoto"),
        ({"name": "Valido", "color": "red;background:url(//x)", "icon": "shapes"}, "Colore non valido"),
    ]:
        resp = client.post(modifica, data=dati, follow_redirects=True)
        assert resp.status_code == 200 and atteso in resp.data.decode("utf-8"), dati

    with app.app_context():
        admin = User.query.first()
        assert Category.query.filter_by(owner_id=admin.id).count() == quante
        cat = db.session.get(Category, secondo_id)
        assert (cat.name, cat.color) == (nome_secondo, colore_secondo)


def test_la_meta_non_viene_spezzata_dentro_le_parole():
    assert _split_destination_candidates("Rio de Janeiro")[0] == "Rio de Janeiro"
    assert _split_destination_candidates("Grand Canyon")[0] == "Grand Canyon"
    # Si cerca prima la PRIMA meta, poi il testo intero.
    assert _split_destination_candidates("Kyoto e Osaka") == ["Kyoto", "Kyoto e Osaka"]
    assert _split_destination_candidates("Paris et Lyon")[0] == "Paris"
    assert _split_destination_candidates("Nice & Monaco")[0] == "Nice"
    assert _split_destination_candidates("Roma, Napoli")[0] == "Roma"


def test_una_ricerca_di_copertina_a_vuoto_non_cancella_quella_caricata(app, data_dir):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        trip = _make_trip(User.query.first())
        trip_id = trip.id

    resp = client.post(
        f"/viaggi/{trip_id}/copertina/carica",
        data={"cover_file": (io.BytesIO(b"\xff\xd8\xff\xe0finta-jpeg"), "mare.jpg")},
        content_type="multipart/form-data", follow_redirects=True,
    )
    assert resp.status_code == 200
    with app.app_context():
        assert db.session.get(Trip, trip_id).cover_image_is_upload is True
    caricati = list((data_dir / "cover-uploads").iterdir())
    assert len(caricati) == 1

    # Wikipedia non trova nulla (vedi conftest.py: nei test non risponde mai).
    payload = client.post(f"/viaggi/{trip_id}/aggiorna-copertina", json={"destination": "Zzyzx", "search_terms": ""}).get_json()
    assert payload["ok"] and payload["found"] is False

    with app.app_context():
        assert db.session.get(Trip, trip_id).cover_image_is_upload is True
    assert caricati[0].exists()
    assert client.get(f"/viaggi/{trip_id}/copertina/file").status_code == 200


# ---------------------------------------------------------------------------
# 6. Backup completo
# ---------------------------------------------------------------------------
@pytest.fixture()
def file_app(tmp_path, monkeypatch, data_dir):
    """App su un database vero (file): il backup non esiste per un database in memoria."""
    monkeypatch.setenv("VALIGIA_DATABASE_URI_OVERRIDE", f"sqlite:///{tmp_path / 'valigia.db'}")
    monkeypatch.setenv("SECRET_KEY", "test-backup-secret")
    return create_app("testing")


def test_il_backup_completo_contiene_database_foto_e_copertine_e_si_ripristina(file_app, data_dir, tmp_path):
    client = file_app.test_client()
    _login_admin(client)
    (data_dir / "item-photos").mkdir()
    (data_dir / "item-photos" / "item_1.jpg").write_bytes(b"foto-originale")
    (data_dir / "cover-uploads").mkdir()
    (data_dir / "cover-uploads" / "trip_1.jpg").write_bytes(b"copertina-originale")
    (data_dir / "catalogo_base.json").write_text('{"categorie": []}')

    resp = client.post("/backup/esporta")
    assert resp.status_code == 200 and resp.mimetype == "application/zip"
    archivio = zipfile.ZipFile(io.BytesIO(resp.data))
    assert {"valigia.db", "MANIFEST.json", "catalogo_base.json", "item-photos/item_1.jpg", "cover-uploads/trip_1.jpg"} <= set(archivio.namelist())
    assert archivio.read("item-photos/item_1.jpg") == b"foto-originale"

    # Dopo il backup i dati cambiano...
    with file_app.app_context():
        User.query.first().display_name_override = None
        db.session.add(User(username="creato_dopo", role=UserRole.MEMBER, password_hash="x"))
        db.session.commit()
    (data_dir / "item-photos" / "item_1.jpg").write_bytes(b"foto-cambiata")
    (data_dir / "item-photos" / "item_2.jpg").write_bytes(b"foto-nuova")

    # ...e il ripristino riporta TUTTO a com'era.
    resp = client.post(
        "/backup/ripristina", data={"backup_file": (io.BytesIO(resp.data), "backup.zip")},
        content_type="multipart/form-data", follow_redirects=True,
    )
    assert "Backup completo ripristinato" in resp.data.decode("utf-8")
    with file_app.app_context():
        assert User.query.filter_by(username="creato_dopo").first() is None
        assert User.query.filter_by(username="admin").first() is not None
    assert (data_dir / "item-photos" / "item_1.jpg").read_bytes() == b"foto-originale"
    assert not (data_dir / "item-photos" / "item_2.jpg").exists()
    assert (data_dir / "cover-uploads" / "trip_1.jpg").read_bytes() == b"copertina-originale"

    # Niente è stato buttato: database e file di prima sono stati messi da parte.
    backups = tmp_path / "backups"
    assert any(backups.glob("valigia-*-prima-del-ripristino.db"))
    messi_da_parte = list(backups.glob("valigia-*-prima-del-ripristino-file"))
    assert (messi_da_parte[0] / "item-photos" / "item_2.jpg").read_bytes() == b"foto-nuova"


def test_un_archivio_costruito_ad_arte_non_scrive_fuori_dalla_cartella_dati(file_app, data_dir, tmp_path):
    client = file_app.test_client()
    _login_admin(client)
    buono = zipfile.ZipFile(io.BytesIO(client.post("/backup/esporta").data))

    cattivo = io.BytesIO()
    with zipfile.ZipFile(cattivo, "w") as z:
        z.writestr("valigia.db", buono.read("valigia.db"))
        z.writestr("../../fuori.txt", "x")
        z.writestr("item-photos/../../fuori2.txt", "x")
        z.writestr("item-photos/sotto/cartella.jpg", "x")
        z.writestr("altro/file.txt", "x")
        z.writestr("item-photos/item_7.jpg", "lecita")
    cattivo.seek(0)

    resp = client.post(
        "/backup/ripristina", data={"backup_file": (cattivo, "backup.zip")},
        content_type="multipart/form-data", follow_redirects=True,
    )
    assert resp.status_code == 200
    assert sorted(p.name for p in (data_dir / "item-photos").iterdir()) == ["item_7.jpg"]
    assert not list(tmp_path.rglob("fuori*.txt")) and not list(tmp_path.parent.glob("fuori*.txt"))

    # Uno zip senza database viene rifiutato senza toccare nulla.
    vuoto = io.BytesIO()
    with zipfile.ZipFile(vuoto, "w") as z:
        z.writestr("item-photos/item_9.jpg", "x")
    vuoto.seek(0)
    resp = client.post(
        "/backup/ripristina", data={"backup_file": (vuoto, "backup.zip")},
        content_type="multipart/form-data", follow_redirects=True,
    )
    assert "non contiene il database" in resp.data.decode("utf-8")
    assert sorted(p.name for p in (data_dir / "item-photos").iterdir()) == ["item_7.jpg"]


def test_comando_flask_backup_per_i_backup_programmati(file_app, data_dir, tmp_path):
    (data_dir / "item-photos").mkdir()
    (data_dir / "item-photos" / "item_1.jpg").write_bytes(b"foto")
    destinazione = tmp_path / "esterno"

    result = file_app.test_cli_runner().invoke(args=["backup", "--cartella", str(destinazione)])
    assert result.exit_code == 0, result.output
    creati = list(destinazione.glob("valigia-backup-*.zip"))
    assert len(creati) == 1
    assert {"valigia.db", "item-photos/item_1.jpg"} <= set(zipfile.ZipFile(creati[0]).namelist())
    assert not list(destinazione.glob("*.parziale"))


# ---------------------------------------------------------------------------
# 7. Prestazioni
# ---------------------------------------------------------------------------
def test_il_numero_di_query_non_cresce_con_il_numero_di_oggetti(app):
    """
    Home, elenco viaggi, viaggio e ogni tocco su +/- facevano alcune
    query PER OGGETTO (misurato prima della correzione, con 117 oggetti
    e 8 viaggi: ~2.000 query per la Home, ~350 per un tocco). Il tetto
    qui sotto è largo rispetto ai valori attuali ma lontanissimo da
    quelli di prima: scatta se torna un ciclo di query per riga.
    """
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        db.session.add_all([Item(owner_id=admin.id, name=f"Oggetto {i:03d}", category_id=cat.id, weight_grams=100) for i in range(80)])
        db.session.commit()
        trips = [_make_trip(admin, start_offset=10 * i, destination=f"Meta {i}") for i in range(4)]
        quanti_oggetti = TripItem.query.filter_by(trip_id=trips[0].id).count()
        assert quanti_oggetti > 80
        ti_id = TripItem.query.filter_by(trip_id=trips[0].id).first().id
        tl_id = _first_luggage(trips[0], admin).id
        trip_id = trips[0].id

    counter = {"n": 0}

    def _count(*_args, **_kwargs):
        counter["n"] += 1

    def misura(fn):
        counter["n"] = 0
        resp = fn()
        assert resp.status_code == 200
        return counter["n"]

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", _count)
        try:
            tocco = misura(lambda: client.post("/api/quantita", json={"trip_item_id": ti_id, "trip_luggage_id": tl_id, "quantity": 1}))
            polling = misura(lambda: client.get(f"/viaggi/{trip_id}/stats-live"))
            home = misura(lambda: client.get("/"))
            elenco = misura(lambda: client.get("/viaggi/"))
        finally:
            event.remove(db.engine, "before_cursor_execute", _count)

    assert tocco < 45, tocco
    assert polling < 40, polling
    assert home < 140, home
    assert elenco < 140, elenco


# ---------------------------------------------------------------------------
# 8. Calendario e dettaglio valigia (funzioni delle versioni 3.12–3.18)
# ---------------------------------------------------------------------------
def test_il_calendario_di_un_viaggio_concluso_resta_leggibile_e_non_si_modifica(app):
    """Eliminando un modello dopo il rientro, dal calendario spariva ciò che si era indossato quel giorno."""
    from app.models import TripItemDayAssignment

    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        trip = _make_trip(admin)
        camicie = _new_item(admin, "Camicie")
        variant = ItemVariant(item_id=camicie.id, description="Lino bianca", owned_qty=2)
        db.session.add(variant)
        giacca = _new_item(admin, "Giacca a vento")
        db.session.commit()
        sync_trip_items(trip, admin)
        tl = _first_luggage(trip, admin)
        ti_camicie, ti_giacca = _trip_item(trip, camicie), _trip_item(trip, giacca)
        db.session.add(TripItemVariantQty(
            trip_item_id=ti_camicie.id, item_variant_id=variant.id, trip_luggage_id=tl.id, quantity=1,
        ))
        _set_qty(ti_giacca, tl, 1)
        _conclude(trip)  # le date si spostano nel passato: le assegnazioni vanno create sui giorni NUOVI
        trip.frozen_at = None
        db.session.commit()
        giorno = trip.start_date
        db.session.add_all([
            TripItemDayAssignment(trip_item_id=ti_camicie.id, item_variant_id=variant.id, day=giorno),
            TripItemDayAssignment(trip_item_id=ti_giacca.id, item_variant_id=None, day=giorno),
        ])
        db.session.commit()
        assert freeze_due_trips() == 1
        ids = (trip.id, camicie.id, variant.id, giacca.id, ti_giacca.id, tl.id)
    trip_id, camicie_id, variant_id, giacca_id, ti_giacca_id, tl_id = ids

    # Dopo il rientro: il modello viene eliminato e la giacca rinominata, poi eliminata.
    from tests.item_page import save_item_page
    save_item_page(client, app, camicie_id, variants={variant_id: {"elimina": "1"}})
    with app.app_context():
        giacca = db.session.get(Item, giacca_id)
        giacca.name, giacca.archived = "Giacca nuova", True
        db.session.commit()
    client.post(f"/catalogo/oggetti/{giacca_id}/elimina", follow_redirects=True)

    html = client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8")
    assert "Camicie — Lino bianca" in html
    assert "Giacca a vento" in html and "Giacca nuova" not in html
    assert "non si può più modificare" in html
    assert "calendar_unassign" not in html and "/calendario/rimuovi" not in html

    # Né aggiungere né togliere.
    resp = client.post(f"/viaggi/{trip_id}/calendario/rimuovi", data={
        "trip_item_id": ti_giacca_id, "day": giorno.isoformat(),
    }, follow_redirects=True)
    assert "congelata" in resp.data.decode("utf-8")
    with app.app_context():
        assert TripItemDayAssignment.query.count() == 2

    # Il dettaglio della valigia mostra ancora il contenuto di allora.
    dettaglio = client.get(f"/viaggi/{trip_id}/valigia/{tl_id}/dettaglio")
    assert dettaglio.status_code == 200
    testo = dettaglio.data.decode("utf-8")
    assert "Giacca a vento" in testo and "Lino bianca" in testo


def test_il_dettaglio_di_una_valigia_condivisa_non_mostra_le_cose_di_un_ex_collaboratore(app):
    from app.models import TripLuggageShare

    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        admin = User.query.first()
        ospite = db.session.get(User, _make_user("ospite"))
        trip = _make_trip(admin)
        share = TripShare(trip_id=trip.id, user_id=ospite.id)
        db.session.add(share)
        db.session.commit()
        tl = _first_luggage(trip, admin)
        db.session.add(TripLuggageShare(trip_luggage_id=tl.id, shared_with_user_id=ospite.id))
        db.session.commit()
        suo = _new_item(ospite, "Phon dell'ospite", weight=400)
        sync_trip_items(trip, ospite)
        _set_qty(_trip_item(trip, suo), tl, 1)
        trip_id, tl_id, share_id = trip.id, tl.id, share.id

    url = f"/viaggi/{trip_id}/valigia/{tl_id}/dettaglio"
    assert "Phon dell" in client.get(url).data.decode("utf-8")
    client.post(f"/viaggi/{trip_id}/condividi/{share_id}/rimuovi", follow_redirects=True)
    assert "Phon dell" not in client.get(url).data.decode("utf-8")
