"""
cli.py
======
Comandi da riga di comando aggiuntivi, disponibili con `flask <comando>`
dentro il container (o nel virtualenv locale).

    flask reset-admin-password <nuova_password>
        Reimposta la password del primo utente amministratore trovato.

    flask disattiva-due-passaggi <utente>
        Spegne la verifica in due passaggi di un utente che ha perso
        telefono e codici di riserva.

    flask backup [--cartella DIR] [--conserva N]
        Crea un backup COMPLETO (.zip: database + foto + copertine) —
        pensato per essere lanciato da cron, vedi README.

    flask import-notion <percorso_csv> --user-id N [--trip-id M]
        Importa il CSV nel catalogo dell'utente indicato (obbligatorio,
        dato che ogni utente ha un catalogo separato), opzionalmente
        popolando anche un viaggio specifico.
"""

import click
from flask import Flask


def register_cli(app: Flask) -> None:

    @app.cli.command("reset-admin-password")
    @click.argument("new_password")
    def reset_admin_password(new_password):
        """Reimposta la password del primo utente amministratore."""
        from app.extensions import db
        from app.models import User, UserRole

        admin = User.query.filter_by(role=UserRole.ADMIN).order_by(User.id).first()
        if admin is None:
            click.echo("Nessun amministratore trovato: avvia l'app almeno una volta prima.")
            return
        admin.set_password(new_password)
        admin.must_change_password = True
        admin.failed_login_count = 0
        admin.last_failed_login_at = None
        # È il comando di chi è rimasto chiuso fuori: deve bastare da solo
        # a rientrare, anche se il telefono con i codici non c'è più.
        had_two_factor = admin.totp_enabled
        admin.disable_two_factor()
        db.session.commit()
        click.echo(f'Password di "{admin.username}" reimpostata. Al prossimo login verrà richiesto il cambio.')
        if had_two_factor:
            click.echo("La verifica in due passaggi è stata disattivata: riattivala dalle Impostazioni.")

    @app.cli.command("disattiva-due-passaggi")
    @click.argument("username")
    def disable_two_factor(username):
        """Disattiva la verifica in due passaggi di un utente (telefono e codici di riserva persi)."""
        from app.extensions import db
        from app.models import User

        user = User.query.filter_by(username=username).first()
        if user is None:
            raise click.ClickException(f'Nessun utente "{username}".')
        user.disable_two_factor()
        user.failed_login_count = 0
        user.last_failed_login_at = None
        db.session.commit()
        click.echo(f'Verifica in due passaggi disattivata per "{user.username}".')

    @app.cli.command("import-notion")
    @click.argument("csv_path")
    @click.option("--user-id", type=int, required=True, help="ID dell'utente nel cui catalogo importare.")
    @click.option("--trip-id", type=int, default=None, help="ID del viaggio da popolare con le quantità.")
    def import_notion(csv_path, user_id, trip_id):
        """Importa oggetti (e opzionalmente un viaggio) dal CSV esportato da Notion."""
        from app.models import Trip, User
        from app.importer import import_notion_csv

        owner = User.query.get(user_id)
        if owner is None:
            click.echo(f"Nessun utente con id {user_id}.")
            return

        target_trip = None
        if trip_id is not None:
            target_trip = Trip.query.get(trip_id)
            if target_trip is None or target_trip.owner_id != owner.id:
                click.echo(f"Nessun viaggio con id {trip_id} di proprietà dell'utente {owner.username}.")
                return

        summary = import_notion_csv(csv_path, owner=owner, target_trip=target_trip)

        click.echo(f"--- Importazione completata per {owner.username} ---")
        click.echo(f"Categorie create:       {summary.categories_created}")
        click.echo(f"Oggetti creati:         {summary.items_created}")
        click.echo(f"Oggetti già esistenti:  {summary.items_matched}")
        click.echo(f"Righe saltate (vuote):  {summary.rows_skipped}")
        if target_trip:
            click.echo(f"Righe viaggio scritte:  {summary.trip_items_written}")
        for w in summary.warnings:
            click.echo(f"ATTENZIONE: {w}")

    @app.cli.command("backup")
    @click.option(
        "--cartella", "target_dir", type=click.Path(file_okay=False), default=None,
        help="Dove scrivere il file (predefinito: data/backups/).",
    )
    @click.option(
        "--conserva", "keep", type=click.IntRange(min=1), default=None,
        help="Tiene solo gli N backup programmati più recenti in quella cartella. Senza questa opzione non viene mai cancellato nulla.",
    )
    def backup(target_dir, keep):
        """Crea un backup completo (.zip): database, foto degli oggetti, copertine, catalogo di base."""
        from pathlib import Path

        from app.backup.archive import create_backup_file
        from app.config import DATA_DIR
        from app.utils import db_file_path

        db_path = db_file_path()
        if db_path is None or not db_path.exists():
            raise click.ClickException("Nessun database su file in questo ambiente.")

        destination = Path(target_dir) if target_dir else db_path.parent / "backups"
        created = create_backup_file(destination, db_path, DATA_DIR, app.config.get("APP_VERSION", ""))
        click.echo(f"Backup creato: {created} ({created.stat().st_size / (1024 * 1024):.1f} MB)")

        if keep is not None:
            # Solo i file creati da QUESTO comando (valigia-backup-*.zip):
            # le copie di sicurezza automatiche non vengono mai toccate.
            scheduled = sorted(destination.glob("valigia-backup-*.zip"), key=lambda f: f.name, reverse=True)
            for old in scheduled[keep:]:
                old.unlink()
                click.echo(f"Rimosso backup più vecchio: {old.name}")

    @app.cli.command("list-users")
    def list_users():
        """Elenca gli utenti esistenti (utile per trovare l'--user-id da usare)."""
        from app.models import User

        for u in User.query.order_by(User.id).all():
            stato = "attivo" if u.active else "disattivato"
            click.echo(f"#{u.id}  {u.username}  ruolo={u.role}  {stato}")
