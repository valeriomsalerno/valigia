"""
app/catalog/editor.py
=====================
La pagina di un oggetto, nuovo o esistente, si salva con UN solo
pulsante (v3.29.0): nome, regole, foto e modelli insieme.

Prima un oggetto esistente aveva un modulo per i campi, uno per
aggiungere un modello, una pagina a parte per modificarne uno e un
modulo per ogni foto; ciascuno tornava "alla pagina di prima" leggendo
il Referer. Dalla pagina "Modifica modello" la pagina di prima era se
stessa: salvando si restava lì, e ogni salvataggio aggiungeva una copia
alla cronologia (segnalato: "devo tornare indietro per poter salvare,
sembra ci siano milioni di redirect").

Campi del modulo per i modelli (tutti con form="item-edit-form"):
- modelli-<id>-{descrizione,peso,posseduti,foto,foto_url,togli_foto,elimina}
  per i modelli già salvati;
- nuovi_modelli-<n>-{descrizione,peso,posseduti,foto,foto_url}
  per le righe aggiunte nella pagina.
Per la foto dell'oggetto: photo_file, photo_url, togli_foto.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.catalog import photos
from app.extensions import db
from app.models import Item, ItemVariant

_ROW_FIELD = re.compile(
    r"(modelli|nuovi_modelli)-(\d{1,9})-(descrizione|peso|posseduti|foto_url|foto|togli_foto|elimina)"
)


@dataclass
class VariantRow:
    """Una riga "Modelli" come l'ha mandata il browser (o come la si ripresenta)."""

    variant_id: int | None = None      # None: modello nuovo
    key: str = ""                      # il numero nel nome dei campi
    descrizione: str = ""
    peso_testo: str = ""
    posseduti_testo: str = "1"
    foto_url: str = ""
    foto: object = None                # FileStorage
    togli_foto: bool = False
    elimina: bool = False
    peso: float | None = None
    posseduti: int = 1
    current_variant: ItemVariant | None = field(default=None, repr=False)

    @property
    def is_new(self) -> bool:
        return self.variant_id is None

    @property
    def field_prefix(self) -> str:
        return f"nuovi_modelli-{self.key}" if self.is_new else f"modelli-{self.key}"


def format_weight(grams) -> str:
    """Un peso come lo si scriverebbe a mano (350,5), per ripresentarlo in un campo di testo."""
    if grams is None:
        return ""
    text = f"{grams:.1f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def rows_from_item(item: Item | None, with_ids: bool = True) -> list[VariantRow]:
    """Le righe "Modelli" di un oggetto salvato. with_ids=False: come righe nuove (Duplica)."""
    rows = []
    for n, v in enumerate(item.variants if item else []):
        rows.append(VariantRow(
            variant_id=v.id if with_ids else None, key=str(v.id if with_ids else n),
            descrizione=v.description, peso_testo=format_weight(v.weight_grams),
            posseduti_testo=str(v.owned_qty), current_variant=v if with_ids else None,
        ))
    return rows


