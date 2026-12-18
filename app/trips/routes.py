"""
trips/routes.py
================
Creazione e gestione dei viaggi, incluso il "workspace" di ogni viaggio
(`/viaggi/<id>`): la schermata con la carta d'imbarco, il pannello
Valigia (personale) e il pannello Lista della spesa (condivisa, divisa
per acquirente).

Permessi, in breve (vedi anche app/access.py e models.py):
  - meta/date/note, condivisione, eliminazione: solo il proprietario;
  - valigie attive nel viaggio: ciascun collaboratore gestisce le PROPRIE
    (nessuna relazione con l'essere proprietario del viaggio);
  - lista da mettere in valigia: personale, ogni collaboratore vede e
    modifica solo le proprie righe;
  - lista della spesa: condivisa tra i collaboratori. La QUANTITÀ da
    comprare e l'assegnazione le decide solo chi ha inserito la voce,
    ma "Acquistato" può premerlo chiunque partecipi al viaggio, anche
    sulle voci degli altri (decisione esplicita: in famiglia si compra
    spesso per un'altra persona);
  - viaggio CONCLUSO (Trip.frozen_at): la lista è congelata — quantità,
    obiettivi, valigie e ordine non si modificano più, e il catalogo
    può cambiare senza toccarla. Restano attive solo lista della spesa
    e note. Spostare la data di ritorno a oggi o più avanti lo riapre.
"""

from flask import Blueprint, render_template, redirect, url_for, flash, request, abort, send_file, jsonify
from flask_login import login_required, current_user
import json
from datetime import date, timedelta

from app.extensions import db
from app.models import (
    Trip, TripLuggage, Luggage, Item, Category, TripItem, TripShare, User, LuggageType,
    TripItemQty, TripItemVariantQty, TripItemDayAssignment, TripDayLocation, QuantityRule,
)
from app.forms import TripForm, ShareTripForm
from app.access import get_accessible_trip_or_403
from app.utils import (
    sync_trip_items, ensure_default_trip_luggages, recompute_automatic_quantities,
    resync_trip_with_catalog, trip_stats, fetch_trip_cover_image,
    trip_shopping_summary, user_trip_luggages, luggage_display_labels, shopping_badge_counts,
    geocode_place, ensure_weather_cached, WEATHER_FORECAST_HORIZON_DAYS,
)

FROZEN_MESSAGE = (
    "Questo viaggio è concluso: la lista è congelata e non si può più modificare. "
    "Per riaprirla, sposta la data di ritorno a oggi o più avanti."
)

trips_bp = Blueprint("trips", __name__, url_prefix="/viaggi", template_folder="../templates/trips")


def _owner_required(trip: Trip):
    if trip.owner_id != current_user.id:
        abort(403)


def _populate_copy_choices(form: TripForm) -> None:
    trips = Trip.query.filter_by(owner_id=current_user.id).order_by(Trip.start_date.desc()).all()
    form.copy_from_trip_id.choices = [(0, "— Non copiare, parti da zero —")] + [
        (t.id, f"{t.destination} ({t.start_date.strftime('%d/%m/%Y')})") for t in trips
    ]


@trips_bp.route("/")
@login_required
def list_trips():
    """Stessa pagina della Home (v3.33.0): vedi dashboard/routes.py::trips_overview."""
    from app.dashboard.routes import trips_overview
    return trips_overview()


@trips_bp.route("/nuovo", methods=["GET", "POST"])
@login_required
def new():
    form = TripForm()
    _populate_copy_choices(form)

    if form.validate_on_submit():
        trip = Trip(
            owner_id=current_user.id,
            destination=form.destination.data.strip(),
            start_date=form.start_date.data,
            end_date=form.end_date.data,
            notes=(form.notes.data or "").strip(),
            cover_search_terms=(form.cover_search_terms.data or "").strip() or None,
        )
        db.session.add(trip)
        db.session.commit()

        try:
            trip.cover_image_url = fetch_trip_cover_image(trip.destination, trip.cover_search_terms)
            db.session.commit()
        except Exception:
            db.session.rollback()

        ensure_default_trip_luggages(trip, current_user)

        copy_from_id = form.copy_from_trip_id.data or 0
        copy_from_trip = db.session.get(Trip, copy_from_id) if copy_from_id else None
        sync_trip_items(trip, current_user, copy_from_trip=copy_from_trip)

        flash(f'Viaggio "{trip.destination}" creato! Buona preparazione della valigia.', "success")
        return redirect(url_for("trips.workspace", trip_id=trip.id))

    has_trips = Trip.query.filter_by(owner_id=current_user.id).count() > 0
    return render_template("trips/form.html", form=form, trip=None, has_trips=has_trips)


@trips_bp.route("/<int:trip_id>")
@login_required
def workspace(trip_id):
    """Il workspace del viaggio: carta d'imbarco + pannelli Valigia / Lista della spesa."""
    trip = get_accessible_trip_or_403(trip_id)

    ensure_default_trip_luggages(trip, current_user)
    sync_trip_items(trip, current_user)

    search = request.args.get("q", "").strip()
    category_id = request.args.get("categoria", type=int)

    from types import SimpleNamespace
    from sqlalchemy.orm import joinedload, selectinload
    from app.models import TripItemQty, TripItemVariantQty

    # Tutto ciò che il template legge per ogni riga viene caricato QUI,
    # in poche query, invece che una alla volta mentre la pagina viene
    # composta (erano centinaia di query per un viaggio di un centinaio
    # di oggetti). Nessun JOIN "stretto" con Item: in un viaggio concluso
    # una riga può non avere più il suo oggetto di catalogo.
    query = TripItem.query.filter_by(trip_id=trip.id, user_id=current_user.id).options(
        joinedload(TripItem.item).joinedload(Item.category),
        joinedload(TripItem.item).selectinload(Item.variants),
        selectinload(TripItem.quantities).joinedload(TripItemQty.trip_luggage).joinedload(TripLuggage.luggage),
        selectinload(TripItem.variant_quantities).joinedload(TripItemVariantQty.item_variant),
    )
    # La ricerca testuale ("q") NON filtra più qui: è puramente client-side
    # (vedi initItemSearch/applyItemSearchFilter in dashboard.js), in tempo
    # reale mentre si digita, invece di un giro di andata e ritorno al
    # server per ogni tentativo. `search` resta letto dalla querystring
    # SOLO per precompilare il campo — serve a preservare il testo digitato
    # se si arriva qui con un link diretto (es. da un segnalibro).
    #
    # Lo stesso vale ora per le pillole di stato (In valigia/Da comprare/
    # ecc.) e per il nuovo filtro "per tipologia di valigia": erano
    # link/pagine a sé, ognuno un giro completo al server (bug reale
    # segnalato: "devono precaricarsi senza aggiornare tutta la pagina
    # ogni volta che si clicca") — sono diventati pulsanti puramente
    # client-side (vedi applyStatusFilterToRow/applyLuggageTypeFilterToRow
    # in dashboard.js), quindi qui il server non filtra più per stato: la
    # pagina renderizza SEMPRE tutti gli oggetti dell'utente in questo
    # viaggio, e il filtraggio visivo lo fa il browser.
    trip_items = query.all()
    if category_id:
        trip_items = [ti for ti in trip_items if ti.item is not None and ti.item.category_id == category_id]

    categories = (
        Category.query.filter_by(owner_id=current_user.id)
        .order_by(Category.sort_order, Category.name).all()
    )

    # Raggruppamento per categoria. Una riga "viva" sta sotto la sua
    # categoria di catalogo; una riga che usa l'istantanea (viaggio
    # concluso, o oggetto eliminato) sta sotto la categoria che aveva
    # ALLORA — nome, colore e icona salvati sulla riga — anche se nel
    # frattempo quella categoria è stata rinominata o non esiste più.
    groups: dict = {}
    for ti in trip_items:
        if ti.uses_snapshot:
            key = ("snap", ti.display_category_name)
            if key not in groups:
                groups[key] = {
                    "category": SimpleNamespace(
                        id=f"s{len(groups)}", name=ti.display_category_name,
                        color=ti.display_category_color, icon=ti.display_category_icon,
                    ),
                    "order": (ti.snap_category_sort if ti.snap_category_sort is not None else 9999,
                              ti.display_category_name.lower()),
                    "trip_items": [],
                }
        else:
            cat = ti.item.category
            key = ("cat", cat.id)
            if key not in groups:
                groups[key] = {"category": cat, "order": (cat.sort_order, cat.name.lower()), "trip_items": []}
        groups[key]["trip_items"].append(ti)

    grouped = sorted(groups.values(), key=lambda g: g["order"])
    for group in grouped:
        group["trip_items"].sort(key=lambda ti: (ti.sort_order, ti.display_name.lower()))

    my_luggages = user_trip_luggages(trip, current_user)
    shopping_summary = trip_shopping_summary(trip)

    return render_template(
        "trips/workspace.html",
        trip=trip,
        is_owner=(trip.owner_id == current_user.id),
        grouped=grouped,
        my_luggages=my_luggages,
        luggage_labels=luggage_display_labels(my_luggages),
        # Simbolo di ogni valigia (quello scelto in Impostazioni per la sua
        # tipologia): sul telefono è l'unico segno, dentro il contatore, di
        # quale valigia sia (vedi .qty-icon in style.css).
        luggage_icons={tl.id: current_user.luggage_type_icon(tl.luggage.tipologia) for tl in my_luggages},
        stats=trip_stats(trip, current_user),
        categories=categories,
        search=search,
        category_id=category_id,
        shopping_summary=shopping_summary,
        frozen=trip.is_frozen,
    )


