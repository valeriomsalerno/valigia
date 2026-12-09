"""
utils.py
========
Logica di business che non appartiene né ai modelli né alle route.

Cambio chiave rispetto alla v2.0: quasi tutte le funzioni relative a un
viaggio ora richiedono anche l'utente (`user`) per cui si sta operando,
perché la lista da mettere in valigia è personale (vedi models.py per la
spiegazione completa). Le "valigie" (`Luggage`/`TripLuggage`) sostituiscono
il vecchio concetto di "tipo di bagaglio".
"""

import json
import re
import urllib.request
import urllib.parse
import urllib.error
from datetime import date, datetime
from pathlib import Path

from flask import current_app
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload, selectinload

from app.extensions import db
from app.models import (
    Item, Trip, TripLuggage, TripItem, TripItemQty, QuantityRule, Luggage,
    LuggageType, User, TripShare, TripItemVariantQty,
)


def db_file_path() -> Path | None:
    """
    Percorso del file SQLite corrente, oppure None se il database non è
    un file su disco (es. ':memory:' usato nei test): condivisa tra i
    blueprint backup e settings (statistiche), che ne hanno entrambi
    bisogno.
    """
    uri = current_app.config.get("SQLALCHEMY_DATABASE_URI", "")
    prefix = "sqlite:///"
    if not uri.startswith(prefix):
        return None
    raw_path = uri[len(prefix):]
    if raw_path in (":memory:", ""):
        return None
    return Path(raw_path)


# ---------------------------------------------------------------------------
# Numeri in stile italiano/internazionale: punto = separatore delle
# migliaia, virgola = separatore decimale (es. "1.500,25"). Usate sia dal
# campo form DecimalCommaFloatField (app/forms.py) sia dal filtro Jinja
# `numero_it` (app/__init__.py), così le due direzioni (scrittura e
# lettura) restano sempre coerenti tra loro.
# ---------------------------------------------------------------------------
def format_number_it(value, decimals: int = 2) -> str:
    """
    Formatta un numero secondo la convenzione italiana. Es. 1500.5 con
    decimals=2 -> "1.500,5" (gli zeri decimali superflui vengono tolti).
    Restituisce stringa vuota per None.
    """
    if value is None:
        return ""
    # f"{...:,.Nf}" usa la virgola per le migliaia e il punto per i
    # decimali (stile statunitense): scambiamo i due separatori per
    # ottenere lo stile italiano.
    formatted = f"{float(value):,.{decimals}f}"
    if "." in formatted:
        integer_part, decimal_part = formatted.split(".")
        decimal_part = decimal_part.rstrip("0")
    else:
        integer_part, decimal_part = formatted, ""
    integer_part = integer_part.replace(",", ".")
    return f"{integer_part},{decimal_part}" if decimal_part else integer_part


def parse_number_it(raw: str) -> float | None:
    """
    Converte una stringa scritta in stile italiano in un float standard:
    il PUNTO (se presente) è SEMPRE trattato come separatore delle
    migliaia e rimosso; la VIRGOLA (se presente) è SEMPRE il separatore
    decimale e diventa un punto per il parsing. Restituisce None per una
    stringa vuota; solleva ValueError se il risultato non è un numero.
    """
    raw = (raw or "").strip().replace(" ", "")
    if not raw:
        return None
    raw = raw.replace(".", "").replace(",", ".")
    return float(raw)


# ---------------------------------------------------------------------------
# Calcolo della quantità automatica di un oggetto per un dato viaggio
# ---------------------------------------------------------------------------
def compute_auto_quantity(item: Item, trip: Trip) -> int:
    if item.quantity_rule == QuantityRule.FIXED:
        return max(item.fixed_qty, 0)
    if item.quantity_rule == QuantityRule.PER_DAY:
        return max(trip.days + item.per_day_extra, 0)
    return 0  # MANUAL


def trip_luggages_loaded(trip: Trip) -> list[TripLuggage]:
    """
    Tutte le valigie attive del viaggio, già complete di valigia fisica
    e condivisioni (due query in tutto, invece di una per ogni valigia).
    Esclude le righe "orfane" (valigia fisica inesistente — vedi sotto)
    e quelle di chi NON è più collaboratore del viaggio: quando una
    condivisione viene rimossa i dati dell'ex collaboratore restano nel
    database (tornano visibili se il viaggio gli viene ricondiviso), ma
    nel frattempo non devono comparire a nessuno.
    """
    collaborator_ids = trip.collaborator_ids()
    rows = (
        TripLuggage.query.filter_by(trip_id=trip.id)
        .options(joinedload(TripLuggage.luggage), selectinload(TripLuggage.shares))
        .order_by(TripLuggage.sort_order)
        .all()
    )
    return [tl for tl in rows if tl.luggage is not None and tl.user_id in collaborator_ids]


