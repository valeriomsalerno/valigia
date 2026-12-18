"""
models.py
=========
Modello dati dell'applicazione "Valigia" — v2.1.

Cambi principali rispetto alla v2.0:

  1. **Le "valigie" sono l'unico concetto di bagaglio.** Non esiste più
     un catalogo separato di "tipi di bagaglio" (BagType): ogni oggetto
     fisico che possiedi (`Luggage`) ha una `tipologia` fissa (cabina /
     stiva / zaino) e viene scelto direttamente, per nome, quando prepari
     un viaggio (`TripLuggage`).

  2. **La lista da mettere in valigia è personale.** Anche su un viaggio
     condiviso, ogni utente ha le PROPRIE righe `TripItem` (quantità,
     "conservato"): non condivide più lo stato di imballaggio con gli
     altri utenti che vedono lo stesso viaggio. Questo vale perché
     `TripItem.item_id` fa sempre riferimento a un Item del catalogo DI
     CHI LO STA COMPILANDO (`TripItem.user_id`), non del proprietario del
     viaggio — due utenti diversi hanno sempre righe Item distinte, anche
     con lo stesso nome, quindi la separazione è automatica.

  3. **Gli acquisti restano condivisi, ma assegnabili.** Il numero di
     unità mancanti (`TripItem.missing_qty`) resta sulla riga personale
     di chi l'ha segnalato, ma può essere assegnato a un altro
     collaboratore del viaggio (`assigned_buyer_id`) che se lo vedrà
     comparire nella propria sezione della lista della spesa condivisa
     (raggruppata per acquirente — vedi `app/utils.py::trip_shopping_summary`).

  4. Resta invariato che **le impostazioni del viaggio** (meta, date,
     note, condivisione, valigie attive) sono un'unica versione condivisa,
     modificabile solo dal proprietario per meta/date/note; la scelta di
     QUALI valigie proprie usare in un viaggio resta invece personale
     (una `TripLuggage` fa riferimento a una Luggage, la cui proprietà ne
     determina automaticamente l'utente).
"""

from datetime import datetime, date

from flask_login import UserMixin
from sqlalchemy import event
from sqlalchemy.orm import Session
from werkzeug.security import generate_password_hash, check_password_hash

from app.extensions import db


# ---------------------------------------------------------------------------
# Utenti
# ---------------------------------------------------------------------------
class UserRole:
    ADMIN = "admin"
    MEMBER = "member"


