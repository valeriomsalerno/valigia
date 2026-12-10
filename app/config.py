"""
config.py
=========
Configurazione centralizzata dell'applicazione "Valigia".

Tutti i valori "sensibili" o dipendenti dall'ambiente (chiave segreta,
percorso del database, credenziali iniziali dell'admin) vengono letti da
variabili d'ambiente, con dei valori di default sensati per lo sviluppo
locale. In produzione (Docker) questi valori vanno impostati tramite il
file `.env` (vedi `.env.example`).
"""

import os
from datetime import timedelta
from pathlib import Path

# Cartella radice del progetto (un livello sopra la cartella app/)
BASE_DIR = Path(__file__).resolve().parent.parent

# Cartella dove viene salvato il database SQLite e altri dati persistenti.
# In Docker questa cartella viene montata come volume, così i dati
# sopravvivono ai riavvii/aggiornamenti del container.
DATA_DIR = Path(os.environ.get("VALIGIA_DATA_DIR", BASE_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)


# Valori di SECRET_KEY che NON sono segreti: il ripiego storico scritto
# in questo file e il segnaposto di .env.example sono entrambi pubblici
# su GitHub. Chi li conosce può firmarsi da solo un cookie di sessione
# valido per qualunque utente. Vedi resolve_secret_key() qui sotto.
INSECURE_SECRET_KEYS = {
    "",
    "dev-chiave-non-sicura-cambiami",
    "cambia-questa-chiave-con-una-stringa-lunga-e-casuale",
}


def resolve_secret_key(configured: str | None) -> str:
    """
    Restituisce la chiave da usare davvero. Se quella configurata è
    assente o è uno dei valori pubblici qui sopra, ne genera una casuale
    e la conserva in DATA_DIR/.secret_key (cartella dati persistente:
    sopravvive ai riavvii e agli aggiornamenti dell'immagine, quindi le
    sessioni non si azzerano ad ogni avvio). Scelta al posto di un
    errore all'avvio: un'installazione già in uso col segnaposto diventa
    sicura da sola al primo aggiornamento, senza restare spenta — l'unico
    effetto visibile è che tutti devono rifare l'accesso una volta.
    """
    import secrets

    if configured and configured not in INSECURE_SECRET_KEYS:
        return configured

    key_file = DATA_DIR / ".secret_key"
    try:
        saved = key_file.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    except OSError:
        pass

    generated = secrets.token_hex(32)
    try:
        # "x": fallisce se nel frattempo un altro worker l'ha già creato
        # (gunicorn ne avvia più d'uno): in quel caso si rilegge il suo,
        # così tutti i processi firmano con la STESSA chiave.
        with open(key_file, "x", encoding="utf-8") as f:
            f.write(generated)
        os.chmod(key_file, 0o600)
        return generated
    except FileExistsError:
        return key_file.read_text(encoding="utf-8").strip() or generated
    except OSError:
        return generated  # cartella dati non scrivibile: chiave valida solo per questo processo


class Config:
    """Configurazione base, condivisa da tutti gli ambienti."""

    # Chiave usata da Flask per firmare i cookie di sessione e i token CSRF.
    # Impostala nel file .env; se manca (o è rimasto il segnaposto di
    # esempio) create_app() ne usa una generata e salvata nella cartella
    # dati — vedi resolve_secret_key() qui sopra.
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-chiave-non-sicura-cambiami")

    # Percorso del database SQLite (di default dentro la cartella data/).
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL", f"sqlite:///{DATA_DIR / 'valigia.db'}"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Credenziali dell'utente amministratore creato al primo avvio.
    # Vengono usate SOLO se nel database non esiste ancora nessun utente.
    ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin")

    # Ricerca delle foto degli oggetti (v3.28.0, vedi app/photo_fetch.py):
    # facoltativa, con questa chiave si cercano anche le foto dei
    # prodotti tramite Brave Search. Senza, solo servizi gratuiti.
    BRAVE_SEARCH_API_KEY = os.environ.get("VALIGIA_BRAVE_API_KEY", "").strip() or None

    # Numero di "cambi extra" di default per gli oggetti con regola
    # "per giorno" (es. mutande/calzini): giorni_viaggio + questo valore.
    DEFAULT_PER_DAY_EXTRA = 1

    # Durata della sessione: app ad uso familiare/domestico, non serve
    # dover rifare il login di continuo (bug reale corretto: la chiave
    # usata prima, REMEMBER_COOKIE_DURATION_DAYS, non è quella che
    # Flask-Login legge davvero — non aveva mai avuto alcun effetto; la
    # sessione "normale", senza permanent=True, dura solo finché il
    # browser non la scarta, il che su iOS può succedere in fretta).
    # Login sempre "ricordato": vedi auth/routes.py::login.
    REMEMBER_COOKIE_DURATION = timedelta(days=180)
    PERMANENT_SESSION_LIFETIME = timedelta(days=180)

    # Il token CSRF vale quanto la sessione, non un'ora (il default di
    # Flask-WTF). Con il default, una pagina rimasta aperta più di un'ora
    # — caso normale per l'app installata sul telefono, e CERTO per le
    # pagine consultate offline in volo — rifiutava ogni salvataggio, e
    # le modifiche fatte offline andavano perse alla sincronizzazione
    # (bug reale). Il token resta comunque legato alla sessione
    # dell'utente: non è meno sicuro, è solo senza scadenza propria.
    WTF_CSRF_TIME_LIMIT = None

    # I cookie non partono con richieste generate da altri siti (difesa
    # in più oltre al token CSRF). "Lax" lascia funzionare i normali link
    # verso l'app (es. aprirla da un segnalibro o da un messaggio).
    SESSION_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_HTTPONLY = True

    # Tetto alla dimensione di QUALUNQUE richiesta (foto, copertine,
    # ripristino di un backup): oltre, Flask risponde 413 senza nemmeno
    # leggerla. I limiti più stretti per singola foto restano nelle route.
    MAX_CONTENT_LENGTH = 512 * 1024 * 1024

    # Lunghezza minima di una password NUOVA (creazione utente, cambio,
    # reimpostazione). Le password già esistenti continuano a funzionare.
    PASSWORD_MIN_LENGTH = 8

    # Nome del cookie di sessione (personalizzato per evitare conflitti se
    # sulla stessa macchina girano altre app Flask dietro Cloudflare Tunnel)
    SESSION_COOKIE_NAME = "valigia_session"

    # Applicazione installabile su iOS/iPadOS come Web App (PWA-like)
    APP_NAME = "Valigia"

    # Versione corrente, mostrata in fondo a ogni pagina e nella pagina di
    # login: serve a verificare a colpo d'occhio, da browser, se il
    # container in esecuzione è stato davvero aggiornato all'ultima build
    # (senza dover controllare log o entrare in SSH). Va aggiornata ad
    # ogni release insieme a CHANGELOG.md — vedi CONTEXT.md, sezione 9.
    APP_VERSION = "3.28.1"


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False
    # Dietro Cloudflare Tunnel il traffico è HTTPS end-to-end fino al
    # container solo se configurato: per sicurezza lasciamo i cookie
    # "Secure" disattivabili tramite variabile d'ambiente, dato che il
    # tunnel Cloudflare termina normalmente il TLS lui stesso.
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE


class TestingConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False


# Mappa usata da create_app() per scegliere la configurazione in base a
# FLASK_ENV / VALIGIA_ENV
config_by_name = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}
