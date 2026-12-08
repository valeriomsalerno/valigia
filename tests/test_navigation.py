"""
tests/test_navigation.py
========================
Navigazione (dalla v3.25.0): barra in basso per i telefoni.
"""

from datetime import date, timedelta

from app.extensions import db
from app.models import Trip, User
from tests.test_v3_19 import app, _login_admin  # noqa: F401 (app è la fixture)


def _bottom_nav(html: str) -> str:
    assert html.count('<nav class="bottom-nav"') == 1
    return html.split('<nav class="bottom-nav"')[1].split("</nav>")[0]


def test_barra_in_basso_con_le_destinazioni_di_tutti_i_giorni(app):
    client = app.test_client()
    _login_admin(client)

    nav = _bottom_nav(client.get("/").data.decode("utf-8"))
    for href in ('href="/"', 'href="/viaggi/"', 'href="/lista-della-spesa"', 'href="/catalogo/oggetti"'):
        assert href in nav
    assert "Prossimo" not in nav                      # nessun viaggio in programma: la voce non c'è
    assert nav.count('class="active"') == 1 and 'href="/" class="active"' in nav

    with app.app_context():
        admin = User.query.first()
        trip = Trip(owner_id=admin.id, destination="Kyoto",
                    start_date=date.today() + timedelta(days=5), end_date=date.today() + timedelta(days=9))
        db.session.add(trip)
        db.session.commit()
        trip_id = trip.id

    nav = _bottom_nav(client.get(f"/viaggi/{trip_id}").data.decode("utf-8"))
    assert f'href="/viaggi/{trip_id}" class="active"' in nav   # dentro il prossimo viaggio è accesa "Prossimo"...
    assert 'href="/viaggi/" class=""' in nav                    # ...e non anche "Viaggi"
    nav = _bottom_nav(client.get("/viaggi/").data.decode("utf-8"))
    assert 'href="/viaggi/" class="active"' in nav

    # Il contatore della spesa esiste due volte (menu in alto e barra): il JS li aggiorna entrambi.
    html = client.get("/").data.decode("utf-8")
    assert html.count("data-nav-shopping-badge") == 2


def test_niente_barra_per_chi_non_e_entrato_o_deve_cambiare_password(app):
    client = app.test_client()
    assert "bottom-nav" not in client.get("/login").data.decode("utf-8")
    client.post("/login", data={"username": "admin", "password": "admin"})   # password di partenza: va cambiata
    assert '<nav class="bottom-nav"' not in client.get("/account/password").data.decode("utf-8")


# ---------------------------------------------------------------------------
# v3.26.0: sezioni del viaggio, filtri, ricerca rapida, Impostazioni
# ---------------------------------------------------------------------------
def _trip(app, owner_name="admin", days_ahead=5, destination="Kyoto"):
    with app.app_context():
        owner = User.query.filter_by(username=owner_name).first()
        trip = Trip(owner_id=owner.id, destination=destination,
                    start_date=date.today() + timedelta(days=days_ahead),
                    end_date=date.today() + timedelta(days=days_ahead + 4))
        db.session.add(trip)
        db.session.commit()
        return trip.id


def _trip_nav(html: str) -> str:
    assert html.count('<div class="trip-nav"') == 1
    return html.split('<div class="trip-nav"')[1].split('<div class="dropdown-menu"')[0]


def _trip_menu(html: str) -> str:
    return html.split('<div class="trip-nav"')[1].split('<div class="dropdown-menu" data-dropdown-menu>')[1].split("</div>")[0]


