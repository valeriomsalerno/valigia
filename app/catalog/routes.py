"""
catalog/routes.py
==================
Gestione del catalogo PERSONALE dell'utente autenticato: categorie e
oggetti. Ogni query è filtrata per `owner_id == current_user.id`. La
gestione dei "tipi di bagaglio" non esiste più come catalogo separato:
è sostituita dalla sezione Valigie (vedi app/luggage/routes.py).

Qui vivono le viste; la pagina di un oggetto si salva con la logica di
catalog/editor.py, le foto stanno in catalog/photos.py (v3.29.0).
"""

import re

from flask import Blueprint, abort, render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user

from app.extensions import db
from app.models import Category, Item, TripItem, Trip, ItemVariant
from app.forms import CategoryForm, ItemForm, HEX_COLOR_PATTERN
from app.utils import sync_trip_items, upcoming_trip_items_of
from app.importer import import_base_catalog_for_user, has_custom_base_catalog
from app.access import return_target
from app.catalog import editor, photos

catalog_bp = Blueprint("catalog", __name__, url_prefix="/catalogo", template_folder="../templates/catalog")


# ---------------------------------------------------------------------------
# Categorie
# ---------------------------------------------------------------------------
@catalog_bp.route("/categorie", methods=["GET", "POST"])
@login_required
def categories():
    form = CategoryForm()
    if form.validate_on_submit():
        name = form.name.data.strip()
        if _category_name_taken(name):
            # Senza questo controllo il vincolo di unicità del database
            # (uq_category_owner_name) faceva finire l'utente sulla
            # pagina "Qualcosa è andato storto" (bug reale).
            flash(f'Hai già una categoria che si chiama "{name}".', "error")
        else:
            cat = Category(
                owner_id=current_user.id,
                name=name,
                color=form.color.data.strip(),
                icon=(form.icon.data or "shapes").strip(),
                is_clothing=form.is_clothing.data,
                sort_order=Category.query.filter_by(owner_id=current_user.id).count(),
            )
            db.session.add(cat)
            db.session.commit()
            flash(f'Categoria "{cat.name}" creata.', "success")
            return redirect(url_for("catalog.categories"))
    elif form.is_submitted():
        for errors in form.errors.values():
            for e in errors:
                flash(e, "error")

    all_categories = (
        Category.query.filter_by(owner_id=current_user.id)
        .order_by(Category.sort_order, Category.name).all()
    )
    return render_template("catalog/categories.html", form=form, categories=all_categories)


@catalog_bp.route("/categorie/<int:category_id>/modifica", methods=["POST"])
@login_required
def edit_category(category_id):
    cat = Category.query.filter_by(id=category_id, owner_id=current_user.id).first_or_404()

    # Questo modulo è scritto a mano nella tabella (non passa da
    # CategoryForm), quindi le stesse regole vanno applicate qui: prima
    # si poteva salvare una categoria senza nome, con un "colore"
    # qualsiasi (finisce in uno style="..." in pagina) o con un nome già
    # usato — quest'ultimo caso dava errore 500 (bug reali).
    name = request.form.get("name", cat.name).strip()
    color = request.form.get("color", cat.color).strip()
    icon = request.form.get("icon", cat.icon).strip() or cat.icon

    error = None
    if not name:
        error = "Il nome della categoria non può essere vuoto."
    elif len(name) > 120:
        error = "Il nome della categoria è troppo lungo (massimo 120 caratteri)."
    elif _category_name_taken(name, except_id=cat.id):
        error = f'Hai già una categoria che si chiama "{name}".'
    elif not re.match(HEX_COLOR_PATTERN, color):
        error = "Colore non valido: usa un esadecimale, es. #8C6D46."
    elif len(icon) > 40:
        error = "Il nome dell'icona è troppo lungo (massimo 40 caratteri)."

    if error:
        flash(error, "error")
        return redirect(url_for("catalog.categories"))

    cat.name, cat.color, cat.icon = name, color, icon
    # Checkbox: assente nel corpo della richiesta se deselezionata (comportamento standard dei browser per le checkbox).
    cat.is_clothing = request.form.get("is_clothing") == "on"
    db.session.commit()
    flash(f'Categoria "{cat.name}" aggiornata.', "success")
    return redirect(url_for("catalog.categories"))


