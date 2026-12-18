"""
migrations.py
=============
Sistema di migrazioni leggere, senza Flask-Migrate/Alembic: ad ogni
avvio, DOPO che `db.create_all()` ha creato le tabelle mancanti, questo
modulo porta lo schema di un database GIÀ POPOLATO al passo più recente,
senza mai perdere i dati esistenti.

Come funziona:
  - la tabella `schema_meta` (una riga sola) ricorda l'ultima migrazione
    applicata con successo;
  - ogni migrazione è una funzione numerata, applicata UNA SOLA VOLTA;
  - le migrazioni usano SQL diretto (non i modelli SQLAlchemy, che
    riflettono già lo schema NUOVO) per leggere/scrivere lo schema VECCHIO
    con `ALTER TABLE ... ADD COLUMN` (mai `DROP`/`RENAME`: le colonne e le
    tabelle superate dalla versione precedente restano semplicemente
    inutilizzate, per non rischiare mai di perdere dati per un errore in
    una migrazione).

Per aggiungere una nuova migrazione in futuro: scrivi una nuova funzione
`_migrate_to_vN(conn)`, aggiungila in fondo a `_MIGRATIONS`, e basta —
verrà applicata automaticamente al prossimo avvio sui database che sono
ancora alla versione N-1. Vedi CONTEXT.md, sezione 8, per una guida più
estesa con esempi.
"""

from sqlalchemy import text


def _table_exists(conn, name: str) -> bool:
    row = conn.execute(
        text("SELECT name FROM sqlite_master WHERE type='table' AND name=:n"), {"n": name}
    ).fetchone()
    return row is not None


def _column_exists(conn, table: str, column: str) -> bool:
    rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
    return any(r[1] == column for r in rows)


def _add_column(conn, table: str, column: str, coldef: str) -> None:
    """ALTER TABLE ... ADD COLUMN, ma solo se la colonna non esiste già (idempotente)."""
    if not _column_exists(conn, table, column):
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {coldef}"))


def _guess_luggage_type(name: str) -> str:
    """Deduce la tipologia (cabina/stiva/zaino) dal nome di un vecchio 'tipo di bagaglio'."""
    n = (name or "").lower()
    if "stiva" in n:
        return "stiva"
    if "mano" in n or "cabina" in n:
        return "cabina"
    if "zaino" in n:
        return "zaino"
    return "stiva"


def _migrate_to_v1(conn) -> None:
    """
    v2.0.x -> v2.1: le valigie diventano l'unico concetto di bagaglio
    (prima esisteva un catalogo separato "tipi di bagaglio"), e la lista
    da mettere in valigia diventa personale per ogni utente invece che
    condivisa su un viaggio condiviso.
    """
    # --- Colonne nuove sulle tabelle già esistenti ---------------------------
    _add_column(conn, "users", "full_name", "TEXT DEFAULT ''")
    _add_column(conn, "luggage", "tipologia", "TEXT DEFAULT 'stiva'")
    _add_column(conn, "luggage", "is_default_for_new_trip", "BOOLEAN DEFAULT 0")
    _add_column(conn, "items", "default_luggage_type", "TEXT")
    _add_column(conn, "trip_items", "user_id", "INTEGER")
    _add_column(conn, "trip_items", "assigned_buyer_id", "INTEGER")
    _add_column(conn, "trip_items", "target_qty", "INTEGER")
    _add_column(conn, "trip_item_qty", "trip_luggage_id", "INTEGER")

    # --- Migrazione dei vecchi "tipi di bagaglio" verso Luggage reali --------
    bagtype_to_luggage: dict[int, int] = {}
    if _table_exists(conn, "bag_types"):
        bag_types = conn.execute(text("SELECT id, owner_id, name, is_default_for_new_trip FROM bag_types")).fetchall()
        for bt_id, owner_id, name, is_default in bag_types:
            tipologia = _guess_luggage_type(name)
            result = conn.execute(
                text(
                    "INSERT INTO luggage (owner_id, brand, name, tipologia, "
                    "is_default_for_new_trip, notes, created_at) "
                    "VALUES (:owner_id, '', :name, :tipologia, :is_default, "
                    "'Migrata automaticamente da un vecchio tipo di bagaglio: verificane la tipologia.', "
                    "CURRENT_TIMESTAMP)"
                ),
                {"owner_id": owner_id, "name": name, "tipologia": tipologia, "is_default": bool(is_default)},
            )
            bagtype_to_luggage[bt_id] = result.lastrowid

    # --- Migrazione delle vecchie TripBag verso TripLuggage ------------------
    tripbag_to_tripluggage: dict[int, int] = {}
    if _table_exists(conn, "trip_bags"):
        has_luggage_col = _column_exists(conn, "trip_bags", "luggage_id")
        cols = "id, trip_id, bag_type_id, sort_order" + (", luggage_id" if has_luggage_col else "")
        trip_bags = conn.execute(text(f"SELECT {cols} FROM trip_bags")).fetchall()
        for row in trip_bags:
            tb_id, trip_id, bag_type_id, sort_order = row[0], row[1], row[2], row[3]
            existing_luggage_id = row[4] if has_luggage_col else None

            effective_luggage_id = existing_luggage_id or bagtype_to_luggage.get(bag_type_id)
            if effective_luggage_id is None:
                continue  # nessun modo di sapere quale valigia usare: la riga viene saltata

            owner_row = conn.execute(
                text("SELECT owner_id FROM luggage WHERE id = :lid"), {"lid": effective_luggage_id}
            ).fetchone()
            if owner_row is None:
                continue
            luggage_owner_id = owner_row[0]

            already = conn.execute(
                text("SELECT id FROM trip_luggage WHERE trip_id=:t AND luggage_id=:l"),
                {"t": trip_id, "l": effective_luggage_id},
            ).fetchone()
            if already:
                tripbag_to_tripluggage[tb_id] = already[0]
                continue

            result = conn.execute(
                text(
                    "INSERT INTO trip_luggage (trip_id, luggage_id, user_id, sort_order) "
                    "VALUES (:trip_id, :luggage_id, :user_id, :sort_order)"
                ),
                {"trip_id": trip_id, "luggage_id": effective_luggage_id,
                 "user_id": luggage_owner_id, "sort_order": sort_order},
            )
            tripbag_to_tripluggage[tb_id] = result.lastrowid

    # --- Migrazione delle quantità (trip_item_qty.trip_bag_id -> trip_luggage_id) ---
    if _column_exists(conn, "trip_item_qty", "trip_bag_id"):
        qty_rows = conn.execute(text("SELECT id, trip_bag_id FROM trip_item_qty")).fetchall()
        for qty_id, old_bag_id in qty_rows:
            new_luggage_id = tripbag_to_tripluggage.get(old_bag_id)
            if new_luggage_id is not None:
                conn.execute(
                    text("UPDATE trip_item_qty SET trip_luggage_id = :nl WHERE id = :id"),
                    {"nl": new_luggage_id, "id": qty_id},
                )

    # --- trip_items: attribuisce le righe esistenti al proprietario del viaggio ---
    # (prima della v2.1 la lista era unica e condivisa: al proprietario è
    # l'attribuzione più sensata per non perdere lo stato già inserito).
    conn.execute(
        text(
            "UPDATE trip_items SET user_id = (SELECT owner_id FROM trips WHERE trips.id = trip_items.trip_id) "
            "WHERE user_id IS NULL"
        )
    )
    conn.execute(
        text(
            "UPDATE trip_items SET target_qty = "
            "(SELECT COALESCE(SUM(quantity), 0) FROM trip_item_qty WHERE trip_item_qty.trip_item_id = trip_items.id) "
            "WHERE target_qty IS NULL"
        )
    )

    # --- items.default_luggage_type dal vecchio default_bag_type_id ----------
    if _column_exists(conn, "items", "default_bag_type_id") and _table_exists(conn, "bag_types"):
        items_with_default = conn.execute(
            text("SELECT id, default_bag_type_id FROM items WHERE default_bag_type_id IS NOT NULL")
        ).fetchall()
        for item_id, bag_type_id in items_with_default:
            bt = conn.execute(text("SELECT name FROM bag_types WHERE id = :id"), {"id": bag_type_id}).fetchone()
            if bt:
                conn.execute(
                    text("UPDATE items SET default_luggage_type = :t WHERE id = :id"),
                    {"t": _guess_luggage_type(bt[0]), "id": item_id},
                )