def user_trip_luggages(trip: Trip, user: User) -> list[TripLuggage]:
    """
    Le valigie utilizzabili da `user` in questo viaggio: le PROPRIE
    valigie attive, più quelle di ALTRI collaboratori condivise
    esplicitamente con `user` (vedi TripLuggageShare) — così può
    metterci dentro le proprie cose anche se non è lui il proprietario
    della valigia fisica. Ordinate cabina/stiva/zaino.

    Esclude difensivamente eventuali righe "orfane" (TripLuggage.luggage_id
    che punta a una Luggage ormai eliminata): SQLite non applica i
    vincoli di integrità referenziale di default, quindi eliminare una
    valigia ancora usata in un viaggio poteva lasciare in giro un
    riferimento a nulla e mandare in errore l'intera Home/Viaggi (bug
    reale, vedi CHANGELOG). La causa a monte è corretta in models.py
    (cascade automatico) e in migrations.py (pulizia dei dati già
    orfani), ma questo controllo resta comunque utile come ulteriore
    rete di sicurezza.
    """
    usable = [tl for tl in trip_luggages_loaded(trip) if tl.is_usable_by(user.id)]
    return sorted(usable, key=lambda tl: (LuggageType.sort_key(tl.luggage.tipologia), tl.sort_order))


def luggage_display_labels(trip_luggages: list[TripLuggage]) -> dict[int, str]:
    """
    Etichetta breve da mostrare per ciascuna valigia attiva negli steppers:
    solo la tipologia (es. "Cabina") se è l'UNICA di quel tipo nel
    viaggio; se ce ne sono due o più della stessa tipologia (es. due
    valigie da cabina), aggiunge un riferimento alla valigia specifica
    (marca o nome) per poterle distinguere — altrimenti, sullo stepper,
    sarebbero indistinguibili a colpo d'occhio (specialmente su mobile,
    dove il nome completo compare solo al tocco prolungato/hover, poco
    scopribile — bug reale segnalato).
    """
    counts: dict[str, int] = {}
    for tl in trip_luggages:
        counts[tl.luggage.tipologia] = counts.get(tl.luggage.tipologia, 0) + 1

    labels = {}
    for tl in trip_luggages:
        base = tl.luggage.tipologia_label
        if counts[tl.luggage.tipologia] > 1:
            labels[tl.id] = f"{base} · {tl.luggage.brand or tl.luggage.name}"
        else:
            labels[tl.id] = base
    return labels


def sync_trip_items(trip: Trip, user: User, copy_from_trip: Trip | None = None) -> None:
    """
    Garantisce che esista un TripItem PERSONALE di `user` per ogni oggetto
    attivo del SUO catalogo, per il viaggio indicato. Idempotente: righe
    già esistenti non vengono toccate. Se `copy_from_trip` è indicato (un
    viaggio precedente dello STESSO utente), le quantità vengono copiate
    per valigia fisica (stessa `Luggage.id`, se ancora attiva in questo
    viaggio) invece che ricalcolate da zero.

    IMPORTANTE: l'automazione (Fissa/Per giorno) determina SOLO
    `target_qty` (l'obiettivo). La distribuzione tra le valigie resta
    SEMPRE a zero e va compilata a mano dall'utente — non viene mai
    pre-scelta una valigia "di default" per l'automazione, nemmeno se
    `Item.default_luggage_type` è impostato (quel campo serve solo a
    mostrare un avviso se l'oggetto finisce in una valigia diversa, vedi
    TripItem.has_luggage_mismatch). Unica eccezione: quando si copiano le
    quantità da un viaggio precedente, che restano quelle scelte a mano
    dall'utente in quel viaggio.
    """
    # Un viaggio CONCLUSO è congelato: il catalogo può crescere quanto
    # vuole, lì dentro non entra più niente (bug reale: un oggetto
    # creato oggi compariva anche nei viaggi di mesi fa, come "da
    # preparare", falsandone le percentuali).
    if trip.is_frozen:
        return

    existing_item_ids = {
        ti.item_id for ti in TripItem.query.filter_by(trip_id=trip.id, user_id=user.id).all()
    }
    active_items = Item.query.filter_by(owner_id=user.id, archived=False).all()
    if all(item.id in existing_item_ids for item in active_items):
        return  # caso di gran lunga più comune: niente da aggiungere, niente da scrivere
    user_luggages = user_trip_luggages(trip, user)

    prev_data = {}
    if copy_from_trip is not None:
        prev_items = TripItem.query.filter_by(trip_id=copy_from_trip.id, user_id=user.id).all()
        for pti in prev_items:
            qty_by_luggage_id = {q.trip_luggage.luggage_id: q.quantity for q in pti.quantities}
            prev_data[pti.item_id] = {
                "target_qty": pti.target_qty,
                "missing_qty": pti.missing_qty,
                "note": pti.note,
                "qty_by_luggage_id": qty_by_luggage_id,
            }

    try:
        for item in active_items:
            if item.id in existing_item_ids:
                continue

            ti = TripItem(trip_id=trip.id, item_id=item.id, user_id=user.id, sort_order=item.sort_order)
            prev = prev_data.get(item.id)

            if prev is not None:
                ti.missing_qty = prev["missing_qty"]
                ti.note = prev["note"]
                ti.target_qty = prev["target_qty"]
            elif item.quantity_rule != QuantityRule.MANUAL:
                ti.target_qty = compute_auto_quantity(item, trip)

            db.session.add(ti)
            db.session.flush()

            for tl in user_luggages:
                qty = prev["qty_by_luggage_id"].get(tl.luggage_id, 0) if prev is not None else 0
                db.session.add(TripItemQty(trip_item_id=ti.id, trip_luggage_id=tl.id, quantity=qty))

        db.session.commit()
    except IntegrityError:
        # Due richieste aprono lo stesso viaggio nello stesso istante
        # (es. il precaricamento offline + un tocco dell'utente) e
        # provano entrambe ad aggiungere lo stesso oggetto nuovo: la
        # seconda trova già la riga creata dalla prima (vincolo
        # uq_trip_item). Non è un errore: il lavoro è già stato fatto
        # dall'altra richiesta, questa lascia perdere la propria copia.
        db.session.rollback()