def _category_name_taken(name: str, except_id: int | None = None) -> bool:
    """Vero se l'utente corrente ha già un'ALTRA categoria con questo nome."""
    query = Category.query.filter_by(owner_id=current_user.id, name=name)
    if except_id is not None:
        query = query.filter(Category.id != except_id)
    return query.first() is not None


@catalog_bp.route("/categorie/<int:category_id>/elimina", methods=["POST"])
@login_required
def delete_category(category_id):
    cat = Category.query.filter_by(id=category_id, owner_id=current_user.id).first_or_404()
    if cat.items:
        flash(
            f'Non puoi eliminare "{cat.name}": contiene ancora {len(cat.items)} oggetti. '
            "Spostali in un'altra categoria prima di eliminarla.",
            "error",
        )
    else:
        db.session.delete(cat)
        db.session.commit()
        flash(f'Categoria "{cat.name}" eliminata.', "success")
    return redirect(url_for("catalog.categories"))


# ---------------------------------------------------------------------------
# Oggetti: elenco
# ---------------------------------------------------------------------------
def _populate_item_choices(form: ItemForm) -> None:
    form.category_id.choices = [
        (c.id, c.name)
        for c in Category.query.filter_by(owner_id=current_user.id)
        .order_by(Category.sort_order, Category.name).all()
    ]


def _catalog_url(item: Item | None = None) -> str:
    """Il catalogo, sulla lista giusta (attivi o archiviati) e sulla riga dell'oggetto."""
    if item is None:
        return url_for("catalog.items")
    return url_for("catalog.items", archiviati=("1" if item.archived else None)) + f"#item-{item.id}"


@catalog_bp.route("/oggetti")
@login_required
def items():
    show_archived = request.args.get("archiviati") == "1"

    query = Item.query.filter_by(owner_id=current_user.id, archived=show_archived)

    # Categoria e modelli di tutti gli oggetti caricati insieme (due
    # query in tutto), invece di una query per riga mentre la tabella
    # viene composta.
    from sqlalchemy.orm import contains_eager, selectinload
    all_items = (
        query.join(Category)
        .options(contains_eager(Item.category), selectinload(Item.variants))
        .order_by(Category.sort_order, Item.sort_order, Item.name).all()
    )
    all_categories = (
        Category.query.filter_by(owner_id=current_user.id)
        .order_by(Category.sort_order, Category.name).all()
    )

    # Raggruppati per categoria, come nel workspace di un viaggio.
    grouped = []
    for cat in all_categories:
        cat_items = [i for i in all_items if i.category_id == cat.id]
        if cat_items:
            grouped.append({"category": cat, "catalog_items": cat_items})

    return render_template(
        "catalog/items.html",
        grouped=grouped,
        show_archived=show_archived,
        has_custom_base=has_custom_base_catalog(),
        list_url=url_for("catalog.items", archiviati=("1" if show_archived else None)),
    )


@catalog_bp.route("/oggetti/importa-base", methods=["POST"])
@login_required
def import_base():
    """(Ri)importa il catalogo di base nel catalogo dell'utente corrente, senza duplicare oggetti già presenti."""
    summary = import_base_catalog_for_user(current_user)

    for trip in Trip.query.filter_by(owner_id=current_user.id).all():
        sync_trip_items(trip, current_user)

    if summary.items_created:
        flash(
            f"Catalogo di base importato: {summary.categories_created} categorie e "
            f"{summary.items_created} oggetti nuovi aggiunti al tuo catalogo "
            f"({summary.items_matched} già presenti, lasciati invariati).",
            "success",
        )
    else:
        flash("Il tuo catalogo contiene già tutti gli oggetti del catalogo di base.", "info")
    return redirect(url_for("catalog.items"))