def read_variant_rows(form, files, item: Item | None) -> tuple[list[VariantRow], list[str]]:
    """
    Le righe "Modelli" mandate dal browser, nell'ordine: prima i modelli
    già salvati (nell'ordine dell'oggetto), poi quelli nuovi. Le righe
    nuove del tutto vuote si scartano; un modello salvato di un ALTRO
    oggetto (numero contraffatto) si ignora. Ritorna (righe, errori).
    """
    from app.utils import parse_number_it

    raw: dict[tuple[str, str], dict] = {}
    for key, value in list(form.items()) + list(files.items()):
        m = _ROW_FIELD.fullmatch(key)
        if m:
            raw.setdefault((m.group(1), m.group(2)), {})[m.group(3)] = value

    # Solo i modelli di QUESTO oggetto: un numero contraffatto non trova
    # niente. Un modello salvato assente dal modulo (pagina vecchia
    # rimasta aperta) resta com'è: non si cancella niente di nascosto.
    ordered = [(("modelli", str(v.id)), v) for v in (item.variants if item else []) if ("modelli", str(v.id)) in raw]
    ordered += sorted(
        ((k, None) for k in raw if k[0] == "nuovi_modelli"), key=lambda kv: int(kv[0][1])
    )

    rows, errors = [], []
    for (kind, key), variant in ordered:
        data = raw[(kind, key)]
        photo = data.get("foto")
        row = VariantRow(
            variant_id=variant.id if variant else None, key=key, current_variant=variant,
            descrizione=(data.get("descrizione") or "").strip(),
            peso_testo=(data.get("peso") or "").strip(),
            posseduti_testo=(data.get("posseduti") or "").strip() or "1",
            foto_url=(data.get("foto_url") or "").strip(),
            foto=photo if (photo is not None and getattr(photo, "filename", "")) else None,
            togli_foto=data.get("togli_foto") == "1",
            elimina=data.get("elimina") == "1",
        )
        if row.is_new and not row.descrizione and not row.peso_testo and not row.foto and not row.foto_url:
            continue
        rows.append(row)
        if row.elimina:
            continue
        name = row.descrizione or "senza nome"
        if not row.descrizione:
            errors.append('Ogni modello ha bisogno di un nome (es. "Camicia bianca").')
        elif len(row.descrizione) > 200:
            errors.append(f'Il nome del modello "{row.descrizione[:30]}…" è troppo lungo (massimo 200 caratteri).')
        if row.peso_testo:
            try:
                row.peso = parse_number_it(row.peso_testo)
                if row.peso is None or not 0 <= row.peso <= 100000:
                    raise ValueError
            except (TypeError, ValueError):
                errors.append(f'Peso non valido per il modello "{name}": scrivi i grammi, es. 350,5.')
        try:
            row.posseduti = int(row.posseduti_testo)
            if not 0 <= row.posseduti <= 999:
                raise ValueError
        except ValueError:
            errors.append(f'"Quanti ne possiedo" non valido per il modello "{name}".')
    return rows, errors


def apply_item_fields(item: Item, form) -> bool:
    """Copia i campi del modulo sull'oggetto. Ritorna True se è cambiata la categoria."""
    category_changed = item.category_id is not None and item.category_id != form.category_id.data
    item.name = form.name.data.strip()
    item.category_id = form.category_id.data
    item.icon = (form.icon.data or "").strip() or None
    item.quantity_rule = form.quantity_rule.data
    item.fixed_qty = form.fixed_qty.data or 0
    item.per_day_extra = form.per_day_extra.data or 0
    item.default_luggage_type = form.default_luggage_type.data or None
    item.weight_grams = form.weight_grams.data
    item.notes = (form.notes.data or "").strip()
    return category_changed


def apply_variant_rows(item: Item, rows: list[VariantRow]) -> list[tuple[ItemVariant, VariantRow]]:
    """
    Crea, aggiorna ed elimina i modelli secondo le righe. Ritorna le
    coppie (modello, riga) ancora vive, per salvarne le foto dopo il
    commit. Le foto dei modelli eliminati si tolgono dal disco subito.
    """
    alive = []
    position = 0
    for row in rows:
        variant = row.current_variant
        if row.elimina:
            if variant is not None:
                photos.remove_photo(photos.variant_prefix(variant))
                db.session.delete(variant)
            continue
        if variant is None:
            variant = ItemVariant(item_id=item.id)
            db.session.add(variant)
        variant.description = row.descrizione
        variant.weight_grams = row.peso
        variant.owned_qty = row.posseduti
        variant.sort_order = position
        position += 1
        alive.append((variant, row))
    return alive