@trips_bp.route("/<int:trip_id>/spesa-frammento")
@login_required
def shopping_panel_fragment(trip_id):
    """
    Ricalcola e ritorna solo il markup del pannello "Lista della spesa",
    per l'aggiornamento istantaneo via JS (senza ricaricare l'intera
    pagina) quando qualcosa passa "da comprare" o viene acquistato.
    """
    trip = get_accessible_trip_or_403(trip_id)
    return render_template("trips/_shopping_panel.html", trip=trip, shopping_summary=trip_shopping_summary(trip))


@trips_bp.route("/<int:trip_id>/stats-live")
@login_required
def stats_live(trip_id):
    """
    Solo le statistiche (quantità/peso per valigia, conteggi di stato),
    per l'aggiornamento periodico via JS del workspace: serve soprattutto
    per le valigie CONDIVISE, il cui contenuto può cambiare per mano di
    un altro collaboratore senza che il proprio browser abbia modo di
    saperlo altrimenti (nessuna azione propria che lo faccia scattare).
    """
    trip = get_accessible_trip_or_403(trip_id)
    stats = trip_stats(trip, current_user)
    stats.update(shopping_badge_counts(current_user, trip))
    response = jsonify({"ok": True, "stats": stats})
    response.headers["Cache-Control"] = "no-store"
    return response


@trips_bp.route("/<int:trip_id>/modifica", methods=["GET", "POST"])
@login_required
def edit(trip_id):
    """
    Pagina unica del viaggio (v3.33.0): meta, date, note e copertina, le
    tue valigie, con chi è condiviso, azzera ed elimina. Prima erano tre
    pagine (Modifica e Condividi nel menu "⋯", Valigie in una scheda) e
    la copertina aveva tre comandi separati sotto il "Salva".

    La aprono tutti i collaboratori, perché ognuno gestisce qui le
    proprie valigie; meta, date e condivisione restano del proprietario
    (il POST di questo modulo e le sezioni relative sono solo suoi).
    """
    trip = get_accessible_trip_or_403(trip_id)
    is_owner = trip.owner_id == current_user.id
    if request.method == "POST":
        _owner_required(trip)

    form = TripForm(obj=trip) if is_owner else None
    if form is not None:
        _populate_copy_choices(form)

    if form is not None and form.validate_on_submit():
        old_days = trip.days
        destination_changed = trip.destination != form.destination.data.strip()
        terms_changed = (trip.cover_search_terms or "") != (form.cover_search_terms.data or "").strip()

        trip.destination = form.destination.data.strip()
        trip.start_date = form.start_date.data
        trip.end_date = form.end_date.data
        trip.notes = (form.notes.data or "").strip()
        trip.cover_search_terms = (form.cover_search_terms.data or "").strip() or None

        # Un viaggio concluso (congelato) il cui ritorno viene spostato a
        # oggi o più avanti torna "vivo": la lista si può di nuovo
        # modificare e si riallinea al catalogo alla prossima apertura.
        # Le righe il cui oggetto è stato nel frattempo eliminato restano,
        # mostrate con la loro istantanea. Se il viaggio è ancora nel
        # passato resta congelato (cambiano solo meta/date/note).
        reopened = trip.is_frozen and not trip.is_past
        if reopened:
            trip.frozen_at = None
        db.session.commit()
        if reopened:
            flash("Il viaggio non è più concluso: la lista è di nuovo modificabile.", "info")

        # Non tocca una copertina caricata a mano dall'utente: la ricerca
        # automatica riparte solo se la destinazione o i termini di
        # ricerca cambiano, e solo se l'immagine attuale non è un upload.
        if (destination_changed or terms_changed) and not trip.cover_image_is_upload:
            try:
                trip.cover_image_url = fetch_trip_cover_image(trip.destination, trip.cover_search_terms)
                db.session.commit()
            except Exception:
                db.session.rollback()

        if trip.days != old_days:
            for collaborator in trip.collaborators():
                updated = recompute_automatic_quantities(trip, collaborator)
                if updated and collaborator.id == current_user.id:
                    flash(
                        f"Le date sono cambiate: {updated} tuoi oggetti con quantità automatica "
                        "sono stati ricalcolati (lo stesso vale per gli altri collaboratori).",
                        "info",
                    )

        flash(f'Viaggio "{trip.destination}" aggiornato.', "success")
        return redirect(url_for("trips.workspace", trip_id=trip.id))

    context = _trip_luggage_context(trip)
    if is_owner:
        context["share_form"] = _share_form(trip)
    return render_template("trips/edit.html", form=form, trip=trip, is_owner=is_owner, **context)


@trips_bp.route("/<int:trip_id>/aggiorna-copertina", methods=["POST"])
@login_required
def refresh_cover(trip_id):
    """
    Cerca (o ricerca) un'immagine di copertina, usando i valori di meta e
    termini di ricerca INVIATI nella richiesta — NON quelli già salvati
    sul viaggio — così funziona subito con quanto scritto nel modulo,
    senza dover prima cliccare "Salva viaggio" (bug reale corretto: la
    ricerca usava sempre l'ultimo valore salvato, ignorando le modifiche
    non ancora salvate — vedi CHANGELOG). Risponde in JSON per
    aggiornare l'anteprima all'istante, senza ricaricare la pagina;
    salva comunque subito anche destinazione e termini di ricerca usati,
    così restano coerenti con l'immagine trovata anche prima di un
    salvataggio esplicito del resto del modulo.
    """
    trip = get_accessible_trip_or_403(trip_id)
    if trip.owner_id != current_user.id:
        return jsonify({"ok": False, "error": "Solo il proprietario del viaggio può farlo."}), 403

    data = request.get_json(silent=True) or {}
    destination = (data.get("destination") or trip.destination or "").strip()
    search_terms = (data.get("search_terms") or "").strip() or None

    if not destination:
        return jsonify({"ok": False, "error": "Manca la meta del viaggio."}), 400

    try:
        image_url = fetch_trip_cover_image(destination, search_terms)
    except Exception:
        image_url = None

    trip.cover_search_terms = search_terms
    if image_url is None:
        # Niente trovato (o Wikipedia non raggiungibile): la copertina
        # attuale NON si tocca. Prima veniva comunque azzerata, e se era
        # una foto caricata a mano il file veniva eliminato dal disco —
        # bastava una ricerca a vuoto per perderla (bug reale).
        db.session.commit()
        return jsonify({
            "ok": True, "found": False,
            "image_url": trip.cover_image_url, "position": trip.cover_image_position,
        })

    trip.cover_image_url = image_url
    trip.cover_image_is_upload = False
    trip.cover_image_position = "50% 50%"
    _delete_uploaded_cover_file(trip)
    db.session.commit()

    return jsonify({
        "ok": True,
        "found": True,
        "image_url": image_url,
        "position": trip.cover_image_position,
    })


def _cover_uploads_dir():
    from app.config import DATA_DIR
    d = DATA_DIR / "cover-uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _delete_uploaded_cover_file(trip):
    """Rimuove il file caricato in precedenza per questo viaggio, se esiste (es. prima di sostituirlo o tornare all'automatica)."""
    d = _cover_uploads_dir()
    for f in d.glob(f"trip_{trip.id}.*"):
        f.unlink(missing_ok=True)


_ALLOWED_COVER_EXTENSIONS = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "webp": "webp"}


