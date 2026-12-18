"""
tests/test_migration.py
========================
Verifica che `app/migrations.py` converta correttamente un database allo
schema "vecchio" (v2.0.x: tipi di bagaglio separati, lista condivisa
senza `user_id`) nel nuovo schema v2.1 (valigie tipizzate, liste
personali), SENZA PERDITE DI DATI. È il test più importante di questa
versione: una migrazione difettosa significherebbe dati reali persi per
chi aggiorna l'app.
"""

import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest


OLD_SCHEMA_SQL = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member', must_change_password BOOLEAN NOT NULL DEFAULT 1,
    active BOOLEAN NOT NULL DEFAULT 1, created_at DATETIME
);
CREATE TABLE categories (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '#8C6D46', icon TEXT NOT NULL DEFAULT 'shapes', sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE bag_types (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, name TEXT NOT NULL,
    short_label TEXT NOT NULL DEFAULT 'Borsa', icon TEXT NOT NULL DEFAULT 'luggage',
    sort_order INTEGER NOT NULL DEFAULT 0, is_default_for_new_trip BOOLEAN NOT NULL DEFAULT 0
);
CREATE TABLE luggage (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, brand TEXT NOT NULL DEFAULT '', name TEXT NOT NULL,
    weight_kg REAL, capacity_liters REAL, notes TEXT NOT NULL DEFAULT '', created_at DATETIME
);
CREATE TABLE items (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, name TEXT NOT NULL, category_id INTEGER NOT NULL,
    quantity_rule TEXT NOT NULL DEFAULT 'manual', fixed_qty INTEGER NOT NULL DEFAULT 1,
    per_day_extra INTEGER NOT NULL DEFAULT 1, default_bag_type_id INTEGER, weight_grams REAL,
    notes TEXT NOT NULL DEFAULT '', archived BOOLEAN NOT NULL DEFAULT 0, created_at DATETIME
);
CREATE TABLE trips (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, destination TEXT NOT NULL,
    start_date DATE NOT NULL, end_date DATE NOT NULL, notes TEXT NOT NULL DEFAULT '',
    cover_image_url TEXT, created_at DATETIME
);
CREATE TABLE trip_shares (id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL, user_id INTEGER NOT NULL, created_at DATETIME);
CREATE TABLE trip_bags (
    id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL, bag_type_id INTEGER NOT NULL,
    luggage_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE trip_items (
    id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL, item_id INTEGER NOT NULL,
    conservato BOOLEAN NOT NULL DEFAULT 0, missing_qty INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '', updated_at DATETIME
);
CREATE TABLE trip_item_qty (
    id INTEGER PRIMARY KEY, trip_item_id INTEGER NOT NULL, trip_bag_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 0
);
"""

OLD_SCHEMA_DATA = """
INSERT INTO users (id, username, password_hash, role, must_change_password, active)
    VALUES (1, 'admin', 'x', 'admin', 0, 1);
INSERT INTO categories (id, owner_id, name, sort_order) VALUES (1, 1, 'Vestiti', 0);
INSERT INTO bag_types (id, owner_id, name, is_default_for_new_trip) VALUES (1, 1, 'Valigia da stiva', 1);
INSERT INTO bag_types (id, owner_id, name, is_default_for_new_trip) VALUES (2, 1, 'Bagaglio a mano', 1);
INSERT INTO items (id, owner_id, name, category_id, quantity_rule, per_day_extra, default_bag_type_id)
    VALUES (1, 1, 'Calzini', 1, 'per_day', 1, 1);
INSERT INTO trips (id, owner_id, destination, start_date, end_date)
    VALUES (1, 1, 'Roma', '2026-01-01', '2026-01-05');
INSERT INTO trip_bags (id, trip_id, bag_type_id, sort_order) VALUES (1, 1, 1, 0);
INSERT INTO trip_bags (id, trip_id, bag_type_id, sort_order) VALUES (2, 1, 2, 1);
INSERT INTO trip_items (id, trip_id, item_id, conservato, missing_qty) VALUES (1, 1, 1, 1, 0);
INSERT INTO trip_item_qty (id, trip_item_id, trip_bag_id, quantity) VALUES (1, 1, 1, 5);
INSERT INTO trip_item_qty (id, trip_item_id, trip_bag_id, quantity) VALUES (2, 1, 2, 1);
"""


@pytest.fixture()
def old_db_path():
    tmp_dir = tempfile.mkdtemp()
    db_path = Path(tmp_dir) / "valigia.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(OLD_SCHEMA_SQL)
    conn.executescript(OLD_SCHEMA_DATA)
    conn.commit()
    conn.close()
    return tmp_dir, db_path


def test_migration_preserves_data_and_upgrades_schema(old_db_path, monkeypatch):
    tmp_dir, db_path = old_db_path
    monkeypatch.setenv("SECRET_KEY", "test-migration-secret")
    monkeypatch.setenv("VALIGIA_DATABASE_URI_OVERRIDE", f"sqlite:///{db_path}")

    from app import create_app
    app = create_app("development")

    with app.app_context():
        from app.extensions import db
        from app.models import Item, Trip, TripLuggage, TripItem, TripItemQty, Luggage, LuggageType

        # --- Le valigie sono state create dai vecchi tipi di bagaglio -------
        stiva = Luggage.query.filter_by(owner_id=1, name="Valigia da stiva").first()
        cabina = Luggage.query.filter_by(owner_id=1, name="Bagaglio a mano").first()
        assert stiva is not None and cabina is not None
        assert stiva.tipologia == LuggageType.STIVA
        assert cabina.tipologia == LuggageType.CABINA
        assert stiva.is_default_for_new_trip is True

        # --- Le TripLuggage sono state create per il viaggio esistente -------
        trip = Trip.query.get(1)
        trip_luggages = TripLuggage.query.filter_by(trip_id=trip.id).all()
        assert len(trip_luggages) == 2
        luggage_ids = {tl.luggage_id for tl in trip_luggages}
        assert luggage_ids == {stiva.id, cabina.id}
        assert all(tl.user_id == 1 for tl in trip_luggages)

        # --- Le quantità sono state trasferite senza perdite -----------------
        trip_item = TripItem.query.get(1)
        assert trip_item.user_id == 1  # attribuito al proprietario del viaggio
        assert trip_item.conservato is True
        assert trip_item.target_qty == 6  # 5 + 1, backfillato dalla somma esistente

        qty_rows = TripItemQty.query.filter_by(trip_item_id=trip_item.id).all()
        assert len(qty_rows) == 2
        by_luggage = {q.trip_luggage.luggage_id: q.quantity for q in qty_rows}
        assert by_luggage[stiva.id] == 5
        assert by_luggage[cabina.id] == 1

        # --- L'automazione dell'oggetto punta ora alla tipologia giusta ------
        item = Item.query.get(1)
        assert item.default_luggage_type == LuggageType.STIVA

        # --- LA VERIFICA DECISIVA: dopo la migrazione si può inserire una
        # nuova riga (esattamente quello che sync_trip_items/api/quantita
        # fanno per un oggetto nuovo). Bug reale: la vecchia colonna
        # trip_bag_id restava NOT NULL anche dopo l'aggiunta di
        # trip_luggage_id, bloccando OGNI nuovo inserimento con
        # "NOT NULL constraint failed: trip_item_qty.trip_bag_id" —
        # impediva di aprire un viaggio o crearne uno nuovo.
        # (Si libera prima la coppia oggetto/valigia: dalla v3.23.0 la
        # tabella ricostruita ha anche il vincolo "una riga sola per
        # oggetto e valigia" dichiarato dal modello.)
        TripItemQty.query.filter_by(trip_item_id=trip_item.id, trip_luggage_id=trip_luggages[0].id).delete()
        db.session.commit()
        new_qty = TripItemQty(trip_item_id=trip_item.id, trip_luggage_id=trip_luggages[0].id, quantity=0)
        db.session.add(new_qty)
        db.session.commit()  # non deve sollevare IntegrityError
        assert new_qty.id is not None

        # --- v3.19.0: prima di toccare un database con dati ne è stata
        # fatta una copia, ed è la copia dello schema VECCHIO (quello di
        # partenza: ha ancora la tabella trip_bags). -------------------------
        copies = list((Path(tmp_dir) / "backups").glob("valigia-*-prima-aggiornamento-schema-v0.db"))
        assert len(copies) == 1
        saved = sqlite3.connect(copies[0])
        assert saved.execute("SELECT COUNT(*) FROM trip_bags").fetchone()[0] == 2
        assert saved.execute("SELECT quantity FROM trip_item_qty WHERE id = 1").fetchone()[0] == 5
        saved.close()

        # --- v3.24.0: colonne della verifica in due passaggi, spenta per chi c'era già.
        from app.models import User as _User
        for _u in _User.query.all():
            assert _u.totp_enabled is False and _u.totp_secret is None

        # --- v3.29.0: versione della foto, 0 per gli oggetti che c'erano già.
        assert Item.query.get(1).photo_rev == 0
        cols = {r[1] for r in db.session.execute(db.text("PRAGMA table_info(item_variants)")).fetchall()}
        assert "photo_rev" in cols

        # --- v3.34.0: "ogni giorno" spento per gli oggetti che c'erano già.
        assert Item.query.get(1).every_day is False

        # --- v3.19.0: trip_items.item_id ora può essere vuoto (viaggi
        # conclusi il cui oggetto è stato eliminato dal catalogo). ------------
        info = {r[1]: r for r in db.session.execute(db.text("PRAGMA table_info(trip_items)")).fetchall()}
        assert info["item_id"][3] == 0
        assert {"snap_name", "snap_category_name", "snap_weight_grams"} <= set(info)

        # --- La migrazione è idempotente: rilanciarla non duplica nulla -------
        from app.migrations import run_migrations
        run_migrations(app)
        assert TripLuggage.query.filter_by(trip_id=trip.id).count() == 2
        assert Luggage.query.filter_by(owner_id=1).count() == 2
        # ...e non ha ricreato la vecchia colonna né perso la riga appena inserita.
        assert TripItemQty.query.get(new_qty.id) is not None


def test_migration_v2_removes_orphaned_trip_luggage(monkeypatch):
    """
    Bug reale segnalato dall'utente: eliminare una valigia ancora attiva
    in un viaggio lasciava un riferimento "orfano" in `trip_luggage`
    (SQLite non applica i vincoli di integrità referenziale di default),
    mandando in errore Home/Viaggi con
    "AttributeError: 'NoneType' object has no attribute 'tipologia'".

    Simula esattamente questo stato (già presente in un database v2.1.1
    reale) e verifica che la migrazione lo ripari senza intervento manuale.
    """
    import tempfile
    tmp_dir = tempfile.mkdtemp()
    db_path = Path(tmp_dir) / "valigia.db"

    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, full_name TEXT DEFAULT '',
            password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'member',
            must_change_password BOOLEAN NOT NULL DEFAULT 1, active BOOLEAN NOT NULL DEFAULT 1,
            created_at DATETIME
        );
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, name TEXT NOT NULL,
            color TEXT NOT NULL DEFAULT '#8C6D46', icon TEXT NOT NULL DEFAULT 'shapes',
            sort_order INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE luggage (
            id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, brand TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL, tipologia TEXT DEFAULT 'stiva', weight_kg REAL, capacity_liters REAL,
            is_default_for_new_trip BOOLEAN DEFAULT 0, notes TEXT NOT NULL DEFAULT '', created_at DATETIME
        );
        CREATE TABLE items (
            id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, name TEXT NOT NULL, category_id INTEGER NOT NULL,
            quantity_rule TEXT NOT NULL DEFAULT 'manual', fixed_qty INTEGER NOT NULL DEFAULT 1,
            per_day_extra INTEGER NOT NULL DEFAULT 1, default_luggage_type TEXT, weight_grams REAL,
            notes TEXT NOT NULL DEFAULT '', archived BOOLEAN NOT NULL DEFAULT 0, created_at DATETIME
        );
        CREATE TABLE trips (
            id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, destination TEXT NOT NULL,
            start_date DATE NOT NULL, end_date DATE NOT NULL, notes TEXT NOT NULL DEFAULT '',
            cover_image_url TEXT, created_at DATETIME
        );
        CREATE TABLE trip_shares (id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL, user_id INTEGER NOT NULL, created_at DATETIME);
        CREATE TABLE trip_luggage (
            id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL, luggage_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE trip_items (
            id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL, item_id INTEGER NOT NULL, user_id INTEGER,
            conservato BOOLEAN NOT NULL DEFAULT 0, missing_qty INTEGER NOT NULL DEFAULT 0,
            assigned_buyer_id INTEGER, target_qty INTEGER, note TEXT NOT NULL DEFAULT '', updated_at DATETIME
        );
        CREATE TABLE trip_item_qty (
            id INTEGER PRIMARY KEY, trip_item_id INTEGER NOT NULL, trip_luggage_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE schema_meta (id INTEGER PRIMARY KEY, schema_version INTEGER DEFAULT 0);

        INSERT INTO users (id, username, password_hash, role, must_change_password) VALUES (1, 'admin', 'x', 'admin', 0);
        INSERT INTO categories (id, owner_id, name) VALUES (1, 1, 'Vestiti');
        INSERT INTO luggage (id, owner_id, name, tipologia) VALUES (1, 1, 'Valigia da stiva', 'stiva');
        -- NB: la valigia id=2 ("Bagaglio a mano") NON esiste più: è stata eliminata
        -- mentre era ancora attiva sul viaggio, lasciando trip_luggage id=2 orfana.
        INSERT INTO items (id, owner_id, name, category_id) VALUES (1, 1, 'Calzini', 1);
        INSERT INTO trips (id, owner_id, destination, start_date, end_date) VALUES (1, 1, 'Roma', '2026-01-01', '2026-01-05');
        INSERT INTO trip_luggage (id, trip_id, luggage_id, user_id, sort_order) VALUES (1, 1, 1, 1, 0);
        INSERT INTO trip_luggage (id, trip_id, luggage_id, user_id, sort_order) VALUES (2, 1, 2, 1, 1);
        INSERT INTO trip_items (id, trip_id, item_id, user_id, conservato) VALUES (1, 1, 1, 1, 0);
        INSERT INTO trip_item_qty (id, trip_item_id, trip_luggage_id, quantity) VALUES (1, 1, 1, 3);
        INSERT INTO trip_item_qty (id, trip_item_id, trip_luggage_id, quantity) VALUES (2, 1, 2, 2);
        INSERT INTO schema_meta (id, schema_version) VALUES (1, 1);
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("VALIGIA_DATABASE_URI_OVERRIDE", f"sqlite:///{db_path}")
    monkeypatch.setenv("SECRET_KEY", "test-migration-v2-secret")

    from app import create_app
    app = create_app("development")

    with app.app_context():
        from app.models import TripLuggage, TripItemQty, Trip, User

        # La riga orfana (valigia 2, eliminata) è stata ripulita...
        assert TripLuggage.query.get(2) is None
        assert TripItemQty.query.filter_by(trip_luggage_id=2).count() == 0

        # ...ma quella valida (valigia 1) resta intatta.
        assert TripLuggage.query.get(1) is not None
        assert TripItemQty.query.filter_by(trip_luggage_id=1).first().quantity == 3

        # La pagina Home/Viaggi (che prima andava in errore) ora funziona.
        admin = User.query.first()
        from app.utils import user_trip_luggages, trip_stats
        trip = Trip.query.first()
        assert len(user_trip_luggages(trip, admin)) == 1
        stats = trip_stats(trip, admin)  # non deve sollevare AttributeError
        assert len(stats["luggages"]) == 1


def test_migration_v13_v14_fixes_variant_unique_constraint(monkeypatch):
    """
    Bug reale in produzione: `trip_item_variant_qty` veniva creata (v9)
    con un vincolo di unicità su (trip_item_id, item_variant_id) — da
    quando un modello è diventato legato a una valigia specifica (v13),
    quel vecchio vincolo impediva di salvare LO STESSO modello in DUE
    valigie diverse, fallendo con "UNIQUE constraint failed" (500
    dell'endpoint /api/variante, percepito come "un errore di
    comunicazione senza un motivo chiaro"). Simula esattamente lo
    schema v9-senza-v14 (colonna trip_luggage_id già presente, ma
    ancora col vecchio vincolo a 2 colonne) e verifica che la
    migrazione lo ripari senza perdita di dati.
    """
    tmp_dir = tempfile.mkdtemp()
    db_path = Path(tmp_dir) / "valigia.db"

    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, full_name TEXT DEFAULT '',
            password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'member',
            must_change_password BOOLEAN NOT NULL DEFAULT 1, active BOOLEAN NOT NULL DEFAULT 1,
            created_at DATETIME, catalog_column_style TEXT DEFAULT 'auto',
            catalog_icon_prefs_json TEXT, nav_order_json TEXT
        );
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, name TEXT NOT NULL,
            color TEXT NOT NULL DEFAULT '#8C6D46', icon TEXT NOT NULL DEFAULT 'shapes',
            sort_order INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE luggage (
            id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, brand TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL, tipologia TEXT DEFAULT 'stiva', weight_kg REAL, capacity_liters REAL,
            is_default_for_new_trip BOOLEAN DEFAULT 0, notes TEXT NOT NULL DEFAULT '', created_at DATETIME
        );
        CREATE TABLE items (
            id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, name TEXT NOT NULL, category_id INTEGER NOT NULL,
            quantity_rule TEXT NOT NULL DEFAULT 'manual', fixed_qty INTEGER NOT NULL DEFAULT 1,
            per_day_extra INTEGER NOT NULL DEFAULT 1, default_luggage_type TEXT, weight_grams REAL,
            notes TEXT NOT NULL DEFAULT '', archived BOOLEAN NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME
        );
        CREATE TABLE item_variants (
            id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL, description TEXT NOT NULL,
            weight_grams REAL, owned_qty INTEGER NOT NULL DEFAULT 1, sort_order INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE trips (
            id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL, destination TEXT NOT NULL,
            start_date DATE NOT NULL, end_date DATE NOT NULL, notes TEXT NOT NULL DEFAULT '',
            cover_image_url TEXT, created_at DATETIME
        );
        CREATE TABLE trip_luggage (
            id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL, luggage_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE trip_items (
            id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL, item_id INTEGER NOT NULL, user_id INTEGER,
            conservato BOOLEAN NOT NULL DEFAULT 0, missing_qty INTEGER NOT NULL DEFAULT 0,
            assigned_buyer_id INTEGER, target_qty INTEGER, note TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0, updated_at DATETIME
        );
        CREATE TABLE trip_item_qty (
            id INTEGER PRIMARY KEY, trip_item_id INTEGER NOT NULL, trip_luggage_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 0
        );
        -- Esattamente lo schema dopo v13: la colonna trip_luggage_id è già
        -- stata aggiunta, ma il vincolo di unicità è ancora quello VECCHIO
        -- a 2 colonne (v9), perché ALTER TABLE non può rimuoverlo da solo.
        CREATE TABLE trip_item_variant_qty (
            id INTEGER PRIMARY KEY, trip_item_id INTEGER NOT NULL, item_variant_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 0, trip_luggage_id INTEGER,
            UNIQUE(trip_item_id, item_variant_id)
        );
        CREATE TABLE schema_meta (id INTEGER PRIMARY KEY, schema_version INTEGER DEFAULT 0);

        INSERT INTO users (id, username, password_hash, role, must_change_password) VALUES (1, 'admin', 'x', 'admin', 0);
        INSERT INTO categories (id, owner_id, name) VALUES (1, 1, 'Vestiti');
        INSERT INTO luggage (id, owner_id, name, tipologia) VALUES (1, 1, 'Zaino cabina', 'cabina');
        INSERT INTO luggage (id, owner_id, name, tipologia) VALUES (2, 1, 'Trolley stiva', 'stiva');
        INSERT INTO items (id, owner_id, name, category_id) VALUES (1, 1, 'Camicie', 1);
        INSERT INTO item_variants (id, item_id, description, weight_grams, owned_qty) VALUES (1, 1, 'Bianca elegante', 200, 3);
        INSERT INTO trips (id, owner_id, destination, start_date, end_date) VALUES (1, 1, 'Kyoto', '2026-01-01', '2026-01-10');
        INSERT INTO trip_luggage (id, trip_id, luggage_id, user_id, sort_order) VALUES (1, 1, 1, 1, 0);
        INSERT INTO trip_luggage (id, trip_id, luggage_id, user_id, sort_order) VALUES (2, 1, 2, 1, 1);
        INSERT INTO trip_items (id, trip_id, item_id, user_id) VALUES (1, 1, 1, 1);
        -- Un modello già presente in UNA valigia (stato reale prima del bug).
        INSERT INTO trip_item_variant_qty (id, trip_item_id, item_variant_id, quantity, trip_luggage_id) VALUES (1, 1, 1, 1, 1);
        INSERT INTO schema_meta (id, schema_version) VALUES (1, 13);
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("VALIGIA_DATABASE_URI_OVERRIDE", f"sqlite:///{db_path}")
    monkeypatch.setenv("SECRET_KEY", "test-migration-v14-secret")

    from app import create_app
    app = create_app("development")

    with app.app_context():
        from app.extensions import db
        from app.models import TripItemVariantQty

        # Il dato esistente non è andato perso.
        existing = TripItemVariantQty.query.get(1)
        assert existing is not None
        assert existing.trip_luggage_id == 1
        assert existing.quantity == 1

        # LA VERIFICA DECISIVA: si può ora salvare lo STESSO modello in
        # un'ALTRA valigia dello stesso oggetto — prima falliva con
        # "UNIQUE constraint failed" (bug reale in produzione).
        second = TripItemVariantQty(trip_item_id=1, item_variant_id=1, trip_luggage_id=2, quantity=1)
        db.session.add(second)
        db.session.commit()  # non deve sollevare IntegrityError
        assert second.id is not None

        # Ma il vincolo corretto (stessa valigia, stesso modello, due
        # righe) resta comunque attivo — non deve diventare "senza
        # vincoli del tutto".
        with pytest.raises(Exception):
            dup = TripItemVariantQty(trip_item_id=1, item_variant_id=1, trip_luggage_id=1, quantity=5)
            db.session.add(dup)
            db.session.commit()
        db.session.rollback()


def test_migration_v27_makes_item_reference_optional_without_losing_rows(monkeypatch, tmp_path):
    """
    v3.19.0 (viaggi conclusi "congelati"): trip_items.item_id e
    trip_item_variant_qty.item_variant_id devono poter restare vuoti,
    perché in un viaggio concluso la riga sopravvive all'eliminazione
    dell'oggetto dal catalogo. In SQLite togliere un NOT NULL significa
    RICOSTRUIRE la tabella: qui si parte da un database com'era alla
    v3.18.0 (schema 25, colonne ancora obbligatorie, con dati veri e una
    colonna residua di versioni passate) e si verifica che dopo
    l'aggiornamento ci siano tutte le righe, con gli stessi valori.
    """
    db_path = tmp_path / "valigia.db"
    monkeypatch.setenv("SECRET_KEY", "test-migration-secret")
    monkeypatch.setenv("VALIGIA_DATABASE_URI_OVERRIDE", f"sqlite:///{db_path}")

    from datetime import date, timedelta
    from app import create_app
    from app.extensions import db

    app = create_app("development")
    with app.app_context():
        from app.models import Category, Item, ItemVariant, Trip, TripItem, TripItemVariantQty, User
        from app.utils import ensure_default_trip_luggages, sync_trip_items, user_trip_luggages

        admin = User.query.first()
        cat = Category.query.filter_by(owner_id=admin.id).first()
        shirts = Item(owner_id=admin.id, name="Camicie", category_id=cat.id)
        db.session.add(shirts)
        db.session.commit()
        variant = ItemVariant(item_id=shirts.id, description="Lino bianca", owned_qty=2)
        db.session.add(variant)
        trip = Trip(owner_id=admin.id, destination="Lisbona",
                    start_date=date.today(), end_date=date.today() + timedelta(days=3))
        db.session.add(trip)
        db.session.commit()
        ensure_default_trip_luggages(trip, admin)
        sync_trip_items(trip, admin)
        ti = TripItem.query.filter_by(trip_id=trip.id, item_id=shirts.id).one()
        ti.target_qty, ti.missing_qty, ti.note = 4, 2, "stirare prima"
        db.session.add(TripItemVariantQty(
            trip_item_id=ti.id, item_variant_id=variant.id,
            trip_luggage_id=user_trip_luggages(trip, admin)[0].id, quantity=3,
        ))
        db.session.commit()
        trip_item_id, variant_id = ti.id, variant.id
        db.session.remove()
        db.engine.dispose()

    # Riporta le due tabelle a com'erano prima della v3.19.0: riferimento
    # obbligatorio, niente colonne "istantanea", schema dichiarato a 25.
    conn = sqlite3.connect(db_path)
    rows_before = conn.execute(
        "SELECT id, trip_id, item_id, user_id, target_qty, missing_qty, note, sort_order FROM trip_items ORDER BY id"
    ).fetchall()
    variant_rows_before = conn.execute(
        "SELECT id, trip_item_id, item_variant_id, trip_luggage_id, quantity FROM trip_item_variant_qty ORDER BY id"
    ).fetchall()
    assert len(rows_before) > 10 and len(variant_rows_before) == 1
    conn.executescript("""
        ALTER TABLE trip_items RENAME TO ti_tmp;
        CREATE TABLE trip_items (
            id INTEGER NOT NULL PRIMARY KEY, trip_id INTEGER NOT NULL, item_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL, conservato BOOLEAN NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL DEFAULT 0,
            indossato_qty INTEGER NOT NULL DEFAULT 0, missing_qty INTEGER NOT NULL DEFAULT 0,
            assigned_buyer_id INTEGER, target_qty INTEGER, note TEXT NOT NULL DEFAULT '', updated_at DATETIME,
            colonna_di_una_vecchia_versione TEXT DEFAULT 'da conservare',
            CONSTRAINT uq_trip_item UNIQUE (trip_id, item_id)
        );
        INSERT INTO trip_items (id, trip_id, item_id, user_id, conservato, sort_order, indossato_qty,
                                missing_qty, assigned_buyer_id, target_qty, note, updated_at)
            SELECT id, trip_id, item_id, user_id, conservato, sort_order, indossato_qty,
                   missing_qty, assigned_buyer_id, target_qty, note, updated_at FROM ti_tmp;
        DROP TABLE ti_tmp;

        ALTER TABLE trip_item_variant_qty RENAME TO vq_tmp;
        CREATE TABLE trip_item_variant_qty (
            id INTEGER PRIMARY KEY, trip_item_id INTEGER NOT NULL, item_variant_id INTEGER NOT NULL,
            trip_luggage_id INTEGER NOT NULL, quantity INTEGER NOT NULL DEFAULT 0,
            CONSTRAINT uq_tripitem_variant_luggage UNIQUE (trip_item_id, item_variant_id, trip_luggage_id)
        );
        INSERT INTO trip_item_variant_qty SELECT id, trip_item_id, item_variant_id, trip_luggage_id, quantity FROM vq_tmp;
        DROP TABLE vq_tmp;

        ALTER TABLE trips DROP COLUMN frozen_at;
        UPDATE schema_meta SET schema_version = 25;
    """)
    conn.commit()
    conn.close()

    app = create_app("development")

    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT schema_version FROM schema_meta").fetchone()[0] >= 27
    info = {r[1]: r for r in conn.execute("PRAGMA table_info(trip_items)").fetchall()}
    assert info["item_id"][3] == 0 and "snap_name" in info
    variant_info = {r[1]: r for r in conn.execute("PRAGMA table_info(trip_item_variant_qty)").fetchall()}
    assert variant_info["item_variant_id"][3] == 0 and "snap_description" in variant_info

    assert conn.execute(
        "SELECT id, trip_id, item_id, user_id, target_qty, missing_qty, note, sort_order FROM trip_items ORDER BY id"
    ).fetchall() == rows_before
    assert conn.execute(
        "SELECT id, trip_item_id, item_variant_id, trip_luggage_id, quantity FROM trip_item_variant_qty ORDER BY id"
    ).fetchall() == variant_rows_before
    # Anche la colonna che il codice non conosce più ha attraversato la ricostruzione.
    assert conn.execute(
        "SELECT COUNT(*) FROM trip_items WHERE colonna_di_una_vecchia_versione = 'da conservare'"
    ).fetchone()[0] == len(rows_before)
    conn.close()

    # Copia di sicurezza presa PRIMA di ricostruire, dallo schema 25.
    assert len(list((tmp_path / "backups").glob("valigia-*-prima-aggiornamento-schema-v25.db"))) == 1

    # E lo scopo di tutto: concluso il viaggio, eliminare oggetto e modello lascia la riga com'era.
    with app.app_context():
        from app.models import Item, ItemVariant, Trip, TripItem
        from app.utils import freeze_due_trips

        trip = Trip.query.filter_by(destination="Lisbona").one()
        trip.start_date, trip.end_date = date.today() - timedelta(days=9), date.today() - timedelta(days=2)
        db.session.commit()
        assert freeze_due_trips() == 1

        db.session.delete(db.session.get(ItemVariant, variant_id))
        db.session.commit()
        db.session.delete(Item.query.filter_by(name="Camicie").one())
        db.session.commit()

        ti = db.session.get(TripItem, trip_item_id)
        assert ti.item_id is None and ti.display_name == "Camicie"
        assert (ti.target_qty, ti.missing_qty, ti.note) == (4, 2, "stirare prima")
        assert ti.variant_summary() == [{"description": "Lino bianca", "weight_grams": None, "quantity": 3}]
        db.session.remove()
        db.engine.dispose()
