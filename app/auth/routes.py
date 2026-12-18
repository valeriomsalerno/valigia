"""
auth/routes.py
===============
Login, logout e cambio password.

Ogni utente ha le proprie credenziali; il primo admin viene creato al
primissimo avvio (vedi app/__init__.py::_ensure_seed_data). Al primo
accesso (o dopo un reset da parte dell'amministratore) l'utente viene
obbligato a cambiare la password prima di poter usare il resto della
piattaforma (flag `must_change_password`).
"""

import time
from datetime import datetime

from flask import Blueprint, render_template, redirect, url_for, flash, request, session, current_app
from flask_login import login_user, logout_user, login_required, current_user

from app.access import safe_redirect_target
from app.extensions import db
from app.forms import LoginForm, ChangePasswordForm, SecondStepForm

auth_bp = Blueprint("auth", __name__, template_folder="../templates/auth")


# Verifica in due passaggi: quanto tempo si ha, dopo la password giusta,
# per inserire il codice prima di dover ricominciare.
SECOND_STEP_MAX_SECONDS = 10 * 60
_PENDING_KEYS = ("2fa_user_id", "2fa_started", "2fa_next")


def _lock_message(locked_seconds: int) -> str:
    minutes = -(-locked_seconds // 60)
    attesa = "1 minuto" if minutes <= 1 else f"{minutes} minuti"
    return f"Troppi tentativi di accesso falliti. Riprova tra {attesa}."


def _register_failure(user) -> None:
    user.failed_login_count = (user.failed_login_count or 0) + 1
    user.last_failed_login_at = datetime.utcnow()
    db.session.commit()


def _complete_login(user, next_url):
    """Ultimo passo comune ai due percorsi di accesso (solo password, oppure password + codice)."""
    if user.failed_login_count:
        user.failed_login_count = 0
        user.last_failed_login_at = None
    db.session.commit()
    # Sessione sempre "lunga" (vedi PERMANENT_SESSION_LIFETIME in
    # config.py), a prescindere dalla spunta "ricordami": è un'app
    # ad uso familiare/domestico, non serve dover rifare il login
    # di continuo.
    login_user(user, remember=True)
    session.permanent = True
    if user.must_change_password:
        flash("Per sicurezza, imposta subito una nuova password.", "info")
        return redirect(url_for("auth.change_password"))
    # `next` arriva dall'indirizzo, quindi da chiunque abbia
    # costruito il link: si segue solo se porta dentro l'app.
    return redirect(safe_redirect_target(next_url) or url_for("dashboard.index"))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    form = LoginForm()
    if form.validate_on_submit():
        from app.models import User  # import locale per evitare cicli

        user = User.query.filter_by(username=form.username.data.strip()).first()
        locked_seconds = user.login_locked_seconds() if user else 0
        if locked_seconds > 0:
            # Troppi errori di fila su questo utente: si aspetta, e nel
            # frattempo non si prova nemmeno la password (altrimenti il
            # blocco non rallenterebbe chi sta tirando a indovinare).
            flash(_lock_message(locked_seconds), "error")
            return render_template("auth/login.html", form=form)

        if user and not user.active:
            flash("Questo utente è stato disattivato. Contatta l'amministratore.", "error")
        elif user and user.check_password(form.password.data):
            if user.totp_enabled:
                # Password giusta, ma NON si è ancora dentro: l'accesso
                # vero (login_user) avviene solo dopo il codice. Fino ad
                # allora la sessione ricorda soltanto "chi sta provando
                # a entrare". Il conteggio degli errori non si azzera
                # qui: i codici sbagliati devono continuare a contare.
                session["2fa_user_id"] = user.id
                session["2fa_started"] = int(time.time())
                session["2fa_next"] = request.args.get("next") or ""
                return redirect(url_for("auth.login_second_step"))
            return _complete_login(user, request.args.get("next"))
        else:
            if user:
                _register_failure(user)
            flash("Utente o password non corretti.", "error")

    return render_template("auth/login.html", form=form)


@auth_bp.route("/login/codice", methods=["GET", "POST"])
def login_second_step():
    """Secondo passaggio dell'accesso: il codice dell'app di autenticazione, o un codice di riserva."""
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    from app.models import User

    user_id, started = session.get("2fa_user_id"), session.get("2fa_started", 0)
    user = db.session.get(User, user_id) if user_id else None
    expired = time.time() - started > SECOND_STEP_MAX_SECONDS
    if user is None or expired or not user.active or not user.totp_enabled:
        for key in _PENDING_KEYS:
            session.pop(key, None)
        if user is not None and expired:
            flash("È passato troppo tempo: inserisci di nuovo utente e password.", "info")
        return redirect(url_for("auth.login"))

    form = SecondStepForm()
    if form.validate_on_submit():
        locked_seconds = user.login_locked_seconds()
        if locked_seconds > 0:
            flash(_lock_message(locked_seconds), "error")
            return render_template("auth/login_code.html", form=form)

        used = user.verify_second_factor(form.code.data)
        if used is None:
            _register_failure(user)
            flash("Codice non corretto.", "error")
            return render_template("auth/login_code.html", form=form)

        next_url = session.get("2fa_next") or None
        for key in _PENDING_KEYS:
            session.pop(key, None)
        if used == "riserva":
            flash(
                f"Hai usato un codice di riserva: te ne restano {user.recovery_codes_left}. "
                "Se non hai più il telefono, disattiva e riattiva la verifica in due passaggi dalle Impostazioni.",
                "info",
            )
        return _complete_login(user, next_url)

    return render_template("auth/login_code.html", form=form)


@auth_bp.route("/account/due-passaggi", methods=["GET", "POST"])
@login_required
def two_factor():
    """
    Pagina personale della verifica in due passaggi: attivarla (codice
    QR + codice di conferma), rigenerare i codici di riserva,
    disattivarla. Ogni modifica richiede la password attuale: chi trova
    il computer sbloccato non deve poterla spegnere.
    """
    from app import totp

    action = request.form.get("action", "") if request.method == "POST" else ""
    recovery_codes = None

    if action and action != "annulla" and not current_user.check_password(request.form.get("password", "")):
        flash("La password non è corretta.", "error")
        action = ""

    if action == "prepara" and not current_user.totp_enabled:
        # La chiave nuova resta nella sessione finché non viene
        # confermata con un codice: se si abbandona a metà, l'account
        # non resta con una verifica attiva che nessuna app sa soddisfare.
        session["2fa_setup_secret"] = totp.generate_secret()
    elif action == "annulla":
        session.pop("2fa_setup_secret", None)
    elif action == "attiva" and not current_user.totp_enabled:
        secret = session.get("2fa_setup_secret")
        counter = totp.verify(secret, request.form.get("code", "")) if secret else None
        if counter is None:
            flash("Codice non corretto: controlla che l'ora del telefono sia giusta e riprova con il codice attuale.", "error")
        else:
            recovery_codes = current_user.enable_two_factor(secret, counter)
            db.session.commit()
            session.pop("2fa_setup_secret", None)
            flash("Verifica in due passaggi attivata.", "success")
    elif action == "rigenera" and current_user.totp_enabled:
        recovery_codes = current_user.new_recovery_codes()
        db.session.commit()
        flash("Nuovi codici di riserva creati: quelli di prima non valgono più.", "success")
    elif action == "disattiva" and current_user.totp_enabled:
        current_user.disable_two_factor()
        db.session.commit()
        flash("Verifica in due passaggi disattivata.", "success")

    setup_secret = None if current_user.totp_enabled else session.get("2fa_setup_secret")
    setup = None
    if setup_secret:
        uri = totp.provisioning_uri(setup_secret, current_user.username, current_app.config.get("APP_NAME", "Valigia"))
        setup = {"qr_svg": totp.qr_svg(uri), "secret": totp.format_secret(setup_secret)}
    return render_template("auth/two_factor.html", setup=setup, recovery_codes=recovery_codes)


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    # Solo POST (con token CSRF): un semplice link o un'immagine su
    # un'altra pagina non possono più far uscire l'utente a sua insaputa.
    # Le pagine salvate per l'uso offline vengono svuotate dal browser
    # PRIMA dell'invio (vedi static/js/app.js::initLogout), così su un
    # dispositivo condiviso non restano consultabili da chi entra dopo.
    logout_user()
    flash("Hai effettuato il logout.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/account/password", methods=["GET", "POST"])
@login_required
def change_password():
    form = ChangePasswordForm()
    if form.validate_on_submit():
        if not current_user.check_password(form.current_password.data):
            flash("La password attuale non è corretta.", "error")
        elif form.new_password.data == form.current_password.data:
            # Senza questo controllo, il cambio "obbligato" al primo
            # accesso si superava reinserendo la password provvisoria.
            flash("La nuova password deve essere diversa da quella attuale.", "error")
        else:
            was_forced = current_user.must_change_password
            current_user.set_password(form.new_password.data)
            current_user.must_change_password = False
            db.session.commit()
            flash("Password aggiornata con successo.", "success")
            # Dal cambio obbligato al primo accesso si entra nell'app; da
            # "Il tuo account" si torna lì.
            if was_forced:
                return redirect(url_for("dashboard.index"))
            return redirect(url_for("users.edit_user", user_id=current_user.id, _anchor="password"))

    # Se l'utente è obbligato al cambio password, glielo ricordiamo in UI
    forced = current_user.must_change_password
    return render_template("auth/change_password.html", form=form, forced=forced)
