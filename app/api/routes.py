"""
api/routes.py
==============
Endpoint JSON usati dal JavaScript della dashboard per le modifiche al
volo. La lista da mettere in valigia è personale: quasi tutti questi
endpoint verificano che il TripItem coinvolto appartenga proprio
all'utente autenticato (`trip_item.user_id == current_user.id`), non
solo che il viaggio sia accessibile — altrimenti un collaboratore
potrebbe modificare la lista di un altro.
"""

from flask import Blueprint, request, jsonify, url_for
from flask_login import login_required, current_user

from app.extensions import db
from app.models import TripItem, TripItemQty, TripLuggage, User

api_bp = Blueprint("api", __name__)


def _forbidden():
    return jsonify({"ok": False, "error": "Non hai accesso a questo oggetto."}), 403


def _get_own_trip_item(trip_item_id):
    """Recupera un TripItem verificando che appartenga all'utente corrente. None se non trovato/non tuo."""
    if trip_item_id is None:
        return None
    ti = db.session.get(TripItem, trip_item_id)
    if ti is None:
        return None
    if ti.user_id != current_user.id:
        return None
    if not ti.trip.is_accessible_by(current_user):
        return None
    return ti


def _frozen():
    """Risposta per chi prova a modificare la lista di un viaggio concluso (vedi Trip.frozen_at)."""
    return jsonify({
        "ok": False,
        "error": "Questo viaggio è concluso: la lista è congelata. Per modificarla, sposta la data di ritorno.",
    }), 409


def _as_int(value):
    """Intero da un valore arrivato via JSON, oppure None se non lo è (mai un'eccezione: i dati arrivano dal client)."""
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _stats_with_badges(trip, user) -> dict:
    """Statistiche del viaggio + i due conteggi dei pallini "da comprare" (vedi utils.shopping_badge_counts)."""
    from app.utils import trip_stats, shopping_badge_counts

    stats = trip_stats(trip, user)
    stats.update(shopping_badge_counts(user, trip))
    return stats


def _trip_item_payload(trip_item: TripItem) -> dict:
    mismatch_message = None
    if trip_item.item is not None and trip_item.item.default_luggage_type:
        mismatch_message = f"{trip_item.item.name} {trip_item.item.mismatch_hint}"

    return {
        "trip_item_id": trip_item.id,
        "total_qty": trip_item.total_qty,
        "total_ready_qty": trip_item.total_ready_qty,
        "owned_qty": trip_item.owned_qty,
        "target_qty": trip_item.target_qty,
        "missing_qty": trip_item.missing_qty,
        "indossato_qty": trip_item.indossato_qty,
        "status": trip_item.status,
        "status_label": trip_item.status_label,
        "is_overflowing": trip_item.is_overflowing,
        "quantities": {q.trip_luggage_id: q.quantity for q in trip_item.quantities},
        # Per ciascuna valigia con quantità impostata, indica se è "sbagliata"
        # rispetto alla tipologia predefinita dell'oggetto (solo un avviso,
        # mai un blocco). Il messaggio è lo stesso per tutte, cambia solo
        # QUALE valigia risulta segnalata.
        "mismatches": {q.trip_luggage_id: trip_item.has_luggage_mismatch(q.trip_luggage_id) for q in trip_item.quantities},
        "mismatch_message": mismatch_message,
        "variants_total_qty": trip_item.variants_total_qty,
        # Per ciascun modello, quante unità in CIASCUNA valigia — usato
        # dalla finestra di scelta del modello per precompilare i valori
        # correnti quando la si riapre.
        "variant_quantities": _variant_quantities_by_variant_and_luggage(trip_item),
        # Totale (di TUTTI i modelli insieme) per ciascuna valigia —
        # usato per aggiornare lo stepper della valigia dopo un
        # salvataggio, esattamente come "quantities" sopra per un
        # oggetto senza modelli.
        "variant_luggage_totals": _variant_totals_by_luggage(trip_item),
        "stats": _stats_with_badges(trip_item.trip, current_user),
    }


def _variant_quantities_by_variant_and_luggage(trip_item: TripItem) -> dict:
    result: dict = {}
    for vq in trip_item.variant_quantities:
        result.setdefault(vq.item_variant_id, {})[vq.trip_luggage_id] = vq.quantity
    return result