@trips_bp.route("/<int:trip_id>/copertina/carica", methods=["POST"])
@login_required
def upload_cover(trip_id):
    trip = get_accessible_trip_or_403(trip_id)
    _owner_required(trip)

    uploaded = request.files.get("cover_file")
    if not uploaded or not uploaded.filename:
        flash("Seleziona un'immagine da caricare.", "error")
        return redirect(url_for("trips.edit", trip_id=trip.id))

    ext = uploaded.filename.rsplit(".", 1)[-1].lower() if "." in uploaded.filename else ""
    if ext not in _ALLOWED_COVER_EXTENSIONS:
        flash("Formato non supportato: usa JPG, PNG o WEBP.", "error")
        return redirect(url_for("trips.edit", trip_id=trip.id))

    uploaded.seek(0, 2)
    size = uploaded.tell()
    uploaded.seek(0)
    if size > 8 * 1024 * 1024:
        flash("Immagine troppo grande (massimo 8 MB).", "error")
        return redirect(url_for("trips.edit", trip_id=trip.id))

    _delete_uploaded_cover_file(trip)
    dest = _cover_uploads_dir() / f"trip_{trip.id}.{ext}"
    uploaded.save(dest)

    trip.cover_image_url = url_for("trips.cover_image_file", trip_id=trip.id)
    trip.cover_image_is_upload = True
    trip.cover_image_position = "50% 50%"
    db.session.commit()

    flash("Immagine caricata. Trascinala nel riquadro del viaggio per inquadrarla come preferisci.", "success")
    return redirect(url_for("trips.edit", trip_id=trip.id))


@trips_bp.route("/<int:trip_id>/copertina/file")
@login_required
def cover_image_file(trip_id):
    trip = get_accessible_trip_or_403(trip_id)
    d = _cover_uploads_dir()
    matches = list(d.glob(f"trip_{trip.id}.*"))
    if not matches:
        abort(404)
    path = matches[0]
    # ?mini=1: versione ridotta per gli elenchi di viaggi (vedi
    # Trip.cover_thumb_url e app/thumbnails.py).
    if request.args.get("mini"):
        from app.thumbnails import thumbnail_for, COVER_THUMB_PX
        path = thumbnail_for(path, COVER_THUMB_PX) or path
    return send_file(path)


@trips_bp.route("/<int:trip_id>/copertina/posizione", methods=["POST"])
@login_required
def update_cover_position(trip_id):
    """Salva la posizione (CSS background-position) scelta trascinando l'immagine di copertina caricata a mano."""
    trip = get_accessible_trip_or_403(trip_id)
    if trip.owner_id != current_user.id:
        return jsonify({"ok": False}), 403

    data = request.get_json(silent=True) or {}
    try:
        x = max(0.0, min(100.0, float(data.get("x"))))
        y = max(0.0, min(100.0, float(data.get("y"))))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Posizione non valida."}), 400

    trip.cover_image_position = f"{x:.1f}% {y:.1f}%"
    db.session.commit()
    return jsonify({"ok": True, "position": trip.cover_image_position})


@trips_bp.route("/<int:trip_id>/elimina", methods=["POST"])
@login_required
def delete(trip_id):
    trip = get_accessible_trip_or_403(trip_id)
    _owner_required(trip)

    nome = trip.destination
    _delete_uploaded_cover_file(trip)
    db.session.delete(trip)
    db.session.commit()
    flash(f'Viaggio "{nome}" eliminato.', "success")
    return redirect(url_for("dashboard.index"))


@trips_bp.route("/<int:trip_id>/ricalcola", methods=["POST"])
@login_required
def recompute(trip_id):
    trip = get_accessible_trip_or_403(trip_id)
    if trip.is_frozen:
        flash(FROZEN_MESSAGE, "info")
        return redirect(url_for("trips.workspace", trip_id=trip.id))
    updated = recompute_automatic_quantities(trip, current_user)
    sync_result = resync_trip_with_catalog(trip, current_user)

    parts = []
    if updated:
        parts.append(f"{updated} quantità automatiche ricalcolate")
    if sync_result["added"]:
        parts.append(f"{sync_result['added']} oggetti aggiunti dal catalogo")
    if sync_result["removed"]:
        parts.append(f"{sync_result['removed']} oggetti rimossi (nel frattempo archiviati nel catalogo)")

    if parts:
        flash("Ricalcolo completato: " + ", ".join(parts) + ".", "success")
    else:
        flash("I tuoi oggetti sono già allineati al catalogo: nessuna modifica necessaria.", "info")

    return redirect(url_for("trips.workspace", trip_id=trip.id))


# ---------------------------------------------------------------------------
# Condivisione di un viaggio con altri utenti
# ---------------------------------------------------------------------------
@trips_bp.route("/<int:trip_id>/condividi", methods=["GET", "POST"])
@login_required
def manage_sharing(trip_id):
    """La sezione "Con chi lo condividi" sta nella pagina del viaggio
    (trips.edit): qui resta solo l'invio, e il vecchio indirizzo ci porta."""
    trip = get_accessible_trip_or_403(trip_id)
    _owner_required(trip)

    form = _share_form(trip)
    if request.method == "POST" and form.user_id.choices and form.validate_on_submit():
        db.session.add(TripShare(trip_id=trip.id, user_id=form.user_id.data))
        db.session.commit()
        flash("Viaggio condiviso.", "success")
    return redirect(_settings_url(trip, "condividi"))


def _share_form(trip) -> ShareTripForm:
    form = ShareTripForm()
    already_shared_ids = {s.user_id for s in trip.shares}
    shareable_users = User.query.filter(
        User.id != current_user.id, User.active.is_(True)
    ).order_by(User.username).all()
    form.user_id.choices = [
        (u.id, u.display_name) for u in shareable_users if u.id not in already_shared_ids
    ]
    return form


def _settings_url(trip, section: str) -> str:
    """Pagina del viaggio, alla sezione indicata (valigie, condividi, altro)."""
    return url_for("trips.edit", trip_id=trip.id, _anchor=section)


@trips_bp.route("/<int:trip_id>/condividi/<int:share_id>/rimuovi", methods=["POST"])
@login_required
def remove_sharing(trip_id, share_id):
    trip = get_accessible_trip_or_403(trip_id)
    _owner_required(trip)

    share = TripShare.query.filter_by(id=share_id, trip_id=trip.id).first_or_404()
    # Si elimina SOLO l'accesso. La lista, le valigie e le voci "da
    # comprare" di quella persona restano nel database (decisione
    # esplicita): se il viaggio le viene ricondiviso ritrova tutto
    # com'era. Nel frattempo sono invisibili a chi resta — vedi
    # Trip.collaborator_ids() e i filtri in utils.py (lista della spesa,
    # pallini, peso delle valigie condivise).
    db.session.delete(share)
    db.session.commit()
    flash("Condivisione rimossa. La sua lista resta conservata: la ritrova se ricondividi il viaggio.", "success")
    return redirect(_settings_url(trip, "condividi"))


# ---------------------------------------------------------------------------
# Valigie attive nel viaggio — PERSONALI: ogni collaboratore gestisce le proprie
# ---------------------------------------------------------------------------
@trips_bp.route("/<int:trip_id>/valigie", methods=["GET", "POST"])
@login_required
def manage_luggage(trip_id):
    trip = get_accessible_trip_or_403(trip_id)

    if request.method == "POST":
        if trip.is_frozen:
            flash(FROZEN_MESSAGE, "error")
            return redirect(_settings_url(trip, "valigie"))
        luggage_id = request.form.get("luggage_id", type=int)
        luggage = Luggage.query.filter_by(id=luggage_id, owner_id=current_user.id, archived=False).first_or_404()

        already_active = any(
            tl.luggage_id == luggage_id and tl.user_id == current_user.id for tl in trip.trip_luggages
        )
        if already_active:
            flash(f'"{luggage.display_name}" è già attiva per questo viaggio.', "info")
        else:
            my_count = sum(1 for tl in trip.trip_luggages if tl.user_id == current_user.id)
            new_tl = TripLuggage(trip_id=trip.id, luggage_id=luggage.id, user_id=current_user.id, sort_order=my_count)
            db.session.add(new_tl)
            db.session.commit()

            from app.models import TripItemQty
            my_items = TripItem.query.filter_by(trip_id=trip.id, user_id=current_user.id).all()
            for ti in my_items:
                db.session.add(TripItemQty(trip_item_id=ti.id, trip_luggage_id=new_tl.id, quantity=0))
            db.session.commit()
            flash(f'"{luggage.display_name}" aggiunta a questo viaggio.', "success")
        return redirect(_settings_url(trip, "valigie"))

    return redirect(_settings_url(trip, "valigie"))