class User(UserMixin, db.Model):
    """Un utente della piattaforma. Username = nickname di accesso, separato dal nome completo."""

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    full_name = db.Column(db.String(150), default="", nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default=UserRole.MEMBER, nullable=False)

    must_change_password = db.Column(db.Boolean, default=True, nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Protezione contro i tentativi ripetuti di indovinare la password
    # (l'app è raggiungibile da Internet): dopo LOGIN_MAX_FAILURES errori
    # consecutivi l'accesso a QUESTO utente resta sospeso per un tempo
    # che cresce ad ogni ulteriore errore — vedi auth/routes.py::login.
    # Un accesso riuscito azzera il conteggio.
    failed_login_count = db.Column(db.Integer, default=0, nullable=False)
    last_failed_login_at = db.Column(db.DateTime, nullable=True)

    # Verifica in due passaggi (vedi app/totp.py e auth/routes.py).
    # Facoltativa, la attiva ciascun utente per sé. `totp_secret` è la
    # chiave condivisa con l'app di autenticazione; `totp_last_counter`
    # ricorda l'ultimo codice accettato, perché non si possa riusare;
    # `totp_recovery_hashes` è l'elenco (JSON) delle impronte dei codici
    # di riserva non ancora usati.
    totp_enabled = db.Column(db.Boolean, default=False, nullable=False)
    totp_secret = db.Column(db.String(64), nullable=True)
    totp_last_counter = db.Column(db.Integer, nullable=True)
    totp_recovery_hashes = db.Column(db.Text, nullable=True)

    LOGIN_MAX_FAILURES = 5
    LOGIN_LOCK_MAX_MINUTES = 15

    def login_locked_seconds(self) -> int:
        """Secondi che mancano prima di poter riprovare l'accesso (0 = nessun blocco)."""
        failures = self.failed_login_count or 0
        if failures < self.LOGIN_MAX_FAILURES or self.last_failed_login_at is None:
            return 0
        lock_minutes = min(2 ** (failures - self.LOGIN_MAX_FAILURES), self.LOGIN_LOCK_MAX_MINUTES)
        elapsed = (datetime.utcnow() - self.last_failed_login_at).total_seconds()
        return max(int(lock_minutes * 60 - elapsed), 0)

    # Preferenze di visualizzazione del catalogo (colonne Regola
    # quantità/Valigia predefinita/Peso come icona o testo) — personali,
    # non condivise tra utenti. "auto" = icone su mobile, testo su
    # desktop (deciso via CSS, nessun controllo lato server sul
    # dispositivo). Vedi DEFAULT_QUANTITY_RULE_ICONS/
    # DEFAULT_LUGGAGE_TYPE_ICONS più sotto per le icone di default.
    catalog_column_style = db.Column(db.String(10), default="auto", nullable=False)
    catalog_icon_prefs_json = db.Column(db.Text, nullable=True)
    # Larghezze di colonna scelte A MANO dall'utente (trascinando il
    # bordo di un'intestazione), per tabella — es. {"catalog-items": [30,19,15,12,24]}.
    # Si applicano SOLO quando la vista è "testo" (mai con le icone, dove
    # non ha senso: le colonne sono già strette per definizione). Una
    # tabella non presente qui usa semplicemente le percentuali di
    # default del CSS.
    table_column_widths_json = db.Column(db.Text, nullable=True)

    def get_column_widths(self, table_key: str) -> list | None:
        import json
        try:
            data = json.loads(self.table_column_widths_json) if self.table_column_widths_json else {}
        except (TypeError, ValueError):
            return None
        widths = data.get(table_key)
        return widths if isinstance(widths, list) and widths else None

    def set_column_widths(self, table_key: str, widths: list) -> None:
        import json
        try:
            data = json.loads(self.table_column_widths_json) if self.table_column_widths_json else {}
        except (TypeError, ValueError):
            data = {}
        data[table_key] = widths
        self.table_column_widths_json = json.dumps(data)

    DEFAULT_QUANTITY_RULE_ICONS = {"fixed": "hash", "per_day": "repeat", "manual": "hand"}
    DEFAULT_LUGGAGE_TYPE_ICONS = {"cabina": "briefcase", "stiva": "package", "zaino": "backpack", "indossa": "shirt"}

    def _icon_prefs(self) -> dict:
        import json
        try:
            return json.loads(self.catalog_icon_prefs_json) if self.catalog_icon_prefs_json else {}
        except (TypeError, ValueError):
            return {}

    def quantity_rule_icon(self, rule: str) -> str:
        prefs = self._icon_prefs().get("quantity_rule", {})
        return prefs.get(rule) or self.DEFAULT_QUANTITY_RULE_ICONS.get(rule, "circle")

    def luggage_type_icon(self, tipologia: str) -> str:
        prefs = self._icon_prefs().get("luggage_type", {})
        return prefs.get(tipologia) or self.DEFAULT_LUGGAGE_TYPE_ICONS.get(tipologia, "briefcase")

    def set_icon_prefs(self, quantity_rule_icons: dict, luggage_type_icons: dict) -> None:
        import json
        self.catalog_icon_prefs_json = json.dumps({
            "quantity_rule": quantity_rule_icons,
            "luggage_type": luggage_type_icons,
        })

    # Ordine PERSONALE delle voci del menu in alto e del sottomenu
    # Catalogo — puramente visivo, non cambia nessun comportamento,
    # solo l'ordine di comparsa. Le chiavi non presenti nel valore
    # salvato (es. una voce aggiunta in una versione successiva)
    # vengono semplicemente accodate alla fine, non perse.
    nav_order_json = db.Column(db.Text, nullable=True)

    # "home" non c'è più (v3.33.0): Viaggi è la Home. Un ordine salvato che
    # la contiene la perde da solo (_ordered scarta le chiavi sconosciute).
    DEFAULT_NAV_ORDER = ["viaggi", "catalogo", "spesa"]
    DEFAULT_CATALOG_SUBMENU_ORDER = ["oggetti", "categorie", "valigie"]

    def _ordered(self, key: str, default: list) -> list:
        import json
        try:
            saved = json.loads(self.nav_order_json) if self.nav_order_json else {}
        except (TypeError, ValueError):
            saved = {}
        order = saved.get(key) or []
        # Solo chiavi valide, poi quelle mancanti in coda nell'ordine di default.
        order = [k for k in order if k in default]
        order += [k for k in default if k not in order]
        return order

    @property
    def nav_order(self) -> list:
        return self._ordered("top", self.DEFAULT_NAV_ORDER)

    @property
    def catalog_submenu_order(self) -> list:
        return self._ordered("catalogo_submenu", self.DEFAULT_CATALOG_SUBMENU_ORDER)

    def set_nav_order(self, top: list, catalogo_submenu: list) -> None:
        import json
        self.nav_order_json = json.dumps({"top": top, "catalogo_submenu": catalogo_submenu})

    def set_password(self, raw_password: str) -> None:
        self.password_hash = generate_password_hash(raw_password)

    # --- Verifica in due passaggi -------------------------------------------
    @property
    def recovery_codes_left(self) -> int:
        import json
        return len(json.loads(self.totp_recovery_hashes or "[]"))

    def enable_two_factor(self, secret: str, counter: int) -> list:
        """Attiva la verifica con questa chiave e ritorna i codici di riserva IN CHIARO (l'unica volta in cui esistono)."""
        self.totp_secret = secret
        self.totp_enabled = True
        self.totp_last_counter = counter
        return self.new_recovery_codes()

    def new_recovery_codes(self) -> list:
        import json
        from app import totp

        codes = totp.generate_recovery_codes()
        self.totp_recovery_hashes = json.dumps([totp.hash_recovery_code(c) for c in codes])
        return codes

    def disable_two_factor(self) -> None:
        self.totp_enabled = False
        self.totp_secret = None
        self.totp_last_counter = None
        self.totp_recovery_hashes = None

    def verify_second_factor(self, code: str) -> str | None:
        """
        Controlla il secondo passaggio: il codice a 6 cifre dell'app
        oppure un codice di riserva. Ritorna "app" o "riserva" (e
        aggiorna lo stato: il codice appena usato non vale più), None
        se il codice è sbagliato. Chi chiama deve fare il commit.
        """
        import json
        from app import totp

        if not self.totp_enabled or not self.totp_secret:
            return None
        counter = totp.verify(self.totp_secret, code, self.totp_last_counter)
        if counter is not None:
            self.totp_last_counter = counter
            return "app"
        hashes = json.loads(self.totp_recovery_hashes or "[]")
        candidate = totp.hash_recovery_code(code)
        if len(totp.normalize_recovery_code(code)) == 10 and candidate in hashes:
            hashes.remove(candidate)
            self.totp_recovery_hashes = json.dumps(hashes)
            return "riserva"
        return None

    def check_password(self, raw_password: str) -> bool:
        return check_password_hash(self.password_hash, raw_password)

    @property
    def is_admin(self) -> bool:
        return self.role == UserRole.ADMIN

    @property
    def is_active(self) -> bool:  # noqa: A003 (nome richiesto da Flask-Login)
        return self.active

    @property
    def display_name(self) -> str:
        """Nome mostrato nell'interfaccia: nome completo se impostato, altrimenti il nickname."""
        return self.full_name.strip() if self.full_name and self.full_name.strip() else self.username

    def __repr__(self):
        return f"<User {self.username}>"


# ---------------------------------------------------------------------------
# Catalogo: Categorie (per utente)
# ---------------------------------------------------------------------------
class Category(db.Model):
    """Categoria di oggetti, di proprietà di un singolo utente."""

    __tablename__ = "categories"
    __table_args__ = (
        db.UniqueConstraint("owner_id", "name", name="uq_category_owner_name"),
    )

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False)

    color = db.Column(db.String(7), default="#8C6D46", nullable=False)
    icon = db.Column(db.String(40), default="shapes", nullable=False)
    sort_order = db.Column(db.Integer, default=0, nullable=False)
    # Spuntata dall'utente per includere questa categoria nel catalogo
    # PUBBLICO esportabile (vedi settings/routes.py::export_public_catalog)
    # — di default tutto è privato, va scelto esplicitamente cosa rendere
    # pubblico. Non ha alcun effetto sull'uso normale dell'app.
    is_public = db.Column(db.Boolean, default=False, nullable=False)
    # Spuntata dall'utente per gli oggetti che si indossano (vestiti):
    # nella sezione "Calendario" del workspace di un viaggio, solo gli
    # oggetti di una categoria così marcata compaiono di default tra
    # quelli assegnabili a un giorno — richiesta esplicita ("mostriamo
    # solo i vestiti di default: se devo selezionare altri oggetti,
    # usiamo un elenco a parte"). Non ha alcun altro effetto altrove.
    is_clothing = db.Column(db.Boolean, default=False, nullable=False)

    owner = db.relationship("User")
    items = db.relationship(
        "Item", back_populates="category", cascade="all, delete-orphan"
    )

    def __repr__(self):
        return f"<Category {self.name} (utente {self.owner_id})>"


# ---------------------------------------------------------------------------
# Valigie fisiche — l'unico concetto di "bagaglio" della v2.1
# ---------------------------------------------------------------------------
class LuggageType:
    """
    Le tre tipologie di valigia REALI riconosciute dall'app (quelle che
    puoi possedere davvero — vedi Luggage.tipologia). L'ordine di questa
    lista è anche l'ordine di visualizzazione richiesto nella schermata
    di viaggio (cabina, poi stiva, poi zaino).

    INDOSSA non è una di queste: non esiste una valigia "Indossa" da
    possedere, quindi NON compare in CHOICES/ORDER (usate per il form di
    una valigia reale, vedi forms.py::LuggageForm, e per l'ordinamento
    delle valigie di un viaggio). È comunque un valore legittimo per
    Item.default_luggage_type (la "posizione predefinita" di un
    oggetto — vedi forms.py::ItemForm), aggiunto separatamente a quella
    lista di scelte: un oggetto la cui posizione predefinita è
    "indossa" ottiene già gratuitamente, tramite has_luggage_mismatch
    qui sotto, l'avviso se finisce impacchettato in una valigia vera
    invece che segnato come indossato (TripItem.indossato_qty, che
    conta già a tutti gli effetti come "pronto" — vedi total_ready_qty).
    """

    CABINA = "cabina"
    STIVA = "stiva"
    ZAINO = "zaino"
    INDOSSA = "indossa"

    CHOICES = [(CABINA, "Cabina"), (STIVA, "Stiva"), (ZAINO, "Zaino")]
    ORDER = [CABINA, STIVA, ZAINO]
    LABELS = {CABINA: "Cabina", STIVA: "Stiva", ZAINO: "Zaino", INDOSSA: "Indossa"}

    # Scelte per Item.default_luggage_type ("posizione predefinita"):
    # le tre valigie reali PIÙ "Indossa".
    POSITION_CHOICES = CHOICES + [(INDOSSA, "Indossa")]

    @classmethod
    def sort_key(cls, tipologia: str) -> int:
        try:
            return cls.ORDER.index(tipologia)
        except ValueError:
            return len(cls.ORDER)