def _variant_totals_by_luggage(trip_item: TripItem) -> dict:
    result: dict = {}
    for vq in trip_item.variant_quantities:
        result[vq.trip_luggage_id] = result.get(vq.trip_luggage_id, 0) + vq.quantity
    return result


@api_bp.route("/quantita", methods=["POST"])
@login_required
def update_quantity():
    data = request.get_json(silent=True) or {}
    trip_item = _get_own_trip_item(_as_int(data.get("trip_item_id")))
    if trip_item is None:
        return _forbidden()
    if trip_item.is_frozen:
        return _frozen()

    trip_luggage_id = _as_int(data.get("trip_luggage_id"))
    trip_luggage = db.session.get(TripLuggage, trip_luggage_id) if trip_luggage_id is not None else None
    if trip_luggage is None or trip_luggage.trip_id != trip_item.trip_id or not trip_luggage.is_usable_by(current_user.id):
        return jsonify({"ok": False, "error": "Valigia non valida."}), 404

    quantity = _as_int(data.get("quantity"))
    if quantity is None:
        return jsonify({"ok": False, "error": "Quantità non valida."}), 400
    quantity = max(0, min(quantity, 999))

    qty_row = next((q for q in trip_item.quantities if q.trip_luggage_id == trip_luggage.id), None)
    if qty_row is None:
        qty_row = TripItemQty(trip_item_id=trip_item.id, trip_luggage_id=trip_luggage.id, quantity=quantity)
        db.session.add(qty_row)
    else:
        qty_row.quantity = quantity

    # "Da comprare" NON viene toccato qui: è un numero che decide solo
    # l'utente (vedi /api/mancante). Prima veniva abbassato in silenzio
    # a "quanto c'è già nelle valigie" ad ogni tocco su uno stepper —
    # segnavi 3 pezzi da comprare, ne mettevi 1 in valigia e sulla lista
    # della spesa ne restava 1; riportando la valigia a 0 spariva del
    # tutto (bug reale).

    db.session.commit()
    payload = _trip_item_payload(trip_item)
    payload["ok"] = True
    return jsonify(payload)


@api_bp.route("/mancante", methods=["POST"])
@login_required
def update_missing_qty():
    data = request.get_json(silent=True) or {}
    trip_item = _get_own_trip_item(_as_int(data.get("trip_item_id")))
    if trip_item is None:
        return _forbidden()

    missing_qty = _as_int(data.get("missing_qty"))
    if missing_qty is None:
        return jsonify({"ok": False, "error": "Quantità non valida."}), 400

    # Nessun tetto legato alla quantità già nelle valigie: si può segnare
    # "da comprare" un numero qualunque di unità, a prescindere da quante
    # ne hai già smistate (bug reale corretto: prima restava bloccato a 1
    # se non avevi ancora messo nulla in una valigia — vedi CHANGELOG).
    trip_item.missing_qty = max(0, min(missing_qty, 999))
    db.session.commit()
    payload = _trip_item_payload(trip_item)
    payload["ok"] = True
    return jsonify(payload)


@api_bp.route("/acquistato", methods=["POST"])
@login_required
def mark_purchased():
    """
    Pulsante "Acquistato" della lista della spesa: azzera le unità "da
    comprare" di una voce. A differenza di /api/mancante (che modifica
    solo le PROPRIE righe), questo è aperto a QUALUNQUE collaboratore
    attuale del viaggio, anche per le voci degli altri — decisione
    esplicita: in famiglia capita di continuo di comprare qualcosa per
    un'altra persona, e chi lo compra deve poterlo spuntare. (Prima il
    pulsante passava da /api/mancante e, sulle voci altrui, rispondeva
    "Non hai accesso a questo oggetto".) Tocca SOLO "da comprare": le
    quantità nella lista dell'altra persona restano sue.
    """
    data = request.get_json(silent=True) or {}
    trip_item_id = _as_int(data.get("trip_item_id"))
    trip_item = db.session.get(TripItem, trip_item_id) if trip_item_id is not None else None
    if trip_item is None or not trip_item.trip.is_accessible_by(current_user):
        return _forbidden()
    # La voce deve essere di chi è ANCORA nel viaggio: quelle di un ex
    # collaboratore sono conservate ma nascoste, quindi non modificabili.
    if trip_item.user_id not in trip_item.trip.collaborator_ids():
        return _forbidden()

    trip_item.missing_qty = 0
    db.session.commit()

    if trip_item.user_id == current_user.id:
        payload = _trip_item_payload(trip_item)
    else:
        payload = {"trip_item_id": trip_item.id, "stats": _stats_with_badges(trip_item.trip, current_user)}
    payload["ok"] = True
    payload["is_mine"] = trip_item.user_id == current_user.id
    return jsonify(payload)


