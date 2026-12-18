"""
users/routes.py
================
Gestione utenti. La creazione, l'attivazione/disattivazione e il reset
password restano riservate all'amministratore. La modifica di nome
completo e nickname è invece raggiungibile sia dall'amministratore (per
qualunque utente, se stesso incluso) sia da ciascun utente per il
proprio profilo (link "Profilo" nel menu utente).
"""

from flask import Blueprint, render_template, redirect, url_for, flash, request, abort, current_app
from flask_login import login_required, current_user

from app.extensions import db
from app.models import User, UserRole
from app.forms import NewUserForm, EditUserForm, ChangePasswordForm
from app.access import admin_required
from app.utils import provision_new_user_defaults

users_bp = Blueprint("users", __name__, url_prefix="/utenti", template_folder="../templates/users")


@users_bp.route("/")
@login_required
@admin_required
def list_users():
    all_users = User.query.order_by(User.created_at).all()
    return render_template("users/list.html", users=all_users)


@users_bp.route("/nuovo", methods=["GET", "POST"])
@login_required
@admin_required
def new_user():
    form = NewUserForm()
    if form.validate_on_submit():
        username = form.username.data.strip()
        if User.query.filter_by(username=username).first():
            flash(f'Esiste già un utente "{username}".', "error")
        else:
            user = User(
                username=username,
                full_name=(form.full_name.data or "").strip(),
                role=form.role.data,
                must_change_password=True,
            )
            user.set_password(form.password.data)
            db.session.add(user)
            db.session.commit()

            provision_new_user_defaults(user)

            flash(
                f'Utente "{username}" creato con il proprio catalogo personale '
                "(precaricato dal catalogo di base). Comunicagli le credenziali: "
                "dovrà cambiare la password al primo accesso.",
                "success",
            )
            return redirect(url_for("users.list_users"))

    return render_template("users/form.html", form=form)


@users_bp.route("/<int:user_id>/modifica", methods=["GET", "POST"])
@login_required
def edit_user(user_id):
    """Modifica nome completo e nickname: consentita all'admin per chiunque, o a chiunque per sé stesso."""
    if user_id != current_user.id and not current_user.is_admin:
        abort(403)

    user = User.query.get_or_404(user_id)
    form = EditUserForm(obj=user)

    if form.validate_on_submit():
        new_username = form.username.data.strip()
        clash = User.query.filter(User.username == new_username, User.id != user.id).first()
        if clash:
            flash(f'Esiste già un utente "{new_username}".', "error")
        else:
            user.username = new_username
            user.full_name = (form.full_name.data or "").strip()
            db.session.commit()
            flash("Profilo aggiornato.", "success")
            return redirect(url_for("users.edit_user", user_id=user.id))

    # Per sé stessi la pagina è "Il tuo account": c'è anche il cambio
    # password, che si invia a auth.change_password.
    is_self = user.id == current_user.id
    return render_template(
        "users/edit.html", form=form, edited_user=user, is_self=is_self,
        pw_form=ChangePasswordForm() if is_self else None,
    )


@users_bp.route("/<int:user_id>/attiva-disattiva", methods=["POST"])
@login_required
@admin_required
def toggle_active(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash("Non puoi disattivare te stesso.", "error")
        return redirect(url_for("users.edit_user", user_id=user.id))

    user.active = not user.active
    db.session.commit()
    flash(f'Utente "{user.username}" {"riattivato" if user.active else "disattivato"}.', "success")
    return redirect(url_for("users.edit_user", user_id=user.id))


@users_bp.route("/<int:user_id>/disattiva-due-passaggi", methods=["POST"])
@login_required
@admin_required
def reset_two_factor(user_id):
    """Per chi ha perso il telefono E i codici di riserva: l'amministratore spegne la verifica, l'utente la riattiverà."""
    user = User.query.get_or_404(user_id)
    user.disable_two_factor()
    db.session.commit()
    flash(f'Verifica in due passaggi disattivata per "{user.username}".', "success")
    return redirect(url_for("users.edit_user", user_id=user.id))


@users_bp.route("/<int:user_id>/reset-password", methods=["POST"])
@login_required
@admin_required
def reset_password(user_id):
    user = User.query.get_or_404(user_id)
    new_password = request.form.get("new_password", "").strip()
    min_length = current_app.config["PASSWORD_MIN_LENGTH"]
    if len(new_password) < min_length:
        flash(f"La nuova password deve avere almeno {min_length} caratteri.", "error")
        return redirect(url_for("users.edit_user", user_id=user.id))

    user.set_password(new_password)
    user.must_change_password = True
    # Sblocca anche un eventuale blocco per troppi tentativi falliti:
    # è il modo in cui l'amministratore rimette in pista chi è rimasto fuori.
    user.failed_login_count = 0
    user.last_failed_login_at = None
    db.session.commit()
    flash(f'Password di "{user.username}" reimpostata: dovrà cambiarla al prossimo accesso.', "success")
    return redirect(url_for("users.edit_user", user_id=user.id))