def _migrate_to_v2(conn) -> None:
    """
    Pulizia dati: rimuove eventuali righe `trip_luggage` "orfane" (il cui
    `luggage_id` punta a una valigia ormai eliminata) e le relative
    `trip_item_qty` collegate. Erano un residuo possibile prima della
    correzione del cascade in models.py (eliminare una valigia ancora
    attiva in un viaggio lasciava un riferimento a nulla, mandando in
    errore Home/Viaggi con "AttributeError: 'NoneType' object has no
    attribute 'tipologia'" — bug reale, vedi CHANGELOG). Questa
    migrazione ripara i database già in questo stato; il cascade in
    models.py impedisce che il problema si ripresenti in futuro.
    """
    orphaned = conn.execute(
        text(
            "SELECT id FROM trip_luggage "
            "WHERE luggage_id NOT IN (SELECT id FROM luggage)"
        )
    ).fetchall()
    orphaned_ids = [row[0] for row in orphaned]

    if not orphaned_ids:
        return

    placeholders = ", ".join(f":id{i}" for i in range(len(orphaned_ids)))
    params = {f"id{i}": tl_id for i, tl_id in enumerate(orphaned_ids)}

    conn.execute(
        text(f"DELETE FROM trip_item_qty WHERE trip_luggage_id IN ({placeholders})"),
        params,
    )
    conn.execute(
        text(f"DELETE FROM trip_luggage WHERE id IN ({placeholders})"),
        params,
    )


def _migrate_to_v3(conn) -> None:
    """
    Aggiunge `items.sort_order` (riordino manuale trascinabile all'interno
    di ogni categoria) e lo precompila con l'ordine alfabetico attuale,
    così l'ordine visivo non cambia di colpo al primo avvio di questa
    versione: da qui in poi l'utente può riordinare a mano.
    """
    _add_column(conn, "items", "sort_order", "INTEGER DEFAULT 0")

    rows = conn.execute(
        text("SELECT id, owner_id, category_id FROM items ORDER BY owner_id, category_id, name")
    ).fetchall()

    current_key = None
    order = 0
    for item_id, owner_id, category_id in rows:
        key = (owner_id, category_id)
        order = 0 if key != current_key else order + 1
        current_key = key
        conn.execute(text("UPDATE items SET sort_order = :o WHERE id = :id"), {"o": order, "id": item_id})


def _migrate_to_v4(conn) -> None:
    """
    Ricostruisce `trip_item_qty` se contiene ancora la vecchia colonna
    `trip_bag_id` (schema v1.0/v2.0, con vincolo NOT NULL). `_migrate_to_v1`
    aveva AGGIUNTO `trip_luggage_id` accanto ad essa senza mai rimuovere
    la vecchia colonna — corretto per la filosofia "mai perdere dati",
    ma SQLite non permette di rilassare un vincolo NOT NULL con
    `ALTER TABLE`, quindi quella colonna ormai inutilizzata bloccava
    OGNI NUOVO inserimento con "NOT NULL constraint failed:
    trip_item_qty.trip_bag_id" — impediva letteralmente di aprire un
    viaggio o crearne uno nuovo (bug reale, vedi CHANGELOG). Qui la
    tabella viene ricostruita da zero con lo schema corretto,
    preservando tutte le quantità già collegate a una valigia valida.
    """
    if not _table_exists(conn, "trip_item_qty"):
        return
    if not _column_exists(conn, "trip_item_qty", "trip_bag_id"):
        return  # schema già pulito, niente da fare

    conn.execute(text("ALTER TABLE trip_item_qty RENAME TO trip_item_qty_old_v3"))
    conn.execute(
        text(
            "CREATE TABLE trip_item_qty ("
            "id INTEGER PRIMARY KEY, "
            "trip_item_id INTEGER NOT NULL, "
            "trip_luggage_id INTEGER NOT NULL, "
            "quantity INTEGER NOT NULL DEFAULT 0"
            ")"
        )
    )
    conn.execute(
        text(
            "INSERT INTO trip_item_qty (id, trip_item_id, trip_luggage_id, quantity) "
            "SELECT id, trip_item_id, trip_luggage_id, quantity FROM trip_item_qty_old_v3 "
            "WHERE trip_luggage_id IS NOT NULL"
        )
    )
    conn.execute(text("DROP TABLE trip_item_qty_old_v3"))


def _migrate_to_v5(conn) -> None:
    """Aggiunge trip_items.indossato (per gli oggetti indossati direttamente, non messi in valigia)."""
    _add_column(conn, "trip_items", "indossato", "BOOLEAN DEFAULT 0")


def _migrate_to_v6(conn) -> None:
    """
    Rinomina trip_items.indossato (booleano sì/no) in indossato_qty
    (quantità intera): ora si può specificare QUANTE unità di un
    oggetto si indossano direttamente (es. non posso indossare 13 paia
    di boxer contemporaneamente). SQLite tratta i booleani come interi
    0/1, quindi i valori esistenti restano validi dopo la rinomina.
    """
    if _column_exists(conn, "trip_items", "indossato_qty"):
        return
    if _column_exists(conn, "trip_items", "indossato"):
        conn.execute(text("ALTER TABLE trip_items RENAME COLUMN indossato TO indossato_qty"))
    else:
        _add_column(conn, "trip_items", "indossato_qty", "INTEGER DEFAULT 0")


def _migrate_to_v7(conn) -> None:
    """Crea trip_luggage_shares (condivisione di una valigia con un altro collaboratore dello stesso viaggio)."""
    if _table_exists(conn, "trip_luggage_shares"):
        return
    conn.execute(text(
        "CREATE TABLE trip_luggage_shares ("
        "id INTEGER PRIMARY KEY, "
        "trip_luggage_id INTEGER NOT NULL, "
        "shared_with_user_id INTEGER NOT NULL, "
        "created_at DATETIME, "
        "UNIQUE(trip_luggage_id, shared_with_user_id)"
        ")"
    ))


def _migrate_to_v8(conn) -> None:
    """Aggiunge i campi per termini di ricerca personalizzati, posizione e origine (upload/automatica) della copertina del viaggio."""
    _add_column(conn, "trips", "cover_search_terms", "TEXT")
    _add_column(conn, "trips", "cover_image_position", "TEXT DEFAULT '50% 50%'")
    _add_column(conn, "trips", "cover_image_is_upload", "BOOLEAN DEFAULT 0")