# ---------------------------------------------------------------------------
# Oggetti: la pagina di un oggetto (nuovo o esistente), un solo "Salva"
# ---------------------------------------------------------------------------
def _from_trip():
    """
    Il viaggio da cui si è arrivati (parametro `da_viaggio`, messo dai
    link del workspace), se accessibile. Decide dove porta "Torna" e
    dove si torna dopo il salvataggio: il viaggio, oppure il catalogo
    sulla riga dell'oggetto. Mai la "pagina di prima" (Referer): si
    comportava come il pulsante Indietro e poteva finire ovunque.
    """
    trip_id = request.values.get("da_viaggio", type=int)
    if trip_id:
        trip = db.session.get(Trip, trip_id)
        if trip is not None and trip.is_accessible_by(current_user):
            return trip
    return None


def _nav_kwargs(from_trip) -> dict:
    """Il parametro da riattaccare ai link Precedente/Successivo, per non perdere il viaggio di provenienza."""
    return {"da_viaggio": from_trip.id} if from_trip else {}


def _return_url(item, from_trip) -> str:
    if from_trip:
        return url_for("trips.workspace", trip_id=from_trip.id)
    return _catalog_url(item)


def _siblings(item: Item) -> tuple[int | None, int | None]:
    """Oggetto precedente e successivo nella stessa categoria (ordine del catalogo, stesso insieme attivo/archiviato)."""
    ids = [i for (i,) in db.session.query(Item.id).filter_by(
        owner_id=current_user.id, category_id=item.category_id, archived=item.archived,
    ).order_by(Item.sort_order, Item.name)]
    if item.id not in ids:
        return None, None
    idx = ids.index(item.id)
    return (ids[idx - 1] if idx > 0 else None), (ids[idx + 1] if idx < len(ids) - 1 else None)


def _end_of_category(category_id: int) -> int:
    return Item.query.filter_by(owner_id=current_user.id, category_id=category_id).count()


def _item_page(item: Item | None):
    """
    Nuovo oggetto (item None) o oggetto esistente: stessa pagina, stesso
    salvataggio (vedi app/catalog/editor.py per il perché).
    """
    from_trip = _from_trip()
    nav = _nav_kwargs(from_trip)

    source = None
    if item is None and request.values.get("duplica", type=int):
        source = Item.query.filter_by(id=request.values.get("duplica", type=int), owner_id=current_user.id).first()

    form = ItemForm(obj=item or source)
    _populate_item_choices(form)
    if request.method == "GET":
        base = item or source
        form.default_luggage_type.data = (base.default_luggage_type or "") if base else ""
        if source is not None:
            form.name.data = f"{source.name} (copia)"

    if request.method == "POST":
        rows, row_errors = editor.read_variant_rows(request.form, request.files, item)
    else:
        rows = editor.rows_from_item(item) if item else editor.rows_from_item(source, with_ids=False)
        row_errors = []

    prev_id, next_id = _siblings(item) if item else (None, None)

    if form.validate_on_submit() and not row_errors:
        is_new = item is None
        if is_new:
            item = Item(owner_id=current_user.id, sort_order=_end_of_category(form.category_id.data))
            editor.apply_item_fields(item, form)
            db.session.add(item)
            db.session.flush()
        elif editor.apply_item_fields(item, form):
            # Spostato in un'altra categoria (solo da qui, mai per
            # trascinamento): va in fondo al suo nuovo ordine.
            item.sort_order = _end_of_category(item.category_id)
        alive = editor.apply_variant_rows(item, rows)
        db.session.commit()

        problems = editor.save_photos(
            item, request.files.get("photo_file"), request.form.get("photo_url", ""),
            request.form.get("togli_foto") == "1", alive,
        )
        if is_new:
            for trip in Trip.query.filter_by(owner_id=current_user.id).all():
                sync_trip_items(trip, current_user)

        flash(f'Oggetto "{item.name}" {"aggiunto al catalogo" if is_new else "salvato"}.', "success")
        for problem in problems:
            flash(problem, "error")
        if problems:
            # Resta sull'oggetto, per poter riprovare con la foto.
            return redirect(url_for("catalog.item_detail", item_id=item.id, **nav))
        if "save_and_next" in request.form and next_id:
            return redirect(url_for("catalog.item_detail", item_id=next_id, **nav))
        return redirect(_return_url(item, from_trip))

    for e in row_errors:
        flash(e, "error")
    if item is None and not any(r.is_new for r in rows):
        rows.append(editor.VariantRow(key="0"))
    next_key = max([int(r.key) for r in rows if r.is_new] + [-1]) + 1

    history = []
    upcoming_trip_count = 0
    if item is not None:
        history = (
            TripItem.query.filter_by(item_id=item.id, user_id=current_user.id)
            .join(Trip).order_by(Trip.start_date.desc()).all()
        )
        upcoming_trip_count = len({ti.trip_id for ti in upcoming_trip_items_of(item)})

    return render_template(
        "catalog/item_detail.html", form=form, item=item, source=source,
        variant_rows=rows, next_variant_key=next_key, blank_variant_row=editor.VariantRow(key="__i__"),
        prev_item_id=prev_id, next_item_id=next_id,
        from_trip=from_trip, return_to=_return_url(item, from_trip), nav_kwargs=nav,
        history=history, upcoming_trip_count=upcoming_trip_count,
    )


