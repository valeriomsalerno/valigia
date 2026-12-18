"""
app/__init__.py
================
Application factory: costruisce e configura l'istanza Flask.

Perché una "application factory" (funzione create_app) invece di un
oggetto Flask globale? Perché rende l'app testabile (si può creare
un'istanza con configurazione diversa nei test) e disaccoppia
l'inizializzazione dal semplice import del pacchetto.
"""

import os
import re
from datetime import date, datetime

from flask import Flask

from app.config import config_by_name
from app.extensions import db, login_manager, csrf


def create_app(config_name: str | None = None) -> Flask:
    _never_touch_data_as_root()  # PRIMA di tutto: più sotto si leggono/creano già file nella cartella dati
    app = Flask(__name__)

    config_name = config_name or os.environ.get("VALIGIA_ENV", "production")
    app.config.from_object(config_by_name[config_name])

    # Permette ai test di puntare il database a un percorso temporaneo
    # SENZA dover ricaricare il modulo app.config (fragile: i moduli già
    # importati altrove, come questo stesso file, non vedrebbero comunque
    # il reload). Non usato in produzione.
    if os.environ.get("VALIGIA_DATABASE_URI_OVERRIDE"):
        app.config["SQLALCHEMY_DATABASE_URI"] = os.environ["VALIGIA_DATABASE_URI_OVERRIDE"]

    # Mai partire con una chiave nota a chiunque (vedi config.py).
    from app.config import resolve_secret_key, INSECURE_SECRET_KEYS
    configured_key = os.environ.get("SECRET_KEY") or app.config.get("SECRET_KEY")
    app.config["SECRET_KEY"] = resolve_secret_key(configured_key)
    if config_name == "production" and (not configured_key or configured_key in INSECURE_SECRET_KEYS):
        app.logger.warning(
            "SECRET_KEY non impostata (o rimasta al valore di esempio): ne uso una generata "
            "automaticamente e salvata in data/.secret_key. Per sceglierla tu, impostala nel file .env."
        )

    # --- Inizializzazione estensioni ------------------------------------
    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)

    # SQLite di default blocca i LETTORI quando c'è una scrittura in corso
    # (modalità "rollback journal"). Con gunicorn a più worker, questo può
    # causare errori intermittenti "database is locked" — ad es. aprire
    # la Home mentre un altro worker sta ancora salvando la modifica di
    # una valigia. La modalità WAL (Write-Ahead Logging) permette letture
    # concorrenti durante una scrittura, eliminando quasi del tutto questo
    # problema; `busy_timeout` fa aspettare (invece di fallire subito) nei
    # rari casi in cui una vera contesa capiti comunque.
    _configure_sqlite_for_concurrency(app)

    # --- Registrazione blueprint -----------------------------------------
    from app.auth.routes import auth_bp
    from app.dashboard.routes import dashboard_bp
    from app.catalog.routes import catalog_bp
    from app.trips.routes import trips_bp
    from app.api.routes import api_bp
    from app.users.routes import users_bp
    from app.luggage.routes import luggage_bp
    from app.backup.routes import backup_bp
    from app.settings.routes import settings_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(catalog_bp)
    app.register_blueprint(trips_bp)
    app.register_blueprint(api_bp, url_prefix="/api")
    app.register_blueprint(users_bp)
    app.register_blueprint(luggage_bp)
    app.register_blueprint(backup_bp)
    app.register_blueprint(settings_bp)

    _register_service_worker(app)

    # --- Tempi di risposta e cache dei file statici (v3.26.1) ---------------
    _register_request_timing(app)
    _register_html_compaction(app)

    # --- Comandi CLI personalizzati -----------------------------------------
    from app.cli import register_cli
    register_cli(app)

    # --- User loader per Flask-Login --------------------------------------
    from app.models import User

    @login_manager.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

    # --- Sessione scaduta / token CSRF rifiutato: risposte leggibili dal JS ---
    _register_api_friendly_auth_errors(app)

    # --- Blocco globale: obbliga il cambio password prima di usare l'app ---
    _register_password_change_guard(app)

    # --- Congela i viaggi conclusi PRIMA che una richiesta tocchi il catalogo ---
    _register_freeze_guard(app)

    # --- Filtri e variabili disponibili in tutti i template ----------------
    _register_template_helpers(app)

    # --- Gestori di errore personalizzati -----------------------------------
    _register_error_handlers(app)

    # --- Creazione tabelle + migrazioni + dati iniziali (idempotente) --------
    # Protetta da un lock di file: gunicorn avvia più worker (processi
    # separati) che importano ed eseguono create_app() in parallelo. Senza
    # questo lock, due worker possono provare a creare le stesse tabelle
    # nello stesso istante e uno dei due fallisce con "table already
    # exists" (visto succedere davvero con --workers 2, vedi CONTEXT.md).
    with app.app_context():
        _init_database_with_lock(app)
        _enable_foreign_keys_if_safe(app)

    return app