def _migrate_to_v9(conn) -> None:
    """Crea item_variants e trip_item_variant_qty (modelli di un oggetto, es. camicie/pantaloni di taglio diverso, con peso e quantità posseduta propri)."""
    if not _table_exists(conn, "item_variants"):
        conn.execute(text(
            "CREATE TABLE item_variants ("
            "id INTEGER PRIMARY KEY, "
            "item_id INTEGER NOT NULL, "
            "description TEXT NOT NULL, "
            "weight_grams REAL, "
            "owned_qty INTEGER NOT NULL DEFAULT 1, "
            "sort_order INTEGER NOT NULL DEFAULT 0"
            ")"
        ))
    if not _table_exists(conn, "trip_item_variant_qty"):
        conn.execute(text(
            "CREATE TABLE trip_item_variant_qty ("
            "id INTEGER PRIMARY KEY, "
            "trip_item_id INTEGER NOT NULL, "
            "item_variant_id INTEGER NOT NULL, "
            "quantity INTEGER NOT NULL DEFAULT 0, "
            "UNIQUE(trip_item_id, item_variant_id)"
            ")"
        ))


def _migrate_to_v10(conn) -> None:
    """Aggiunge le preferenze di visualizzazione del catalogo (icone o testo per regola quantità/tipologia valigia)."""
    _add_column(conn, "users", "catalog_column_style", "TEXT DEFAULT 'auto'")
    _add_column(conn, "users", "catalog_icon_prefs_json", "TEXT")


def _migrate_to_v11(conn) -> None:
    """
    Aggiunge un ordine PER VIAGGIO (trip_items.sort_order), separato da
    quello del catalogo (items.sort_order): prima trascinare un oggetto
    in un viaggio cambiava l'ordine anche nel catalogo e in tutti gli
    altri viaggi (un unico campo condiviso). Le righe già esistenti
    ereditano l'ordine attuale del catalogo come punto di partenza (poi
    restano libere di essere cambiate indipendentemente).
    """
    _add_column(conn, "trip_items", "sort_order", "INTEGER NOT NULL DEFAULT 0")
    conn.execute(text(
        "UPDATE trip_items SET sort_order = ("
        "SELECT items.sort_order FROM items WHERE items.id = trip_items.item_id"
        ") WHERE EXISTS (SELECT 1 FROM items WHERE items.id = trip_items.item_id)"
    ))


def _migrate_to_v12(conn) -> None:
    """Aggiunge l'ordine personale (puramente visivo) delle voci del menu in alto e del sottomenu Catalogo."""
    _add_column(conn, "users", "nav_order_json", "TEXT")


def _migrate_to_v13(conn) -> None:
    """
    Aggiunge trip_luggage_id a trip_item_variant_qty: prima un modello
    (ItemVariant) portato in un viaggio non era legato a NESSUNA
    valigia specifica, quindi il suo peso non finiva mai nel calcolo
    del peso per valigia nella carta d'imbarco (bug reale segnalato,
    "il peso della valigia non cambia aggiungendo oggetti con
    modelli"). Le righe già esistenti vengono assegnate alla PRIMA
    valigia dello stesso proprietario in quel viaggio (la scelta più
    ragionevole senza poter chiedere all'utente); se non ne esiste
    nessuna, la riga viene scartata (nessuna valigia a cui assegnarla —
    andrà semplicemente reinserita dall'utente, dato che senza una
    valigia non aveva comunque alcun effetto sul peso).
    """
    _add_column(conn, "trip_item_variant_qty", "trip_luggage_id", "INTEGER")
    conn.execute(text(
        "UPDATE trip_item_variant_qty "
        "SET trip_luggage_id = ("
        "  SELECT tl.id FROM trip_luggage tl "
        "  JOIN trip_items ti ON ti.trip_id = tl.trip_id AND ti.user_id = tl.user_id "
        "  WHERE ti.id = trip_item_variant_qty.trip_item_id "
        "  ORDER BY tl.id LIMIT 1"
        ") "
        "WHERE trip_luggage_id IS NULL"
    ))
    conn.execute(text("DELETE FROM trip_item_variant_qty WHERE trip_luggage_id IS NULL"))


def _migrate_to_v14(conn) -> None:
    """
    Ricostruisce trip_item_variant_qty per rimuovere il VECCHIO vincolo
    di unicità (trip_item_id, item_variant_id) — creato quando un
    modello non era ancora legato a una valigia specifica. _migrate_to_v13
    ha aggiunto la colonna trip_luggage_id, ma SQLite non permette di
    rimuovere un vincolo di unicità con ALTER TABLE: quel vecchio
    vincolo restava attivo, e impediva di salvare lo STESSO modello in
    DUE valigie diverse dello stesso oggetto — fallendo con
    "UNIQUE constraint failed: trip_item_variant_qty.trip_item_id,
    trip_item_variant_qty.item_variant_id" (bug reale in produzione:
    l'endpoint /api/variante rispondeva con un errore del server invece
    di salvare, percepito come "un errore di comunicazione senza un
    motivo chiaro"). Qui la tabella viene ricostruita da zero con SOLO
    il vincolo corretto su (trip_item_id, item_variant_id, trip_luggage_id).
    """
    if not _table_exists(conn, "trip_item_variant_qty"):
        return

    conn.execute(text("ALTER TABLE trip_item_variant_qty RENAME TO trip_item_variant_qty_old_v13"))
    conn.execute(text(
        "CREATE TABLE trip_item_variant_qty ("
        "id INTEGER PRIMARY KEY, "
        "trip_item_id INTEGER NOT NULL, "
        "item_variant_id INTEGER NOT NULL, "
        "trip_luggage_id INTEGER NOT NULL, "
        "quantity INTEGER NOT NULL DEFAULT 0, "
        "UNIQUE(trip_item_id, item_variant_id, trip_luggage_id)"
        ")"
    ))
    conn.execute(text(
        "INSERT OR IGNORE INTO trip_item_variant_qty "
        "(id, trip_item_id, item_variant_id, trip_luggage_id, quantity) "
        "SELECT id, trip_item_id, item_variant_id, trip_luggage_id, quantity "
        "FROM trip_item_variant_qty_old_v13 "
        "WHERE trip_luggage_id IS NOT NULL"
    ))
    conn.execute(text("DROP TABLE trip_item_variant_qty_old_v13"))


def _migrate_to_v15(conn) -> None:
    """
    Ripulisce righe ORFANE in trip_item_variant_qty: puntavano a una
    valigia (trip_luggage_id) ormai eliminata. Causa: la relazione
    TripLuggage -> TripItemVariantQty non aveva un cascade di
    eliminazione (a differenza di TripLuggage -> TripItemQty, che ce
    l'ha sempre avuto) — eliminare una valigia lasciava le quantità dei
    suoi modelli "appese" nel database, invisibili in qualunque stepper
    (che elenca solo le valigie ancora esistenti) ma CONTATE UGUALMENTE
    nel totale (TripItem.variants_total_qty somma OGNI riga, senza
    verificare se la sua valigia esiste ancora) — gonfiando lo stato
    dell'oggetto (es. mostrato "in valigia" nonostante gli stepper
    visibili sommassero molto meno del necessario: bug reale segnalato,
    "c'è un errore sull'obiettivo che non ha senso").
    """
    if not _table_exists(conn, "trip_item_variant_qty"):
        return
    conn.execute(text(
        "DELETE FROM trip_item_variant_qty "
        "WHERE trip_luggage_id NOT IN (SELECT id FROM trip_luggage)"
    ))