def recompute_automatic_quantities(trip: Trip, user: User) -> int:
    """
    Ricalcola SOLO `target_qty` per gli oggetti FIXED/PER_DAY di `user` in
    questo viaggio (es. sono cambiate le date). Non tocca MAI la
    distribuzione tra le valigie, che resta quella scelta a mano
    dall'utente — vedi la nota in sync_trip_items.
    """
    updated = 0
    if trip.is_frozen:
        return 0

    trip_items = (
        TripItem.query.filter_by(trip_id=trip.id, user_id=user.id)
        .join(Item)
        .filter(Item.quantity_rule.in_([QuantityRule.FIXED, QuantityRule.PER_DAY]))
        .all()
    )
    for ti in trip_items:
        new_qty = compute_auto_quantity(ti.item, trip)
        if ti.target_qty != new_qty:
            ti.target_qty = new_qty
            updated += 1

    db.session.commit()
    return updated


def upcoming_trip_items_of(item: Item) -> list:
    """
    Le righe di `item` nei viaggi NON ANCORA INIZIATI (v3.28.0): le sole
    che l'archiviazione toglie. Un viaggio concluso è storia (congelato,
    vedi freeze_trip), uno in corso è già in valigia: archiviare l'iPhone
    vecchio perché se n'è comprato uno nuovo non deve farlo sparire da lì.
    """
    return [ti for ti in item.trip_items if ti.trip is not None and not ti.trip.is_frozen and ti.trip.is_upcoming]


def remove_archived_item_from_upcoming_trips(item: Item) -> int:
    """Toglie un oggetto appena archiviato dai viaggi in programma. Ritorna quanti viaggi ha toccato."""
    rows = upcoming_trip_items_of(item)
    for ti in rows:
        db.session.delete(ti)
    return len({ti.trip_id for ti in rows})


def resync_trip_with_catalog(trip: Trip, user: User) -> dict:
    """
    Tutto quello che il pulsante "Ricalcola" del workspace di un viaggio
    fa OLTRE al ricalcolo delle quantità automatiche (vedi
    recompute_automatic_quantities qui sopra, chiamata separatamente
    dalla route — le due cose restano funzioni distinte perché
    rispondono a domande diverse: "quanti me ne servono" qui sopra,
    "quali oggetti ci sono e in che ordine" qui sotto):

    1. aggiunge gli oggetti nuovi del catalogo (sync_trip_items, già
       idempotente — normalmente avviene già da sola ad ogni apertura
       del workspace, richiamarla qui è innocuo);
    2. rimuove dal viaggio quelli il cui oggetto di catalogo è stato
       nel frattempo archiviato (bug reale segnalato: restavano lì
       per sempre, anche una volta archiviati) — solo se il viaggio non
       è ancora iniziato (v3.28.0);
    3. riallinea l'ordine di TUTTI gli oggetti del viaggio a quello
       attuale del catalogo (un oggetto riordinato nel Catalogo DOPO
       essere stato aggiunto al viaggio restava nella vecchia
       posizione finché non lo si trascinava a mano anche qui — bug
       reale segnalato).

    Tocca SOLO i TripItem di `user` (mai quelli di altri collaboratori
    dello stesso viaggio, che restano indipendenti — vedi il docstring
    di TripItem). Ritorna un dizionario di conteggi per il messaggio di
    conferma mostrato all'utente.
    """
    if trip.is_frozen:
        return {"added": 0, "removed": 0, "reordered": 0}

    ids_before = {
        ti.item_id for ti in TripItem.query.filter_by(trip_id=trip.id, user_id=user.id).all()
    }

    sync_trip_items(trip, user)

    trip_items = (
        TripItem.query.filter_by(trip_id=trip.id, user_id=user.id).join(Item).all()
    )
    added = len({ti.item_id for ti in trip_items} - ids_before)

    removed = 0
    still_present = []
    for ti in trip_items:
        if ti.item is None:
            # Riga rimasta da quando il viaggio era concluso (oggetto poi
            # eliminato dal catalogo): è storico, non si tocca.
            continue
        # Un oggetto archiviato lascia solo i viaggi non ancora iniziati
        # (v3.28.0, vedi upcoming_trip_items_of): in un viaggio in corso resta.
        if ti.item.archived and trip.is_upcoming:
            db.session.delete(ti)
            removed += 1
        else:
            still_present.append(ti)

    reordered = 0
    for ti in still_present:
        if ti.sort_order != ti.item.sort_order:
            ti.sort_order = ti.item.sort_order
            reordered += 1

    db.session.commit()
    return {"added": added, "removed": removed, "reordered": reordered}


