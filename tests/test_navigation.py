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