def test_stessa_barra_delle_sezioni_in_tutte_le_pagine_del_viaggio(app):
    client = app.test_client()
    _login_admin(client)
    trip_id = _trip(app)

    html = client.get(f"/viaggi/{trip_id}").data.decode("utf-8")
    nav = _trip_nav(html)
    # Nel viaggio Lista e Spesa sono pulsanti (pannelli senza ricaricare) e la barra porta data-main-tabs.
    assert f'data-main-tabs data-trip-id="{trip_id}"' in nav
    assert 'data-main-tab-btn="valigia"' in nav and 'data-main-tab-btn="spesa"' in nav
    assert html.count("data-main-tabs") == 1
    menu = _trip_menu(html)
    assert "Modifica viaggio" in menu and "Condividi" in menu and "Ricalcola" in menu and "Nuovo oggetto" in menu
    assert f"da_viaggio={trip_id}" in menu

    pages = {
        f"/viaggi/{trip_id}/calendario": f'class="main-tab active" href="/viaggi/{trip_id}/calendario"',
        f"/viaggi/{trip_id}/valigie": f'class="main-tab active" href="/viaggi/{trip_id}/valigie"',
        f"/viaggi/{trip_id}/condividi": "trip-nav-more-toggle active",
        f"/viaggi/{trip_id}/modifica": "trip-nav-more-toggle active",
    }
    for url, active_marker in pages.items():
        html = client.get(url).data.decode("utf-8")
        assert "data-main-tabs" not in html, url        # altrimenti il JS lo scambierebbe per il workspace
        assert active_marker in html, url
        nav = _trip_nav(html)
        assert f'href="/viaggi/{trip_id}#spesa"' in nav and f'href="/viaggi/{trip_id}"' in nav
        assert "Kyoto" in html.split('class="trip-nav-title"')[1].split("</a>")[0]
    # Il modulo "Nuovo viaggio" (stessa pagina) non ha la barra.
    assert "trip-nav" not in client.get("/viaggi/nuovo").data.decode("utf-8")


def test_chi_e_ospite_non_vede_modifica_e_condividi(app):
    from app.models import TripShare
    from tests.test_v3_19 import _login, _make_user

    client = app.test_client()
    _login_admin(client)
    trip_id = _trip(app)
    with app.app_context():
        db.session.add(TripShare(trip_id=trip_id, user_id=_make_user("ospite")))
        db.session.commit()
    menu = _trip_menu(_login(app, "ospite").get(f"/viaggi/{trip_id}").data.decode("utf-8"))
    assert "Modifica viaggio" not in menu and "Condividi" not in menu
    assert "Ricalcola" in menu


def test_viaggio_concluso_niente_ricalcola_ne_nuovo_oggetto(app):
    client = app.test_client()
    _login_admin(client)
    trip_id = _trip(app, days_ahead=-30)
    client.get("/")  # il congelamento scatta alla prima pagina
    menu = _trip_menu(client.get(f"/viaggi/{trip_id}").data.decode("utf-8"))
    assert "Ricalcola" not in menu and "Nuovo oggetto" not in menu
    assert "Modifica viaggio" in menu


def test_conteggio_spesa_anche_fuori_dal_viaggio(app):
    from app.models import TripItem, Item
    from tests.test_v3_19 import _new_item

    client = app.test_client()
    _login_admin(client)
    trip_id = _trip(app)
    with app.app_context():
        admin = User.query.first()
        item = _new_item(admin, "Adattatore presa")
        db.session.add(TripItem(trip_id=trip_id, item_id=item.id, user_id=admin.id, missing_qty=1))
        db.session.commit()
    nav = _trip_nav(client.get(f"/viaggi/{trip_id}/calendario").data.decode("utf-8"))
    assert '<span class="badge-count">1</span>' in nav


def test_filtri_dietro_un_pulsante(app):
    client = app.test_client()
    _login_admin(client)
    html = client.get(f"/viaggi/{_trip(app)}").data.decode("utf-8")
    toolbar = html.split('<div class="toolbar workspace-toolbar">')[1].split('<div class="filters-panel"')[0]
    assert "data-item-search" in toolbar and "data-filters-toggle" in toolbar
    panel = html.split('<div class="filters-panel"')[1].split("{% if")[0].split('class="empty-state"')[0]
    for marker in ("data-status-pills", "data-luggage-type-pills", "data-hide-completed", "data-hide-unnecessary", "data-filters-reset"):
        assert marker in panel, marker
    assert "data-filters-panel hidden" in html   # chiuso finché il JS non decide in base allo schermo