@api_bp.route("/indossato", methods=["POST"])
@login_required
def update_indossato_qty():
    """Imposta quante unità di un oggetto si indossano direttamente (non vanno in valigia)."""
    data = request.get_json(silent=True) or {}
    trip_item = _get_own_trip_item(_as_int(data.get("trip_item_id")))
    if trip_item is None:
        return _forbidden()
    if trip_item.is_frozen:
        return _frozen()

    qty = _as_int(data.get("quantity"))
    if qty is None:
        return jsonify({"ok": False, "error": "Quantità non valida."}), 400

    trip_item.indossato_qty = max(0, min(qty, 999))
    db.session.commit()
    payload = _trip_item_payload(trip_item)
    payload["ok"] = True
    return jsonify(payload)


@api_bp.route("/variante", methods=["POST"])
@login_required
def update_variant_qty():
    """
    Imposta quante unità di un MODELLO specifico (ItemVariant) si
    portano in QUESTA valigia, per questo viaggio. Il limite rispetto
    al posseduto (Item.owned_qty) è calcolato sulla SOMMA in TUTTE le
    valigie insieme — non ha senso possedere 2 camicie bianche e
    poterne mettere 2 in cabina E 2 in stiva contemporaneamente.
    """
    from app.models import ItemVariant, TripItemVariantQty, TripLuggage

    data = request.get_json(silent=True) or {}
    trip_item = _get_own_trip_item(_as_int(data.get("trip_item_id")))
    if trip_item is None:
        return _forbidden()
    if trip_item.is_frozen:
        return _frozen()

    variant_id = _as_int(data.get("item_variant_id"))
    variant = db.session.get(ItemVariant, variant_id) if variant_id is not None else None
    if variant is None or trip_item.item_id is None or variant.item_id != trip_item.item_id:
        return jsonify({"ok": False, "error": "Modello non valido."}), 404

    trip_luggage_id = _as_int(data.get("trip_luggage_id"))
    trip_luggage = db.session.get(TripLuggage, trip_luggage_id) if trip_luggage_id is not None else None
    if trip_luggage is None or trip_luggage.trip_id != trip_item.trip_id or not trip_luggage.is_usable_by(current_user.id):
        return jsonify({"ok": False, "error": "Valigia non valida."}), 404

    qty = _as_int(data.get("quantity"))
    if qty is None:
        return jsonify({"ok": False, "error": "Quantità non valida."}), 400
    qty = max(0, qty)

    # Somma nelle ALTRE valigie (per il limite rispetto al posseduto,
    # che vale sul totale, non per singola valigia).
    qty_in_other_luggages = sum(
        vq.quantity for vq in trip_item.variant_quantities
        if vq.item_variant_id == variant.id and vq.trip_luggage_id != trip_luggage.id
    )
    upper_bound = max(variant.owned_qty, 0)
    if qty_in_other_luggages + qty > upper_bound:
        remaining = max(upper_bound - qty_in_other_luggages, 0)
        return jsonify({
            "ok": False,
            "error": f'Ne possiedi solo {upper_bound} di "{variant.description}" (al massimo {remaining} qui, il resto è già in un\'altra valigia).',
        }), 400

    vq = next(
        (v for v in trip_item.variant_quantities
         if v.item_variant_id == variant.id and v.trip_luggage_id == trip_luggage.id),
        None,
    )
    if vq is None:
        vq = TripItemVariantQty(
            trip_item_id=trip_item.id, item_variant_id=variant.id,
            trip_luggage_id=trip_luggage.id, quantity=qty,
        )
        db.session.add(vq)
    else:
        vq.quantity = qty
    db.session.commit()

    payload = _trip_item_payload(trip_item)
    payload["ok"] = True
    return jsonify(payload)


