"""
access.py
=========
Helper di controllo accessi condivisi tra più blueprint. Tenuti in un
modulo a parte (invece che dentro auth/ o trips/) per evitare import
circolari, dato che sono usati da auth, users, trips e dashboard.
"""

from functools import wraps
from urllib.parse import urlparse

from flask import abort, request
from flask_login import current_user


def safe_redirect_target(url: str | None) -> str | None:
    """
    Restituisce `url` solo se porta a una pagina di QUESTA applicazione,
    altrimenti None. Va usata per qualunque destinazione che arriva da
    fuori (parametro `next` del login, campo "ritorno", header Referer)
    prima di usarla in un redirect o in un href.

    Accetta solo due forme:
      - un percorso locale che inizia con UNA barra ("/viaggi/3");
      - un indirizzo http(s) completo il cui host è quello di questa
        richiesta (è la forma in cui arriva il Referer).
    Tutto il resto viene scartato: altri siti ("https://altro.example",
    "//altro.example"), e soprattutto gli schemi che in un href
    eseguono codice ("javascript:...", "data:...") — bug reali corretti:
    il login reindirizzava ovunque dicesse `next`, e il campo "ritorno"
    finiva tale e quale in un link.
    """
    if not url or not isinstance(url, str):
        return None
    url = url.strip()
    # I browser trattano "\" come "/" e ignorano tab/a-capo dentro un URL:
    # nessun indirizzo legittimo dell'app li contiene.
    if not url or any(ch in url for ch in "\\\t\r\n"):
        return None

    parsed = urlparse(url)
    if not parsed.scheme and not parsed.netloc:
        return url if url.startswith("/") and not url.startswith("//") else None
    if parsed.scheme in ("http", "https") and parsed.netloc == request.host:
        return url
    return None


def return_target(default: str) -> str:
    """
    Dove tornare dopo un'azione (v3.29.0): il campo "ritorno" che la
    pagina mette nel modulo, se porta a questa app, altrimenti `default`.
    Mai il Referer: è "la pagina di prima", che dopo un modulo
    ripresentato o un salvataggio è la pagina stessa (bug reale: la
    pagina "Modifica modello" tornava su se stessa a ogni salvataggio).
    """
    return safe_redirect_target(request.values.get("ritorno")) or default


def admin_required(view_func):
    """
    Decoratore da usare DOPO @login_required: restituisce 403 se
    l'utente autenticato non è un amministratore. Usato dalla sezione
    "Utenti", raggiungibile solo dall'admin.
    """
    @wraps(view_func)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_admin:
            abort(403)
        return view_func(*args, **kwargs)
    return wrapper


def get_accessible_trip_or_403(trip_id: int):
    """
    Recupera un Trip verificando che l'utente corrente possa accedervi
    (proprietario o condiviso — vedi Trip.is_accessible_by). Solleva 404
    se il viaggio non esiste, 403 se esiste ma non è accessibile
    all'utente corrente (così non si rivela nemmeno l'esistenza del
    viaggio altrui).
    """
    from app.models import Trip

    trip = Trip.query.get_or_404(trip_id)
    if not trip.is_accessible_by(current_user):
        abort(403)
    return trip