def save_photos(item: Item, item_file, item_url: str, remove_item_photo: bool,
                variants: list[tuple[ItemVariant, VariantRow]]) -> list[str]:
    """
    Le foto, DOPO il commit dell'oggetto: un sito che non risponde non
    deve far perdere quello che si è appena scritto. Ritorna i problemi
    (frasi da mostrare), uno per foto non salvata.
    """
    problems = []

    def handle(target, prefix, file_storage, url, remove, label):
        saved, problem = photos.save_chosen_photo(file_storage, url, prefix)
        if saved:
            target.has_photo = True
            target.photo_rev = (target.photo_rev or 0) + 1
        elif remove and target.has_photo:
            photos.remove_photo(prefix)
            target.has_photo = False
            target.photo_rev = (target.photo_rev or 0) + 1
        if problem:
            problems.append(f"Non salvata la foto {label}: {problem}")

    handle(item, photos.item_prefix(item), item_file, item_url, remove_item_photo, "dell'oggetto")
    for variant, row in variants:
        handle(variant, photos.variant_prefix(variant), row.foto, row.foto_url, row.togli_foto,
               f'di "{variant.description}"')
    db.session.commit()
    return problems


# ---------------------------------------------------------------------------
# Un oggetto intero, dal modulo: usato dalla pagina del catalogo e dal
# pannello (i) del viaggio (v3.32.0), che mostrano lo stesso editor
# (catalog/_item_editor.html) e devono salvare allo stesso modo.
# ---------------------------------------------------------------------------
def populate_choices(form, owner_id: int) -> None:
    """Le categorie dell'utente nella tendina, nell'ordine del catalogo."""
    from app.models import Category
    form.category_id.choices = [
        (c.id, c.name)
        for c in Category.query.filter_by(owner_id=owner_id).order_by(Category.sort_order, Category.name).all()
    ]


def end_of_category(owner_id: int, category_id: int) -> int:
    """La posizione in fondo a una categoria (un oggetto nuovo o spostato va lì)."""
    return Item.query.filter_by(owner_id=owner_id, category_id=category_id).count()


@dataclass
class SaveResult:
    item: Item
    is_new: bool
    problems: list[str]


def save_item(item: Item | None, form, rows: list[VariantRow], owner, request_form, request_files) -> SaveResult:
    """
    Salva campi, modelli e foto di un oggetto già validato (form e righe
    senza errori). Un oggetto nuovo entra anche nei viaggi dell'utente;
    uno spostato in un'altra categoria va in fondo al suo nuovo ordine
    (lo si sposta solo da qui, mai trascinando).
    """
    from app.models import Trip
    from app.utils import sync_trip_items

    is_new = item is None
    if is_new:
        item = Item(owner_id=owner.id, sort_order=end_of_category(owner.id, form.category_id.data))
        apply_item_fields(item, form)
        db.session.add(item)
        db.session.flush()
    elif apply_item_fields(item, form):
        item.sort_order = end_of_category(owner.id, item.category_id)
    alive = apply_variant_rows(item, rows)
    db.session.commit()

    problems = save_photos(
        item, request_files.get("photo_file"), request_form.get("photo_url", ""),
        request_form.get("togli_foto") == "1", alive,
    )
    if is_new:
        for trip in Trip.query.filter_by(owner_id=owner.id).all():
            sync_trip_items(trip, owner)
    return SaveResult(item=item, is_new=is_new, problems=problems)


def editor_context(item: Item | None, rows: list[VariantRow]) -> dict:
    """
    Quello che il template dell'editor vuole oltre al modulo: le righe
    "Modelli" (più una vuota per un oggetto nuovo), il numero della
    prossima riga e lo stampo per quelle aggiunte dal browser.
    """
    if item is None and not any(r.is_new for r in rows):
        rows = rows + [VariantRow(key="0")]
    next_key = max([int(r.key) for r in rows if r.is_new] + [-1]) + 1
    return {
        "variant_rows": rows,
        "next_variant_key": next_key,
        "blank_variant_row": VariantRow(key="__i__"),
    }