def _trip_luggage_context(trip) -> dict:
    """Le valigie dell'utente nel viaggio, per la sezione della pagina del viaggio."""
    my_active = [tl for tl in trip.trip_luggages if tl.user_id == current_user.id and tl.luggage is not None]
    my_active.sort(key=lambda tl: (LuggageType.sort_key(tl.luggage.tipologia), tl.sort_order))
    my_active_luggage_ids = {tl.luggage_id for tl in my_active}
    my_available_luggage = (
        Luggage.query.filter_by(owner_id=current_user.id, archived=False)
        .order_by(Luggage.brand, Luggage.name).all()
    )

    # Valigie di ALTRI collaboratori condivise con me: mostrate qui in sola
    # lettura, per trasparenza (spiega perché nel workspace compaiono
    # steppers in più oltre alle proprie valigie).
    still_in_trip = trip.collaborator_ids()
    shared_with_me = [
        tl for tl in trip.trip_luggages
        if tl.luggage is not None and tl.user_id != current_user.id
        and tl.user_id in still_in_trip and current_user.id in tl.shared_with_user_ids()
    ]

    other_collaborators = [u for u in trip.collaborators() if u.id != current_user.id]

    return dict(
        my_active=my_active,
        inactive_luggage=[lug for lug in my_available_luggage if lug.id not in my_active_luggage_ids],
        shared_with_me=shared_with_me, other_collaborators=other_collaborators,
        frozen=trip.is_frozen,
    )


@trips_bp.route("/<int:trip_id>/valigie/<int:trip_luggage_id>/condividi", methods=["POST"])
@login_required
def share_trip_luggage(trip_id, trip_luggage_id):
    """
    Sostituisce l'intero insieme di collaboratori con cui questa valigia
    è condivisa (solo il proprietario può farlo). Chi riceve la
    condivisione può mettere le PROPRIE cose in questa valigia, anche
    oggetti che il proprietario della valigia non ha nel suo catalogo.
    """
    trip = get_accessible_trip_or_403(trip_id)
    tl = TripLuggage.query.get_or_404(trip_luggage_id)
    if tl.trip_id != trip.id or tl.user_id != current_user.id:
        abort(403)
    if trip.is_frozen:
        flash(FROZEN_MESSAGE, "error")
        return redirect(_settings_url(trip, "valigie"))

    from app.models import TripLuggageShare

    valid_collaborator_ids = {u.id for u in trip.collaborators() if u.id != current_user.id}
    selected_ids = {int(x) for x in request.form.getlist("shared_with") if x.isdigit()} & valid_collaborator_ids

    TripLuggageShare.query.filter_by(trip_luggage_id=tl.id).delete()
    for uid in selected_ids:
        db.session.add(TripLuggageShare(trip_luggage_id=tl.id, shared_with_user_id=uid))
    db.session.commit()

    flash(f'Condivisione di "{tl.luggage.display_name}" aggiornata.', "success")
    return redirect(_settings_url(trip, "valigie"))


@trips_bp.route("/<int:trip_id>/valigie/<int:trip_luggage_id>/rimuovi", methods=["POST"])
@login_required
def remove_trip_luggage(trip_id, trip_luggage_id):
    trip = get_accessible_trip_or_403(trip_id)
    tl = TripLuggage.query.get_or_404(trip_luggage_id)
    if tl.trip_id != trip.id or tl.user_id != current_user.id:
        abort(403)
    if trip.is_frozen:
        flash(FROZEN_MESSAGE, "error")
        return redirect(_settings_url(trip, "valigie"))

    my_count = sum(1 for x in trip.trip_luggages if x.user_id == current_user.id)
    if my_count <= 1:
        flash("Deve rimanere almeno una tua valigia attiva per il viaggio.", "error")
        return redirect(_settings_url(trip, "valigie"))

    db.session.delete(tl)
    db.session.commit()
    flash("Valigia rimossa da questo viaggio.", "success")
    return redirect(_settings_url(trip, "valigie"))


# ---------------------------------------------------------------------------
# Lista della spesa condivisa
# ---------------------------------------------------------------------------
@trips_bp.route("/<int:trip_id>/spesa/<int:trip_item_id>/acquistato", methods=["POST"])
@login_required
def mark_purchased(trip_id, trip_item_id):
    # Volutamente aperto a QUALUNQUE collaboratore attuale del viaggio,
    # anche per le voci degli altri (vedi la nota sui permessi in cima a
    # questo file e api/routes.py::mark_purchased, che è la strada usata
    # dall'interfaccia; questa resta per i form senza JavaScript).
    trip = get_accessible_trip_or_403(trip_id)
    trip_item = TripItem.query.filter_by(id=trip_item_id, trip_id=trip.id).first_or_404()
    if trip_item.user_id not in trip.collaborator_ids():
        abort(403)

    trip_item.missing_qty = 0
    db.session.commit()
    flash(f'"{trip_item.display_name}" tolto dalla lista della spesa.', "success")
    return redirect(url_for("trips.workspace", trip_id=trip.id) + "#spesa")


@trips_bp.route("/<int:trip_id>/dettaglio/<int:trip_item_id>", methods=["GET", "POST"])
@login_required
def item_detail_panel(trip_id, trip_item_id):
    """
    Il pannello (i) di un oggetto nella lista del viaggio (v3.32.0): in
    cima quello che vale per QUESTO viaggio (riepilogo, nota, chi lo
    compra), sotto l'editor completo dell'oggetto, lo stesso della
    pagina del catalogo. Prima il pannello mostrava solo numeri e un
    link "Vai alle impostazioni dell'oggetto" verso un'altra pagina
    (segnalato: "troppi click, troppi sottomenù inutili").

    GET: il frammento HTML del pannello. POST (da window.apiFetch, un
    modulo con le foto): salva tutto insieme e risponde in JSON; con
    errori, {"ok": false, "html": pannello con gli errori}.
    """
    from app.catalog import editor
    from app.forms import ItemForm

    trip = get_accessible_trip_or_403(trip_id)
    trip_item = TripItem.query.filter_by(id=trip_item_id, trip_id=trip.id).first_or_404()
    if trip_item.user_id != current_user.id:
        abort(403)
    item = trip_item.item
    # Si modifica solo il proprio oggetto, in un viaggio non concluso:
    # in uno concluso il pannello mostra l'istantanea di allora.
    editable = item is not None and item.owner_id == current_user.id and not trip.is_frozen
    collaborators = [u for u in trip.collaborators() if u.id != current_user.id]

    form = rows = None
    errors: list[str] = []
    if editable:
        form = ItemForm(obj=item)
        editor.populate_choices(form, current_user.id)
        if request.method == "GET":
            form.default_luggage_type.data = item.default_luggage_type or ""
            rows = editor.rows_from_item(item)
        else:
            rows, errors = editor.read_variant_rows(request.form, request.files, item)
    elif request.method == "POST":
        return jsonify({"ok": False, "error": "Questo oggetto non si può modificare da qui."}), 403

    if request.method == "POST":
        buyer_id, buyer_error = _posted_buyer(trip, collaborators)
        if buyer_error:
            errors.append(buyer_error)
        if form.validate() and not errors:
            trip_item.note = (request.form.get("nota_viaggio") or "").strip()[:2000]
            if "acquirente" in request.form:
                trip_item.assigned_buyer_id = buyer_id
            result = editor.save_item(item, form, rows, current_user, request.form, request.files)
            flash(f'"{item.name}" salvato.', "success")
            for problem in result.problems:
                flash(problem, "error")
            return jsonify({"ok": True})
        db.session.rollback()
        html = render_template("trips/_item_detail_panel.html", **_item_panel_context(
            trip, trip_item, item, editable, collaborators, form, rows, errors))
        return jsonify({"ok": False, "error": (errors or ["Controlla i campi segnati."])[0], "html": html})

    return render_template("trips/_item_detail_panel.html", **_item_panel_context(
        trip, trip_item, item, editable, collaborators, form, rows, errors))


def _posted_buyer(trip, collaborators):
    """Chi compra quello che manca: io (vuoto) o un collaboratore del viaggio."""
    raw = request.form.get("acquirente", "")
    if raw in ("", "0"):
        return None, None
    try:
        buyer_id = int(raw)
    except ValueError:
        return None, "Chi compra: scelta non valida."
    if buyer_id not in {u.id for u in collaborators}:
        return None, "Chi compra: non partecipa a questo viaggio."
    return buyer_id, None