def ensure_default_trip_luggages(trip: Trip, user: User) -> None:
    """
    Se `user` non ha ancora nessuna valigia attiva su questo viaggio,
    attiva automaticamente le sue valigie marcate "predefinita per un
    nuovo viaggio". Chiamata sia alla creazione di un viaggio (per il
    proprietario) sia, in modo pigro, la prima volta che un collaboratore
    apre un viaggio condiviso.
    """
    if trip.is_frozen:
        return
    already_active_ids = {tl.luggage_id for tl in trip.trip_luggages if tl.user_id == user.id}
    if already_active_ids:
        # Come dice il nome: solo se non ne ha ANCORA nessuna. (Prima le
        # valigie predefinite venivano ri-aggiunte ad ogni apertura del
        # viaggio, anche dopo averle tolte a mano.)
        return
    defaults = Luggage.query.filter_by(owner_id=user.id, is_default_for_new_trip=True, archived=False).all()
    sort_order = len(trip.trip_luggages)
    for lug in defaults:
        db.session.add(TripLuggage(trip_id=trip.id, luggage_id=lug.id, user_id=user.id, sort_order=sort_order))
        sort_order += 1
    if defaults:
        db.session.commit()


# ---------------------------------------------------------------------------
# Provisioning di un nuovo utente
# ---------------------------------------------------------------------------
def provision_new_user_defaults(user: User) -> None:
    """
    Importa il catalogo di base nel catalogo personale del nuovo
    utente, poi crea le due valigie generiche di partenza SOLO se il
    catalogo importato non ne ha già portate (un catalogo JSON
    personalizzato, a differenza del vecchio CSV, può includere le
    proprie valigie — due valigie generiche IN PIÙ, oltre a quelle già
    scelte con cura in un catalogo curato, sarebbero solo doppioni).
    """
    from app.importer import import_base_catalog_for_user

    import_base_catalog_for_user(user)

    if Luggage.query.filter_by(owner_id=user.id, archived=False).count() == 0:
        db.session.add_all([
            Luggage(owner_id=user.id, name="Valigia da stiva", tipologia=LuggageType.STIVA,
                    is_default_for_new_trip=True),
            Luggage(owner_id=user.id, name="Bagaglio a mano", tipologia=LuggageType.CABINA,
                    is_default_for_new_trip=True),
        ])
        db.session.commit()


# ---------------------------------------------------------------------------
# Accesso ai viaggi (proprietà + condivisione)
# ---------------------------------------------------------------------------
def accessible_trips_query(user: User):
    shared_trip_ids = [s.trip_id for s in TripShare.query.filter_by(user_id=user.id).all()]
    if shared_trip_ids:
        return Trip.query.filter(db.or_(Trip.owner_id == user.id, Trip.id.in_(shared_trip_ids)))
    return Trip.query.filter(Trip.owner_id == user.id)


# ---------------------------------------------------------------------------
# Ricerca rapida (v3.26.0, pagina /cerca)
# ---------------------------------------------------------------------------
SEARCH_MAX_PER_SECTION = 30


