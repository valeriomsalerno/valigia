"""
tests/test_foreign_keys.py
==========================
Controllo dei riferimenti tra tabelle (v3.23.0): migrazione 28 e
accensione prudente di PRAGMA foreign_keys.

Lo schema qui sotto è quello REALE del database di produzione alla
v3.22.0 (solo la struttura, stampata con `select sql from sqlite_master`):
un database cresciuto una versione alla volta, con tabelle delle
primissime versioni mai eliminate e cinque tabelle ricreate da vecchie
migrazioni senza alcun riferimento dichiarato. È il caso che la
migrazione deve saper trattare, e che un database creato da zero nei
test non riproduce.
"""

import sqlite3

import pytest
from sqlalchemy.exc import IntegrityError

PRODUCTION_SCHEMA_V27 = """
CREATE TABLE bag_types (id INTEGER NOT NULL, owner_id INTEGER NOT NULL, name VARCHAR(120) NOT NULL, short_label VARCHAR(12) NOT NULL, icon VARCHAR(40) NOT NULL, sort_order INTEGER NOT NULL, is_default_for_new_trip BOOLEAN NOT NULL, PRIMARY KEY (id), CONSTRAINT uq_bagtype_owner_name UNIQUE (owner_id, name), FOREIGN KEY(owner_id) REFERENCES users (id));
CREATE TABLE categories (id INTEGER NOT NULL, owner_id INTEGER NOT NULL, name VARCHAR(120) NOT NULL, color VARCHAR(7) NOT NULL, icon VARCHAR(40) NOT NULL, sort_order INTEGER NOT NULL, is_public BOOLEAN DEFAULT 0, is_clothing BOOLEAN DEFAULT 0, PRIMARY KEY (id), CONSTRAINT uq_category_owner_name UNIQUE (owner_id, name), FOREIGN KEY(owner_id) REFERENCES users (id));
CREATE TABLE item_variants (id INTEGER NOT NULL, item_id INTEGER NOT NULL, description VARCHAR(200) NOT NULL, weight_grams FLOAT, owned_qty INTEGER NOT NULL, sort_order INTEGER NOT NULL, has_photo BOOLEAN DEFAULT 0, PRIMARY KEY (id), FOREIGN KEY(item_id) REFERENCES items (id));
CREATE TABLE items (id INTEGER NOT NULL, owner_id INTEGER NOT NULL, name VARCHAR(150) NOT NULL, category_id INTEGER NOT NULL, quantity_rule VARCHAR(20) NOT NULL, fixed_qty INTEGER NOT NULL, per_day_extra INTEGER NOT NULL, default_bag_type_id INTEGER, weight_grams FLOAT, notes TEXT NOT NULL, archived BOOLEAN NOT NULL, created_at DATETIME, default_luggage_type TEXT, sort_order INTEGER DEFAULT 0, is_public BOOLEAN DEFAULT 0, has_photo BOOLEAN DEFAULT 0, icon VARCHAR(40), PRIMARY KEY (id), FOREIGN KEY(owner_id) REFERENCES users (id), FOREIGN KEY(category_id) REFERENCES categories (id), FOREIGN KEY(default_bag_type_id) REFERENCES bag_types (id));
CREATE TABLE luggage (id INTEGER NOT NULL, owner_id INTEGER NOT NULL, brand VARCHAR(120) NOT NULL, name VARCHAR(150) NOT NULL, weight_kg FLOAT, capacity_liters FLOAT, notes TEXT NOT NULL, created_at DATETIME, tipologia TEXT DEFAULT 'stiva', is_default_for_new_trip BOOLEAN DEFAULT 0, is_public BOOLEAN DEFAULT 0, archived BOOLEAN NOT NULL DEFAULT 0, PRIMARY KEY (id), FOREIGN KEY(owner_id) REFERENCES users (id));
CREATE TABLE schema_meta (id INTEGER NOT NULL, schema_version INTEGER NOT NULL, PRIMARY KEY (id));
CREATE TABLE trip_bags (id INTEGER NOT NULL, trip_id INTEGER NOT NULL, bag_type_id INTEGER NOT NULL, luggage_id INTEGER, sort_order INTEGER NOT NULL, PRIMARY KEY (id), CONSTRAINT uq_trip_bagtype UNIQUE (trip_id, bag_type_id), FOREIGN KEY(trip_id) REFERENCES trips (id), FOREIGN KEY(bag_type_id) REFERENCES bag_types (id), FOREIGN KEY(luggage_id) REFERENCES luggage (id));
CREATE TABLE trip_day_locations (id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL, day DATE NOT NULL, place_name VARCHAR(200) NOT NULL, latitude FLOAT NOT NULL, longitude FLOAT NOT NULL, weather_json TEXT, weather_fetched_at DATETIME, sort_order INTEGER DEFAULT 0);
CREATE TABLE trip_item_day_assignments (id INTEGER PRIMARY KEY, trip_item_id INTEGER NOT NULL, item_variant_id INTEGER, day DATE NOT NULL, snap_label VARCHAR(360), UNIQUE(trip_item_id, day, item_variant_id));
CREATE TABLE trip_item_qty (id INTEGER PRIMARY KEY, trip_item_id INTEGER NOT NULL, trip_luggage_id INTEGER NOT NULL, quantity INTEGER NOT NULL DEFAULT 0);
CREATE TABLE trip_item_variant_qty (id INTEGER PRIMARY KEY, trip_item_id INTEGER NOT NULL, item_variant_id INTEGER, trip_luggage_id INTEGER NOT NULL, quantity INTEGER NOT NULL DEFAULT 0, snap_description VARCHAR(200), snap_weight_grams FLOAT, CONSTRAINT uq_tripitem_variant_luggage UNIQUE (trip_item_id, item_variant_id, trip_luggage_id));
CREATE TABLE trip_items (id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL, item_id INTEGER, user_id INTEGER, snap_name VARCHAR(150), snap_category_name VARCHAR(120), snap_category_color VARCHAR(7), snap_category_icon VARCHAR(40), snap_category_sort INTEGER, snap_weight_grams FLOAT, snap_icon VARCHAR(40), conservato BOOLEAN NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL DEFAULT 0, indossato_qty INTEGER NOT NULL DEFAULT 0, missing_qty INTEGER NOT NULL DEFAULT 0, assigned_buyer_id INTEGER, target_qty INTEGER, note TEXT NOT NULL DEFAULT '', updated_at DATETIME, CONSTRAINT uq_trip_item UNIQUE (trip_id, item_id));
CREATE TABLE trip_luggage (id INTEGER NOT NULL, trip_id INTEGER NOT NULL, luggage_id INTEGER NOT NULL, user_id INTEGER NOT NULL, sort_order INTEGER NOT NULL, PRIMARY KEY (id), CONSTRAINT uq_trip_luggage UNIQUE (trip_id, luggage_id), FOREIGN KEY(trip_id) REFERENCES trips (id), FOREIGN KEY(luggage_id) REFERENCES luggage (id), FOREIGN KEY(user_id) REFERENCES users (id));
CREATE TABLE trip_luggage_shares (id INTEGER NOT NULL, trip_luggage_id INTEGER NOT NULL, shared_with_user_id INTEGER NOT NULL, created_at DATETIME, PRIMARY KEY (id), CONSTRAINT uq_trip_luggage_share UNIQUE (trip_luggage_id, shared_with_user_id), FOREIGN KEY(trip_luggage_id) REFERENCES trip_luggage (id), FOREIGN KEY(shared_with_user_id) REFERENCES users (id));
CREATE TABLE trip_shares (id INTEGER NOT NULL, trip_id INTEGER NOT NULL, user_id INTEGER NOT NULL, created_at DATETIME, PRIMARY KEY (id), CONSTRAINT uq_tripshare_trip_user UNIQUE (trip_id, user_id), FOREIGN KEY(trip_id) REFERENCES trips (id), FOREIGN KEY(user_id) REFERENCES users (id));
CREATE TABLE trips (id INTEGER NOT NULL, owner_id INTEGER NOT NULL, destination VARCHAR(150) NOT NULL, start_date DATE NOT NULL, end_date DATE NOT NULL, notes TEXT NOT NULL, cover_image_url VARCHAR(500), created_at DATETIME, cover_search_terms TEXT, cover_image_position TEXT DEFAULT '50% 50%', cover_image_is_upload BOOLEAN DEFAULT 0, frozen_at DATETIME, PRIMARY KEY (id), FOREIGN KEY(owner_id) REFERENCES users (id));
CREATE TABLE users (id INTEGER NOT NULL, username VARCHAR(80) NOT NULL, password_hash VARCHAR(255) NOT NULL, role VARCHAR(20) NOT NULL, must_change_password BOOLEAN NOT NULL, active BOOLEAN NOT NULL, created_at DATETIME, full_name TEXT DEFAULT '', catalog_column_style TEXT DEFAULT 'auto', catalog_icon_prefs_json TEXT, nav_order_json TEXT, table_column_widths_json TEXT, failed_login_count INTEGER NOT NULL DEFAULT 0, last_failed_login_at DATETIME, PRIMARY KEY (id), UNIQUE (username));
"""