@catalog_bp.route("/oggetti/nuovo", methods=["GET", "POST"])
@login_required
def new_item():
    """
    Nuovo oggetto, con tutto già nella pagina (foto e modelli). Con
    ?duplica=<id> parte dalle informazioni di un oggetto esistente
    (nome, categoria, regole, peso, note, modelli) ma senza foto: niente
    viene salvato finché non si preme "Salva oggetto".
    """
    return _item_page(None)


@catalog_bp.route("/oggetti/<int:item_id>", methods=["GET", "POST"])
@login_required
def item_detail(item_id):
    item = Item.query.filter_by(id=item_id, owner_id=current_user.id).first_or_404()
    return _item_page(item)


@catalog_bp.route("/oggetti/<int:item_id>/modifica")
@login_required
def edit_item(item_id):
    """Indirizzo vecchio (segnalibri): la pagina di modifica è la pagina dell'oggetto."""
    return redirect(url_for("catalog.item_detail", item_id=item_id, da_viaggio=request.args.get("da_viaggio")))


@catalog_bp.route("/oggetti/<int:item_id>/modelli/<int:variant_id>/modifica")
@login_required
def edit_variant(item_id, variant_id):
    """Indirizzo vecchio: i modelli si modificano nella pagina dell'oggetto (v3.29.0)."""
    return redirect(url_for("catalog.item_detail", item_id=item_id) + "#modelli")


# ---------------------------------------------------------------------------
# Oggetti: archiviare ed eliminare
# ---------------------------------------------------------------------------
@catalog_bp.route("/oggetti/<int:item_id>/archivia", methods=["POST"])
@login_required
def toggle_archive_item(item_id):
    """
    Archivia o ripristina. Archiviare (v3.28.0) toglie l'oggetto SOLO dai
    viaggi non ancora iniziati: nei viaggi conclusi e in quello in corso
    resta com'è. Ripristinandolo, i viaggi aperti lo riprendono da soli
    alla prossima apertura (sync_trip_items).
    """
    from app.utils import remove_archived_item_from_upcoming_trips

    item = Item.query.filter_by(id=item_id, owner_id=current_user.id).first_or_404()
    item.archived = not item.archived
    removed_from = remove_archived_item_from_upcoming_trips(item) if item.archived else 0
    db.session.commit()
    if not item.archived:
        flash(f'Oggetto "{item.name}" ripristinato nel catalogo attivo.', "success")
    elif removed_from:
        flash(
            f'Oggetto "{item.name}" archiviato e tolto da {removed_from} '
            f'viaggi{"o" if removed_from == 1 else ""} in programma. Nei viaggi già fatti e in quello in corso resta.',
            "success",
        )
    else:
        flash(f'Oggetto "{item.name}" archiviato. Nei viaggi già fatti resta com\'era.', "success")
    return redirect(return_target(url_for("catalog.item_detail", item_id=item.id)))


