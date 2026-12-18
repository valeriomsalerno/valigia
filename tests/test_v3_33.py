"""
tests/test_v3_33.py
===================
v3.33.0, razionalizzazione delle sezioni:
- Home = elenco dei viaggi (anche su /viaggi/), menu senza "Home";
  "Prepara per l'uso offline" nel menu utente (in cima alla Home usciva
  dallo schermo del telefono);
- una sola pagina del viaggio (Impostazioni) al posto di Modifica,
  Condividi e Valigie;
- account e aspetto in una pagina ciascuno; l'elenco utenti senza campi
  in linea, le azioni dell'amministratore nella pagina dell'utente;
- calendario, testata del viaggio e intestazioni compatte sul telefono.
"""

from app.extensions import db
from app.models import TripShare, User
from tests.test_v3_19 import (  # noqa: F401 (app e data_dir sono fixture)
    ADMIN_PASSWORD, app, data_dir, _login, _login_admin, _make_trip, _make_user,
)


def _client(app):
    client = app.test_client()
    _login_admin(client)
    return client


def _trip(app, **kw) -> int:
    with app.app_context():
        return _make_trip(User.query.filter_by(username="admin").first(), **kw).id


# --- Home e menu --------------------------------------------------------------

def test_home_is_the_trip_list_and_viaggi_shows_the_same(app):
    upcoming = _trip(app, start_offset=3, destination="Kyoto")
    _trip(app, start_offset=-40, destination="Parigi")
    client = _client(app)
    home = client.get("/").data.decode()
    assert "In programma" in home and "Conclusi" in home
    assert f'href="/viaggi/{upcoming}"' in home and "trip-card-row--featured" in home
    # Niente più riquadri che ripetevano il menu.
    assert "Oggetti attivi" not in home and "Nessuna valigia censita" not in home
    trips = client.get("/viaggi/").data.decode()
    assert trips.count("trip-card-row") == home.count("trip-card-row")


def test_menu_without_home_and_offline_in_user_menu(app):
    _trip(app, start_offset=3)
    html = _client(app).get("/").data.decode()
    nav = html.split("data-topnav")[1].split("</nav>")[0]
    assert "> Home" not in nav and "Viaggi" in nav and "Prossimo viaggio" in nav
    user_menu = html.split('class="dropdown user-menu"')[1].split("</form>")[0]
    assert "data-prepare-offline-btn" in user_menu and "data-prepare-offline-status" in user_menu
    assert html.count("data-prepare-offline-btn") == 1


# --- Pagina unica del viaggio -------------------------------------------------

def test_trip_page_has_every_section_for_the_owner(app):
    trip_id = _trip(app, start_offset=3)
    html = _client(app).get(f"/viaggi/{trip_id}/modifica").data.decode()
    for marker in ('id="viaggio"', 'id="trip-form"', 'id="valigie"', 'id="condividi"', 'id="altro"',
                   "Elimina il viaggio", "Azzera i tuoi oggetti", "data-search-cover-btn", 'name="cover_file"'):
        assert marker in html, marker
    # Indirizzo esplicito, senza il #sezione della pagina.
    assert f'action="/viaggi/{trip_id}/modifica"' in html
    # Il campo della copertina appartiene al modulo del viaggio.
    assert 'form="trip-form"' in html.split('name="cover_search_terms"')[0][-300:] + html.split('name="cover_search_terms"')[1][:300]


def test_trip_actions_come_back_to_their_section(app):
    trip_id = _trip(app, start_offset=3)
    client = _client(app)
    with app.app_context():
        other = _make_user("ospite")
    resp = client.post(f"/viaggi/{trip_id}/condividi", data={"user_id": str(other)})
    assert resp.headers["Location"].endswith(f"/viaggi/{trip_id}/modifica#condividi")
    with app.app_context():
        share_id = TripShare.query.filter_by(trip_id=trip_id).one().id
    resp = client.post(f"/viaggi/{trip_id}/condividi/{share_id}/rimuovi")
    assert resp.headers["Location"].endswith("#condividi")
    resp = client.post(f"/viaggi/{trip_id}/reset-tutti-oggetti")
    assert resp.headers["Location"].endswith(f"/viaggi/{trip_id}/modifica#altro")
    resp = client.post(f"/viaggi/{trip_id}/elimina")
    assert resp.headers["Location"].endswith("/")


def test_new_trip_form_without_cover_terms(app):
    html = _client(app).get("/viaggi/nuovo").data.decode()
    assert 'name="cover_search_terms"' not in html and "trip-nav" not in html
    assert 'name="copy_from_trip_id"' in html and "two-col--keep" in html


