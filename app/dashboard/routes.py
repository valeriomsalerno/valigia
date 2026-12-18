"""
dashboard/routes.py
====================
La schermata iniziale ("/") è l'elenco dei viaggi (v3.33.0): il prossimo
in evidenza, poi gli altri in programma e quelli conclusi, con la lista
della spesa in sospeso in cima. "/viaggi/" mostra la stessa pagina (vedi
trips/routes.py::list_trips): prima Home e Viaggi erano due pagine con
la stessa lista.

Ogni viaggio ha un proprio URL permanente (`/viaggi/<id>`), quindi
qui non serve tenere in sessione un "viaggio corrente".
"""

from flask import Blueprint, render_template, request
from flask_login import login_required, current_user

from app.models import Trip
from app.utils import accessible_trips_query, trip_stats, trip_shopping_summary, quick_search

dashboard_bp = Blueprint("dashboard", __name__, template_folder="../templates/dashboard")


def trips_overview():
    all_trips = accessible_trips_query(current_user).all()
    upcoming = sorted((t for t in all_trips if not t.is_past), key=lambda t: t.start_date)
    past = sorted((t for t in all_trips if t.is_past), key=lambda t: t.end_date, reverse=True)
    return render_template(
        "dashboard/index.html",
        upcoming_with_stats=[(t, trip_stats(t, current_user)) for t in upcoming],
        past_with_stats=[(t, trip_stats(t, current_user)) for t in past],
    )


@dashboard_bp.route("/")
@login_required
def index():
    return trips_overview()


@dashboard_bp.route("/lista-della-spesa")
@login_required
def shopping_index():
    """
    Le liste della spesa di TUTTI i viaggi accessibili, ordinate per
    vicinanza della data di partenza (i viaggi in corso/imminenti prima).
    """
    all_trips = accessible_trips_query(current_user).all()

    def _departure_key(t: Trip):
        # I viaggi futuri/in corso vengono prima (ordinati per partenza più
        # vicina), quelli passati dopo (dal più recente al più vecchio).
        if not t.is_past:
            return (0, t.start_date)
        return (1, -t.start_date.toordinal())

    sorted_trips = sorted(all_trips, key=_departure_key)

    rows = []
    for trip in sorted_trips:
        summary = trip_shopping_summary(trip)
        total_missing = sum(len(s["missing_items"]) for s in summary)
        if total_missing == 0:
            continue
        rows.append({"trip": trip, "summary": summary, "total_missing": total_missing})

    return render_template("dashboard/shopping_index.html", rows=rows)


@dashboard_bp.route("/cerca")
@login_required
def search():
    """
    Ricerca rapida (v3.26.0): viaggi, oggetti del catalogo e valigie da
    un unico campo, raggiungibile dalla lente in alto in ogni pagina. Con
    `frammento=1` restituisce solo i risultati, che initQuickSearch
    (app.js) inserisce nella pagina mentre si scrive.
    """
    q = request.args.get("q", "").strip()[:100]
    results = quick_search(current_user, q) if q else None
    template = "dashboard/_search_results.html" if request.args.get("frammento") else "dashboard/search.html"
    return render_template(template, q=q, results=results)