@api_bp.route("/obiettivo", methods=["POST"])
@login_required
def update_target_qty():
    """Aggiorna la quantità 'obiettivo' per il viaggio (riferimento libero, non vincolante)."""
    data = request.get_json(silent=True) or {}
    trip_item = _get_own_trip_item(_as_int(data.get("trip_item_id")))
    if trip_item is None:
        return _forbidden()
    if trip_item.is_frozen:
        return _frozen()

    raw = data.get("target_qty")
    if raw in (None, ""):
        trip_item.target_qty = None
    else:
        target = _as_int(raw)
        if target is None:
            return jsonify({"ok": False, "error": "Quantità non valida."}), 400
        trip_item.target_qty = max(0, min(target, 999))

    db.session.commit()
    payload = _trip_item_payload(trip_item)
    payload["ok"] = True
    return jsonify(payload)


@api_bp.route("/assegna-acquisto", methods=["POST"])
@login_required
def assign_purchase():
    """Assegna (o rimuove l'assegnazione de) l'acquisto delle unità mancanti a un altro collaboratore."""
    data = request.get_json(silent=True) or {}
    trip_item = _get_own_trip_item(_as_int(data.get("trip_item_id")))
    if trip_item is None:
        return _forbidden()

    buyer_id = data.get("assigned_buyer_id")
    if buyer_id in (None, "", 0):
        trip_item.assigned_buyer_id = None
    else:
        buyer_id = _as_int(buyer_id)
        buyer = db.session.get(User, buyer_id) if buyer_id is not None else None
        if buyer is None or not trip_item.trip.is_accessible_by(buyer):
            return jsonify({"ok": False, "error": "Utente non valido per questo viaggio."}), 400
        trip_item.assigned_buyer_id = buyer.id

    db.session.commit()
    return jsonify({"ok": True, "assigned_buyer_id": trip_item.assigned_buyer_id})


@api_bp.route("/nota", methods=["POST"])
@login_required
def update_note():
    data = request.get_json(silent=True) or {}
    trip_item = _get_own_trip_item(_as_int(data.get("trip_item_id")))
    if trip_item is None:
        return _forbidden()

    trip_item.note = str(data.get("note") or "").strip()[:2000]
    db.session.commit()
    return jsonify({"ok": True, "note": trip_item.note})


@api_bp.route("/riordina-oggetti", methods=["POST"])
@login_required
def reorder_items():
    """
    Riordina (trascinamento) gli oggetti di UNA categoria del proprio
    catalogo, e porta subito il nuovo ordine nei viaggi non ancora
    conclusi (v3.29.0). Prima l'ordine del catalogo arrivava solo nei
    viaggi creati dopo, o premendo "Ricalcola" (segnalato: "non viene
    aggiornato se li ordino dal catalogo"). Riordinare DENTRO un viaggio
    resta invece una cosa di quel viaggio soltanto (riordina-oggetti-viaggio).

    L'elenco può essere una parte della categoria (la lista degli
    archiviati, per esempio): quegli oggetti si scambiano tra loro i
    posti che già occupavano, gli altri restano dove sono.
    """
    from app.models import Item, Trip, TripItem

    data = request.get_json(silent=True) or {}
    item_ids = data.get("item_ids")
    if not isinstance(item_ids, list) or not item_ids:
        return jsonify({"ok": False, "error": "Elenco non valido."}), 400
    try:
        item_ids = [int(i) for i in item_ids]
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Elenco non valido."}), 400
    if len(set(item_ids)) != len(item_ids):
        return jsonify({"ok": False, "error": "Elenco non valido."}), 400

    moved = Item.query.filter(Item.id.in_(item_ids), Item.owner_id == current_user.id).all()
    if len(moved) != len(item_ids):
        return jsonify({"ok": False, "error": "Alcuni oggetti non sono più validi: ricarica la pagina."}), 400
    # Si riordina solo ALL'INTERNO di una categoria.
    categories = {i.category_id for i in moved}
    if len(categories) != 1:
        return jsonify({"ok": False, "error": "Gli oggetti non appartengono alla stessa categoria."}), 400

    whole = (
        Item.query.filter_by(owner_id=current_user.id, category_id=categories.pop())
        .order_by(Item.sort_order, Item.name).all()
    )
    wanted = iter(item_ids)
    moving = set(item_ids)
    by_id = {i.id: i for i in whole}
    new_order = [by_id[next(wanted)] if i.id in moving else i for i in whole]
    for position, item in enumerate(new_order):
        item.sort_order = position

    # Nei viaggi aperti le righe di questi oggetti prendono il nuovo ordine.
    positions = {i.id: i.sort_order for i in whole}
    open_rows = (
        TripItem.query.join(Trip, TripItem.trip_id == Trip.id)
        .filter(TripItem.user_id == current_user.id, TripItem.item_id.in_(list(positions)),
                Trip.frozen_at.is_(None))
        .all()
    )
    for ti in open_rows:
        ti.sort_order = positions[ti.item_id]
    db.session.commit()
    return jsonify({"ok": True})