def _fold(text) -> str:
    """Minuscolo e senza accenti: "caffè" si trova scrivendo "caffe", "Kyōto" scrivendo "kyoto"."""
    import unicodedata

    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def quick_search(user: User, query: str) -> dict:
    """
    Cerca insieme viaggi (quelli a cui `user` ha accesso), oggetti del
    SUO catalogo (anche archiviati, segnalati come tali; anche per nome
    di un modello) e sue valigie. Ogni parola scritta deve comparire.

    In Python e non in SQL: il LIKE di SQLite ignora maiuscole/minuscole
    solo per le lettere senza accento, e un catalogo personale sono
    poche centinaia di righe. Chiavi italiane apposta: un dizionario
    passato a un template non deve avere chiavi "items"/"keys"/"values".
    """
    from sqlalchemy.orm import joinedload, selectinload

    words = [w for w in _fold(query).split() if w]
    if not words:
        return {"viaggi": [], "oggetti": [], "valigie": []}

    def matches(*fields) -> bool:
        haystack = " ".join(_fold(f) for f in fields if f)
        return all(w in haystack for w in words)

    def rank(name: str):
        # Prima ciò che INIZIA con quanto scritto, poi il resto, in ordine alfabetico.
        return (not _fold(name).startswith(words[0]), _fold(name))

    trips = [t for t in accessible_trips_query(user).all() if matches(t.destination)]
    trips.sort(key=lambda t: t.start_date, reverse=True)

    items = [
        it for it in Item.query.filter_by(owner_id=user.id)
        .options(joinedload(Item.category), selectinload(Item.variants)).all()
        if matches(it.name, *(v.description for v in it.variants))
    ]
    items.sort(key=lambda it: (it.archived,) + rank(it.name))

    luggages = [
        lg for lg in Luggage.query.filter_by(owner_id=user.id, archived=False).all()
        if matches(lg.name, lg.brand, lg.tipologia_label)
    ]
    luggages.sort(key=lambda lg: rank(lg.name))

    return {
        "viaggi": trips[:SEARCH_MAX_PER_SECTION],
        "oggetti": items[:SEARCH_MAX_PER_SECTION],
        "valigie": luggages[:SEARCH_MAX_PER_SECTION],
    }


# ---------------------------------------------------------------------------
# Statistiche personali per un viaggio (chi guarda vede il PROPRIO stato)
# ---------------------------------------------------------------------------
def trip_stats(trip: Trip, user: User) -> dict:
    """
    Numeri della carta d'imbarco per `user`. Costa un numero FISSO di
    query (una manciata), qualunque sia il numero di oggetti: prima ne
    faceva alcune per ogni riga, e veniva chiamata per ogni viaggio in
    Home/Viaggi e ad ogni tocco su uno stepper (misurato: ~2.000 query
    per aprire la Home con 8 viaggi da 117 oggetti).
    """
    trip_items = (
        TripItem.query.filter_by(trip_id=trip.id, user_id=user.id)
        .options(selectinload(TripItem.quantities), selectinload(TripItem.variant_quantities))
        .all()
    )

    totale = len(trip_items)
    statuses = [ti.status for ti in trip_items]
    conservati = statuses.count("conservato")
    da_indossare = statuses.count("da_indossare")
    da_comprare = statuses.count("da_comprare")
    da_preparare = statuses.count("da_preparare")
    non_necessari = statuses.count("non_necessario")
    unita_mancanti = sum(ti.missing_qty for ti in trip_items)

    necessari = totale - non_necessari
    # "Da indossare" È pronto (l'obiettivo è raggiunto, solo non tramite
    # qualcosa messo in valigia) — conta anch'esso ai fini della
    # percentuale di completamento, insieme a "conservato".
    percentuale_pronta = round(((conservati + da_indossare) / necessari) * 100) if necessari else 0

    my_luggages = user_trip_luggages(trip, user)
    luggage_ids = [tl.id for tl in my_luggages]
    collaborator_ids = trip.collaborator_ids()
    packed_qty = {tl_id: 0 for tl_id in luggage_ids}
    content_grams = {tl_id: 0.0 for tl_id in luggage_ids}

    if luggage_ids:
        # Somma GREZZA di quanto è fisicamente in ciascuna valigia,
        # indipendentemente dallo stato dell'oggetto: da quando la
        # distribuzione tra le valigie è sempre manuale, ogni quantità
        # > 0 rappresenta davvero qualcosa di smistato lì dentro.
        #
        # Se la valigia è CONDIVISA, il contenuto somma TUTTI gli utenti
        # che ci hanno messo qualcosa (non solo `user`) — ma solo chi è
        # ANCORA collaboratore del viaggio: le cose di un ex
        # collaboratore restano nel database, non nel peso.
        qty_rows = (
            TripItemQty.query.filter(TripItemQty.trip_luggage_id.in_(luggage_ids), TripItemQty.quantity > 0)
            .join(TripItem, TripItemQty.trip_item_id == TripItem.id)
            .filter(TripItem.trip_id == trip.id, TripItem.user_id.in_(collaborator_ids))
            .options(joinedload(TripItemQty.trip_item).joinedload(TripItem.item))
            .all()
        )
        for q in qty_rows:
            packed_qty[q.trip_luggage_id] += q.quantity
            content_grams[q.trip_luggage_id] += (q.trip_item.display_weight_grams or 0) * q.quantity

        # Oggetti con MODELLI: il peso di ciascun modello si somma con
        # lo stesso criterio (per valigia, su tutti i collaboratori).
        variant_rows = (
            TripItemVariantQty.query.filter(
                TripItemVariantQty.trip_luggage_id.in_(luggage_ids), TripItemVariantQty.quantity > 0
            )
            .join(TripItem, TripItemVariantQty.trip_item_id == TripItem.id)
            .filter(TripItem.trip_id == trip.id, TripItem.user_id.in_(collaborator_ids))
            .options(joinedload(TripItemVariantQty.trip_item), joinedload(TripItemVariantQty.item_variant))
            .all()
        )
        for vq in variant_rows:
            packed_qty[vq.trip_luggage_id] += vq.quantity
            content_grams[vq.trip_luggage_id] += (vq.display_weight_grams or 0) * vq.quantity

    luggages = []
    for tl in my_luggages:
        empty_grams = (tl.luggage.weight_kg or 0) * 1000
        luggages.append({
            "trip_luggage_id": tl.id,
            "luggage_id": tl.luggage_id,
            "name": tl.luggage.display_name,
            "tipologia": tl.luggage.tipologia,
            "tipologia_label": LuggageType.LABELS.get(tl.luggage.tipologia, tl.luggage.tipologia),
            "packed_qty": packed_qty[tl.id],
            "content_weight_grams": content_grams[tl.id],
            "total_weight_grams": content_grams[tl.id] + empty_grams,
            "is_shared": tl.is_shared,
            "is_mine": tl.user_id == user.id,
        })

    return {
        "totale": totale,
        "conservati": conservati,
        "da_indossare": da_indossare,
        "da_comprare": da_comprare,
        "da_preparare": da_preparare,
        "non_necessari": non_necessari,
        "necessari": necessari,
        "percentuale_pronta": percentuale_pronta,
        "unita_mancanti": unita_mancanti,
        "luggages": luggages,
    }