class Luggage(db.Model):
    """
    Una valigia/borsa reale che possiedi: marca, nome, tipologia (cabina/
    stiva/zaino), peso a vuoto e capacità. È il catalogo da cui scegli,
    viaggio per viaggio, quali borse porti con te (`TripLuggage`).
    """

    __tablename__ = "luggage"

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)

    brand = db.Column(db.String(120), default="", nullable=False)
    name = db.Column(db.String(150), nullable=False)
    tipologia = db.Column(db.String(20), default=LuggageType.STIVA, nullable=False)

    weight_kg = db.Column(db.Float, nullable=True)          # peso a vuoto
    capacity_liters = db.Column(db.Float, nullable=True)

    # Se vera, questa valigia viene proposta automaticamente come attiva
    # su ogni nuovo viaggio (l'utente può comunque toglierla/aggiungerne altre).
    is_default_for_new_trip = db.Column(db.Boolean, default=False, nullable=False)

    notes = db.Column(db.Text, default="", nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    is_public = db.Column(db.Boolean, default=False, nullable=False)
    # Vera per una valigia "eliminata" dall'utente ma ancora usata in
    # almeno un viaggio CONCLUSO (congelato, vedi Trip.frozen_at): la
    # riga resta nel database solo per non far sparire quello storico,
    # ma non compare più da nessuna parte nell'uso normale (elenco
    # Valigie, scelta per un viaggio, Home, catalogo pubblico) — vedi
    # luggage/routes.py::delete_luggage.
    archived = db.Column(db.Boolean, default=False, nullable=False)

    owner = db.relationship("User")

    # cascade="all, delete-orphan": se elimini questa valigia, vengono
    # eliminate automaticamente anche le righe TripLuggage che la usano
    # in qualunque viaggio (e, a cascata, le relative quantità — vedi
    # TripLuggage.quantities). Prima di questa correzione, eliminare una
    # valigia ancora attiva in un viaggio lasciava un riferimento
    # "orfano" che mandava in errore Home/Viaggi (bug reale, vedi
    # CHANGELOG e app/utils.py::user_trip_luggages).
    trip_luggages = db.relationship(
        "TripLuggage", back_populates="luggage", cascade="all, delete-orphan"
    )

    @property
    def display_name(self) -> str:
        return f"{self.brand} {self.name}".strip() if self.brand else self.name

    @property
    def tipologia_label(self) -> str:
        return LuggageType.LABELS.get(self.tipologia, self.tipologia)

    def __repr__(self):
        return f"<Luggage {self.display_name} ({self.tipologia})>"


# ---------------------------------------------------------------------------
# Catalogo: Oggetti (per utente)
# ---------------------------------------------------------------------------
class QuantityRule:
    MANUAL = "manual"
    FIXED = "fixed"
    PER_DAY = "per_day"

    CHOICES = [
        (MANUAL, "Manuale — la imposto io ogni volta"),
        (FIXED, "Fissa — sempre lo stesso numero"),
        (PER_DAY, "Per giorno — giorni di viaggio + extra"),
    ]


class Item(db.Model):
    """Oggetto "di catalogo", di proprietà di un utente."""

    __tablename__ = "items"

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    name = db.Column(db.String(150), nullable=False)

    category_id = db.Column(db.Integer, db.ForeignKey("categories.id"), nullable=False)
    category = db.relationship("Category", back_populates="items")

    quantity_rule = db.Column(db.String(20), default=QuantityRule.MANUAL, nullable=False)
    fixed_qty = db.Column(db.Integer, default=1, nullable=False)
    per_day_extra = db.Column(db.Integer, default=1, nullable=False)

    # Tipologia di valigia in cui proporre di default la quantità
    # calcolata automaticamente (non una valigia specifica: quella si
    # sceglie per ogni viaggio). Es. "mutande" -> stiva.
    default_luggage_type = db.Column(db.String(20), nullable=True)

    @property
    def default_luggage_type_label(self) -> str:
        return LuggageType.LABELS.get(self.default_luggage_type, self.default_luggage_type or "")

    @property
    def mismatch_hint(self) -> str:
        """
        Frase per l'avviso "posizione predefinita diversa da dove hai
        effettivamente messo l'oggetto" (vedi TripItem.has_luggage_mismatch),
        con la grammatica giusta sia per una valigia reale ("andrebbe
        messo nella valigia da Stiva") sia per "Indossa" ("andrebbe
        indossato, non messo in valigia") — le due frasi non sono
        intercambiabili, "andrebbe messo nella valigia da indossa"
        non si può dire.
        """
        if self.default_luggage_type == LuggageType.INDOSSA:
            return "andrebbe indossato, non messo in valigia"
        return f"andrebbe messo nella valigia da {self.default_luggage_type_label.lower()}"

    weight_grams = db.Column(db.Float, nullable=True)

    # Ordine manuale (trascinamento) all'interno della propria categoria,
    # nella schermata di un viaggio. Spostare un oggetto in un'ALTRA
    # categoria resta possibile solo dal Catalogo (cambiando il campo
    # category_id), non trascinandolo: qui si riordina solo all'interno.
    sort_order = db.Column(db.Integer, default=0, nullable=False)

    notes = db.Column(db.Text, default="", nullable=False)
    archived = db.Column(db.Boolean, default=False, nullable=False)
    is_public = db.Column(db.Boolean, default=False, nullable=False)
    # Vera se è stata caricata una foto per questo oggetto (il file
    # vive su disco, in DATA_DIR/item-photos/item_<id>.<ext> — vedi
    # catalog/photos.py). Un booleano invece del
    # nome del file: l'estensione può cambiare a ogni ricaricamento
    # (jpg sostituito da png, per dire), quindi si cerca sul disco al
    # momento di servirla, non si tiene il nome esatto in database.
    has_photo = db.Column(db.Boolean, default=False, nullable=False)
    # Versione della foto, nell'indirizzo (?v=): vedi migrations._migrate_to_v30.
    photo_rev = db.Column(db.Integer, default=0, nullable=False)
    # "Lo metto ogni giorno" (boxer, calzini…): spuntato nel riquadro
    # "Ogni giorno" del Calendario, che lo ricorda per i viaggi seguenti
    # così basta un tocco per distribuirlo sui giorni. Vedi
    # trips.calendar_every_day e migrations._migrate_to_v31.
    every_day = db.Column(db.Boolean, default=False, nullable=False)
    # Icona Lucide (lucide.dev) a scelta libera — come Category.icon,
    # mai un menu a tendina curato — mostrata al posto dell'icona
    # generica "immagine" quando l'oggetto NON ha una foto caricata
    # (le due cose sono alternative: la foto, se c'è, ha sempre la
    # precedenza — vedi item_detail.html e ovunque compare una
    # miniatura). Nullable: la maggior parte degli oggetti non ne
    # avrà bisogno (foto già sufficiente, o nessuna delle due).
    icon = db.Column(db.String(40), nullable=True)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    owner = db.relationship("User")
    # NESSUNA cascata di eliminazione qui (a differenza di prima): se
    # elimini un oggetto, le sue righe nei viaggi ANCORA APERTI vengono
    # eliminate, ma quelle nei viaggi CONCLUSI (congelati) restano, con
    # la propria istantanea di nome/categoria/peso — vedi
    # _protect_frozen_history in fondo a questo file, che se ne occupa
    # per QUALUNQUE percorso di eliminazione (route, cascata da
    # categoria, codice futuro).
    trip_items = db.relationship("TripItem", back_populates="item")
    variants = db.relationship(
        "ItemVariant", back_populates="item", cascade="all, delete-orphan",
        order_by="ItemVariant.sort_order",
    )

    @property
    def has_variants(self) -> bool:
        return len(self.variants) > 0

    def photo_src(self, mini: bool = True) -> str:
        """
        Indirizzo della foto: con mini la miniatura per gli elenchi
        (app/thumbnails.py), senza l'originale per lo zoom. Porta la
        versione (?v=photo_rev): cambiando foto cambia l'indirizzo, e il
        telefono non mostra più quella vecchia rimasta in cache.
        """
        from flask import url_for
        return url_for("catalog.item_photo_file", item_id=self.id, v=self.photo_rev, mini=1 if mini else None)

    def __repr__(self):
        return f"<Item {self.name} (utente {self.owner_id})>"


class ItemVariant(db.Model):
    """
    Un "modello" specifico di un oggetto che ne ha più d'uno diverso tra
    loro (es. l'oggetto "Camicie" può avere più modelli — "Camicia
    bianca elegante", "Camicia casual azzurra" — ciascuno col proprio
    peso e la propria quantità posseduta). Del tutto facoltativo: un
    oggetto senza modelli si comporta esattamente come sempre (uno
    stepper generico per valigia). Se un oggetto HA modelli, la
    preparazione per un viaggio chiede quanti di CIASCUN modello si
    portano (vedi TripItemVariantQty), invece del generico stepper per
    valigia — così si sa sempre quale modello specifico si sta
    mettendo in valigia, non solo "quante camicie in totale".
    """

    __tablename__ = "item_variants"

    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("items.id"), nullable=False)
    description = db.Column(db.String(200), nullable=False)
    weight_grams = db.Column(db.Float, nullable=True)
    # Quanti ne possiedo di QUESTO modello specifico (non quanti ne porto
    # in un dato viaggio: quello è TripItemVariantQty.quantity).
    owned_qty = db.Column(db.Integer, default=1, nullable=False)
    sort_order = db.Column(db.Integer, default=0, nullable=False)
    has_photo = db.Column(db.Boolean, default=False, nullable=False)
    # Versione della foto, nell'indirizzo (?v=): vedi migrations._migrate_to_v30.
    photo_rev = db.Column(db.Integer, default=0, nullable=False)

    item = db.relationship("Item", back_populates="variants")
    # Come Item.trip_items: nessuna cascata cieca, ci pensa
    # _protect_frozen_history (righe dei viaggi aperti eliminate, quelle
    # dei viaggi conclusi conservate con la propria istantanea).
    trip_quantities = db.relationship("TripItemVariantQty", back_populates="item_variant")

    def photo_src(self, mini: bool = True) -> str:
        """Indirizzo della foto (miniatura per gli elenchi), con la versione: vedi Item.photo_src."""
        from flask import url_for
        return url_for("catalog.variant_photo_file", item_id=self.item_id, variant_id=self.id,
                       v=self.photo_rev, mini=1 if mini else None)

    def __repr__(self):
        return f"<ItemVariant {self.description} (oggetto {self.item_id})>"