def _item_panel_context(trip, trip_item, item, editable, collaborators, form, rows, errors) -> dict:
    from app.catalog import editor
    from app.utils import compute_auto_quantity
    from app.models import QuantityRule

    auto_info = None
    history = []
    if item is not None and not trip.is_frozen:
        if item.quantity_rule == QuantityRule.FIXED:
            auto_info = f"Quantità fissa: sempre {item.fixed_qty}."
        elif item.quantity_rule == QuantityRule.PER_DAY:
            suggerita = compute_auto_quantity(item, trip)
            auto_info = f"{trip.days} giorni + {item.per_day_extra} di scorta = {suggerita}."
    if item is not None:
        history = (
            TripItem.query.filter(TripItem.item_id == item.id, TripItem.trip_id != trip.id, TripItem.user_id == current_user.id)
            .join(Trip)
            .order_by(Trip.start_date.desc())
            .limit(5)
            .all()
        )
    context = dict(
        trip_item=trip_item, item=item, trip=trip, auto_info=auto_info, history=history,
        collaborators=collaborators, frozen=trip.is_frozen, editable=editable, form=form, errors=errors,
    )
    if editable:
        context.update(editor.editor_context(item, rows))
    return context


@trips_bp.route("/<int:trip_id>/valigia/<int:trip_luggage_id>/dettaglio")
@login_required
def luggage_detail_panel(trip_id, trip_luggage_id):
    """
    Frammento HTML per il pannello di dettaglio di UNA valigia attiva
    di questo viaggio (richiesta esplicita: "cliccando sulla valigia
    si deve poter vedere quali oggetti ci sono e chi li ha inseriti") —
    stesso meccanismo (overlay + fetch di un frammento) già usato per
    il dettaglio di un oggetto, vedi initDetailPanel in dashboard.js,
    esteso per intercettare anche il click su una riga valigia nella
    carta d'imbarco (.bp-luggage-row).

    Se la valigia è CONDIVISA, elenca gli oggetti di TUTTI i
    collaboratori che ci hanno messo qualcosa dentro (stesso criterio
    di trip_stats: TripItemQty non filtrata per utente), con accanto
    chi ce l'ha messo — non solo i propri.
    """
    trip = get_accessible_trip_or_403(trip_id)
    tl = TripLuggage.query.filter_by(id=trip_luggage_id, trip_id=trip.id).first_or_404()
    accessible_user_ids = {tl.user_id} | tl.shared_with_user_ids()
    if current_user.id not in accessible_user_ids:
        abort(403)

    # Solo le cose di chi è ANCORA collaboratore del viaggio (quelle di
    # un ex collaboratore restano nel database ma non si mostrano — vedi
    # Trip.collaborator_ids), con lo stesso criterio usato per il peso
    # della valigia in utils.trip_stats: i due numeri devono coincidere.
    still_in_trip = trip.collaborator_ids()
    qty_rows = (
        TripItemQty.query.filter_by(trip_luggage_id=tl.id)
        .join(TripItem)
        .filter(TripItem.trip_id == trip.id, TripItem.user_id.in_(still_in_trip))
        .filter(TripItemQty.quantity > 0)
        .all()
    )
    variant_qty_rows = (
        TripItemVariantQty.query.filter_by(trip_luggage_id=tl.id)
        .join(TripItem)
        .filter(TripItem.trip_id == trip.id, TripItem.user_id.in_(still_in_trip))
        .filter(TripItemVariantQty.quantity > 0)
        .all()
    )

    # Un'unica lista mista (oggetti semplici + modelli), ordinata per
    # nome oggetto poi per chi l'ha inserito — più leggibile che due
    # elenchi separati per chi apre il pannello.
    contents = []
    for q in qty_rows:
        contents.append({
            "item_name": q.trip_item.display_name,
            "variant_name": None,
            "quantity": q.quantity,
            "added_by": q.trip_item.user,
            "weight_grams": q.trip_item.display_weight_grams,
        })
    for vq in variant_qty_rows:
        # display_*: in un viaggio concluso valgono nome e peso di allora,
        # e oggetto/modello possono non esistere più nel catalogo.
        contents.append({
            "item_name": vq.trip_item.display_name,
            "variant_name": vq.display_description,
            "quantity": vq.quantity,
            "added_by": vq.trip_item.user,
            "weight_grams": vq.display_weight_grams,
        })
    contents.sort(key=lambda c: (c["item_name"].lower(), c["variant_name"] or "", c["added_by"].display_name.lower()))

    total_weight_grams = sum((c["weight_grams"] or 0) * c["quantity"] for c in contents)

    return render_template(
        "trips/_luggage_detail_panel.html",
        trip=trip, trip_luggage=tl, contents=contents,
        total_weight_grams=total_weight_grams,
        is_shared=tl.is_shared,
    )


def _calendar_options(ti):
    """
    Le "opzioni" assegnabili ai giorni per una riga del viaggio: un
    modello impacchettato per opzione, o l'oggetto se non ha modelli,
    ciascuna con quante unità ne hai in valigia (`packed_qty`). Usata
    dal Calendario e dal riquadro "Ogni giorno", che devono contare le
    stesse cose.

    La capacità di un'opzione è SEMPRE quante unità ne hai
    impacchettate, MAI legata a Item.quantity_rule (bug reale: "se ho 2
    modelli di camicia bianca a righe blu, devo poterla usare in due
    giorni, non 3" — con la regola "Manuale" restava selezionabile
    all'infinito). quantity_rule decide solo quanto SUGGERIRE di
    impacchettare.

    Ed è PER SINGOLA OPZIONE, non condivisa tra i modelli di uno stesso
    oggetto (bug reale: "mostra il numero complessivo e non quello
    effettivo dei modelli" — con un totale comune la STESSA camicia
    bianca restava assegnabile finché gli altri modelli avevano unità).
    """
    if ti.item.has_variants:
        packed_by_variant = {}
        for vq in ti.variant_quantities:
            if vq.quantity > 0:
                packed_by_variant[vq.item_variant_id] = packed_by_variant.get(vq.item_variant_id, 0) + vq.quantity
        return [{
            "key": f"{ti.id}-{v.id}", "trip_item": ti, "variant": v,
            "label": f"{ti.item.name} — {v.description}",
            "packed_qty": packed_by_variant[v.id],
        } for v in ti.item.variants if packed_by_variant.get(v.id, 0) > 0]
    if ti.total_qty > 0:
        return [{"key": str(ti.id), "trip_item": ti, "variant": None, "label": ti.item.name, "packed_qty": ti.total_qty}]
    return []


def _build_calendar_days(trip, user):
    """
    Calcola tutto il necessario alla sezione "Calendario" (vedi
    calendar() più sotto per i dettagli su regole/esclusioni) —
    condivisa dalla pagina GET e dal frammento AJAX ri-renderizzato
    dopo ogni assegna/rimuovi/imposta luogo, così le due strade non
    possono mai disallinearsi. Ritorna (days, has_packed_items).
    """
    trip_items = TripItem.query.filter_by(trip_id=trip.id, user_id=user.id).all()
    trip_items.sort(key=lambda ti: ti.display_name.lower())

    if trip.is_frozen:
        return _build_frozen_calendar_days(trip, trip_items)

    options = []
    for ti in trip_items:
        if ti.item is None:
            # Riga rimasta da quando il viaggio era concluso (oggetto poi
            # eliminato dal catalogo): non è più assegnabile a un giorno.
            continue
        options.extend(_calendar_options(ti))

    options_by_key = {o["key"]: o for o in options}

    assignments_by_day = {}
    assigned_count_by_key = {}  # key -> quante volte, in TUTTO il viaggio, è già assegnata QUESTA specifica opzione
    for ti in trip_items:
        for a in ti.day_assignments:
            key = f"{a.trip_item_id}-{a.item_variant_id}" if a.item_variant_id else str(a.trip_item_id)
            option = options_by_key.get(key)
            if not option:
                continue
            assignments_by_day.setdefault(a.day, []).append(option)
            assigned_count_by_key[key] = assigned_count_by_key.get(key, 0) + 1

    # Quante unità restano ancora da assegnare — calcolato una volta,
    # uguale su tutti i giorni: è un totale sull'intero viaggio (non
    # "per giorno"), per QUESTA specifica opzione. SEMPRE applicato, per
    # qualunque oggetto (vedi commento sopra).
    for o in options:
        used = assigned_count_by_key.get(o["key"], 0)
        o["remaining"] = max(0, o["packed_qty"] - used)

    locations_by_day = {}
    for loc in TripDayLocation.query.filter_by(trip_id=trip.id).order_by(TripDayLocation.sort_order, TripDayLocation.id).all():
        locations_by_day.setdefault(loc.day, []).append(loc)

    days = []
    for day in trip.date_range():
        assigned = sorted(assignments_by_day.get(day, []), key=lambda o: o["label"].lower())
        assigned_keys = {o["key"] for o in assigned}
        day_available = [
            o for o in options
            if o["key"] not in assigned_keys and o["remaining"] > 0
        ]
        # Di default, nella sezione Calendario, solo i VESTITI —
        # richiesta esplicita: "mostriamo solo i vestiti di default: se
        # devo selezionare altri oggetti, usiamo un elenco a parte".
        # Category.is_clothing è una spunta libera dell'utente per
        # categoria (vedi models.py) — un oggetto la cui categoria non
        # è così marcata finisce nell'elenco separato, non sparisce.
        available_clothes = [o for o in day_available if o["trip_item"].item.category.is_clothing]
        available_other = [o for o in day_available if not o["trip_item"].item.category.is_clothing]

        locations = locations_by_day.get(day, [])
        for loc in locations:
            loc.weather = ensure_weather_cached(loc)

        days.append({
            "date": day, "assigned": assigned,
            "available_clothes": available_clothes, "available_other": available_other,
            "locations": locations,
            "within_forecast_horizon": date.today() <= day <= date.today() + timedelta(days=WEATHER_FORECAST_HORIZON_DAYS),
        })

    db.session.commit()  # salva eventuali previsioni appena richieste/aggiornate da ensure_weather_cached (no-op se nessuna era scaduta)

    return days, bool(options)


