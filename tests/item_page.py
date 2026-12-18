"""
tests/item_page.py
==================
Aiuto per i test: salva la pagina di un oggetto come fa il browser
(v3.29.0: un solo modulo per campi, foto e modelli, vedi
app/catalog/editor.py). Parte dai valori attuali dell'oggetto, così ogni
test scrive solo quello che cambia.
"""

from __future__ import annotations


def _weight(grams) -> str:
    if grams is None:
        return ""
    return f"{grams:.1f}".rstrip("0").rstrip(".").replace(".", ",")


def item_page_data(app, item_id: int, *, fields=None, variants=None, new_variants=None, files=None) -> dict:
    """
    I campi che il browser manderebbe premendo "Salva oggetto":
    - fields: campi dell'oggetto da cambiare (item_title, notes, togli_foto, ...);
    - variants: {id del modello: {campo: valore}} per i modelli salvati
      (descrizione, peso, posseduti, elimina, togli_foto, foto, foto_url);
    - new_variants: [{campo: valore}] per le righe nuove;
    - files: file dell'oggetto, es. {"photo_file": (BytesIO, "foto.jpg")}.
    """
    from app.extensions import db
    from app.models import Item

    with app.app_context():
        item = db.session.get(Item, item_id)
        data = {
            "item_title": item.name, "category_id": str(item.category_id), "icon": item.icon or "",
            "quantity_rule": item.quantity_rule, "fixed_qty": str(item.fixed_qty or 0),
            "per_day_extra": str(item.per_day_extra or 0), "default_luggage_type": item.default_luggage_type or "",
            "weight_grams": _weight(item.weight_grams), "notes": item.notes or "",
        }
        for v in item.variants:
            data[f"modelli-{v.id}-descrizione"] = v.description
            data[f"modelli-{v.id}-peso"] = _weight(v.weight_grams)
            data[f"modelli-{v.id}-posseduti"] = str(v.owned_qty)
    data.update(fields or {})
    for variant_id, changes in (variants or {}).items():
        for key, value in changes.items():
            data[f"modelli-{variant_id}-{key}"] = value
    for n, row in enumerate(new_variants or []):
        for key, value in row.items():
            data[f"nuovi_modelli-{n}-{key}"] = value
    data.update(files or {})
    return data


def save_item_page(client, app, item_id: int, follow_redirects=True, **kwargs):
    data = item_page_data(app, item_id, **kwargs)
    return client.post(f"/catalogo/oggetti/{item_id}", data=data, content_type="multipart/form-data",
                       follow_redirects=follow_redirects)