def _migrate_to_v16(conn) -> None:
    """
    Ripulisce righe ORFANE in trip_item_variant_qty: puntavano a un
    MODELLO (item_variant_id) ormai eliminato o modificato. Stessa causa
    di _migrate_to_v15, ma sull'altro lato della riga: la relazione
    ItemVariant -> TripItemVariantQty non aveva un cascade di
    eliminazione — eliminare (o, in casi più rari, sostituire) un
    modello dal catalogo lasciava le quantità già portate in viaggio
    "appese" nel database: invisibili in QUALUNQUE finestra di scelta
    modello (che elenca solo i modelli ancora esistenti dell'oggetto),
    ma CONTATE UGUALMENTE nel totale — causando esattamente il bug
    segnalato: uno stepper mostrava un numero (es. 5) mentre aprendo la
    finestra OGNI modello elencato risultava a 0, e l'obiettivo
    risultava "superato" anche quando la somma visibile era ben al di
    sotto del limite.
    """
    if not _table_exists(conn, "trip_item_variant_qty"):
        return
    conn.execute(text(
        "DELETE FROM trip_item_variant_qty "
        "WHERE item_variant_id NOT IN (SELECT id FROM item_variants)"
    ))


def _migrate_to_v17(conn) -> None:
    """Aggiunge le larghezze di colonna scelte a mano dall'utente, per tabella (solo per la vista testo)."""
    _add_column(conn, "users", "table_column_widths_json", "TEXT")


def _migrate_to_v18(conn) -> None:
    """
    Aggiunge is_public a categories/items/luggage: per scegliere, con
    una spunta, quali oggetti del proprio catalogo personale finiscono
    nel catalogo PUBBLICO esportabile (vedi
    settings/routes.py::export_public_catalog) — tutto parte privato
    per default, va scelto esplicitamente cosa condividere.
    """
    _add_column(conn, "categories", "is_public", "BOOLEAN DEFAULT 0")
    _add_column(conn, "items", "is_public", "BOOLEAN DEFAULT 0")
    _add_column(conn, "luggage", "is_public", "BOOLEAN DEFAULT 0")


def _migrate_to_v19(conn) -> None:
    """Aggiunge has_photo a items e item_variants (foto caricata dall'utente, vedi catalog/routes.py)."""
    _add_column(conn, "items", "has_photo", "BOOLEAN DEFAULT 0")
    _add_column(conn, "item_variants", "has_photo", "BOOLEAN DEFAULT 0")


def _migrate_to_v20(conn) -> None:
    """
    Aggiunge icon a items: un'icona Lucide (lucide.dev) a scelta libera
    — come Category.icon, mai un menu a tendina curato (vedi
    CONTEXT.md) — mostrata al posto dell'icona generica "immagine"
    quando l'oggetto non ha una foto caricata.
    """
    _add_column(conn, "items", "icon", "VARCHAR(40)")


def _migrate_to_v21(conn) -> None:
    """
    Crea trip_item_day_assignments: la sezione "Calendario" del
    workspace di un viaggio (associa un oggetto già impacchettato a
    uno o più giorni del viaggio — vedi TripItemDayAssignment in
    models.py). Niente colonna quantity: la riga stessa, per la coppia
    (trip_item_id, day), È l'informazione — lo stesso oggetto può
    comparire in più giorni diversi (es. gli stessi jeans indossati
    due volte), quindi niente vincolo che lo impedisca.
    """
    if _table_exists(conn, "trip_item_day_assignments"):
        return
    conn.execute(text(
        "CREATE TABLE trip_item_day_assignments ("
        "id INTEGER PRIMARY KEY, "
        "trip_item_id INTEGER NOT NULL, "
        "day DATE NOT NULL, "
        "UNIQUE(trip_item_id, day)"
        ")"
    ))


def _migrate_to_v22(conn) -> None:
    """
    Ricostruisce trip_item_day_assignments per aggiungere
    item_variant_id (richiesta esplicita: "ogni elemento, se presenta
    dei modelli, devo specificare quale") e sostituire il vecchio
    vincolo UNIQUE(trip_item_id, day) con
    UNIQUE(trip_item_id, day, item_variant_id) — stesso motivo di
    _migrate_to_v14: SQLite non permette di modificare un vincolo con
    ALTER TABLE, va ricreata la tabella da zero (_migrate_to_v21 era
    già stata pubblicata quando è arrivata questa richiesta, quindi
    non si può semplicemente riscriverla: chi l'ha già applicata
    avrebbe uno schema vecchio che non verrebbe più toccato).
    """
    if not _table_exists(conn, "trip_item_day_assignments"):
        return
    cols = [r[1] for r in conn.execute(text("PRAGMA table_info(trip_item_day_assignments)")).fetchall()]
    if "item_variant_id" in cols:
        return

    conn.execute(text("ALTER TABLE trip_item_day_assignments RENAME TO trip_item_day_assignments_old_v21"))
    conn.execute(text(
        "CREATE TABLE trip_item_day_assignments ("
        "id INTEGER PRIMARY KEY, "
        "trip_item_id INTEGER NOT NULL, "
        "item_variant_id INTEGER, "
        "day DATE NOT NULL, "
        "UNIQUE(trip_item_id, day, item_variant_id)"
        ")"
    ))
    conn.execute(text(
        "INSERT INTO trip_item_day_assignments (id, trip_item_id, item_variant_id, day) "
        "SELECT id, trip_item_id, NULL, day FROM trip_item_day_assignments_old_v21"
    ))
    conn.execute(text("DROP TABLE trip_item_day_assignments_old_v21"))


def _migrate_to_v23(conn) -> None:
    """
    Crea trip_day_locations: il luogo (e le previsioni meteo, tenute in
    cache) associato a un giorno del viaggio — sezione "Calendario"
    (richiesta esplicita). A livello di VIAGGIO, non di singolo
    utente: vedi il docstring di TripDayLocation in models.py.
    """
    if _table_exists(conn, "trip_day_locations"):
        return
    conn.execute(text(
        "CREATE TABLE trip_day_locations ("
        "id INTEGER PRIMARY KEY, "
        "trip_id INTEGER NOT NULL, "
        "day DATE NOT NULL, "
        "place_name VARCHAR(200) NOT NULL, "
        "latitude FLOAT NOT NULL, "
        "longitude FLOAT NOT NULL, "
        "weather_json TEXT, "
        "weather_fetched_at DATETIME, "
        "UNIQUE(trip_id, day)"
        ")"
    ))