# Viaggio 1: aperto (nel futuro). Viaggio 2: concluso e congelato.
DATA = """
INSERT INTO schema_meta (id, schema_version) VALUES (1, 27);
INSERT INTO users (id, username, password_hash, role, must_change_password, active) VALUES (1, 'admin', 'x', 'admin', 0, 1), (2, 'ospite', 'x', 'member', 0, 1);
INSERT INTO categories (id, owner_id, name, color, icon, sort_order, is_public, is_clothing) VALUES (1, 1, 'Vestiti', '#aabbcc', 'shirt', 0, 0, 1);
INSERT INTO bag_types (id, owner_id, name, short_label, icon, sort_order, is_default_for_new_trip) VALUES (1, 1, 'Stiva', 'S', 'luggage', 0, 1);
INSERT INTO items (id, owner_id, name, category_id, quantity_rule, fixed_qty, per_day_extra, default_bag_type_id, notes, archived, sort_order) VALUES
    (1, 1, 'Camicie', 1, 'manual', 1, 0, 1, '', 0, 0), (2, 1, 'Calzini', 1, 'per_day', 1, 1, NULL, '', 0, 1);
INSERT INTO item_variants (id, item_id, description, owned_qty, sort_order, has_photo) VALUES (1, 1, 'Lino bianca', 2, 0, 0);
INSERT INTO luggage (id, owner_id, brand, name, notes, tipologia, archived) VALUES (1, 1, '', 'Trolley', '', 'stiva', 0);
INSERT INTO trips (id, owner_id, destination, start_date, end_date, notes, frozen_at) VALUES
    (1, 1, 'Kyoto', '2099-01-01', '2099-01-05', '', NULL), (2, 1, 'Roma', '2020-01-01', '2020-01-05', '', '2020-01-06 00:00:00');
INSERT INTO trip_shares (id, trip_id, user_id) VALUES (1, 1, 2);
INSERT INTO trip_luggage (id, trip_id, luggage_id, user_id, sort_order) VALUES (1, 1, 1, 1, 0), (2, 2, 1, 1, 0);
INSERT INTO trip_items (id, trip_id, item_id, user_id, snap_name, target_qty) VALUES
    (1, 1, 1, 1, NULL, 2), (2, 1, 2, 1, NULL, 5), (3, 2, 1, 1, 'Camicie', 1), (4, 2, NULL, 1, 'Costume eliminato', 1);
INSERT INTO trip_item_qty (id, trip_item_id, trip_luggage_id, quantity) VALUES (1, 2, 1, 5), (2, 4, 2, 1);
INSERT INTO trip_item_variant_qty (id, trip_item_id, item_variant_id, trip_luggage_id, quantity, snap_description) VALUES
    (1, 1, 1, 1, 2, NULL), (2, 3, NULL, 2, 1, 'Seta blu (eliminata)');
INSERT INTO trip_item_day_assignments (id, trip_item_id, item_variant_id, day, snap_label) VALUES
    (1, 1, 1, '2099-01-02', NULL), (2, 2, NULL, '2099-01-02', NULL), (3, 3, NULL, '2020-01-02', 'Camicie — Seta blu');
INSERT INTO trip_day_locations (id, trip_id, day, place_name, latitude, longitude, sort_order) VALUES (1, 1, '2099-01-02', 'Kyoto', 35.0, 135.7, 0);

-- Resti e dati incoerenti, come ne lascia un database vissuto:
INSERT INTO trip_bags (id, trip_id, bag_type_id, luggage_id, sort_order) VALUES (1, 1, 1, 1, 0), (2, 999, 1, NULL, 0);
INSERT INTO trip_item_qty (id, trip_item_id, trip_luggage_id, quantity) VALUES (90, 2, 999, 3);
INSERT INTO trip_item_day_assignments (id, trip_item_id, item_variant_id, day, snap_label) VALUES
    (90, 1, 777, '2099-01-03', NULL), (91, 3, 777, '2020-01-03', 'Camicie — Cotone a righe');
INSERT INTO trip_day_locations (id, trip_id, day, place_name, latitude, longitude, sort_order) VALUES (90, 999, '2021-01-01', 'Viaggio eliminato', 1.0, 1.0, 0);
"""