# ---------------------------------------------------------------------------
# Viaggi
# ---------------------------------------------------------------------------
class Trip(db.Model):
    """Un viaggio: meta, periodo, note. Impostazioni condivise, di proprietà di un utente."""

    __tablename__ = "trips"

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    destination = db.Column(db.String(150), nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=False)
    notes = db.Column(db.Text, default="", nullable=False)
    cover_image_url = db.Column(db.String(500), nullable=True)
    # Facoltativi: termini di ricerca personalizzati per l'immagine
    # automatica (invece della sola destinazione) e posizione della
    # copertina nel riquadro (stile "sposta per inquadrare" di Facebook),
    # formato CSS background-position, es. "50% 30%".
    cover_search_terms = db.Column(db.String(200), nullable=True)
    cover_image_position = db.Column(db.String(20), default="50% 50%", nullable=False)
    # Vero se cover_image_url punta a un file caricato dall'utente
    # (servito da trips.cover_image_file) invece che a un'immagine
    # trovata automaticamente su Wikipedia.
    cover_image_is_upload = db.Column(db.Boolean, default=False, nullable=False)

    @property
    def cover_thumb_url(self) -> str | None:
        """
        La copertina in versione ridotta, per gli elenchi di viaggi (in
        un riquadro di 96 pixel arrivava il file intero caricato dal
        telefono). Solo per le copertine caricate: quelle trovate su
        Wikipedia sono indirizzi esterni, già di dimensione ragionevole.
        """
        if self.cover_image_url and self.cover_image_is_upload:
            return f"{self.cover_image_url}?mini=1"
        return self.cover_image_url

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Impostato quando il viaggio è CONCLUSO (data di ritorno passata):
    # da quel momento la lista è "congelata" — ogni riga conserva
    # un'istantanea di nome, categoria e peso dell'oggetto com'erano in
    # quel momento, e il catalogo può cambiare liberamente (oggetti
    # rinominati, spostati, eliminati, aggiunti) senza che questo viaggio
    # ne risenta. Vedi app/utils.py::freeze_due_trips (chi lo imposta) e
    # trips/routes.py::edit (spostare il ritorno a oggi o più avanti lo
    # riapre). None = viaggio ancora "vivo".
    frozen_at = db.Column(db.DateTime, nullable=True)

    owner = db.relationship("User")
    trip_luggages = db.relationship(
        "TripLuggage", back_populates="trip", cascade="all, delete-orphan",
        order_by="TripLuggage.sort_order",
    )
    trip_items = db.relationship(
        "TripItem", back_populates="trip", cascade="all, delete-orphan"
    )
    shares = db.relationship(
        "TripShare", back_populates="trip", cascade="all, delete-orphan"
    )
    # Bug reale trovato attivando il controllo dei riferimenti (v3.23.0):
    # eliminando un viaggio, i luoghi del suo Calendario restavano nel
    # database per sempre, riferiti a un viaggio che non esiste più.
    day_locations = db.relationship(
        "TripDayLocation", back_populates="trip", cascade="all, delete-orphan"
    )

    @property
    def days(self) -> int:
        delta = (self.end_date - self.start_date).days
        return max(delta + 1, 1)

    def date_range(self) -> list:
        """Ogni data del viaggio, da start_date a end_date inclusi — usata dalla sezione "Calendario"."""
        from datetime import timedelta
        return [self.start_date + timedelta(days=i) for i in range(self.days)]

    @property
    def is_past(self) -> bool:
        return self.end_date < date.today()

    @property
    def is_ongoing(self) -> bool:
        return self.start_date <= date.today() <= self.end_date

    @property
    def is_upcoming(self) -> bool:
        return self.start_date > date.today()

    @property
    def days_to_departure(self) -> int:
        return (self.start_date - date.today()).days

    @property
    def is_frozen(self) -> bool:
        return self.frozen_at is not None

    def collaborator_ids(self) -> set[int]:
        """Id del proprietario + di chi ha OGGI accesso al viaggio (non di chi l'ha avuto in passato)."""
        return {self.owner_id} | {s.user_id for s in self.shares}

    def is_accessible_by(self, user: "User") -> bool:
        if user.id == self.owner_id:
            return True
        return any(s.user_id == user.id for s in self.shares)

    def collaborators(self) -> list["User"]:
        """Proprietario + tutti gli utenti con cui il viaggio è condiviso."""
        users = [self.owner] + [s.user for s in self.shares]
        seen, out = set(), []
        for u in users:
            if u.id not in seen:
                seen.add(u.id)
                out.append(u)
        return out

    def __repr__(self):
        return f"<Trip {self.destination}>"


