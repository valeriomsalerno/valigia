# Valigia — istruzioni per chi lavora sul codice

Punto d'ingresso breve. Lo stato completo del progetto e il perché delle
decisioni sono in `CONTEXT.md` (lungo: leggi le sezioni 1–4 e quella
della versione corrente, la più alta in numero tra le "4.x").

## Comandi

```bash
# Serve Python 3.10+ (l'immagine Docker usa 3.12)
pip install -r requirements.txt pytest
VALIGIA_ENV=testing pytest -q          # dopo QUALSIASI modifica

# Se tocchi stepper, apiFetch o la coda offline (richiede jsdom e
# fake-indexeddb installati in una cartella a parte, vedi il file):
node tests/manual_js_checks/verify_stepper_and_offline_queue.js
```

## Regole del progetto

- **Lingua e stile**: commenti, docstring, messaggi e documentazione in
  italiano; i commenti spiegano il PERCHÉ, citando il bug reale che una
  scelta evita.
- **Modelli e migrazioni**: ogni modifica a `app/models.py` richiede una
  migrazione in `app/migrations.py` (idempotente: `db.create_all()` gira
  PRIMA delle migrazioni, quindi su un database nuovo la colonna esiste
  già) e un aggiornamento di `tests/test_migration.py`.
- **Righe di un viaggio**: per mostrare nome, peso, categoria, icona o
  modelli di un `TripItem` usa `ti.display_*`, `ti.has_variants`,
  `ti.variant_summary()` — mai `ti.item.*` (in un viaggio concluso
  `ti.item` può essere `None` e i dati giusti sono l'istantanea).
- **Riferimenti tra tabelle**: SQLite li fa rispettare (v3.23.0). Un
  modello nuovo con un riferimento obbligatorio vuole un `cascade` sul
  genitore; una migrazione che ricostruisce una tabella segue
  `_rebuild_from_model` (mai rinominare la tabella vecchia).
- **Viaggi conclusi** (`Trip.is_frozen`): ogni nuova azione che modifica
  quantità o valigie deve rifiutarsi su un viaggio congelato.
- **Collaboratori**: ciò che elenca o conta dati di un viaggio filtra su
  `trip.collaborator_ids()` (i dati di un ex collaboratore restano nel
  database ma non si mostrano).
- **Valigie**: le query che elencano valigie sceglibili filtrano
  `archived=False`.
- **JavaScript**: ogni scrittura passa da `window.apiFetch`; gli stepper
  da `initRobustStepper`; il markup della lista della spesa vive solo in
  `trips/_shopping_panel.html`; i pallini restano sempre nel DOM
  (nascosti con `style`).
- **Foto nei template**: `src` con `mini=1` (miniatura, vedi
  `app/thumbnails.py`) e l'originale in `data-full-src` per lo zoom.
- **Pagine di un viaggio**: in cima `trip_nav(...)` da
  `trips/_trip_nav.html`; `data-main-tabs` solo nel workspace. Ciò che
  si imposta di un viaggio (meta, valigie, condivisione, azzera,
  elimina) sta in una sezione di `trips/edit.html`, e le sue azioni
  tornano lì con `_settings_url(trip, "<sezione>")`.
- **Stato da conservare sul telefono** (posizione, filtri): salvalo
  anche a `visibilitychange` hidden, in localStorage; iOS chiude l'app
  senza mandare `beforeunload` e alla riapertura sessionStorage è vuoto.
- **Icone nelle righe del workspace**: `row_icon(...)` da
  `trips/_row_icons.html`, non `<i data-lucide>` (centinaia di righe).
- **Foto prese dal web**: sempre e solo `app.photo_fetch.download_image`
  (controlli contro indirizzi della rete locale, dimensione, formato).
- **Archiviazione**: tocca solo i viaggi non ancora iniziati
  (`utils.upcoming_trip_items_of`); conclusi e in corso non cambiano.
- **Redirect**: dopo un'azione mai il Referer (unica eccezione: il
  token CSRF scaduto, che ricarica la pagina del modulo). Si torna a
  una pagina fissa o al campo `ritorno` scritto dalla pagina, con
  `app.access.return_target`; ogni destinazione che arriva dal browser
  (`next`, `ritorno`) passa da `app.access.safe_redirect_target`.
- **Modulo dell'oggetto**: uno solo, `catalog/_item_editor.html`, usato
  dalla pagina del catalogo e dal pannello (i) del viaggio; si salva con
  `catalog/editor.py::save_item`. Le foto passano da `catalog/photos.py`
  e negli indirizzi si usa `item.photo_src()` / `variant.photo_src()`
  (con la versione). Un modulo inviato dal JS va con `apiFetch` e un
  `FormData` (senza il campo `csrf_token`: il token è nell'intestazione).
- **Elenchi sul telefono**: una tabella nuova con `responsive-stack`
  vuole anche `compact-rows` e una classe `cell-…` per cella, con il suo
  posto in `grid-template-areas` (style.css, "Elenchi compatti").
- **Jinja**: non chiamare `items`, `keys` o `values` le chiavi di un
  dizionario passato a un template.

## Nuova versione

Segui `changelog/README.md`: copia `CHANGELOG.md` in
`changelog/CHANGELOG-<versione precedente>.md`, riscrivilo, aggiungi la
riga all'indice, aggiorna `APP_VERSION` in `app/config.py`, la versione
in cima a `CONTEXT.md` e aggiungi lì la sezione della versione.