def _register_service_worker(app: Flask) -> None:
    """
    Service worker per la consultazione offline: cache "man mano che si
    naviga" (nessuna lista di file da mantenere aggiornata a mano) delle
    pagine e risorse statiche già visitate, così restano consultabili
    anche senza connessione. Le SCRITTURE (POST) non vengono mai
    intercettate qui: quelle passano da apiFetch + la coda offline (vedi
    static/js/offline.js).

    Va servito dalla RADICE del sito (`/sw.js`), non da `/static/sw.js`:
    lo "scope" di un service worker è, di default, la cartella da cui
    viene servito — da `/static/` non potrebbe mai controllare il resto
    dell'app (`/viaggi/`, `/catalogo/`, ecc.).

    IMPORTANTE — limite intrinseco di questa strategia (bug segnalato,
    capito ma non completamente risolvibile): si può consultare offline
    SOLO ciò che è già stato aperto almeno una volta online. Una pagina
    MAI visitata non può comparire dal nulla. Due mitigazioni:
    1. Se manca in cache una pagina di NAVIGAZIONE (un link cliccato,
       non un file statico), mostriamo una pagina di spiegazione chiara
       invece di sostituire silenziosamente con la Home (che prima
       sembrava un link "rotto": l'indirizzo cambiava ma il contenuto
       restava quello della Home, molto confuso).
    2. Un pulsante esplicito "Prepara per l'uso offline" (mai
       automatico: un precaricamento silenzioso consumerebbe dati e
       batteria anche quando non serve) precarica tutte le pagine
       principali in un colpo solo — vedi `prepareOfflineCache` in
       static/js/app.js e l'endpoint `/api/pagine-offline`.
    """
    from flask import Response

    OFFLINE_FALLBACK_URL = "/offline-non-disponibile"

    @app.route(OFFLINE_FALLBACK_URL)
    def offline_fallback():
        from flask import render_template, g
        g.no_remember_page = True  # riaprendo l'app non si deve tornare qui (vedi base.html)
        return render_template("offline_fallback.html")

    @app.route("/sw.js")
    def service_worker():
        cache_name = f"valigia-v{app.config.get('APP_VERSION', '0')}"
        content = f"""
const CACHE_NAME = "{cache_name}";
const OFFLINE_URL = "{OFFLINE_FALLBACK_URL}";

self.addEventListener("install", (event) => {{
  self.skipWaiting();
  // La pagina di spiegazione offline va messa in cache SUBITO
  // all'installazione: deve essere disponibile anche se il resto non
  // è ancora stato visitato da nessuno.
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.add(OFFLINE_URL)).catch(() => {{}})
  );
}});

self.addEventListener("activate", (event) => {{
  event.waitUntil(
    caches.keys().then((names) =>
      Promise.all(
        names.filter((n) => n !== CACHE_NAME).map((n) => caches.delete(n))
      )
    ).then(() => self.clients.claim())
  );
}});

self.addEventListener("fetch", (event) => {{
  const req = event.request;
  // Mai intercettare le scritture: quelle passano da apiFetch (vedi
  // static/js/offline.js), non da qui.
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Le risposte JSON "vive" (token CSRF, statistiche aggiornate ogni
  // pochi secondi, elenco pagine) non vanno MAI servite dalla cache:
  // un token o un numero vecchi sono peggio di nessuna risposta.
  if (url.pathname.startsWith("/api/") || url.pathname.endsWith("/stats-live")) return;

  // File statici con la versione nell'indirizzo (?v=… o vendor/…-x.y.z):
  // non cambiano mai, quindi prima la copia sul telefono e la rete solo
  // se manca. Prima passavano dalla rete a ogni pagina, e dopo le 4 ore
  // di validità ognuno costava un viaggio fino al server (v3.26.1). Una
  // nuova versione dell'app cambia CACHE_NAME, e la cache vecchia sparisce.
  if (url.pathname.startsWith("/static/") && (url.searchParams.has("v") || url.pathname.includes("/vendor/"))) {{
    event.respondWith(
      caches.match(req).then((cached) => cached || fetch(req).then((res) => {{
        if (res && res.status === 200) {{
          const clone = res.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(req, clone));
        }}
        return res;
      }}))
    );
    return;
  }}

  event.respondWith(
    fetch(req)
      .then((res) => {{
        if (res && res.status === 200) {{
          const clone = res.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(req, clone));
        }}
        return res;
      }})
      .catch(() =>
        caches.match(req).then((cached) => {{
          if (cached) return cached;
          if (req.mode === "navigate") return caches.match(OFFLINE_URL);
          return Response.error();
        }})
      )
  );
}});
""".strip()
        return Response(content, mimetype="application/javascript")