def _migrate_to_v24(conn) -> None:
    """
    Due modifiche indipendenti, raggruppate in una sola migrazione
    perché arrivate insieme nella stessa richiesta:

    1. Ricostruisce trip_day_locations SENZA il vincolo UNIQUE(trip_id,
       day) di _migrate_to_v23 — richiesta esplicita: "a volte capita
       di andare in più città diverse... la possibilità di inserire
       più luoghi nello stesso giorno". Stesso motivo/pattern di
       _migrate_to_v14/_migrate_to_v22: SQLite non permette di
       rimuovere un vincolo con ALTER TABLE, va ricreata la tabella.
    2. Aggiunge is_clothing a categories (per la sezione "Calendario":
       di default mostra solo i vestiti) — con un ripescaggio
       automatico, una tantum, delle categorie già chiamate "vestiti"
       o "abbigliamento" (case-insensitive): senza, chi aggiorna da
       una versione precedente si ritroverebbe TUTTO nascosto nella
       lista "altri oggetti" finché non spunta a mano la propria
       categoria vestiti — un fastidio inutile quando è facile
       indovinarla per chi la chiama nel modo ovvio.
    """
    if _table_exists(conn, "trip_day_locations"):
        cols = [r[1] for r in conn.execute(text("PRAGMA table_info(trip_day_locations)")).fetchall()]
        # Se la tabella esiste già SENZA vincolo UNIQUE non c'è modo
        # diretto di verificarlo da PRAGMA table_info (i vincoli UNIQUE
        # multi-colonna non compaiono lì) — usiamo schema_meta stesso
        # come guardia: questa funzione gira una volta sola per
        # definizione (vedi run_migrations), quindi è sicuro ricreare
        # la tabella incondizionatamente qui, a patto di non
        # richiamarla mai una seconda volta a mano.
        conn.execute(text("ALTER TABLE trip_day_locations RENAME TO trip_day_locations_old_v23"))
        conn.execute(text(
            "CREATE TABLE trip_day_locations ("
            "id INTEGER PRIMARY KEY, "
            "trip_id INTEGER NOT NULL, "
            "day DATE NOT NULL, "
            "place_name VARCHAR(200) NOT NULL, "
            "latitude FLOAT NOT NULL, "
            "longitude FLOAT NOT NULL, "
            "weather_json TEXT, "
            "weather_fetched_at DATETIME"
            ")"
        ))
        conn.execute(text(
            "INSERT INTO trip_day_locations "
            "(id, trip_id, day, place_name, latitude, longitude, weather_json, weather_fetched_at) "
            "SELECT id, trip_id, day, place_name, latitude, longitude, weather_json, weather_fetched_at "
            "FROM trip_day_locations_old_v23"
        ))
        conn.execute(text("DROP TABLE trip_day_locations_old_v23"))

    _add_column(conn, "categories", "is_clothing", "BOOLEAN DEFAULT 0")
    conn.execute(text(
        "UPDATE categories SET is_clothing = 1 "
        "WHERE LOWER(name) IN ('vestiti', 'abbigliamento', 'vestiario')"
    ))


def _migrate_to_v25(conn) -> None:
    """
    Aggiunge sort_order a trip_day_locations: ordine di visita tra più
    luoghi dello stesso giorno (richiesta esplicita: "devo poter
    ordinare i luoghi... se ne ho più di uno"). Ripescaggio: le righe
    già esistenti prendono come sort_order iniziale il proprio id
    (l'ordine di inserimento, che è quello con cui erano già mostrate
    prima di questa colonna) — non tutte a 0, altrimenti l'ordine
    attuale (per chi ha già più luoghi in un giorno) cambierebbe a
    caso al primo salvataggio.
    """
    _add_column(conn, "trip_day_locations", "sort_order", "INTEGER DEFAULT 0")
    if _table_exists(conn, "trip_day_locations"):
        conn.execute(text("UPDATE trip_day_locations SET sort_order = id"))


def _column_is_not_null(conn, table: str, column: str) -> bool:
    rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
    return any(r[1] == column and bool(r[3]) for r in rows)


def _rebuild_table(conn, table: str, create_sql: str, columns: dict[str, str | None]) -> None:
    """
    Ricostruisce `table` con uno schema nuovo (l'unico modo, in SQLite,
    per togliere un NOT NULL o un vincolo). `columns` elenca le colonne
    della tabella nuova, ciascuna col valore di ripiego da usare se nel
    vecchio dato è NULL (None = nessun ripiego, si copia com'è). Una
    colonna che nella tabella vecchia non esiste affatto viene lasciata
    al DEFAULT di quella nuova.

    Le colonne della tabella vecchia che NON compaiono in `columns`
    (residui di versioni passate, non più usati dal codice) vengono
    comunque riportate nella nuova con i loro dati: una ricostruzione
    non deve mai essere il momento in cui un dato sparisce in silenzio.
    """
    old_name = f"{table}_old_rebuild"
    conn.execute(text(f"DROP TABLE IF EXISTS {old_name}"))
    conn.execute(text(f"ALTER TABLE {table} RENAME TO {old_name}"))
    conn.execute(text(create_sql))

    old_columns = conn.execute(text(f"PRAGMA table_info({old_name})")).fetchall()
    existing = {r[1] for r in old_columns}
    targets, sources = [], []
    for name, fallback in columns.items():
        if name not in existing:
            continue
        targets.append(name)
        sources.append(name if fallback is None else f"COALESCE({name}, {fallback})")

    for row in old_columns:
        name, declared_type = row[1], row[2] or ""
        if name in columns:
            continue
        conn.execute(text(f'ALTER TABLE {table} ADD COLUMN "{name}" {declared_type}'))
        targets.append(f'"{name}"')
        sources.append(f'"{name}"')

    conn.execute(text(
        f"INSERT INTO {table} ({', '.join(targets)}) SELECT {', '.join(sources)} FROM {old_name}"
    ))
    conn.execute(text(f"DROP TABLE {old_name}"))


def _migrate_to_v26(conn) -> None:
    """
    Colonne nuove della v3.19.0, tutte semplici aggiunte:
      - trips.frozen_at: quando un viaggio concluso è stato "congelato"
        (vedi models.py::Trip.frozen_at);
      - luggage.archived: valigia eliminata dall'utente ma conservata
        perché compare nello storico di un viaggio concluso;
      - users.failed_login_count / last_failed_login_at: blocco
        temporaneo dopo troppi tentativi di accesso falliti;
      - le colonne "istantanea" (snap_*) di trip_items,
        trip_item_variant_qty e trip_item_day_assignments (Calendario).
    """
    _add_column(conn, "trips", "frozen_at", "DATETIME")
    _add_column(conn, "luggage", "archived", "BOOLEAN NOT NULL DEFAULT 0")
    _add_column(conn, "users", "failed_login_count", "INTEGER NOT NULL DEFAULT 0")
    _add_column(conn, "users", "last_failed_login_at", "DATETIME")

    _add_column(conn, "trip_items", "snap_name", "VARCHAR(150)")
    _add_column(conn, "trip_items", "snap_category_name", "VARCHAR(120)")
    _add_column(conn, "trip_items", "snap_category_color", "VARCHAR(7)")
    _add_column(conn, "trip_items", "snap_category_icon", "VARCHAR(40)")
    _add_column(conn, "trip_items", "snap_category_sort", "INTEGER")
    _add_column(conn, "trip_items", "snap_weight_grams", "FLOAT")
    _add_column(conn, "trip_items", "snap_icon", "VARCHAR(40)")

    _add_column(conn, "trip_item_variant_qty", "snap_description", "VARCHAR(200)")
    _add_column(conn, "trip_item_variant_qty", "snap_weight_grams", "FLOAT")

    # Calendario: l'etichetta di allora di ogni assegnazione a un giorno.
    if _table_exists(conn, "trip_item_day_assignments"):
        _add_column(conn, "trip_item_day_assignments", "snap_label", "VARCHAR(360)")