@api_bp.route("/riordina-categorie", methods=["POST"])
@login_required
def reorder_categories():
    """
    Riordina manualmente (trascinamento) le categorie del proprio
    catalogo (Category.sort_order) — un unico elenco piatto, a
    differenza degli oggetti che si riordinano solo dentro la propria
    categoria. Rispettato sia dal Catalogo (catalog.items) sia dal
    workspace di un viaggio (entrambi ordinano già per
    Category.sort_order): un solo ordine, coerente ovunque.
    """
    from app.models import Category

    data = request.get_json(silent=True) or {}
    category_ids = data.get("category_ids")
    if not isinstance(category_ids, list) or not category_ids:
        return jsonify({"ok": False, "error": "Elenco non valido."}), 400

    try:
        category_ids = [int(i) for i in category_ids]
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Elenco non valido."}), 400

    categories = Category.query.filter(Category.id.in_(category_ids), Category.owner_id == current_user.id).all()
    categories_by_id = {c.id: c for c in categories}
    if len(categories_by_id) != len(set(category_ids)):
        return jsonify({"ok": False, "error": "Alcune categorie non sono più valide: ricarica la pagina."}), 400

    for order, category_id in enumerate(category_ids):
        categories_by_id[category_id].sort_order = order
    db.session.commit()
    return jsonify({"ok": True})


@api_bp.route("/riordina-oggetti-viaggio", methods=["POST"])
@login_required
def reorder_trip_items():
    """
    Riordina gli oggetti di una categoria SOLO per questo viaggio
    (TripItem.sort_order): a differenza di /riordina-oggetti (che
    cambia l'ordine nel catalogo, riflesso poi nei NUOVI viaggi), questo
    NON tocca il catalogo né altri viaggi — un cambiamento qui resta
    isolato a questo viaggio soltanto.
    """
    from app.models import TripItem

    data = request.get_json(silent=True) or {}
    trip_item_ids = data.get("trip_item_ids")
    if not isinstance(trip_item_ids, list) or not trip_item_ids:
        return jsonify({"ok": False, "error": "Elenco non valido."}), 400

    try:
        trip_item_ids = [int(i) for i in trip_item_ids]
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Elenco non valido."}), 400

    trip_items = TripItem.query.filter(
        TripItem.id.in_(trip_item_ids), TripItem.user_id == current_user.id
    ).all()
    by_id = {ti.id: ti for ti in trip_items}
    if len(by_id) != len(set(trip_item_ids)):
        return jsonify({"ok": False, "error": "Alcuni oggetti non sono più validi: ricarica la pagina."}), 400

    if len({ti.trip_id for ti in by_id.values()}) != 1:
        return jsonify({"ok": False, "error": "Gli oggetti non appartengono allo stesso viaggio."}), 400
    if any(ti.is_frozen for ti in by_id.values()):
        return _frozen()
    if len({ti.display_category_name for ti in by_id.values()}) != 1:
        return jsonify({"ok": False, "error": "Gli oggetti non appartengono alla stessa categoria."}), 400

    for order, trip_item_id in enumerate(trip_item_ids):
        by_id[trip_item_id].sort_order = order
    db.session.commit()
    return jsonify({"ok": True})