def _register_request_timing(app: Flask) -> None:
    """
    Due cose per la velocità percepita (v3.26.1, segnalato: "ogni pagina
    arriva dopo circa un secondo").

    1. Misura: ogni risposta porta `Server-Timing` (millisecondi spesi dal
       server e numero di query), e una pagina più lenta di
       SLOW_REQUEST_MS finisce nel log come "Pagina lenta". Serve a capire
       quanta parte dell'attesa è del server e quanta della rete, senza
       dover indovinare: in produzione basta
       `docker compose logs | grep "Pagina lenta"`.
    2. File statici con la versione nell'indirizzo (`?v=…` o la cartella
       vendor/, con la versione nel nome): validi un anno. Prima valevano
       4 ore, poi a ogni pagina il telefono richiedeva al server stili,
       script e icone per sapere se erano cambiati.
    """
    import time
    from flask import g, request, has_request_context
    from sqlalchemy import event

    with app.app_context():
        @event.listens_for(db.engine, "before_cursor_execute")
        def _count_query(conn, cursor, statement, parameters, context, executemany):
            if has_request_context():
                g._valigia_queries = g.get("_valigia_queries", 0) + 1

    @app.before_request
    def _start_timer():
        g._valigia_started = time.perf_counter()

    @app.after_request
    def _timing_and_static_cache(response):
        if request.endpoint == "static":
            if "v" in request.args or "/vendor/" in request.path:
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return response
        started = g.get("_valigia_started")
        if started is None:
            return response
        ms = (time.perf_counter() - started) * 1000
        queries = g.get("_valigia_queries", 0)
        response.headers["Server-Timing"] = f'app;dur={ms:.0f}, db;desc="{queries} query"'
        if ms >= app.config.get("SLOW_REQUEST_MS", 500):
            app.logger.warning("Pagina lenta: %s %s %.0f ms (%d query)", request.method, request.path, ms, queries)
        return response


_HTML_INDENT = re.compile(r"<(pre|textarea|script|style)\b[\s\S]*?</\1\s*>|\n\s+", re.IGNORECASE)


def compact_html(html: str) -> str:
    """
    Toglie i rientri a inizio riga e le righe vuote dall'HTML (v3.28.0).
    I template sono indentati per essere leggibili, e nella pagina di un
    viaggio con un centinaio di oggetti quegli spazi erano più di un
    terzo dei byte che il telefono doveva leggere. Resta un a capo dove
    ce n'era uno, quindi il testo si vede identico (per l'HTML un a capo
    è uno spazio come gli altri). Intatti <pre>, <textarea> (le note
    scritte dall'utente), <script> e <style>.
    """
    return _HTML_INDENT.sub(lambda m: m.group(0) if m.group(1) else "\n", html)


def _register_html_compaction(app: Flask) -> None:
    from flask import request

    @app.after_request
    def _compact(response):
        if (
            response.mimetype == "text/html"
            and not response.direct_passthrough
            and not response.is_streamed
            and request.endpoint != "static"
        ):
            response.set_data(compact_html(response.get_data(as_text=True)))
        return response