def _migrate_to_v27(conn) -> None:
    """
    Rende facoltativi trip_items.item_id e
    trip_item_variant_qty.item_variant_id: in un viaggio CONCLUSO la
    riga deve poter sopravvivere all'eliminazione del proprio oggetto (o
    modello) dal catalogo, conservando l'istantanea. SQLite non permette
    di togliere un NOT NULL con ALTER TABLE: le due tabelle vengono
    ricostruite, copiando tutti i dati. Nessuna riga viene scartata.

    Idempotente: su un database creato già con lo schema nuovo (dove le
    colonne nascono facoltative) non fa nulla.
    """
    if _table_exists(conn, "trip_items") and _column_is_not_null(conn, "trip_items", "item_id"):
        _rebuild_table(
            conn, "trip_items",
            "CREATE TABLE trip_items ("
            "id INTEGER PRIMARY KEY, "
            "trip_id INTEGER NOT NULL, "
            "item_id INTEGER, "
            "user_id INTEGER, "
            "snap_name VARCHAR(150), "
            "snap_category_name VARCHAR(120), "
            "snap_category_color VARCHAR(7), "
            "snap_category_icon VARCHAR(40), "
            "snap_category_sort INTEGER, "
            "snap_weight_grams FLOAT, "
            "snap_icon VARCHAR(40), "
            "conservato BOOLEAN NOT NULL DEFAULT 0, "
            "sort_order INTEGER NOT NULL DEFAULT 0, "
            "indossato_qty INTEGER NOT NULL DEFAULT 0, "
            "missing_qty INTEGER NOT NULL DEFAULT 0, "
            "assigned_buyer_id INTEGER, "
            "target_qty INTEGER, "
            "note TEXT NOT NULL DEFAULT '', "
            "updated_at DATETIME, "
            "CONSTRAINT uq_trip_item UNIQUE (trip_id, item_id)"
            ")",
            {
                "id": None, "trip_id": None, "item_id": None, "user_id": None,
                "snap_name": None, "snap_category_name": None, "snap_category_color": None,
                "snap_category_icon": None, "snap_category_sort": None,
                "snap_weight_grams": None, "snap_icon": None,
                "conservato": "0", "sort_order": "0", "indossato_qty": "0", "missing_qty": "0",
                "assigned_buyer_id": None, "target_qty": None, "note": "''", "updated_at": None,
            },
        )

    if _table_exists(conn, "trip_item_variant_qty") and _column_is_not_null(
        conn, "trip_item_variant_qty", "item_variant_id"
    ):
        _rebuild_table(
            conn, "trip_item_variant_qty",
            "CREATE TABLE trip_item_variant_qty ("
            "id INTEGER PRIMARY KEY, "
            "trip_item_id INTEGER NOT NULL, "
            "item_variant_id INTEGER, "
            "trip_luggage_id INTEGER NOT NULL, "
            "quantity INTEGER NOT NULL DEFAULT 0, "
            "snap_description VARCHAR(200), "
            "snap_weight_grams FLOAT, "
            "CONSTRAINT uq_tripitem_variant_luggage UNIQUE (trip_item_id, item_variant_id, trip_luggage_id)"
            ")",
            {
                "id": None, "trip_item_id": None, "item_variant_id": None, "trip_luggage_id": None,
                "quantity": "0", "snap_description": None, "snap_weight_grams": None,
            },
        )


# ---------------------------------------------------------------------------
# v28 — schema allineato ai modelli, per poter accendere il controllo dei
# riferimenti tra tabelle (PRAGMA foreign_keys)
# ---------------------------------------------------------------------------
# Tabelle rimaste dalle primissime versioni (v2.0.x), i cui dati sono già
# stati portati nelle tabelle attuali dalla migrazione 1.
_LEGACY_TABLES = ("trip_bags", "bag_types")
# Colonne rimaste dalle stesse versioni che puntano a quelle tabelle.
_LEGACY_COLUMNS = {("items", "default_bag_type_id")}


def _model_tables():
    from app.extensions import db
    return [t for t in db.metadata.sorted_tables if t.name != "schema_meta"]


def _sql_literal(value) -> str | None:
    """Un valore predefinito semplice del modello, scritto come SQL. None se non è un valore fisso."""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return None


def _column_default_sql(column) -> str | None:
    default = getattr(column.default, "arg", None) if column.default is not None else None
    if default is None or callable(default):
        return None
    return _sql_literal(getattr(default, "value", default))


def _fk_signature(conn, table: str) -> set:
    return {(r[3], r[2], r[4]) for r in conn.execute(text(f'PRAGMA foreign_key_list("{table}")')).fetchall()}


def _model_fk_signature(table) -> set:
    return {(fk.parent.name, fk.column.table.name, fk.column.name) for fk in table.foreign_keys}


def _table_needs_rebuild(conn, table) -> bool:
    info = conn.execute(text(f'PRAGMA table_info("{table.name}")')).fetchall()
    existing = {r[1]: bool(r[3]) for r in info}
    if any((table.name, name) in _LEGACY_COLUMNS for name in existing):
        return True
    if _fk_signature(conn, table.name) != _model_fk_signature(table):
        return True
    for column in table.columns:
        if column.name not in existing:
            return True
        if not column.primary_key and existing[column.name] != (not column.nullable):
            return True
    return False


def _rebuild_problems(conn, table) -> list[str]:
    """Cosa impedirebbe di ricostruire `table` senza perdere righe. Sola lettura."""
    problems = []
    existing = {r[1] for r in conn.execute(text(f'PRAGMA table_info("{table.name}")')).fetchall()}
    for column in table.columns:
        if column.nullable or column.primary_key or _column_default_sql(column) is not None:
            continue
        if column.name not in existing:
            problems.append(f"{table.name}.{column.name} manca e non ha un valore predefinito")
            continue
        n = conn.execute(text(f'SELECT COUNT(*) FROM "{table.name}" WHERE "{column.name}" IS NULL')).scalar()
        if n:
            problems.append(f"{table.name}.{column.name} è vuota in {n} righe ma è obbligatoria")

    # Doppioni che il modello vieta ma la tabella attuale (ricreata da
    # una vecchia migrazione senza il vincolo) ha lasciato passare.
    from sqlalchemy import UniqueConstraint

    for constraint in table.constraints:
        if not isinstance(constraint, UniqueConstraint):
            continue
        cols = [c.name for c in constraint.columns]
        if not all(c in existing for c in cols):
            continue
        col_list = ", ".join(f'"{c}"' for c in cols)
        not_null = " AND ".join(f'"{c}" IS NOT NULL' for c in cols)
        n = conn.execute(text(
            f'SELECT COUNT(*) FROM (SELECT 1 FROM "{table.name}" WHERE {not_null} GROUP BY {col_list} HAVING COUNT(*) > 1)'
        )).scalar()
        if n:
            problems.append(f"{table.name} ha {n} doppioni su ({', '.join(cols)})")
    return problems