STATUS_LABELS = {
    "conservato": "In valigia",
    "da_indossare": "Da indossare",
    "da_comprare": "Da comprare",
    "da_preparare": "Da preparare",
    "non_necessario": "Non necessario",
}


# ---------------------------------------------------------------------------
# Lista della spesa condivisa, divisa per acquirente
# ---------------------------------------------------------------------------
def trip_shopping_summary(trip: Trip) -> list[dict]:
    """
    Tutti gli oggetti a cui manca qualcosa in questo viaggio (di
    QUALUNQUE collaboratore ATTUALE), raggruppati per chi è assegnato
    all'acquisto (o, se non riassegnato, per chi l'ha segnalato). Un
    sotto-pannello per ciascun collaboratore del viaggio, nell'ordine
    proprietario -> condivisi.

    Le righe di chi NON è più collaboratore sono escluse: restano nel
    database (decisione esplicita: se il viaggio gli viene ricondiviso
    ritrova tutto), ma non devono finire nella lista di qualcun altro
    (bug reale: comparivano sotto il nome del proprietario).
    """
    collaborators = trip.collaborators()
    by_buyer = {u.id: {"user": u, "missing_items": []} for u in collaborators}
    valid_ids = set(by_buyer.keys())

    rows = (
        TripItem.query.filter(
            TripItem.trip_id == trip.id, TripItem.missing_qty > 0, TripItem.user_id.in_(valid_ids)
        )
        .options(
            joinedload(TripItem.item).joinedload(Item.category),
            joinedload(TripItem.user),
            selectinload(TripItem.quantities),
            selectinload(TripItem.variant_quantities),
        )
        .all()
    )
    rows.sort(key=lambda ti: ti.display_name.lower())

    for ti in rows:
        buyer_id = ti.assigned_buyer_id if ti.assigned_buyer_id in valid_ids else ti.user_id
        by_buyer[buyer_id]["missing_items"].append(ti)

    return [by_buyer[u.id] for u in collaborators]


def _missing_rows_of_current_collaborators():
    """Filtro SQL: righe "da comprare" il cui autore è ANCORA collaboratore del proprio viaggio."""
    still_shared = (
        db.session.query(TripShare.id)
        .filter(TripShare.trip_id == TripItem.trip_id, TripShare.user_id == TripItem.user_id)
        .exists()
    )
    return (
        TripItem.query.join(Trip, TripItem.trip_id == Trip.id)
        .filter(TripItem.missing_qty > 0, db.or_(TripItem.user_id == Trip.owner_id, still_shared))
    )


def shopping_badge_counts(user: User, trip: Trip | None = None) -> dict:
    """
    I due numeri dei pallini rossi, calcolati con la STESSA regola sia
    al caricamento della pagina sia negli aggiornamenti via JS (bug
    reale: il server mostrava un totale, poi il JS lo sovrascriveva con
    un numero diverso — "i miei oggetti da comprare in questo viaggio"):

      spesa_totale  -> menu in alto: oggetti da comprare in TUTTI i
                       viaggi accessibili a `user`, di tutti i collaboratori
      spesa_viaggio -> scheda "Lista della spesa" di `trip` (se indicato)
    """
    trip_ids = [t_id for (t_id,) in accessible_trips_query(user).with_entities(Trip.id).all()]
    totale = 0
    if trip_ids:
        totale = _missing_rows_of_current_collaborators().filter(TripItem.trip_id.in_(trip_ids)).count()
    counts = {"spesa_totale": totale}
    if trip is not None:
        counts["spesa_viaggio"] = (
            _missing_rows_of_current_collaborators().filter(TripItem.trip_id == trip.id).count()
        )
    return counts