def _init_database_with_lock(app: Flask) -> None:
    """
    Esegue create_all() + migrazioni + seed sotto un lock esclusivo a
    livello di file, così che con più worker gunicorn solo uno alla
    volta tocchi lo schema: gli altri aspettano il proprio turno e, a
    quel punto, trovano tutto già pronto (le operazioni sono idempotenti).
    """
    import fcntl
    from app.config import DATA_DIR

    lock_path = DATA_DIR / ".init.lock"
    with open(lock_path, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            db.create_all()

            from app.migrations import run_migrations
            run_migrations(app)

            _ensure_seed_data(app)
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def _never_touch_data_as_root() -> None:
    """
    Nel container l'app gira come utente `valigia` (vedi
    scripts/drop_privileges.py), ma un comando lanciato a mano —
    `docker compose exec valigia flask backup`, come dice il README —
    parte da root. Se toccasse il database da root, SQLite creerebbe i
    suoi file di servizio (-wal, -shm) di proprietà di root, e l'app
    vera non riuscirebbe più ad aprirli: sito giù per aver fatto un
    backup. Quindi: se siamo root e la cartella dei dati appartiene a un
    altro utente, si diventa quell'utente prima di fare qualunque cosa.
    Fuori da Docker (nessuno è root) non fa nulla.
    """
    import os

    if not hasattr(os, "getuid") or os.getuid() != 0:
        return
    from app.config import DATA_DIR

    try:
        owner = os.stat(DATA_DIR)
        if owner.st_uid == 0:
            return
        os.setgroups([owner.st_gid])
        os.setgid(owner.st_gid)
        os.setuid(owner.st_uid)
        os.environ["HOME"] = str(DATA_DIR)
    except OSError:
        pass  # non si riesce a cambiare utente: si prosegue com'era prima di questa versione


def _configure_sqlite_for_concurrency(app: Flask) -> None:
    """
    Attiva la modalità WAL e un busy_timeout ragionevole su OGNI nuova
    connessione SQLite aperta dal pool di SQLAlchemy. Va registrato prima
    di qualunque query (idealmente subito dopo db.init_app). Non ha
    effetto su database non-SQLite (es. se in futuro si passa a Postgres
    tramite DATABASE_URL).
    """
    if not app.config.get("SQLALCHEMY_DATABASE_URI", "").startswith("sqlite:"):
        return

    from sqlalchemy import event

    with app.app_context():
        @event.listens_for(db.engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

        # Controllo dei riferimenti tra tabelle (v3.23.0): in SQLite è
        # spento finché non lo si chiede, connessione per connessione.
        # Si imposta a ogni "checkout" (quando una connessione esce dal
        # pool, quindi sempre FUORI da una transazione: dentro, questo
        # PRAGMA viene ignorato in silenzio) e non una volta sola alla
        # connessione, perché deve poter restare SPENTO durante le
        # migrazioni — che ricostruiscono tabelle — e accendersi subito
        # dopo senza dover chiudere le connessioni (con il database in
        # memoria dei test, chiuderle vorrebbe dire perderlo).
        @event.listens_for(db.engine, "checkout")
        def _set_foreign_keys(dbapi_connection, connection_record, connection_proxy):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=" + ("ON" if app.config.get("SQLITE_FOREIGN_KEYS") else "OFF"))
            cursor.close()


def _enable_foreign_keys_if_safe(app: Flask) -> None:
    """
    Accende il controllo dei riferimenti tra tabelle SOLO se questo
    database è in ordine (vedi migrations.foreign_keys_blockers): acceso
    su un database con resti di vecchie versioni, bloccherebbe operazioni
    normali — es. eliminare un viaggio a cui punta ancora una riga di una
    tabella che l'app non usa più da anni. In quel caso resta spento,
    come è sempre stato, e il motivo finisce nel log.
    """
    app.config["SQLITE_FOREIGN_KEYS"] = False
    if not app.config.get("SQLALCHEMY_DATABASE_URI", "").startswith("sqlite:"):
        return
    if os.environ.get("VALIGIA_CONTROLLO_RIFERIMENTI", "1").strip().lower() in ("0", "false", "no"):
        app.logger.warning("Controllo dei riferimenti tra tabelle: spento (VALIGIA_CONTROLLO_RIFERIMENTI=0).")
        return

    from app.migrations import foreign_keys_blockers

    with db.engine.connect() as conn:
        blockers = foreign_keys_blockers(conn)
    if blockers:
        app.logger.warning(
            "Controllo dei riferimenti tra tabelle: NON attivato. Motivi: %s", "; ".join(blockers)
        )
        return
    app.config["SQLITE_FOREIGN_KEYS"] = True
    db.session.remove()  # la connessione usata fin qui era uscita dal pool col controllo spento


def _register_api_friendly_auth_errors(app: Flask) -> None:
    """
    Le chiamate fatte dal JavaScript (window.apiFetch) si aspettano
    SEMPRE una risposta JSON. Due casi rispondevano invece con una
    pagina HTML, che il JS poteva solo riportare come "Risposta del
    server non valida" — senza dire cosa fare:

      - token CSRF rifiutato (pagina aperta da prima di un nuovo
        accesso, cookie di sessione cambiato): ora `csrf: true`, e
        apiFetch ne chiede uno nuovo e ritenta da solo;
      - sessione scaduta: ora 401 con `auth: true`, e la coda delle
        modifiche offline (static/js/offline.js) sa di doverle
        CONSERVARE finché l'utente non rientra, invece di buttarle.

    Per le pagine normali (non /api/, non JSON) resta tutto com'è.
    """
    from flask import jsonify, redirect, request, url_for, flash
    from flask_wtf.csrf import CSRFError

    def _wants_json() -> bool:
        # Anche un modulo con file inviato da window.apiFetch (il pannello
        # (i) del viaggio, v3.32.0): non è JSON e non è sotto /api/, ma
        # chi lo manda legge solo JSON. apiFetch lo dice con Accept.
        accept = request.headers.get("Accept", "")
        return request.path.startswith("/api/") or request.is_json or accept.startswith("application/json")

    @app.errorhandler(CSRFError)
    def _csrf_error(error):
        if _wants_json():
            return jsonify({
                "ok": False, "csrf": True,
                "error": "Sessione da rinnovare: ricarica la pagina e riprova.",
            }), 400
        flash("La pagina era aperta da troppo tempo: riprova.", "error")
        return redirect(request.referrer and _safe(request.referrer) or url_for("dashboard.index"))

    def _safe(url):
        from app.access import safe_redirect_target
        return safe_redirect_target(url)

    @login_manager.unauthorized_handler
    def _unauthorized():
        if _wants_json():
            return jsonify({
                "ok": False, "auth": True,
                "error": "Sessione scaduta: accedi di nuovo.",
            }), 401
        flash(login_manager.login_message, login_manager.login_message_category)
        next_url = request.full_path.rstrip("?") if request.method == "GET" else None
        return redirect(url_for("auth.login", next=next_url))


def _register_freeze_guard(app: Flask) -> None:
    """
    All'inizio di ogni richiesta, congela i viaggi la cui data di
    ritorno è passata (vedi app/utils.py::freeze_due_trips e
    models.py::Trip.frozen_at). Farlo QUI, prima di eseguire la route,
    è ciò che rende affidabile l'istantanea: qualunque modifica al
    catalogo (rinomina, eliminazione, spostamento di categoria) arriva
    per forza tramite una richiesta, e a quel punto il viaggio concluso
    ha già la sua copia. Una sola query leggera quando non c'è nulla da
    fare; un errore qui non deve mai impedire di usare l'app.
    """
    from flask import request

    @app.before_request
    def _freeze_concluded_trips():
        if request.endpoint in (None, "static", "service_worker", "offline_fallback"):
            return None
        try:
            from app.utils import freeze_due_trips
            freeze_due_trips()
        except Exception:
            db.session.rollback()
            app.logger.exception("Congelamento dei viaggi conclusi non riuscito.")
        return None


def _register_password_change_guard(app: Flask) -> None:
    """
    Finché un utente non ha cambiato la password iniziale, ogni pagina
    diversa da "cambia password" / "logout" / file statici viene rediretta
    lì. Impedisce di girare per l'app lasciando credenziali temporanee attive.
    """
    from flask import redirect, url_for, request
    from flask_login import current_user

    ALLOWED_ENDPOINTS = {"auth.change_password", "auth.logout", "static", "api.csrf_token"}

    @app.before_request
    def _force_password_change():
        if not current_user.is_authenticated:
            return None
        if not current_user.must_change_password:
            return None
        if request.endpoint in ALLOWED_ENDPOINTS:
            return None
        return redirect(url_for("auth.change_password"))


def _register_template_helpers(app: Flask) -> None:
    """Filtri Jinja e variabili globali (date/numeri in stile italiano, ecc.)."""

    MESI_IT = [
        "", "gen", "feb", "mar", "apr", "mag", "giu",
        "lug", "ago", "set", "ott", "nov", "dic",
    ]

    @app.template_filter("data_it")
    def data_it(value):
        """Formatta una data come '12 ott 2026'."""
        if value is None:
            return ""
        return f"{value.day} {MESI_IT[value.month]} {value.year}"

    @app.template_filter("data_it_estesa")
    def data_it_estesa(value):
        """Formatta una data come 'Lunedì 12 Ottobre 2026' (usata in intestazioni)."""
        GIORNI_IT = ["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"]
        MESI_ESTESI = [
            "", "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
            "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre",
        ]
        if value is None:
            return ""
        return f"{GIORNI_IT[value.weekday()]} {value.day} {MESI_ESTESI[value.month]} {value.year}"

    @app.template_filter("status_color")
    def status_color(status):
        """
        Nome del colore (usato come modificatore di classe
        `status-pill--<colore>`, es. `status-pill--azzurro`) per uno
        stato di TripItem — un'unica mappatura condivisa, per non
        duplicare/disallineare la stessa catena di if/else in più
        template (bug reale prevenuto: "da_indossare" era stato
        aggiunto in un punto e dimenticato in un altro).
        """
        return {
            "conservato": "verde",
            "da_indossare": "azzurro",
            "da_comprare": "rosso",
            "da_preparare": "giallo",
            "non_necessario": "grigio",
        }.get(status, "grigio")

    @app.template_filter("numero_it")
    def numero_it(value, decimali=1):
        """
        Formatta un numero secondo la convenzione italiana: punto per le
        migliaia, virgola per i decimali (es. 1500.2 -> "1.500,2"). Usato
        per pesi e capacità. Se il valore è None restituisce una lineetta.
        """
        if value is None:
            return "—"
        from app.utils import format_number_it
        return format_number_it(value, decimals=decimali)

    @app.template_test("lucide_icon_name")
    def is_lucide_icon_name(value):
        """
        Distingue un nome icona Lucide/Lucide-lab (es. "shirt",
        "shorts-boxer": solo lettere minuscole, cifre e trattini) da
        un'emoji o altro testo libero digitato nello stesso campo
        "Icona" di un oggetto (vedi Item.icon) — le due cose vanno
        renderizzate in modo diverso: la prima come `<i data-lucide=...>`
        (sostituita da lucide.createIcons() con l'SVG corrispondente),
        la seconda come testo/emoji letterale (data-lucide su un valore
        non riconosciuto non produce nulla). Non verifica che l'icona
        ESISTA davvero nel set — solo che la SUA FORMA sia quella di un
        nome icona: un nome inventato ma "sembra un nome" (es.
        "zzz-inesistente") semplicemente non produce nessuna icona,
        stesso comportamento di un nome sbagliato per una categoria.
        """
        import re
        return bool(value) and bool(re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", value))

    @app.template_filter("get_variant_modal_data")
    def get_variant_modal_data(variant, trip_item, trip_luggage_id):
        """
        Un dizionario con tutto il necessario alla finestra di scelta del
        modello (vedi static/js/dashboard.js::initVariantModal) per UN
        modello, IN UNA valigia specifica — calcolato una volta sola al
        render della pagina, così aprire la finestra non richiede
        nessuna richiesta al server.
        """
        from flask import url_for

        return {
            "id": variant.id,
            "description": variant.description,
            "weight_grams": variant.weight_grams,
            "owned_qty": variant.owned_qty,
            "qty_here": trip_item.qty_for_variant_in_luggage(variant.id, trip_luggage_id),
            "qty_elsewhere": trip_item.qty_for_variant(variant.id) - trip_item.qty_for_variant_in_luggage(variant.id, trip_luggage_id),
            # Aggiunto per il bug "anteprima foto assente per gli oggetti coi
            # modelli": la finestra di scelta modello (dashboard.js::buildRow)
            # non riceveva alcuna informazione sulla foto, quindi non poteva
            # mostrarne una nemmeno quando il modello ne aveva una caricata.
            "has_photo": variant.has_photo,
            "photo_url": variant.photo_src(mini=False) if variant.has_photo else None,
            "photo_thumb_url": variant.photo_src() if variant.has_photo else None,
        }

    @app.template_global()
    def trip_spesa_count(trip):
        """Il numero sulla scheda "Spesa" della barra di un viaggio, nelle pagine diverse dal workspace (vedi trips/_trip_nav.html)."""
        from flask_login import current_user
        from app.utils import shopping_badge_counts
        return shopping_badge_counts(current_user, trip).get("spesa_viaggio", 0)

    @app.context_processor
    def inject_globals():
        return {
            "app_name": app.config.get("APP_NAME", "Valigia"),
            "app_version": app.config.get("APP_VERSION", "?"),
            "oggi": date.today(),
            "anno_corrente": datetime.utcnow().year,
            "password_min_length": app.config.get("PASSWORD_MIN_LENGTH", 8),
        }

    @app.context_processor
    def inject_nav_context():
        """
        Rende disponibile in TUTTI i template il numero totale di oggetti
        "da comprare" su tutti i viaggi accessibili all'utente corrente,
        per il pallino rosso sul link "Lista della spesa" nella barra di
        navigazione (che ora porta all'elenco aggregato di tutti i viaggi,
        non più a un singolo "viaggio corrente" in sessione).
        """
        from flask_login import current_user

        if not current_user.is_authenticated:
            return {}

        from app.utils import accessible_trips_query, shopping_badge_counts

        trips = accessible_trips_query(current_user).all()
        if not trips:
            return {"nav_shopping_count": 0, "nav_nearest_trip": None}

        # Stessa identica regola usata dagli aggiornamenti via JS (vedi
        # shopping_badge_counts): il pallino non deve cambiare numero da
        # solo pochi secondi dopo il caricamento della pagina.
        count = shopping_badge_counts(current_user)["spesa_totale"]

        # Il viaggio più vicino alla partenza (non ancora concluso), per
        # il collegamento diretto nel menu in alto.
        upcoming = sorted((t for t in trips if not t.is_past), key=lambda t: t.start_date)
        nearest_trip = upcoming[0] if upcoming else None

        return {"nav_shopping_count": count, "nav_nearest_trip": nearest_trip}


def _register_error_handlers(app: Flask) -> None:
    from flask import render_template, g

    # g.no_remember_page: una pagina di errore non va ricordata come
    # "ultima pagina" da cui far ripartire l'app (vedi base.html, v3.27.0).
    @app.errorhandler(404)
    def not_found(e):
        g.no_remember_page = True
        return render_template("errors/404.html"), 404

    @app.errorhandler(403)
    def forbidden(e):
        g.no_remember_page = True
        return render_template("errors/403.html"), 403

    @app.errorhandler(500)
    def server_error(e):
        db.session.rollback()
        g.no_remember_page = True
        return render_template("errors/500.html"), 500


def _ensure_seed_data(app: Flask) -> None:
    """
    Popola il database al primissimo avvio con l'utente amministratore di
    default (credenziali da config/.env) e il suo catalogo personale
    (valigie di partenza + import del catalogo di base). L'operazione è
    idempotente: se esiste già almeno un utente non fa nulla.
    """
    from app.models import User, UserRole
    from app.utils import provision_new_user_defaults

    if User.query.count() == 0:
        admin = User(
            username=app.config["ADMIN_USERNAME"],
            role=UserRole.ADMIN,
            must_change_password=True,
        )
        admin.set_password(app.config["ADMIN_PASSWORD"])
        db.session.add(admin)
        db.session.commit()

        provision_new_user_defaults(admin)