def _clean_orphans(conn, log) -> None:
    """
    Toglie i riferimenti a righe che non esistono più, tabella per
    tabella partendo da quelle "genitore": dove il riferimento è
    facoltativo lo svuota, dove è obbligatorio elimina la riga (che
    l'app comunque non può più mostrare: es. la quantità di un oggetto
    in una valigia rimossa dal viaggio). Ogni intervento finisce nel log.
    """
    # Calendario, caso a parte: un'assegnazione riferita a un modello
    # eliminato va tolta se il viaggio è ancora aperto (svuotando il
    # riferimento diventerebbe "l'oggetto intero", che non è ciò che era
    # stato scelto); in un viaggio concluso resta, con la sua etichetta.
    if _table_exists(conn, "trip_item_day_assignments"):
        result = conn.execute(text(
            "DELETE FROM trip_item_day_assignments WHERE item_variant_id IS NOT NULL "
            "AND item_variant_id NOT IN (SELECT id FROM item_variants) "
            "AND trip_item_id IN (SELECT ti.id FROM trip_items ti JOIN trips t ON t.id = ti.trip_id WHERE t.frozen_at IS NULL)"
        ))
        if result.rowcount:
            log.warning("Schema v28: tolte %s assegnazioni del Calendario riferite a modelli eliminati.", result.rowcount)

    for table in _model_tables():
        if not _table_exists(conn, table.name):
            continue
        existing = {r[1] for r in conn.execute(text(f'PRAGMA table_info("{table.name}")')).fetchall()}
        for fk in sorted(table.foreign_keys, key=lambda f: f.parent.name):
            col, parent, parent_col = fk.parent.name, fk.column.table.name, fk.column.name
            if col not in existing or not _table_exists(conn, parent):
                continue
            where = f'"{col}" IS NOT NULL AND "{col}" NOT IN (SELECT "{parent_col}" FROM "{parent}")'
            if fk.parent.nullable:
                result = conn.execute(text(f'UPDATE "{table.name}" SET "{col}" = NULL WHERE {where}'))
                action = "svuotato il riferimento in"
            else:
                result = conn.execute(text(f'DELETE FROM "{table.name}" WHERE {where}'))
                action = "eliminate"
            if result.rowcount:
                log.warning(
                    "Schema v28: %s %s righe di %s (%s puntava a %s inesistenti).",
                    action, result.rowcount, table.name, col, parent,
                )


def _rebuild_from_model(conn, table) -> None:
    """
    Ricrea `table` esattamente come la dichiara il modello (colonne,
    obbligatorietà, riferimenti) e ci riversa i dati.

    Si crea la tabella NUOVA con un nome provvisorio, si copia, si
    elimina la vecchia e solo allora si rinomina la nuova. Mai rinominare
    la VECCHIA: da SQLite 3.26 rinominare una tabella riscrive i
    riferimenti che le altre tabelle hanno verso di lei, che finirebbero
    a puntare a una tabella "..._old" poi eliminata.
    """
    from sqlalchemy.schema import CreateTable

    name, tmp = table.name, f"{table.name}__v28"
    ddl = str(CreateTable(table).compile(conn)).strip()
    prefix = f"CREATE TABLE {name} ("
    if not ddl.startswith(prefix):
        raise RuntimeError(f"DDL inattesa per {name}")
    conn.execute(text(f'DROP TABLE IF EXISTS "{tmp}"'))
    conn.execute(text(f'CREATE TABLE "{tmp}" (' + ddl[len(prefix):]))

    old_info = conn.execute(text(f'PRAGMA table_info("{name}")')).fetchall()
    old_columns = {r[1]: (r[2] or "") for r in old_info}
    targets, sources = [], []
    for column in table.columns:
        fallback = _column_default_sql(column)
        if column.name in old_columns:
            targets.append(f'"{column.name}"')
            needs_fallback = fallback is not None and not column.nullable
            sources.append(f'COALESCE("{column.name}", {fallback})' if needs_fallback else f'"{column.name}"')
        elif fallback is not None:
            targets.append(f'"{column.name}"')
            sources.append(fallback)

    # Colonne che il modello non conosce più: si conservano coi loro dati
    # (una ricostruzione non deve mai far sparire qualcosa in silenzio),
    # tranne quelle note per puntare alle tabelle eliminate qui sotto.
    model_columns = {c.name for c in table.columns}
    for old_name, declared_type in old_columns.items():
        if old_name in model_columns or (name, old_name) in _LEGACY_COLUMNS:
            continue
        conn.execute(text(f'ALTER TABLE "{tmp}" ADD COLUMN "{old_name}" {declared_type}'))
        targets.append(f'"{old_name}"')
        sources.append(f'"{old_name}"')

    before = conn.execute(text(f'SELECT COUNT(*) FROM "{name}"')).scalar()
    conn.execute(text(f'INSERT INTO "{tmp}" ({", ".join(targets)}) SELECT {", ".join(sources)} FROM "{name}"'))
    after = conn.execute(text(f'SELECT COUNT(*) FROM "{tmp}"')).scalar()
    if before != after:
        raise RuntimeError(f"Ricostruzione di {name}: {before} righe prima, {after} dopo")
    conn.execute(text(f'DROP TABLE "{name}"'))
    conn.execute(text(f'ALTER TABLE "{tmp}" RENAME TO "{name}"'))


def _migrate_to_v28(conn) -> None:
    """
    v3.23.0 — porta le tabelle di un database "storico" alla stessa forma
    di uno appena creato, così che SQLite possa far rispettare i
    riferimenti tra tabelle (vedi __init__.py::_enable_foreign_keys_if_safe).

    Un database cresciuto versione dopo versione aveva infatti:
      - due tabelle delle primissime versioni (trip_bags, bag_types) mai
        più usate, ma che puntano ancora a viaggi e valigie: a controllo
        acceso, impedirebbero di eliminarli;
      - items.default_bag_type_id, che punta a una di quelle;
      - cinque tabelle ricreate da migrazioni precedenti SENZA alcun
        riferimento dichiarato (trip_items, le due delle quantità, le due
        del Calendario): lì il controllo non avrebbe controllato nulla.

    Prudenza: prima si verifica, in sola lettura, che ogni tabella si
    possa ricostruire senza perdere righe. Se anche una sola non può, la
    migrazione NON tocca niente e lo scrive nel log: l'app parte
    ugualmente, col controllo spento come è sempre stato. (La copia di
    sicurezza del database è già stata fatta da run_migrations.)
    """
    import logging

    log = logging.getLogger("app.migrations")

    if conn.execute(text("PRAGMA foreign_keys")).scalar():
        log.error("Schema v28 saltato: il controllo dei riferimenti risulta già acceso durante le migrazioni.")
        return

    tables = [t for t in _model_tables() if _table_exists(conn, t.name)]
    to_rebuild = [t for t in tables if _table_needs_rebuild(conn, t)]
    legacy = [name for name in _LEGACY_TABLES if _table_exists(conn, name)]
    if not to_rebuild and not legacy:
        return  # database nuovo: db.create_all() l'ha già creato nella forma giusta

    problems = [p for t in to_rebuild for p in _rebuild_problems(conn, t)]
    if problems:
        log.error(
            "Schema v28 NON applicato (nessuna modifica fatta, il controllo dei riferimenti resta spento): %s",
            "; ".join(problems),
        )
        return

    _clean_orphans(conn, log)
    for name in legacy:
        conn.execute(text(f'DROP TABLE "{name}"'))
    for table in to_rebuild:
        _rebuild_from_model(conn, table)
    log.warning(
        "Schema v28: ricostruite %s tabelle, eliminate le tabelle superate %s.",
        len(to_rebuild), ", ".join(legacy) or "(nessuna)",
    )