# --- Account, aspetto, utenti -------------------------------------------------

def test_account_page_and_password_change_return_there(app):
    client = _client(app)
    html = client.get("/utenti/1/modifica").data.decode()
    assert "Il tuo account" in html and 'action="/account/password"' in html and 'href="/account/due-passaggi"' in html
    resp = client.post("/account/password", data={
        "current_password": ADMIN_PASSWORD, "new_password": "ancora-un-altra-1", "confirm_password": "ancora-un-altra-1",
    })
    assert resp.headers["Location"].endswith("/utenti/1/modifica#password")
    resp = client.post("/utenti/1/modifica", data={"username": "admin", "full_name": "Ammi"})
    assert resp.headers["Location"].endswith("/utenti/1/modifica")


def test_forced_password_change_still_enters_the_app(app):
    with app.app_context():
        uid = _make_user("nuovo")
        u = db.session.get(User, uid)
        u.must_change_password = True
        db.session.commit()
    client = _login(app, "nuovo")
    resp = client.post("/account/password", data={
        "current_password": "password123", "new_password": "nuova-password-9", "confirm_password": "nuova-password-9",
    })
    assert resp.headers["Location"].endswith("/")


def test_users_list_has_no_inline_fields_and_admin_actions_live_on_the_user_page(app):
    client = _client(app)
    with app.app_context():
        uid = _make_user("familiare")
    listing = client.get("/utenti/").data.decode()
    assert 'name="new_password"' not in listing and f'href="/utenti/{uid}/modifica"' in listing
    page = client.get(f"/utenti/{uid}/modifica").data.decode()
    assert 'id="accesso"' in page and 'name="new_password"' in page and "Disattiva l'utente" in page
    assert 'action="/account/password"' not in page        # il cambio password personale è solo per sé
    for url, data in ((f"/utenti/{uid}/reset-password", {"new_password": "temporanea-1"}),
                      (f"/utenti/{uid}/reset-password", {"new_password": "x"}),
                      (f"/utenti/{uid}/attiva-disattiva", {}),
                      (f"/utenti/{uid}/disattiva-due-passaggi", {})):
        assert client.post(url, data=data).headers["Location"].endswith(f"/utenti/{uid}/modifica"), url


def test_settings_hub_and_appearance_page(app):
    client = _client(app)
    hub = client.get("/impostazioni/").data.decode()
    assert "Il tuo account" in hub and "Aspetto" in hub
    resp = client.get("/impostazioni/menu")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/impostazioni/catalogo#menu")
    page = client.get("/impostazioni/catalogo").data.decode()
    assert 'data-reorder-list="top"' in page and 'data-reorder-list="sub"' in page and "icon-pref-row" in page
    assert page.count('type="submit"') - page.split("<main")[0].count('type="submit"') >= 1
    # Un ordine manomesso non salva nemmeno le icone.
    client.post("/impostazioni/catalogo", data={
        "column_style": "auto", "icon_fixed": "target", "icon_per_day": "repeat", "icon_manual": "hand",
        "icon_cabina": "briefcase", "icon_stiva": "package", "icon_zaino": "backpack",
        "top_order": ["viaggi"], "sub_order": ["oggetti", "categorie", "valigie"],
    })
    with app.app_context():
        assert User.query.filter_by(username="admin").first().quantity_rule_icon("fixed") == "hash"


# --- Calendario e telefono ----------------------------------------------------

def test_calendar_days_are_compact(app):
    trip_id = _trip(app, start_offset=3)
    html = _client(app).get(f"/viaggi/{trip_id}/calendario").data.decode()
    assert "Nessun oggetto assegnato" not in html
    assert "cosa usare, giorno per giorno" not in html
    assert 'class="flash flash-info calendar-hint"' in html
    assert html.count('class="card calendar-day"') == 5
    assert html.count("calendar-day-weather is-empty") == 5   # senza luoghi: solo il campo


def test_phone_css_for_the_rationalized_sections():
    css = open("app/static/css/style.css", encoding="utf-8").read()
    head = css[css.index("Testata del viaggio compatta sul telefono (v3.33.0)"):]
    assert ".bp-luggage-block { display: contents; }" in head
    assert "flex-wrap: nowrap;" in head and "overflow-x: auto;" in head          # categorie su una riga
    assert ".two-col.two-col--keep { grid-template-columns: repeat(auto-fit, minmax(min(100%, 130px), 1fr));" in css
    assert "p.hint {" in css
    assert ".page-header > div > p { display: none; }" in css