def _is_clothing(ti):
    """Riga di un vestito ancora nel catalogo: in vista nel riquadro "Ogni giorno" (gli altri in una tendina)."""
    return ti.item is not None and ti.item.category is not None and ti.item.category.is_clothing


def _every_day_rows(trip, user):
    """
    Righe del riquadro "Ogni giorno" del Calendario: una per oggetto
    impacchettato (non per modello: si spunta "Boxer", e i modelli si
    alternano sui giorni). `is_clothing` separa i vestiti, in vista, dagli
    altri oggetti, in una tendina chiusa — come nei giorni (v3.34.1,
    richiesta: "di default ci vanno i vestiti", ma "lascia scegliere a me
    se aggiungere altro"; la 3.34.0 li mescolava, spazzolino compreso). `checked` viene da Item.every_day; finché non
    se n'è spuntato nessuno si propongono gli oggetti a regola "Per
    giorno", pensati per un'unità al giorno.
    """
    n_days = len(list(trip.date_range()))
    rows = []
    for ti in TripItem.query.filter_by(trip_id=trip.id, user_id=user.id).all():
        options = _calendar_options(ti) if ti.item is not None else []
        if not options:
            continue
        rows.append({
            "trip_item": ti, "n_days": n_days, "is_clothing": _is_clothing(ti),
            "packed": sum(o["packed_qty"] for o in options),
            "covered": len({a.day for a in ti.day_assignments}),
        })
    rows.sort(key=lambda r: r["trip_item"].display_name.lower())
    ever_chosen = Item.query.filter_by(owner_id=user.id, every_day=True).first() is not None
    for r in rows:
        item = r["trip_item"].item
        # Proposta iniziale solo tra i vestiti: uno spazzolino "Per giorno"
        # non va spuntato da solo in una tendina chiusa.
        r["checked"] = item.every_day if ever_chosen else (r["is_clothing"] and item.quantity_rule == QuantityRule.PER_DAY)
    return rows


def _build_frozen_calendar_days(trip, trip_items):
    """
    Calendario di un viaggio CONCLUSO: sola lettura. Mostra, giorno per
    giorno, ciò che era stato assegnato, con l'etichetta di allora
    (TripItemDayAssignment.snap_label) — niente elenco di cose ancora
    assegnabili, e nessun calcolo che dipenda dal catalogo di oggi (un
    modello eliminato dopo il rientro farebbe altrimenti sparire dal
    calendario ciò che si era indossato quel giorno).
    """
    assignments_by_day = {}
    for ti in trip_items:
        for a in ti.day_assignments:
            assignments_by_day.setdefault(a.day, []).append({
                "key": f"{a.trip_item_id}-{a.item_variant_id}" if a.item_variant_id else str(a.trip_item_id),
                "trip_item": ti, "variant": a.item_variant, "label": a.display_label,
            })

    locations_by_day = {}
    for loc in TripDayLocation.query.filter_by(trip_id=trip.id).order_by(TripDayLocation.sort_order, TripDayLocation.id).all():
        loc.weather = json.loads(loc.weather_json) if loc.weather_json else None  # solo ciò che era già salvato: nessuna richiesta
        locations_by_day.setdefault(loc.day, []).append(loc)

    days = [{
        "date": day,
        "assigned": sorted(assignments_by_day.get(day, []), key=lambda o: o["label"].lower()),
        "available_clothes": [], "available_other": [],
        "locations": locations_by_day.get(day, []),
        "within_forecast_horizon": False,
    } for day in trip.date_range()]
    return days, True


def _is_ajax_request():
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _calendar_frozen_response(trip):
    """Risposta a chi prova a cambiare le assegnazioni del Calendario di un viaggio concluso."""
    if _is_ajax_request():
        return _render_calendar_fragment(trip, toast=FROZEN_MESSAGE)
    flash(FROZEN_MESSAGE, "error")
    return redirect(url_for("trips.calendar", trip_id=trip.id))


def _render_calendar_fragment(trip, toast=None, toast_kind="error"):
    days, has_packed_items = _build_calendar_days(trip, current_user)
    return render_template(
        "trips/_calendar_days.html", trip=trip, days=days, has_packed_items=has_packed_items,
        toast=toast, toast_kind=toast_kind,
        frozen=trip.is_frozen, every_day_rows=[] if trip.is_frozen else _every_day_rows(trip, current_user),
    )


@trips_bp.route("/<int:trip_id>/calendario")
@login_required
def calendar(trip_id):
    """
    Sezione "Calendario": associa gli oggetti già impacchettati (in una
    valigia propria) ai singoli giorni del viaggio — richiesta
    esplicita. Personale come il pannello Valigia: ogni collaboratore
    pianifica i PROPRI oggetti sui PROPRI giorni, indipendentemente
    dagli altri (stessa logica di isolamento di TripItem). Il LUOGO
    (e il meteo) di un giorno, invece, è condiviso a livello di
    viaggio — vedi TripDayLocation in models.py.

    L'unità assegnabile non è sempre "l'oggetto": se ha dei MODELLI
    (Item.has_variants), ogni modello EFFETTIVAMENTE impacchettato
    (quantità > 0 in una valigia) è una opzione A SÉ — richiesta
    esplicita: "ogni elemento, se presenta dei modelli, devo
    specificare quale". La "chiave" di un'opzione è una stringa
    "<trip_item_id>" (oggetto senza modelli) o
    "<trip_item_id>-<item_variant_id>" (un modello specifico) — usata
    sia per le caselle di selezione del modulo sia per confrontare cosa
    è già assegnato a un giorno.

    Un oggetto a regola "Per giorno" (QuantityRule.PER_DAY — quantità
    calcolata sui giorni di viaggio, es. calzini) si usa UNA VOLTA SOLA
    al giorno per costruzione: ogni unità impacchettata (`packed_qty`)
    può quindi comparire come "disponibile" al massimo tante volte
    quante ne hai, in TOTALE, su tutti i giorni del viaggio insieme —
    una volta esaurite, l'opzione sparisce dai giorni ancora liberi
    (richiesta esplicita: "bisogna escluderli dai giorni successivi
    una volta selezionati"). Un oggetto a regola diversa (Manuale/
    Fissa: tipicamente riutilizzabile, es. una giacca) NON ha questo
    limite: resta assegnabile a un numero qualunque di giorni.

    Aggiungere/togliere un oggetto (e impostare il luogo di un giorno)
    avviene TUTTO senza ricaricare la pagina (richiesta esplicita):
    vedi initCalendarAjax in dashboard.js, che intercetta l'invio dei
    moduli e sostituisce il contenuto di .calendar-days con il
    frammento HTML che le route sottostanti restituiscono quando la
    richiesta arriva con l'header X-Requested-With (vedi _is_ajax_request) —
    i moduli restano normali <form method="post"> anche per chi non ha
    JavaScript, che continua a funzionare con un ricaricamento pagina.
    """
    trip = get_accessible_trip_or_403(trip_id)
    days, has_packed_items = _build_calendar_days(trip, current_user)
    return render_template(
        "trips/calendar.html", trip=trip, days=days, has_packed_items=has_packed_items, frozen=trip.is_frozen,
        every_day_rows=[] if trip.is_frozen else _every_day_rows(trip, current_user),
    )