@api_bp.route("/csrf-token")
@login_required
def csrf_token():
    """
    Un token CSRF valido per la sessione corrente. Lo usano apiFetch
    (static/js/app.js) quando il server rifiuta quello scritto nella
    pagina, e la coda offline (static/js/offline.js) prima di rispedire
    le modifiche: una pagina servita dalla cache del service worker può
    contenere un token nato in una sessione precedente.
    """
    from flask_wtf.csrf import generate_csrf

    response = jsonify({"ok": True, "csrf_token": generate_csrf()})
    response.headers["Cache-Control"] = "no-store"
    return response


@api_bp.route("/pagine-offline")
@login_required
def offline_pages():
    """
    Elenco delle pagine "importanti" per l'utente corrente (i suoi
    viaggi + le pagine principali), usato dal pulsante "Prepara per
    l'uso offline" (vedi static/js/app.js::prepareOfflineCache) per
    sapere COSA precaricare — non fa nulla da sé, si limita a elencare
    gli indirizzi: è il browser a scaricarli davvero, uno alla volta.
    """
    from app.utils import accessible_trips_query

    urls = [
        url_for("dashboard.index"), url_for("trips.list_trips"),
        url_for("luggage.list_luggage"), url_for("catalog.items"),
        url_for("catalog.categories"), url_for("dashboard.shopping_index"),
    ]
    for trip in accessible_trips_query(current_user).all():
        urls.append(url_for("trips.workspace", trip_id=trip.id))

    return jsonify({"ok": True, "urls": urls})


# Chiavi valide per le larghezze di colonna scelte a mano — un elenco
# esplicito (non qualunque stringa) per evitare che il campo JSON
# dell'utente si riempia di chiavi arbitrarie nel tempo.
_COLUMN_WIDTH_TABLES = {"catalog-items": 5, "luggage-list": 6, "categories-list": 5}


@api_bp.route("/colonne-larghezza", methods=["POST"])
@login_required
def save_column_widths():
    """
    Salva la larghezza (in percentuale) di ciascuna colonna di una
    tabella, scelta trascinando il bordo di un'intestazione — vedi
    static/js/dashboard.js::initColumnResize. Si applica SOLO in vista
    testo (mai con le icone): salvata comunque anche se in quel momento
    si è in vista icone, così è pronta appena si torna al testo.
    """
    data = request.get_json(silent=True) or {}
    table_key = data.get("table")
    widths = data.get("widths")

    expected_cols = _COLUMN_WIDTH_TABLES.get(table_key)
    if expected_cols is None:
        return jsonify({"ok": False, "error": "Tabella non riconosciuta."}), 400
    if not isinstance(widths, list) or len(widths) != expected_cols:
        return jsonify({"ok": False, "error": "Larghezze non valide."}), 400
    try:
        widths = [round(float(w), 2) for w in widths]
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Larghezze non valide."}), 400
    if any(w < 4 or w > 90 for w in widths):
        return jsonify({"ok": False, "error": "Ogni colonna deve restare tra il 4% e il 90%."}), 400

    current_user.set_column_widths(table_key, widths)
    db.session.commit()
    return jsonify({"ok": True})


@api_bp.route("/pubblico", methods=["POST"])
@login_required
def toggle_public():
    """
    Spunta/togli dal catalogo PUBBLICO esportabile — un oggetto,
    categoria o valigia del PROPRIO catalogo. Non ha alcun effetto
    sull'uso normale dell'app: serve solo a scegliere cosa finisce nel
    file scaricato da "Esporta catalogo pubblico" (impostazioni).
    """
    from app.models import Category, Item, Luggage

    data = request.get_json(silent=True) or {}
    tipo = data.get("tipo")
    obj_id = data.get("id")
    is_public = bool(data.get("is_public"))

    model_by_tipo = {"oggetto": Item, "categoria": Category, "valigia": Luggage}
    model = model_by_tipo.get(tipo)
    if model is None:
        return jsonify({"ok": False, "error": "Tipo non riconosciuto."}), 400

    obj_id = _as_int(obj_id)
    obj = model.query.filter_by(id=obj_id, owner_id=current_user.id).first() if obj_id is not None else None
    if obj is None or (model is Luggage and obj.archived):
        return jsonify({"ok": False, "error": "Non trovato."}), 404

    obj.is_public = is_public
    db.session.commit()
    return jsonify({"ok": True, "is_public": obj.is_public})