def test_ricerca_rapida(app):
    from app.models import ItemVariant, Luggage
    from tests.test_v3_19 import _login, _make_user, _new_item

    client = app.test_client()
    _login_admin(client)
    _trip(app, destination="Kyōto e Ōsaka")
    with app.app_context():
        admin = User.query.first()
        caffe = _new_item(admin, "Caffè solubile")
        camicia = _new_item(admin, "Camicia")
        db.session.add(ItemVariant(item_id=camicia.id, description="Lino azzurro", owned_qty=1))
        vecchio = _new_item(admin, "Caffettiera vecchia")
        vecchio.archived = True
        db.session.add(Luggage(owner_id=admin.id, brand="Samsonite", name="Cosmolite", tipologia="stiva", notes=""))
        other_id = _make_user("altro")
        other = db.session.get(User, other_id)
        _new_item(other, "Caffè dell'altro")
        db.session.commit()
        caffe_id, camicia_id = caffe.id, camicia.id

    html = client.get("/cerca?q=caffe").data.decode("utf-8")
    assert f'href="/catalogo/oggetti/{caffe_id}"' in html          # senza accento trova "Caffè"
    assert "Caffettiera vecchia" in html and "archiviato" in html
    assert html.index("Caffè solubile") < html.index("Caffettiera vecchia")   # gli archiviati in fondo
    assert "altro" not in html.split("data-quick-search-results")[1]         # niente oggetti degli altri

    assert f'href="/catalogo/oggetti/{camicia_id}"' in client.get("/cerca?q=lino").data.decode("utf-8")  # per nome di un modello
    assert "Kyōto e Ōsaka" in client.get("/cerca?q=KYOTO osaka").data.decode("utf-8")
    assert "Cosmolite" in client.get("/cerca?q=samso").data.decode("utf-8")
    assert "Nessun risultato" in client.get("/cerca?q=zzzz").data.decode("utf-8")

    fragment = client.get("/cerca?q=caffe&frammento=1").data.decode("utf-8")
    assert "<html" not in fragment and "Caffè solubile" in fragment

    # Un viaggio di un altro utente, non condiviso, non compare.
    _trip(app, owner_name="altro", destination="Lisbona")
    assert "Lisbona" not in client.get("/cerca?q=lisbona").data.decode("utf-8")
    assert "Lisbona" in _login(app, "altro").get("/cerca?q=lisbona").data.decode("utf-8")

    assert 'data-topbar-search' in client.get("/").data.decode("utf-8")


def test_impostazioni_in_una_pagina(app):
    from tests.test_v3_19 import _login, _make_user

    client = app.test_client()
    _login_admin(client)
    html = client.get("/impostazioni/").data.decode("utf-8")
    for href in ("/account/password", "/account/due-passaggi", "/impostazioni/catalogo", "/impostazioni/menu",
                 "/utenti/", "/backup/", "/impostazioni/statistiche"):
        assert f'href="{href}' in html, href
    menu = client.get("/").data.decode("utf-8").split('class="dropdown user-menu"')[1].split("</form>")[0]
    assert 'href="/impostazioni/"' in menu and "data-submenu" not in menu

    with app.app_context():
        _make_user("familiare")
    html = _login(app, "familiare").get("/impostazioni/").data.decode("utf-8")
    assert "Amministrazione" not in html and 'href="/utenti/"' not in html
    assert 'href="/account/due-passaggi"' in html


# ---------------------------------------------------------------------------
# v3.26.1: velocità percepita
# ---------------------------------------------------------------------------
def test_file_statici_con_versione_validi_un_anno(app):
    client = app.test_client()
    versioned = client.get(f"/static/css/style.css?v={app.config['APP_VERSION']}")
    assert "immutable" in versioned.headers["Cache-Control"]
    assert "max-age=31536000" in client.get("/static/js/vendor/lucide-1.89.0.min.js").headers["Cache-Control"]
    # Senza versione nell'indirizzo (icone, manifest) resta la validità breve: cambiano senza cambiare nome.
    assert "immutable" not in client.get("/static/manifest.webmanifest").headers.get("Cache-Control", "")
    sw = client.get("/sw.js").data.decode("utf-8")
    assert 'url.searchParams.has("v")' in sw and "caches.match(req).then((cached) => cached ||" in sw


def test_tempi_del_server_misurati_e_pagine_lente_nel_log(app, caplog):
    import logging

    client = app.test_client()
    _login_admin(client)
    res = client.get("/")
    timing = res.headers["Server-Timing"]
    assert timing.startswith("app;dur=") and 'query"' in timing
    assert int(timing.split('desc="')[1].split(" ")[0]) > 0

    app.config["SLOW_REQUEST_MS"] = 0
    with caplog.at_level(logging.WARNING):
        client.get("/viaggi/")
    assert any("Pagina lenta: GET /viaggi/" in r.getMessage() for r in caplog.records)


def test_barra_in_alto_su_telefono_ha_l_angolo_destro_libero(app):
    css = open(app.static_folder + "/css/style.css", encoding="utf-8").read()
    block = css.split("Telefono: pulsanti della barra in alto al centro")[1]
    assert "grid-template-columns: minmax(max-content, 1fr) auto auto auto 1fr" in block
    client = app.test_client()
    _login_admin(client)
    assert '<span class="topbar-offline"' in client.get("/").data.decode("utf-8")