# ---------------------------------------------------------------------------
# Viaggi conclusi: congelamento della lista
# ---------------------------------------------------------------------------
def freeze_trip(trip: Trip) -> None:
    """
    Scrive su ogni riga del viaggio (di TUTTI i collaboratori)
    l'istantanea dell'oggetto/modello com'è adesso, e marca il viaggio
    come congelato. Non fa commit: lo fa chi chiama.
    """
    rows = (
        TripItem.query.filter_by(trip_id=trip.id)
        .options(
            joinedload(TripItem.item).joinedload(Item.category),
            selectinload(TripItem.variant_quantities).joinedload(TripItemVariantQty.item_variant),
        )
        .all()
    )
    for ti in rows:
        ti.take_snapshot()
        for vq in ti.variant_quantities:
            vq.take_snapshot()
        # Calendario: l'etichetta va presa ADESSO, finché oggetto e
        # modello esistono ancora col nome di allora.
        for assignment in ti.day_assignments:
            assignment.snap_label = assignment.live_label()
    trip.frozen_at = datetime.utcnow()


def freeze_due_trips() -> int:
    """
    Congela i viaggi la cui data di ritorno è passata e che non lo sono
    ancora. Chiamata all'inizio di OGNI richiesta (vedi
    app/__init__.py::_register_freeze_guard): costa una sola query
    quando non c'è nulla da fare, e garantisce che l'istantanea venga
    presa PRIMA che la richiesta in corso possa modificare il catalogo.
    """
    due = Trip.query.filter(Trip.frozen_at.is_(None), Trip.end_date < date.today()).all()
    for trip in due:
        freeze_trip(trip)
    if due:
        db.session.commit()
    return len(due)


# ---------------------------------------------------------------------------
# Immagine di copertina automatica per un viaggio (best-effort)
# ---------------------------------------------------------------------------
_WIKI_TIMEOUT_SECONDS = 4
_HEADERS = {"User-Agent": "ValigiaApp/2.1 (self-hosted personal travel packing app)"}


def _split_destination_candidates(destination: str) -> list[str]:
    # "e"/"and"/"et" separano due mete SOLO come parole a sé (spazi su
    # entrambi i lati): prima bastava una "e" a fine parola, e "Rio de
    # Janeiro" veniva cercata come "Rio d", "Grand Canyon" come "Gr".
    parts = re.split(r"\s*[,&]\s*|\s+(?:e|and|et)\s+", destination, flags=re.IGNORECASE)
    parts = [p.strip() for p in parts if p.strip()]
    candidates = []
    if parts:
        candidates.append(parts[0])
    if destination.strip() not in candidates:
        candidates.append(destination.strip())
    return candidates


def _wiki_search_title(query: str, lang: str) -> str | None:
    url = (
        f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search"
        f"&srsearch={urllib.parse.quote(query)}&format=json&srlimit=1"
    )
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=_WIKI_TIMEOUT_SECONDS) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    results = data.get("query", {}).get("search", [])
    return results[0]["title"] if results else None


def _wiki_page_image(title: str, lang: str) -> str | None:
    url = f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(title)}"
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=_WIKI_TIMEOUT_SECONDS) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    original = data.get("originalimage", {}).get("source")
    thumbnail = data.get("thumbnail", {}).get("source")
    return original or thumbnail


def fetch_trip_cover_image(destination: str, search_terms: str | None = None) -> str | None:
    """
    Cerca un'immagine rappresentativa su Wikipedia. Se `search_terms` è
    indicato, cerca SOLO quello (non anche la destinazione): utile per
    ottenere un'immagine più precisa (es. "tour eiffel" invece della
    sola città). Non solleva mai eccezioni: None se non trova nulla.
    """
    query = (search_terms or "").strip() or (destination or "").strip()
    if not query:
        return None

    candidates = [query] if search_terms else _split_destination_candidates(destination)
    for candidate in candidates:
        for lang in ("it", "en"):
            try:
                title = _wiki_search_title(candidate, lang)
                if not title:
                    continue
                image_url = _wiki_page_image(title, lang)
                if image_url:
                    return image_url
            except (urllib.error.URLError, TimeoutError, ValueError, KeyError, OSError):
                continue
    return None


# --- Luogo e meteo per un giorno del viaggio (sezione Calendario) ----------
# Open-Meteo (open-meteo.com): API meteo e di geocodifica gratuite, senza
# chiave né registrazione — vedi CONTEXT.md per i dettagli e i limiti.
_OPEN_METEO_TIMEOUT_SECONDS = 5
WEATHER_CACHE_MAX_AGE_HOURS = 3
# Oltre questo orizzonte, Open-Meteo non ha previsioni: niente da
# richiedere (evita chiamate inutili all'API per un giorno troppo lontano).
WEATHER_FORECAST_HORIZON_DAYS = 16