def foreign_keys_blockers(conn) -> list[str]:
    """
    Motivi per cui su questo database il controllo dei riferimenti tra
    tabelle NON può essere acceso senza rischi (lista vuota = si può).
    Sola lettura; chiamata a ogni avvio, dopo le migrazioni.
    """
    blockers = []
    known = {t.name for t in _model_tables()} | {"schema_meta"}
    all_tables = [
        r[0] for r in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
    ]
    for name in all_tables:
        fks = conn.execute(text(f'PRAGMA foreign_key_list("{name}")')).fetchall()
        if name not in known and fks:
            blockers.append(f"la tabella {name}, che l'app non usa, punta ad altre tabelle")
        for fk in fks:
            if fk[2] not in all_tables:
                blockers.append(f"{name}.{fk[3]} punta alla tabella inesistente {fk[2]}")
    violations = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
    if violations:
        tables = sorted({v[0] for v in violations})
        blockers.append(f"{len(violations)} righe puntano a dati inesistenti (in: {', '.join(tables)})")
    return blockers


def _migrate_to_v29(conn) -> None:
    """v3.24.0 — verifica in due passaggi: quattro colonne in più su users (vedi models.py::User)."""
    _add_column(conn, "users", "totp_enabled", "BOOLEAN NOT NULL DEFAULT 0")
    _add_column(conn, "users", "totp_secret", "VARCHAR(64)")
    _add_column(conn, "users", "totp_last_counter", "INTEGER")
    _add_column(conn, "users", "totp_recovery_hashes", "TEXT")


def _migrate_to_v30(conn) -> None:
    """
    v3.29.0 — photo_rev su items e item_variants: cresce a ogni foto
    cambiata e finisce nell'indirizzo della foto (?v=). Il telefono tiene
    le foto in cache per un giorno: senza un indirizzo nuovo, dopo aver
    cambiato una foto si continuava a vedere la vecchia.
    """
    _add_column(conn, "items", "photo_rev", "INTEGER NOT NULL DEFAULT 0")
    _add_column(conn, "item_variants", "photo_rev", "INTEGER NOT NULL DEFAULT 0")


def _migrate_to_v31(conn) -> None:
    """
    v3.34.0 — items.every_day: gli oggetti che si mettono ogni giorno,
    ricordati dal riquadro "Ogni giorno" del Calendario. Spento per gli
    oggetti che c'erano già.
    """
    _add_column(conn, "items", "every_day", "BOOLEAN NOT NULL DEFAULT 0")


# Elenco ordinato delle migrazioni: indice 0 porta alla versione 1, ecc.
_MIGRATIONS = [
    _migrate_to_v1,
    _migrate_to_v2,
    _migrate_to_v3,
    _migrate_to_v4,
    _migrate_to_v5,
    _migrate_to_v6,
    _migrate_to_v7,
    _migrate_to_v8,
    _migrate_to_v9,
    _migrate_to_v10,
    _migrate_to_v11,
    _migrate_to_v12,
    _migrate_to_v13,
    _migrate_to_v14,
    _migrate_to_v15,
    _migrate_to_v16,
    _migrate_to_v17,
    _migrate_to_v18,
    _migrate_to_v19,
    _migrate_to_v20,
    _migrate_to_v21,
    _migrate_to_v22,
    _migrate_to_v23,
    _migrate_to_v24,
    _migrate_to_v25,
    _migrate_to_v26,
    _migrate_to_v27,
    _migrate_to_v28,
    _migrate_to_v29,
    _migrate_to_v30,
    _migrate_to_v31,
]


def _backup_before_migrating(app, from_version: int) -> None:
    """
    Copia di sicurezza del database PRIMA di applicare migrazioni a un
    database che contiene già dati (in data/backups/, la stessa cartella
    delle copie fatte prima di un ripristino — compare quindi nella
    pagina Backup). Usa l'API di backup di SQLite, che produce una copia
    coerente anche in modalità WAL. Se la copia non riesce lo si scrive
    nei log e si prosegue: un aggiornamento non deve restare bloccato
    per questo, ma il motivo deve restare visibile.
    """
    import sqlite3
    from datetime import datetime
    from pathlib import Path

    uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    prefix = "sqlite:///"
    if not uri.startswith(prefix) or uri[len(prefix):] in ("", ":memory:"):
        return
    db_path = Path(uri[len(prefix):])
    if not db_path.exists():
        return

    try:
        source = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            has_users = source.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0
            if not has_users:
                return  # database appena creato: niente da proteggere
            backups_dir = db_path.parent / "backups"
            backups_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            target_path = backups_dir / f"valigia-{stamp}-prima-aggiornamento-schema-v{from_version}.db"
            target = sqlite3.connect(target_path)
            try:
                source.backup(target)
            finally:
                target.close()
            app.logger.warning(f"Copia di sicurezza prima dell'aggiornamento dello schema: {target_path}")
        finally:
            source.close()
    except Exception:
        app.logger.exception("Copia di sicurezza prima della migrazione NON riuscita: proseguo comunque.")


def run_migrations(app) -> None:
    """Applica tutte le migrazioni non ancora eseguite su questo database. Va chiamata DOPO db.create_all()."""
    from app.extensions import db

    with app.app_context():
        # Le migrazioni girano SEMPRE col controllo dei riferimenti tra
        # tabelle spento (ricostruiscono ed eliminano tabelle): lo
        # riaccende, se è il caso, chi le ha chiamate — vedi
        # __init__.py::_enable_foreign_keys_if_safe.
        app.config["SQLITE_FOREIGN_KEYS"] = False
        db.session.remove()

        with db.engine.connect() as probe:
            pending_from = None
            if _table_exists(probe, "schema_meta"):
                row = probe.execute(text("SELECT schema_version FROM schema_meta LIMIT 1")).fetchone()
                version_now = row[0] if row is not None else 0
            else:
                version_now = 0
            if version_now < len(_MIGRATIONS):
                pending_from = version_now
        if pending_from is not None:
            _backup_before_migrating(app, pending_from)

        with db.engine.begin() as conn:
            if not _table_exists(conn, "schema_meta"):
                # db.create_all() dovrebbe averla già creata; per sicurezza
                # (es. modelli importati fuori ordine) la creiamo anche qui.
                conn.execute(
                    text("CREATE TABLE IF NOT EXISTS schema_meta (id INTEGER PRIMARY KEY, schema_version INTEGER DEFAULT 0)")
                )

            row = conn.execute(text("SELECT schema_version FROM schema_meta LIMIT 1")).fetchone()
            if row is None:
                conn.execute(text("INSERT INTO schema_meta (schema_version) VALUES (0)"))
                current_version = 0
            else:
                current_version = row[0]

            target_version = len(_MIGRATIONS)
            for version in range(current_version, target_version):
                migration_fn = _MIGRATIONS[version]
                app.logger.info(f"Applico la migrazione #{version + 1} ({migration_fn.__name__})...")
                migration_fn(conn)
                conn.execute(text("UPDATE schema_meta SET schema_version = :v"), {"v": version + 1})