@trips_bp.route("/<int:trip_id>/calendario/assegna", methods=["POST"])
@login_required
def calendar_assign(trip_id):
    """
    Aggiunge al giorno indicato TUTTE le opzioni selezionate in un
    colpo solo (richiesta esplicita: "devo poter aggiungere molti
    elementi per giorno, non uno solo") — il modulo invia un elenco di
    chiavi "<trip_item_id>" o "<trip_item_id>-<item_variant_id>" (vedi
    calendar() sopra), una per ogni voce scelta tra le caselle. Ogni
    chiave viene validata (l'oggetto/modello deve appartenere
    all'utente corrente E risultare davvero impacchettato) — una
    chiave non valida viene semplicemente ignorata, non blocca le
    altre.
    """
    trip = get_accessible_trip_or_403(trip_id)
    if trip.is_frozen:
        return _calendar_frozen_response(trip)
    day_str = request.form.get("day", "")
    option_keys = request.form.getlist("options")

    from datetime import datetime as dt
    try:
        day = dt.strptime(day_str, "%Y-%m-%d").date()
    except ValueError:
        abort(400)
    if day < trip.start_date or day > trip.end_date:
        abort(400)

    added = 0
    rejected = 0
    for key in option_keys:
        if "-" in key:
            ti_id_str, variant_id_str = key.split("-", 1)
            variant_id = int(variant_id_str) if variant_id_str.isdigit() else None
        else:
            ti_id_str, variant_id = key, None
        if not ti_id_str.isdigit():
            continue
        ti_id = int(ti_id_str)

        ti = TripItem.query.filter_by(id=ti_id, trip_id=trip.id, user_id=current_user.id).first()
        if not ti:
            continue
        if variant_id is not None:
            packed_this_option = sum(vq.quantity for vq in ti.variant_quantities if vq.item_variant_id == variant_id)
        else:
            packed_this_option = ti.total_qty
        if packed_this_option <= 0:
            continue  # QUESTO modello (o l'oggetto, se non ne ha) non risulta impacchettato: chiave non valida, ignorata

        # La capacità di UN'OPZIONE nel Calendario (un modello specifico,
        # o l'oggetto se non ne ha) è SEMPRE limitata a quante unità
        # DI QUELLA SPECIFICA opzione hai impacchettato in TOTALE sul
        # viaggio — MAI legata a Item.quantity_rule (bug reale
        # segnalato, due volte: "se ho 2 modelli di camicia bianca a
        # righe blu, devo poterla usare in due giorni, non 3"), e MAI
        # condivisa con GLI ALTRI modelli dello stesso oggetto (bug
        # reale segnalato una terza volta: "mostra il numero
        # complessivo e non quello effettivo dei modelli" — un pool
        # condiviso tra modelli permetteva di riassegnare la STESSA
        # camicia bianca a un secondo giorno finché restava capienza
        # aggregata, anche se quella specifica non ne aveva più).
        # Stesso limite già applicato lato visualizzazione (vedi
        # _build_calendar_days), riapplicato qui perché il modulo
        # potrebbe arrivare con una selezione non più valida (es. due
        # schede aperte contemporaneamente) — segnalato all'utente
        # (vedi "rejected" più sotto), non più ignorato in silenzio.
        already = TripItemDayAssignment.query.filter_by(trip_item_id=ti.id, item_variant_id=variant_id).count()
        if already >= packed_this_option:
            rejected += 1
            continue

        exists = TripItemDayAssignment.query.filter_by(
            trip_item_id=ti.id, item_variant_id=variant_id, day=day
        ).first()
        if not exists:
            db.session.add(TripItemDayAssignment(trip_item_id=ti.id, item_variant_id=variant_id, day=day))
            db.session.flush()  # così il conteggio "already" sopra vede subito questa riga, anche con chiavi ripetute nella stessa selezione
            added += 1

    message = None
    if added:
        db.session.commit()
        message = f"{added} oggetti aggiunti a {day.strftime('%d/%m/%Y')}."
    if rejected:
        capacity_msg = (
            f"{rejected} " + ("oggetto non aggiunto" if rejected == 1 else "oggetti non aggiunti")
            + ": non ne hai più a disposizione (già assegnati ad altri giorni)."
        )
        message = f"{message} {capacity_msg}" if message else capacity_msg

    if message and not _is_ajax_request():
        flash(message, "success" if added and not rejected else "error" if rejected and not added else "info")

    if _is_ajax_request():
        return _render_calendar_fragment(trip, toast=message, toast_kind="success" if added and not rejected else "error")
    return redirect(url_for("trips.calendar", trip_id=trip.id))


@trips_bp.route("/<int:trip_id>/calendario/ogni-giorno", methods=["POST"])
@login_required
def calendar_every_day(trip_id):
    """
    Riquadro "Ogni giorno" del Calendario (richiesta: "selezionare alcune
    cose che metterò tutti i giorni, così da accorciare i tempi — boxer,
    calzini"). Con `azione=metti` ogni oggetto spuntato va in ogni giorno
    che non ne ha già uno, finché ne hai in valigia: se ha dei modelli si
    alternano (il giorno prende quello con più unità ancora libere, e a
    parità uno diverso dal giorno prima — cinque boxer diversi, uno al
    giorno, invece dello stesso finché finisce). Gli stessi limiti di
    calendar_assign: un'unità impacchettata vale un giorno.
    Con `azione=togli` gli oggetti spuntati spariscono da tutti i giorni.

    La scelta resta sull'oggetto del catalogo (Item.every_day) per i
    viaggi seguenti, solo per gli oggetti tuoi: quello di un altro
    utente non si tocca.
    """
    trip = get_accessible_trip_or_403(trip_id)
    if trip.is_frozen:
        return _calendar_frozen_response(trip)
    action = request.form.get("azione", "metti")
    chosen_ids = {int(v) for v in request.form.getlist("trip_item_ids") if v.isdigit()}
    shown_ids = {int(v) for v in request.form.getlist("shown_ids") if v.isdigit()}
    mine = {ti.id: ti for ti in TripItem.query.filter_by(trip_id=trip.id, user_id=current_user.id).all()
            if ti.item is not None}
    chosen = [mine[i] for i in sorted(chosen_ids) if i in mine]

    message = None
    ok = True
    if action == "togli":
        removed = 0
        for ti in chosen:
            for a in list(ti.day_assignments):
                db.session.delete(a)
                removed += 1
        db.session.commit()
        message = (f"Tolti da tutti i giorni: {', '.join(ti.display_name for ti in chosen)}."
                   if removed else "Niente da togliere.")
    else:
        if action == "metti":
            for i in shown_ids & set(mine):
                item = mine[i].item
                if item.owner_id == current_user.id:
                    item.every_day = i in chosen_ids
        days = list(trip.date_range())
        added = 0
        short = []
        for ti in chosen:
            options = _calendar_options(ti)
            used = {}
            for a in ti.day_assignments:
                key = f"{a.trip_item_id}-{a.item_variant_id}" if a.item_variant_id else str(a.trip_item_id)
                used[key] = used.get(key, 0) + 1
            remaining = {o["key"]: o["packed_qty"] - used.get(o["key"], 0) for o in options}
            covered = {a.day for a in ti.day_assignments}
            missing = 0
            last_key = None
            for day in days:
                if day in covered:
                    continue
                free = [o for o in options if remaining[o["key"]] > 0]
                if not free:
                    missing += 1
                    continue
                best = max(remaining[o["key"]] for o in free)
                pick = next((o for o in free if remaining[o["key"]] == best and o["key"] != last_key),
                            next(o for o in free if remaining[o["key"]] == best))
                db.session.add(TripItemDayAssignment(
                    trip_item_id=ti.id, item_variant_id=pick["variant"].id if pick["variant"] else None, day=day,
                ))
                remaining[pick["key"]] -= 1
                last_key = pick["key"]
                added += 1
            if missing:
                short.append(f"{ti.display_name}: {missing} giorn{'o' if missing == 1 else 'i'} scopert{'o' if missing == 1 else 'i'}")
        db.session.commit()
        if not chosen:
            message = "Scelta salvata: nessun oggetto da mettere ogni giorno."
        elif added:
            message = f"Aggiunti {added} oggetti ai giorni del viaggio."
        else:
            message = "Erano già in tutti i giorni."
        if short:
            message += " Non ne hai abbastanza in valigia — " + "; ".join(short) + "."
            ok = bool(added)

    if _is_ajax_request():
        return _render_calendar_fragment(trip, toast=message, toast_kind="success" if ok else "error")
    flash(message, "success" if ok else "error")
    return redirect(url_for("trips.calendar", trip_id=trip.id))