def geocode_place(query: str) -> list[dict]:
    """
    Cerca un luogo per nome (Open-Meteo Geocoding API) — fino a 5
    risultati, ciascuno {name, admin1, country, latitude, longitude}.
    Non solleva mai eccezioni: lista vuota se non trova nulla o l'API
    non risponde.
    """
    query = (query or "").strip()
    if len(query) < 2:
        return []
    url = (
        "https://geocoding-api.open-meteo.com/v1/search"
        f"?name={urllib.parse.quote(query)}&count=5&language=it&format=json"
    )
    req = urllib.request.Request(url, headers=_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=_OPEN_METEO_TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, OSError):
        return []

    results = []
    for r in data.get("results", []) or []:
        results.append({
            "name": r.get("name", ""),
            "admin1": r.get("admin1", ""),
            "country": r.get("country", ""),
            "latitude": r.get("latitude"),
            "longitude": r.get("longitude"),
        })
    return results


def fetch_weather_forecast(latitude: float, longitude: float, target_date) -> dict | None:
    """
    Previsione ora per ora PER UN GIORNO SPECIFICO (Open-Meteo Forecast
    API): probabilità di pioggia, temperatura percepita, indice UV —
    le tre grandezze richieste esplicitamente. None se il giorno è
    fuori dall'orizzonte di previsione (WEATHER_FORECAST_HORIZON_DAYS),
    o se l'API non risponde (mai un'eccezione).

    Ritorna {"hourly": [{"hour": "14:00", "precipitation_probability":
    int, "apparent_temperature": float, "uv_index": float}, ...],
    "uv_index_max": float, "apparent_temperature_min": float,
    "apparent_temperature_max": float}.
    """
    from datetime import date as date_cls, timedelta

    today = date_cls.today()
    if target_date < today or target_date > today + timedelta(days=WEATHER_FORECAST_HORIZON_DAYS):
        return None

    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={latitude}&longitude={longitude}"
        "&hourly=precipitation_probability,apparent_temperature,uv_index"
        f"&start_date={target_date.isoformat()}&end_date={target_date.isoformat()}"
        "&timezone=auto"
    )
    req = urllib.request.Request(url, headers=_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=_OPEN_METEO_TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, OSError):
        return None

    hourly = data.get("hourly", {})
    times = hourly.get("time", [])
    precip = hourly.get("precipitation_probability", [])
    feels = hourly.get("apparent_temperature", [])
    uv = hourly.get("uv_index", [])
    if not times:
        return None

    rows = []
    for i, t in enumerate(times):
        rows.append({
            "hour": t[-5:],  # "2026-09-20T14:00" -> "14:00"
            "precipitation_probability": precip[i] if i < len(precip) else None,
            "apparent_temperature": feels[i] if i < len(feels) else None,
            "uv_index": uv[i] if i < len(uv) else None,
        })

    feels_values = [r["apparent_temperature"] for r in rows if r["apparent_temperature"] is not None]
    uv_values = [r["uv_index"] for r in rows if r["uv_index"] is not None]

    return {
        "hourly": rows,
        "uv_index_max": max(uv_values) if uv_values else None,
        "apparent_temperature_min": min(feels_values) if feels_values else None,
        "apparent_temperature_max": max(feels_values) if feels_values else None,
    }


def ensure_weather_cached(location) -> dict | None:
    """
    Ritorna le previsioni per `location` (un TripDayLocation),
    richiedendole a Open-Meteo SOLO se mancanti o più vecchie di
    WEATHER_CACHE_MAX_AGE_HOURS — non ad ogni apertura della pagina.
    Aggiorna e salva `location` stessa (il chiamante deve fare
    `db.session.commit()`, qui non lo facciamo per lasciare al
    chiamante la scelta di raggruppare più modifiche in un solo commit).
    None se il giorno è fuori dall'orizzonte di previsione o l'API non
    risponde — in quel caso la cache ESISTENTE (anche se vecchia) resta
    comunque preferibile a niente, quindi si ritorna quella se c'è.
    """
    from datetime import datetime

    is_stale = (
        location.weather_fetched_at is None
        or (datetime.utcnow() - location.weather_fetched_at).total_seconds() > WEATHER_CACHE_MAX_AGE_HOURS * 3600
    )
    if is_stale:
        fresh = fetch_weather_forecast(location.latitude, location.longitude, location.day)
        if fresh is not None:
            location.weather_json = json.dumps(fresh)
            location.weather_fetched_at = datetime.utcnow()
            return fresh
        # L'API non ha risposto (o il giorno è fuori orizzonte): usa la
        # cache esistente se c'è, invece di lasciare la pagina senza nulla.
        if location.weather_json:
            return json.loads(location.weather_json)
        return None

    return json.loads(location.weather_json) if location.weather_json else None