def _start_app(tmp_path, monkeypatch, extra_sql=""):
    db_path = tmp_path / "valigia.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(PRODUCTION_SCHEMA_V27 + DATA + extra_sql)
    conn.commit()
    conn.close()
    monkeypatch.setenv("SECRET_KEY", "test-foreign-keys-secret-0123456789")
    monkeypatch.setenv("VALIGIA_DATABASE_URI_OVERRIDE", f"sqlite:///{db_path}")
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)

    from app import create_app
    return create_app("development"), db_path


def _raw(db_path, sql):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def test_il_database_di_produzione_viene_allineato_e_il_controllo_si_accende(tmp_path, monkeypatch):
    from app.extensions import db
    from app.migrations import _fk_signature, _model_fk_signature, _model_tables
    from app.models import Trip, TripDayLocation, TripItem, TripItemDayAssignment, TripItemQty, TripItemVariantQty

    app, db_path = _start_app(tmp_path, monkeypatch)

    # Copia di sicurezza presa prima di toccare qualcosa, con dentro ancora le tabelle vecchie.
    backups = list((tmp_path / "backups").glob("*-prima-aggiornamento-schema-v27.db"))
    assert len(backups) == 1
    assert _raw(backups[0], "SELECT COUNT(*) FROM trip_bags")[0][0] == 2

    tables = {r[0] for r in _raw(db_path, "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "trip_bags" not in tables and "bag_types" not in tables
    assert not [t for t in tables if t.endswith("__v28")]
    assert "default_bag_type_id" not in {r[1] for r in _raw(db_path, "PRAGMA table_info(items)")}
    assert _raw(db_path, "SELECT schema_version FROM schema_meta")[0][0] >= 28
    assert _raw(db_path, "PRAGMA foreign_key_check") == []

    assert app.config["SQLITE_FOREIGN_KEYS"] is True
    with app.app_context():
        with db.engine.connect() as conn:
            for table in _model_tables():
                assert _fk_signature(conn, table.name) == _model_fk_signature(table), table.name

        # Nessun dato buono è andato perso...
        assert Trip.query.count() == 2
        assert TripItem.query.count() == 4
        assert db.session.get(TripItem, 4).display_name == "Costume eliminato"
        assert {q.id for q in TripItemQty.query.all()} == {1, 2}            # ...la 90 (valigia inesistente) no
        assert TripItemVariantQty.query.count() == 2
        assert db.session.get(TripItemVariantQty, 2).display_description == "Seta blu (eliminata)"
        assert {loc.id for loc in TripDayLocation.query.all()} == {1}       # ...la 90 (viaggio inesistente) no
        # Calendario: modello eliminato -> tolta nel viaggio aperto, conservata (con l'etichetta) in quello concluso.
        assert {a.id for a in TripItemDayAssignment.query.all()} == {1, 2, 3, 91}
        kept = db.session.get(TripItemDayAssignment, 91)
        assert kept.item_variant_id is None and kept.display_label == "Camicie — Cotone a righe"

        # Il controllo ora c'è davvero: una riga che punta al nulla viene rifiutata.
        with pytest.raises(IntegrityError):
            db.session.execute(db.text(
                "INSERT INTO trip_item_qty (trip_item_id, trip_luggage_id, quantity) VALUES (2, 999, 1)"
            ))
        db.session.rollback()

        # E le operazioni normali continuano a funzionare, senza lasciare resti.
        db.session.delete(db.session.get(Trip, 1))
        db.session.commit()
        assert TripDayLocation.query.count() == 0
        assert TripItemDayAssignment.query.filter(TripItemDayAssignment.trip_item_id.in_([1, 2])).count() == 0
    assert _raw(db_path, "PRAGMA foreign_key_check") == []

    # Un secondo avvio non trova più nulla da fare.
    from app import create_app
    again = create_app("development")
    assert again.config["SQLITE_FOREIGN_KEYS"] is True
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1


def test_se_una_tabella_non_si_puo_ricostruire_non_si_tocca_niente_e_l_app_parte(tmp_path, monkeypatch):
    """Un doppione che il modello vieta: meglio lasciare tutto com'è (controllo spento) che fermare il sito."""
    from app.extensions import db
    from app.models import TripItemQty

    app, db_path = _start_app(
        tmp_path, monkeypatch,
        "INSERT INTO trip_item_qty (id, trip_item_id, trip_luggage_id, quantity) VALUES (50, 2, 1, 7);",
    )
    assert app.config["SQLITE_FOREIGN_KEYS"] is False
    tables = {r[0] for r in _raw(db_path, "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"trip_bags", "bag_types"} <= tables
    assert _raw(db_path, "SELECT COUNT(*) FROM trip_item_qty")[0][0] == 4   # nemmeno la riga orfana è stata toccata
    with app.app_context():
        q = db.session.get(TripItemQty, 1)
        q.quantity = 6
        db.session.commit()
    assert app.test_client().get("/login").status_code == 200


def test_si_puo_spegnere_dal_file_env(tmp_path, monkeypatch):
    monkeypatch.setenv("VALIGIA_CONTROLLO_RIFERIMENTI", "0")
    app, _ = _start_app(tmp_path, monkeypatch)
    assert app.config["SQLITE_FOREIGN_KEYS"] is False


def test_su_un_database_nuovo_il_controllo_e_acceso_da_subito():
    from app import create_app
    from app.extensions import db

    app = create_app("testing")
    assert app.config["SQLITE_FOREIGN_KEYS"] is True
    with app.app_context():
        assert db.session.execute(db.text("PRAGMA foreign_keys")).scalar() == 1
        with pytest.raises(IntegrityError):
            db.session.execute(db.text(
                "INSERT INTO trip_shares (trip_id, user_id) VALUES (424242, 424242)"
            ))
        db.session.rollback()