@catalog_bp.route("/oggetti/<int:item_id>/elimina", methods=["POST"])
@login_required
def delete_item(item_id):
    item = Item.query.filter_by(id=item_id, owner_id=current_user.id).first_or_404()
    # Un oggetto ancora ATTIVO e presente in dei viaggi va prima
    # archiviato. Uno archiviato si può eliminare anche se compare in
    # viaggi passati: cosa succede alle sue righe lo decide il modello
    # (models.py::_protect_frozen_history): eliminate nei viaggi ancora
    # aperti, CONSERVATE con la loro istantanea in quelli conclusi.
    if item.trip_items and not item.archived:
        flash(
            f'Non puoi eliminare definitivamente "{item.name}": è presente in '
            f"{len(item.trip_items)} viaggi. Archivialo per poterlo eliminare definitivamente.",
            "error",
        )
        return redirect(url_for("catalog.item_detail", item_id=item.id))

    kept_in_history = sum(1 for ti in item.trip_items if ti.is_frozen)
    photos.remove_photo(photos.item_prefix(item))
    for v in item.variants:
        photos.remove_photo(photos.variant_prefix(v))

    nome = item.name
    db.session.delete(item)
    db.session.commit()
    if kept_in_history:
        flash(
            f'Oggetto "{nome}" eliminato dal catalogo. Resta visibile nello storico di '
            f"{kept_in_history} viaggio/i conclusi.", "success",
        )
    else:
        flash(f'Oggetto "{nome}" eliminato definitivamente.', "success")
    return redirect(return_target(url_for("catalog.items", archiviati="1")))


# ---------------------------------------------------------------------------
# Foto: file e ricerca online (il salvataggio passa dalla pagina oggetto)
# ---------------------------------------------------------------------------
@catalog_bp.route("/foto-online")
@login_required
def search_online_photos():
    """
    Risultati della ricerca di foto (v3.28.0), in JSON per la finestra
    di scelta della pagina oggetto (static/js/item_page.js). Solo
    anteprime e indirizzi: si scarica davvero solo la foto scelta, al
    salvataggio dell'oggetto.
    """
    from flask import jsonify, current_app
    from app.photo_fetch import search_images

    return jsonify(search_images(request.args.get("q", ""), current_app.config.get("BRAVE_SEARCH_API_KEY")))


@catalog_bp.route("/oggetti/<int:item_id>/foto")
@login_required
def item_photo_file(item_id):
    """
    La foto, per chiunque possa vedere questo oggetto (un collaboratore
    vede gli oggetti dell'altro nella stessa lista della spesa). 404 e
    non 403: non si rivela nemmeno che l'oggetto esiste.
    """
    item = Item.query.get_or_404(item_id)
    if not photos.can_view_photos_of(item.owner_id):
        abort(404)
    path = photos.existing_photo_path(photos.item_prefix(item))
    if path is None:
        abort(404)
    return photos.send_photo(path)


@catalog_bp.route("/oggetti/<int:item_id>/modelli/<int:variant_id>/foto")
@login_required
def variant_photo_file(item_id, variant_id):
    variant = ItemVariant.query.filter_by(id=variant_id, item_id=item_id).first_or_404()
    if not photos.can_view_photos_of(variant.item.owner_id):
        abort(404)
    path = photos.existing_photo_path(photos.variant_prefix(variant))
    if path is None:
        abort(404)
    return photos.send_photo(path)