class TripShare(db.Model):
    """Concede a un utente l'accesso a un viaggio (impostazioni condivise + lista spesa condivisa)."""

    __tablename__ = "trip_shares"
    __table_args__ = (
        db.UniqueConstraint("trip_id", "user_id", name="uq_tripshare_trip_user"),
    )

    id = db.Column(db.Integer, primary_key=True)
    trip_id = db.Column(db.Integer, db.ForeignKey("trips.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    trip = db.relationship("Trip", back_populates="shares")
    user = db.relationship("User")


class TripLuggage(db.Model):
    """
    Una valigia attiva per un dato viaggio. `luggage_id` determina anche
    il proprietario (`Luggage.owner_id`): ogni collaboratore di un
    viaggio condiviso sceglie le PROPRIE valigie, indipendentemente dagli
    altri (`user_id` qui è denormalizzato dalla valigia, per query più
    semplici, ma resta sempre coerente con `luggage.owner_id`).
    """

    __tablename__ = "trip_luggage"
    __table_args__ = (
        db.UniqueConstraint("trip_id", "luggage_id", name="uq_trip_luggage"),
    )

    id = db.Column(db.Integer, primary_key=True)
    trip_id = db.Column(db.Integer, db.ForeignKey("trips.id"), nullable=False)
    luggage_id = db.Column(db.Integer, db.ForeignKey("luggage.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    sort_order = db.Column(db.Integer, default=0, nullable=False)

    trip = db.relationship("Trip", back_populates="trip_luggages")
    luggage = db.relationship("Luggage", back_populates="trip_luggages")

    quantities = db.relationship(
        "TripItemQty", back_populates="trip_luggage", cascade="all, delete-orphan"
    )
    variant_quantities = db.relationship(
        "TripItemVariantQty", back_populates="trip_luggage", cascade="all, delete-orphan"
    )
    shares = db.relationship(
        "TripLuggageShare", back_populates="trip_luggage", cascade="all, delete-orphan"
    )

    @property
    def is_shared(self) -> bool:
        return len(self.shares) > 0

    def shared_with_user_ids(self) -> set[int]:
        return {s.shared_with_user_id for s in self.shares}

    def is_usable_by(self, user_id: int) -> bool:
        """Vero se `user_id` può mettere quantità in questa valigia: il proprietario, o chi se l'è vista condividere."""
        return self.user_id == user_id or user_id in self.shared_with_user_ids()

    def __repr__(self):
        return f"<TripLuggage trip={self.trip_id} luggage={self.luggage_id}>"


class TripLuggageShare(db.Model):
    """
    Una valigia (TripLuggage) condivisa dal proprietario con un altro
    collaboratore dello STESSO viaggio: quel collaboratore può mettere
    quantità delle SUE cose (anche oggetti che il proprietario della
    valigia non ha nel proprio catalogo) dentro questa valigia. Il peso
    e il conteggio "in valigia" per questa valigia sommano il contributo
    di TUTTI gli utenti con cui è condivisa, non solo il proprietario.
    """

    __tablename__ = "trip_luggage_shares"
    __table_args__ = (
        db.UniqueConstraint("trip_luggage_id", "shared_with_user_id", name="uq_trip_luggage_share"),
    )

    id = db.Column(db.Integer, primary_key=True)
    trip_luggage_id = db.Column(db.Integer, db.ForeignKey("trip_luggage.id"), nullable=False)
    shared_with_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    trip_luggage = db.relationship("TripLuggage", back_populates="shares")
    shared_with = db.relationship("User")


class TripItem(db.Model):
    """
    Riga PERSONALE di imballaggio: lega un Item (del catalogo di
    `user_id`) a un Trip. Due collaboratori dello stesso viaggio hanno
    sempre TripItem distinti (uno per ciascuno), perché fanno riferimento
    a Item diversi (ognuno il proprio) — non esiste possibilità di
    sovrascrittura incrociata.
    """

    __tablename__ = "trip_items"
    __table_args__ = (
        db.UniqueConstraint("trip_id", "item_id", name="uq_trip_item"),
    )

    id = db.Column(db.Integer, primary_key=True)
    trip_id = db.Column(db.Integer, db.ForeignKey("trips.id"), nullable=False)
    # Nullable: in un viaggio CONCLUSO la riga sopravvive all'eliminazione
    # del suo oggetto di catalogo (resta l'istantanea qui sotto).
    item_id = db.Column(db.Integer, db.ForeignKey("items.id"), nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)

    # Istantanea dell'oggetto, scritta quando il viaggio viene congelato
    # (Trip.frozen_at). Mai letta direttamente da template/route: si
    # passa SEMPRE dalle proprietà display_* più sotto, che scelgono da
    # sole tra il catalogo vivo e l'istantanea.
    snap_name = db.Column(db.String(150), nullable=True)
    snap_category_name = db.Column(db.String(120), nullable=True)
    snap_category_color = db.Column(db.String(7), nullable=True)
    snap_category_icon = db.Column(db.String(40), nullable=True)
    snap_category_sort = db.Column(db.Integer, nullable=True)
    snap_weight_grams = db.Column(db.Float, nullable=True)
    snap_icon = db.Column(db.String(40), nullable=True)

    conservato = db.Column(db.Boolean, default=False, nullable=False)  # non più usato per lo stato (ora automatico), conservato solo per compatibilità dati storici

    # Ordine SOLO per questo viaggio: all'inizio eredita l'ordine del
    # catalogo (vedi sync_trip_items), ma da lì in poi è indipendente —
    # trascinare un oggetto in QUESTO viaggio non cambia l'ordine nel
    # catalogo né negli altri viaggi (prima lo faceva per errore,
    # perché non esisteva ancora questo campo separato).
    sort_order = db.Column(db.Integer, default=0, nullable=False)

    # Quante unità di questo oggetto, per questo viaggio, si indossano
    # direttamente invece di metterle in valigia (es. una giacca pesante):
    # contano come "pronte" allo stesso modo di quelle nelle valigie, ma
    # non hanno un peso/ingombro associato a una valigia specifica.
    indossato_qty = db.Column(db.Integer, default=0, nullable=False)
    missing_qty = db.Column(db.Integer, default=0, nullable=False)

    # A chi è assegnato l'acquisto delle unità mancanti (None = se stesso).
    # Permette di dividere gli acquisti tra i collaboratori di un viaggio
    # condiviso pur restando ognuno responsabile della propria lista.
    assigned_buyer_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    # Quantità "obiettivo" per questo viaggio (di norma pre-compilata
    # dall'automazione, ma modificabile): la somma delle quantità nelle
    # singole valigie non deve necessariamente coinciderci, è solo un
    # riferimento comodo mentre si distribuisce tra più borse.
    target_qty = db.Column(db.Integer, nullable=True)

    note = db.Column(db.Text, default="", nullable=False)

    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    trip = db.relationship("Trip", back_populates="trip_items")
    item = db.relationship("Item", back_populates="trip_items")
    user = db.relationship("User", foreign_keys=[user_id])
    assigned_buyer = db.relationship("User", foreign_keys=[assigned_buyer_id])

    quantities = db.relationship(
        "TripItemQty", back_populates="trip_item", cascade="all, delete-orphan"
    )
    variant_quantities = db.relationship(
        "TripItemVariantQty", back_populates="trip_item", cascade="all, delete-orphan"
    )
    day_assignments = db.relationship(
        "TripItemDayAssignment", back_populates="trip_item", cascade="all, delete-orphan"
    )

    # ------------------------------------------------------------------
    # Catalogo vivo o istantanea? Tutto il resto dell'app (template,
    # route, statistiche) legge nome/categoria/peso SOLO da qui.
    # ------------------------------------------------------------------
    @property
    def is_frozen(self) -> bool:
        return self.trip is not None and self.trip.frozen_at is not None

    @property
    def uses_snapshot(self) -> bool:
        """Vero se va mostrata l'istantanea: oggetto eliminato dal catalogo, oppure viaggio congelato."""
        if self.item is None:
            return True
        return self.is_frozen and self.snap_name is not None

    def take_snapshot(self) -> None:
        """Copia sulla riga nome, categoria e peso ATTUALI dell'oggetto (nulla da fare se non esiste più)."""
        item = self.item
        if item is None:
            return
        self.snap_name = item.name
        self.snap_weight_grams = item.weight_grams
        self.snap_icon = item.icon
        if item.category is not None:
            self.snap_category_name = item.category.name
            self.snap_category_color = item.category.color
            self.snap_category_icon = item.category.icon
            self.snap_category_sort = item.category.sort_order

    @property
    def display_name(self) -> str:
        if self.uses_snapshot:
            return self.snap_name or "(oggetto eliminato)"
        return self.item.name

    @property
    def display_weight_grams(self):
        return self.snap_weight_grams if self.uses_snapshot else self.item.weight_grams

    @property
    def display_icon(self):
        return self.snap_icon if self.uses_snapshot else self.item.icon

    @property
    def display_category_name(self) -> str:
        if self.uses_snapshot:
            return self.snap_category_name or "Senza categoria"
        return self.item.category.name

    @property
    def display_category_color(self) -> str:
        if self.uses_snapshot:
            return self.snap_category_color or "#8C6D46"
        return self.item.category.color

    @property
    def display_category_icon(self) -> str:
        if self.uses_snapshot:
            return self.snap_category_icon or "shapes"
        return self.item.category.icon

    @property
    def has_variants(self) -> bool:
        """
        Vero se questa riga si ragiona "per modello". In un viaggio
        congelato (o senza più oggetto di catalogo) conta solo ciò che
        era stato effettivamente messo in valigia allora: aggiungere
        DOPO dei modelli all'oggetto non deve cambiare come si legge un
        viaggio già concluso.
        """
        if self.item is None or self.is_frozen:
            return len(self.variant_quantities) > 0
        return self.item.has_variants

    def variant_summary(self) -> list[dict]:
        """
        Un elemento per modello — descrizione, peso unitario, quantità
        totale su tutte le valigie — per il pannello di dettaglio. Con
        il catalogo vivo elenca TUTTI i modelli dell'oggetto (anche a
        zero); con l'istantanea, solo quelli registrati in questo viaggio.
        """
        if self.item is not None and not self.is_frozen:
            return [
                {"description": v.description, "weight_grams": v.weight_grams, "quantity": self.qty_for_variant(v.id)}
                for v in self.item.variants
            ]
        merged: dict = {}
        for vq in self.variant_quantities:
            key = vq.item_variant_id if vq.item_variant_id is not None else f"snap:{vq.display_description}"
            row = merged.setdefault(
                key, {"description": vq.display_description, "weight_grams": vq.display_weight_grams, "quantity": 0}
            )
            row["quantity"] += vq.quantity
        return list(merged.values())

    @property
    def total_qty(self) -> int:
        """Somma nelle valigie (NON include le unità indossate direttamente, né i modelli — vedi variants_total_qty)."""
        return sum(q.quantity for q in self.quantities)

    @property
    def packed_luggage_types(self) -> set:
        """
        Le tipologie di valigia (Luggage.tipologia — "cabina"/"stiva"/
        "zaino") in cui questo oggetto ha ALMENO un'unità impacchettata
        (quantità > 0), sommando modelli e non. Usata SOLO per il
        filtro client-side "mostra solo gli oggetti nelle valigie da
        stiva/zaino/cabina" nel workspace di un viaggio (vedi
        applyLuggageTypeFilterToRow in dashboard.js) — un oggetto senza
        alcuna unità impacchettata (es. "da comprare") ha un insieme
        vuoto, e sparisce non appena si attiva uno di quei filtri.
        """
        types = set()
        for q in self.quantities:
            if q.quantity > 0:
                types.add(q.trip_luggage.luggage.tipologia)
        for vq in self.variant_quantities:
            if vq.quantity > 0:
                types.add(vq.trip_luggage.luggage.tipologia)
        return types

    @property
    def variants_total_qty(self) -> int:
        """Somma di tutti i modelli, in TUTTE le valigie, portati in questo viaggio (solo per oggetti con Item.has_variants)."""
        return sum(vq.quantity for vq in self.variant_quantities)

    def qty_for_variant(self, item_variant_id: int) -> int:
        """Quante unità di questo modello, in TUTTE le valigie insieme (usato per il limite rispetto al posseduto)."""
        return sum(vq.quantity for vq in self.variant_quantities if vq.item_variant_id == item_variant_id)

    def qty_for_variant_in_luggage(self, item_variant_id: int, trip_luggage_id: int) -> int:
        for vq in self.variant_quantities:
            if vq.item_variant_id == item_variant_id and vq.trip_luggage_id == trip_luggage_id:
                return vq.quantity
        return 0

    def variant_breakdown_for_luggage(self, trip_luggage_id: int) -> list:
        """Elenco (ItemVariant, quantità) SOLO dei modelli con quantità > 0 in QUESTA valigia — usato nella finestra di scelta del modello."""
        return [
            (vq.item_variant, vq.quantity)
            for vq in self.variant_quantities
            if vq.trip_luggage_id == trip_luggage_id and vq.quantity > 0
        ]

    @property
    def total_ready_qty(self) -> int:
        """Totale 'pronto' per il viaggio: nelle valigie + indossato direttamente + modelli specificati."""
        return self.total_qty + self.indossato_qty + self.variants_total_qty

    @property
    def owned_qty(self) -> int:
        return max(self.total_ready_qty - self.missing_qty, 0)

    def qty_for_luggage(self, trip_luggage_id: int) -> int:
        """
        Quantità mostrata nello stepper di QUESTA valigia. Per un
        oggetto con modelli, è la somma di TUTTI i modelli in questa
        valigia (TripItemVariantQty) — lo stepper resta identico a
        quello di un oggetto normale nell'aspetto, ma +/- aprono la
        finestra di scelta del modello invece di incrementare
        direttamente (vedi static/js/dashboard.js::initVariantModal).
        """
        if self.has_variants:
            return sum(
                vq.quantity for vq in self.variant_quantities if vq.trip_luggage_id == trip_luggage_id
            )
        for q in self.quantities:
            if q.trip_luggage_id == trip_luggage_id:
                return q.quantity
        return 0

    def has_luggage_mismatch(self, trip_luggage_id: int) -> bool:
        """
        Vero se questa valigia ha una tipologia diversa da quella
        predefinita per l'oggetto (Item.default_luggage_type) E contiene
        già una quantità > 0: usato per mostrare un avviso, MAI per
        bloccare o correggere automaticamente la scelta dell'utente.
        """
        # In un viaggio concluso l'avviso non serve più a nulla (non c'è
        # più niente da spostare), e l'oggetto potrebbe non esistere più.
        if self.item is None or self.is_frozen or not self.item.default_luggage_type:
            return False
        for q in self.quantities:
            if q.trip_luggage_id == trip_luggage_id and q.quantity > 0:
                return q.trip_luggage.luggage.tipologia != self.item.default_luggage_type
        return False

    @property
    def is_overflowing(self) -> bool:
        """Vero se valigie + indossato superano l'obiettivo impostato (consentito, ma segnalato in UI)."""
        return bool(self.target_qty) and self.total_ready_qty > self.target_qty

    @property
    def status(self) -> str:
        """
        Stato visivo, usato per la colorazione nella dashboard. Interamente
        automatico, basato su obiettivo, quantità nelle valigie e quantità
        indossate direttamente (non più su un check manuale): priorità, in
        quest'ordine:

            "da_comprare"    -> rosso   (missing_qty > 0: manca qualcosa da acquistare)
            "non_necessario" -> grigio  (nessun obiettivo impostato per questo viaggio)
            "da_indossare"   -> azzurro (obiettivo raggiunto SOLO indossando — bug reale
                                         segnalato: comparivano come "conservato"/verde
                                         pur non essendo affatto "in valigia")
            "conservato"     -> verde   (obiettivo raggiunto con qualcosa nella valigia,
                                         eventualmente insieme a unità indossate — vedi
                                         status_label per il dettaglio "misto")
            "da_preparare"   -> giallo  (obiettivo impostato, ma non ancora raggiunto)
        """
        if self.missing_qty > 0:
            return "da_comprare"
        target = self.target_qty or 0
        if target <= 0:
            return "non_necessario"
        if self.total_ready_qty >= target:
            # "Pronto" arriva DEL TUTTO dall'indossato, niente in valigia
            # (né come oggetto semplice né come modello) — non è "in
            # valigia" in alcun senso, va escluso da quella ricerca.
            if self.total_qty <= 0 and self.variants_total_qty <= 0 and self.indossato_qty > 0:
                return "da_indossare"
            return "conservato"
        return "da_preparare"

    @property
    def status_label(self) -> str:
        """
        Etichetta testuale dello stato. Per il verde ("conservato") MISTO
        (parte in valigia, parte indossato), lo segnala esplicitamente —
        il caso "tutto indossato" ha già il proprio stato "da_indossare"
        (vedi sopra), quindi qui serve solo per il caso misto.
        """
        from app.utils import STATUS_LABELS

        if self.status == "conservato" and self.indossato_qty > 0:
            return "In valigia / da indossare"
        return STATUS_LABELS[self.status]

    def __repr__(self):
        return f"<TripItem trip={self.trip_id} item={self.item_id} user={self.user_id}>"


class TripItemQty(db.Model):
    """Quantità di un TripItem all'interno di una specifica TripLuggage."""

    __tablename__ = "trip_item_qty"
    __table_args__ = (
        db.UniqueConstraint("trip_item_id", "trip_luggage_id", name="uq_tripitem_luggage"),
    )

    id = db.Column(db.Integer, primary_key=True)
    trip_item_id = db.Column(db.Integer, db.ForeignKey("trip_items.id"), nullable=False)
    trip_luggage_id = db.Column(db.Integer, db.ForeignKey("trip_luggage.id"), nullable=False)
    quantity = db.Column(db.Integer, default=0, nullable=False)

    trip_item = db.relationship("TripItem", back_populates="quantities")
    trip_luggage = db.relationship("TripLuggage", back_populates="quantities")

    def __repr__(self):
        return f"<TripItemQty item={self.trip_item_id} luggage={self.trip_luggage_id} qty={self.quantity}>"


class TripItemVariantQty(db.Model):
    """
    Quante unità di un MODELLO specifico (ItemVariant) si portano in una
    data VALIGIA, per il TripItem del proprietario. Per gli oggetti con
    modelli definiti, la ripartizione per valigia funziona esattamente
    come TripItemQty (stesso stepper Cabina/Stiva/Zaino) — solo che
    aggiungere un'unità qui chiede QUALE modello si sta aggiungendo
    (tramite una finestra dedicata), invece di un generico +1. Questo è
    ciò che rende visibile il peso reale nella carta d'imbarco: prima
    (senza trip_luggage_id) il peso dei modelli non finiva MAI nel
    conteggio per valigia (bug reale segnalato), perché trip_stats
    calcola il peso SOLO da quantità legate a una valigia specifica.
    """

    __tablename__ = "trip_item_variant_qty"
    __table_args__ = (
        db.UniqueConstraint("trip_item_id", "item_variant_id", "trip_luggage_id", name="uq_tripitem_variant_luggage"),
    )

    id = db.Column(db.Integer, primary_key=True)
    trip_item_id = db.Column(db.Integer, db.ForeignKey("trip_items.id"), nullable=False)
    # Nullable per lo stesso motivo di TripItem.item_id: in un viaggio
    # concluso la riga sopravvive all'eliminazione del modello.
    item_variant_id = db.Column(db.Integer, db.ForeignKey("item_variants.id"), nullable=True)
    trip_luggage_id = db.Column(db.Integer, db.ForeignKey("trip_luggage.id"), nullable=False)
    quantity = db.Column(db.Integer, default=0, nullable=False)

    # Istantanea del modello (vedi TripItem.snap_*): scritta al
    # congelamento del viaggio, letta solo tramite display_*.
    snap_description = db.Column(db.String(200), nullable=True)
    snap_weight_grams = db.Column(db.Float, nullable=True)

    trip_item = db.relationship("TripItem", back_populates="variant_quantities")
    trip_luggage = db.relationship("TripLuggage", back_populates="variant_quantities")
    item_variant = db.relationship("ItemVariant", back_populates="trip_quantities")

    @property
    def uses_snapshot(self) -> bool:
        if self.item_variant is None:
            return True
        return self.trip_item is not None and self.trip_item.is_frozen and self.snap_description is not None

    def take_snapshot(self) -> None:
        if self.item_variant is None:
            return
        self.snap_description = self.item_variant.description
        self.snap_weight_grams = self.item_variant.weight_grams

    @property
    def display_description(self) -> str:
        if self.uses_snapshot:
            return self.snap_description or "(modello eliminato)"
        return self.item_variant.description

    @property
    def display_weight_grams(self):
        return self.snap_weight_grams if self.uses_snapshot else self.item_variant.weight_grams

    def __repr__(self):
        return f"<TripItemVariantQty item={self.trip_item_id} variant={self.item_variant_id} qty={self.quantity}>"


class TripItemDayAssignment(db.Model):
    """
    Associa un oggetto (impacchettato in una valigia) a UN giorno
    specifico del viaggio — sezione "Calendario" del workspace
    (richiesta esplicita: "voglio associare gli oggetti che sono nelle
    valigie ai vari giorni di viaggio"). Non consuma quantità (a
    differenza di TripItemQty): lo stesso oggetto può benissimo essere
    assegnato a PIÙ giorni (es. gli stessi jeans indossati due giorni
    diversi) — è una pianificazione di "cosa usare quando", non un
    secondo inventario. Per questo niente `quantity` qui: la
    presenza/assenza della riga è già tutta l'informazione che serve.

    Se l'oggetto ha dei MODELLI (Item.has_variants), `item_variant_id`
    indica QUALE modello si assegna a quel giorno (richiesta esplicita:
    "ogni elemento, se presenta dei modelli, devo specificare quale") —
    resta NULL per un oggetto senza modelli. ATTENZIONE: SQLite (come
    lo standard SQL) considera due NULL sempre DIVERSI in un vincolo
    UNIQUE, quindi per gli oggetti SENZA modelli il vincolo qui sotto
    non basta da solo a impedire un doppione nello stesso giorno — la
    deduplica per quel caso è a carico della route
    (trips.calendar_assign), che controlla prima di inserire.
    """

    __tablename__ = "trip_item_day_assignments"
    __table_args__ = (
        db.UniqueConstraint("trip_item_id", "day", "item_variant_id", name="uq_tripitem_day_variant"),
    )

    id = db.Column(db.Integer, primary_key=True)
    trip_item_id = db.Column(db.Integer, db.ForeignKey("trip_items.id"), nullable=False)
    item_variant_id = db.Column(db.Integer, db.ForeignKey("item_variants.id"), nullable=True)
    day = db.Column(db.Date, nullable=False)
    # Istantanea dell'etichetta ("Camicie — Lino bianca"), scritta quando
    # il viaggio viene congelato (vedi Trip.frozen_at e
    # utils.freeze_trip): in un viaggio concluso il Calendario mostra
    # questa, così resta leggibile anche se l'oggetto o il modello
    # vengono poi rinominati o eliminati dal catalogo.
    snap_label = db.Column(db.String(360), nullable=True)

    trip_item = db.relationship("TripItem", back_populates="day_assignments")
    item_variant = db.relationship("ItemVariant")

    @property
    def display_label(self) -> str:
        if self.snap_label and (self.trip_item.is_frozen or self.trip_item.item is None):
            return self.snap_label
        return self.live_label()

    def live_label(self) -> str:
        name = self.trip_item.display_name
        if self.item_variant_id is None:
            return name
        if self.item_variant is not None:
            return f"{name} — {self.item_variant.description}"
        return f"{name} — (modello eliminato)"

    def __repr__(self):
        return f"<TripItemDayAssignment item={self.trip_item_id} variant={self.item_variant_id} day={self.day}>"


class TripDayLocation(db.Model):
    """
    Un luogo in cui ci si troverà in un giorno specifico del viaggio —
    sezione "Calendario" (richiesta esplicita: "aggiungi la possibilità
    di selezionare un luogo in cui mi troverò nei vari giorni").
    A LIVELLO DI VIAGGIO, non per utente (a differenza di TripItem/
    TripItemDayAssignment): il meteo di un giorno non dipende da CHI
    lo guarda, e i collaboratori di uno stesso viaggio sono
    tipicamente nello stesso posto lo stesso giorno — un unico set di
    luoghi condiviso evita N copie ridondanti (e potenzialmente in
    contraddizione) della stessa informazione. Chiunque abbia accesso
    al viaggio può aggiungerne o toglierne.

    PIÙ righe per lo STESSO giorno sono ammesse (richiesta esplicita:
    "a volte capita di andare in più città diverse... la possibilità
    di inserire più luoghi nello stesso giorno, aggiungendoli uno ad
    uno") — nessun vincolo UNIQUE su (trip_id, day): un giorno con più
    tappe ha più righe, ciascuna con le proprie previsioni.

    Le previsioni meteo (`weather_json`) vengono richieste a
    Open-Meteo (api.open-meteo.com — gratuito, senza chiave, vedi
    fetch_weather_forecast in utils.py) e tenute in cache qui, con
    `weather_fetched_at`: rifatte solo se mancanti o troppo vecchie
    (`WEATHER_CACHE_MAX_AGE` in utils.py), per non richiamare l'API
    a ogni apertura della pagina.
    """

    __tablename__ = "trip_day_locations"

    id = db.Column(db.Integer, primary_key=True)
    trip_id = db.Column(db.Integer, db.ForeignKey("trips.id"), nullable=False)
    day = db.Column(db.Date, nullable=False)
    place_name = db.Column(db.String(200), nullable=False)
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    weather_json = db.Column(db.Text, nullable=True)
    weather_fetched_at = db.Column(db.DateTime, nullable=True)
    # Ordine di visita tra PIÙ luoghi dello stesso giorno (richiesta
    # esplicita: "devo poter ordinare i luoghi... se ne ho più di
    # uno") — trascinabile, stesso meccanismo già usato per categorie/
    # oggetti (vedi initDragReorder in dashboard.js).
    sort_order = db.Column(db.Integer, default=0, nullable=False)

    trip = db.relationship("Trip", back_populates="day_locations")

    def __repr__(self):
        return f"<TripDayLocation trip={self.trip_id} day={self.day} place={self.place_name!r}>"


class SchemaMeta(db.Model):
    """
    Tabella a riga singola usata dal sistema di migrazioni leggere (vedi
    app/migrations.py) per ricordare quali migrazioni sono già state
    applicate a questo database, così da renderle sicure da rilanciare
    (idempotenti) e da non riapplicarle ad ogni avvio.
    """

    __tablename__ = "schema_meta"

    id = db.Column(db.Integer, primary_key=True)
    schema_version = db.Column(db.Integer, default=0, nullable=False)


# ---------------------------------------------------------------------------
# Storico dei viaggi conclusi: sopravvive alle eliminazioni dal catalogo
# ---------------------------------------------------------------------------
@event.listens_for(Session, "before_flush")
def _protect_frozen_history(session, flush_context, instances):
    """
    Quando un oggetto (Item) o un modello (ItemVariant) sta per essere
    eliminato — da QUALUNQUE punto del codice, anche per cascata — decide
    riga per riga cosa farne nei viaggi:

      - viaggio ancora APERTO: la riga viene eliminata insieme
        all'oggetto, come è sempre stato;
      - viaggio CONCLUSO (congelato): la riga resta, staccata
        dall'oggetto, con la propria istantanea di nome/categoria/peso.

    Sta qui, come regola del modello, invece che in una singola route:
    un'eliminazione aggiunta in futuro altrove non può "dimenticarsi" di
    rispettare lo storico.
    """
    for obj in list(session.deleted):
        if isinstance(obj, Item):
            for ti in list(obj.trip_items):
                if ti in session.deleted:
                    continue
                if ti.is_frozen:
                    if ti.snap_name is None:
                        ti.take_snapshot()
                    for vq in ti.variant_quantities:
                        if vq.snap_description is None:
                            vq.take_snapshot()
                    ti.item = None
                else:
                    session.delete(ti)
        elif isinstance(obj, ItemVariant):
            for vq in list(obj.trip_quantities):
                if vq in session.deleted:
                    continue
                if vq.trip_item is not None and vq.trip_item.is_frozen:
                    if vq.snap_description is None:
                        vq.take_snapshot()
                    vq.item_variant = None
                else:
                    session.delete(vq)
            # Calendario: le assegnazioni "questo modello, quel giorno".
            # Prima della v3.23.0 restavano nel database riferite a un
            # modello inesistente (bug reale, emerso attivando il
            # controllo dei riferimenti tra tabelle).
            if obj.id is not None:
                for a in TripItemDayAssignment.query.filter_by(item_variant_id=obj.id).all():
                    if a in session.deleted:
                        continue
                    if a.trip_item is not None and a.trip_item.is_frozen:
                        if a.snap_label is None:
                            a.snap_label = a.live_label()
                        a.item_variant = None
                    else:
                        session.delete(a)