@trips_bp.route("/<int:trip_id>/calendario/rimuovi", methods=["POST"])
@login_required
def calendar_unassign(trip_id):
    trip = get_accessible_trip_or_403(trip_id)
    if trip.is_frozen:
        return _calendar_frozen_response(trip)
    trip_item_id = request.form.get("trip_item_id", type=int)
    variant_id = request.form.get("item_variant_id", type=int)  # assente/vuoto -> None
    day_str = request.form.get("day", "")

    ti = TripItem.query.filter_by(id=trip_item_id, trip_id=trip.id, user_id=current_user.id).first_or_404()

    from datetime import datetime as dt
    try:
        day = dt.strptime(day_str, "%Y-%m-%d").date()
    except ValueError:
        abort(400)

    assignment = TripItemDayAssignment.query.filter_by(
        trip_item_id=ti.id, item_variant_id=variant_id, day=day
    ).first()
    if assignment:
        db.session.delete(assignment)
        db.session.commit()

    if _is_ajax_request():
        return _render_calendar_fragment(trip)
    return redirect(url_for("trips.calendar", trip_id=trip.id))


@trips_bp.route("/<int:trip_id>/calendario/cerca-luogo")
@login_required
def calendar_search_place(trip_id):
    """
    Cerca un luogo per nome (Open-Meteo Geocoding, gratuita, senza
    chiave — vedi geocode_place in utils.py) per il selettore "Imposta
    luogo" di un giorno — richiesta esplicita. Risposta JSON, chiamata
    via fetch mentre si digita (vedi initCalendarAjax in dashboard.js).
    """
    get_accessible_trip_or_403(trip_id)
    query = request.args.get("q", "")
    results = geocode_place(query)
    return jsonify({"results": results})


@trips_bp.route("/<int:trip_id>/calendario/<day_str>/luogo", methods=["POST"])
@login_required
def calendar_set_location(trip_id, day_str):
    """
    Aggiunge un luogo per un giorno del viaggio — a livello di viaggio,
    non personale (vedi TripDayLocation) — e richiede subito le
    previsioni meteo per quel giorno e quel luogo. AGGIUNGE, non
    sostituisce: un giorno può avere più luoghi (richiesta esplicita:
    "a volte capita di andare in più città diverse... la possibilità
    di inserire più luoghi nello stesso giorno, aggiungendoli uno ad
    uno") — per cambiare un luogo già impostato, prima lo si toglie
    (calendar_remove_location) e poi se ne aggiunge un altro.
    """
    trip = get_accessible_trip_or_403(trip_id)

    from datetime import datetime as dt
    try:
        day = dt.strptime(day_str, "%Y-%m-%d").date()
    except ValueError:
        abort(400)
    if day < trip.start_date or day > trip.end_date:
        abort(400)

    place_name = (request.form.get("place_name") or "").strip()
    latitude = request.form.get("latitude", type=float)
    longitude = request.form.get("longitude", type=float)
    if not place_name or latitude is None or longitude is None:
        abort(400)

    max_sort_order = db.session.query(db.func.max(TripDayLocation.sort_order)).filter_by(
        trip_id=trip.id, day=day
    ).scalar() or 0
    location = TripDayLocation(
        trip_id=trip.id, day=day, place_name=place_name, latitude=latitude, longitude=longitude,
        sort_order=max_sort_order + 1,
    )
    db.session.add(location)
    db.session.commit()
    ensure_weather_cached(location)
    db.session.commit()

    if _is_ajax_request():
        return _render_calendar_fragment(trip)
    return redirect(url_for("trips.calendar", trip_id=trip.id))


@trips_bp.route("/<int:trip_id>/calendario/luogo/<int:location_id>/rimuovi", methods=["POST"])
@login_required
def calendar_remove_location(trip_id, location_id):
    trip = get_accessible_trip_or_403(trip_id)
    location = TripDayLocation.query.filter_by(id=location_id, trip_id=trip.id).first_or_404()
    db.session.delete(location)
    db.session.commit()

    if _is_ajax_request():
        return _render_calendar_fragment(trip)
    return redirect(url_for("trips.calendar", trip_id=trip.id))


@trips_bp.route("/<int:trip_id>/calendario/<day_str>/luoghi/riordina", methods=["POST"])
@login_required
def calendar_reorder_locations(trip_id, day_str):
    """
    Salva il nuovo ordine di visita tra i luoghi di UN giorno (richiesta
    esplicita: "devo poter ordinare i luoghi... se ne ho più di uno")
    — trascinabile, stesso meccanismo di initDragReorder già usato per
    categorie/oggetti. JSON: {"location_ids": [...]}, l'ordine
    dell'elenco DIVENTA il nuovo sort_order.
    """
    trip = get_accessible_trip_or_403(trip_id)

    from datetime import datetime as dt
    try:
        day = dt.strptime(day_str, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"ok": False, "error": "Data non valida."}), 400

    location_ids = (request.get_json(silent=True) or {}).get("location_ids", [])
    locations = TripDayLocation.query.filter_by(trip_id=trip.id, day=day).all()
    locations_by_id = {loc.id: loc for loc in locations}

    for index, loc_id in enumerate(location_ids):
        loc = locations_by_id.get(loc_id)
        if loc:
            loc.sort_order = index
    db.session.commit()

    return jsonify({"ok": True})


@trips_bp.route("/<int:trip_id>/oggetti/<int:trip_item_id>/reset", methods=["POST"])
@login_required
def reset_trip_item(trip_id, trip_item_id):
    """
    Azzera TUTTO ciò che riguarda "quanto è pronto" per questo oggetto,
    in questo viaggio: quantità per valigia, quantità per modello (in
    OGNI valigia), e indossato — mai l'obiettivo né "da comprare", che
    restano impostazioni intenzionali dell'utente, non dati "da
    riempire". Pensato come rimedio pratico contro eventuali residui
    inconsistenti (es. da bug ormai corretti ma i cui effetti erano già
    stati salvati) — più semplice ed affidabile che inseguire la causa
    esatta di un singolo caso: si riparte da zero per quell'oggetto.
    """
    trip = get_accessible_trip_or_403(trip_id)
    trip_item = TripItem.query.filter_by(id=trip_item_id, trip_id=trip.id).first_or_404()
    if trip_item.user_id != current_user.id:
        abort(403)
    if trip.is_frozen:
        flash(FROZEN_MESSAGE, "error")
        return redirect(url_for("trips.workspace", trip_id=trip.id))

    for q in list(trip_item.quantities):
        db.session.delete(q)
    for vq in list(trip_item.variant_quantities):
        db.session.delete(vq)
    trip_item.indossato_qty = 0
    db.session.commit()

    flash(f'"{trip_item.display_name}" azzerato per questo viaggio (obiettivo e "da comprare" invariati).', "success")
    return redirect(url_for("trips.workspace", trip_id=trip.id))


@trips_bp.route("/<int:trip_id>/reset-tutti-oggetti", methods=["POST"])
@login_required
def reset_all_trip_items(trip_id):
    """Come reset_trip_item, ma per TUTTI gli oggetti del viaggio (solo i propri, non quelli di altri collaboratori)."""
    trip = get_accessible_trip_or_403(trip_id)
    if trip.is_frozen:
        flash(FROZEN_MESSAGE, "error")
        return redirect(_settings_url(trip, "altro"))
    my_items = TripItem.query.filter_by(trip_id=trip.id, user_id=current_user.id).all()

    count = 0
    for trip_item in my_items:
        changed = bool(trip_item.quantities) or bool(trip_item.variant_quantities) or trip_item.indossato_qty
        for q in list(trip_item.quantities):
            db.session.delete(q)
        for vq in list(trip_item.variant_quantities):
            db.session.delete(vq)
        trip_item.indossato_qty = 0
        if changed:
            count += 1
    db.session.commit()

    flash(f'{count} oggetti azzerati per questo viaggio (obiettivi e "da comprare" invariati).', "success")
    return redirect(_settings_url(trip, "altro"))
