# Verifiche manuali JS (non parte della suite pytest)

Questa cartella contiene script Node/jsdom usati per verificare a mano
comportamenti lato client che la suite pytest non può testare (nessun
motore JS reale nei test Python). Non sono automatizzati in CI: vanno
eseguiti manualmente quando si tocca la logica corrispondente.

## verify_workspace_scroll_restore.js

Verifica `initWorkspaceScrollRestore()` in `app/static/js/dashboard.js`
(ripristino della posizione di scroll nel workspace di un viaggio dopo
essere tornati da una pagina di impostazioni, es. "Torna al viaggio"
dalle impostazioni di un oggetto).

Richiede `jsdom` (`npm install jsdom` in una cartella scratch, non nel
progetto: non è una dipendenza dell'app). Esecuzione:

```bash
node verify_workspace_scroll_restore.js
```

Atteso:
- Nessun valore salvato in precedenza → `window.scrollTo` NON viene
  chiamato (il comportamento resta quello di sempre: scroll in cima).
- Valore salvato in precedenza (es. 1234) → `window.scrollTo` viene
  chiamato con quel valore, e la chiave in sessionStorage viene
  rimossa subito dopo (ripristino "una tantum").
- In entrambi i casi, l'evento `beforeunload` salva lo scroll corrente
  in sessionStorage, pronto per il prossimo ritorno alla pagina.

## verify_item_search_filter.js

Verifica `applyItemSearchFilter()`/`initItemSearch()` in
`app/static/js/dashboard.js` (ricerca in tempo reale nel pannello
Valigia del workspace di un viaggio).

Esecuzione:

```bash
node verify_item_search_filter.js
```

Atteso:
- Digitando un testo, le righe che non corrispondono vengono nascoste
  (`is-hidden-by-search`), e una categoria che non ha più risultati
  visibili viene nascosta interamente.
- Se il risultato si trova in una categoria diversa da quella
  attualmente selezionata, la scheda passa automaticamente a "Tutti"
  (altrimenti sembrerebbe "nessun risultato" pur esistendo altrove).
- Svuotando la ricerca, tutto torna visibile come prima.

## verify_generic_scroll_restore.js

Verifica `initGenericScrollRestore()` in `app/static/js/dashboard.js`
(ripristino scroll per QUALSIASI pagina — tipicamente il catalogo
oggetti — dopo un giro "Modifica" -> "Salva oggetto", introdotto
insieme all'unificazione delle pagine dettaglio/modifica dell'oggetto).

Esecuzione:

```bash
node verify_generic_scroll_restore.js
```

Atteso:
- Chiave in sessionStorage basata sull'URL COMPLETO (percorso +
  querystring): pagine con querystring diversa (es. `?archiviati=1`)
  non si "vedono" a vicenda.
- Sul workspace di un viaggio (marcatore `[data-main-tabs]` nel DOM)
  il meccanismo generico si disattiva del tutto: quella pagina ha il
  proprio meccanismo dedicato, per-viaggio (vedi
  verify_workspace_scroll_restore.js).

## verify_lucide_lab_patch.js

Verifica il monkey-patch di `lucide.createIcons()` in `base.html`
(unisce le 357 icone "Lab" di `lucide-lab.js` al set principale, per
qualunque chiamata esistente o futura a `createIcons()` senza
argomenti) usando il VERO bundle UMD di lucide (scaricato dal
registro npm, non un mock) — è stato proprio testando contro il bundle
reale, non contro un mock semplificato, che si è scoperto il bug delle
chiavi in kebab-case invece che PascalCase (vedi il commento in cima a
`lucide-lab.js`). Richiede il file `real-lucide.js` (il bundle UMD
scaricato con `npm pack lucide` — non incluso nel repository, va
riscaricato se si rigenera questa verifica) accanto a questo script.

Esecuzione:

```bash
node verify_lucide_lab_patch.js
```

Atteso: un'icona del set principale e una icona "Lab" vengono
entrambe trovate; un nome inventato resta non trovato (comportamento
invariato per un nome sbagliato).

## verify_item_filters_combined.js

Verifica `applyItemFilters()` in `app/static/js/dashboard.js` — la
funzione unificata che combina ricerca testuale, pillole di stato
(In valigia/Da comprare/...) e pillole di tipologia valigia
(Cabina/Stiva/Zaino), tutte client-side (bug reale segnalato: le
pillole di stato erano link a pagina intera).

Esecuzione:

```bash
node verify_item_filters_combined.js
```

Atteso: ogni filtro riduce l'elenco visibile correttamente da solo, e
combinandone due insieme il risultato è l'intersezione (non l'unione)
delle condizioni.

## verify_apply_row_update_no_throw.js

Verifica che `applyRowUpdate()` in `app/static/js/dashboard.js` non
lanci eccezioni — bug reale segnalato (con screenshot): dopo il
refactor dei filtri (v3.12.0) era rimasto un riferimento a
`applyHideCompletedToRow`, funzione nel frattempo rimossa. L'eccezione
veniva silenziosamente inghiottita dal `.catch()` del fetch che
chiama questa funzione, mostrando all'utente il fuorviante "Errore di
comunicazione con il server" per QUALUNQUE aggiornamento di quantità
(non solo per i modelli) — un errore lato client mascherato da errore
di rete.

Esecuzione:

```bash
node verify_apply_row_update_no_throw.js
```

Atteso: nessuna eccezione, lo stato della riga si aggiorna.

**Lezione**: quando si rimuove/rinomina una funzione JS durante un
refactor, cercarne TUTTE le occorrenze nel file (`grep -n
"nome_funzione"`) prima di considerarlo concluso — un IDE con
"trova tutti gli usi" l'avrebbe segnalato subito, `grep` manuale no se
si dimentica di controllare in un punto. In futuro, prima di ritenere
concluso un refactor che rimuove una funzione, eseguire sempre
`grep -n "<nome_funzione_rimossa>"` su tutto `dashboard.js` per
conferma.

## verify_calendar_ajax.js

Verifica `initCalendarAjax()` in `app/static/js/dashboard.js` — il
submit di un modulo con `data-calendar-ajax-form` viene intercettato,
inviato via fetch con l'header `X-Requested-With`, e il contenuto di
`[data-calendar-root]` viene sostituito col frammento HTML della
risposta (bug reale segnalato: "non ricaricare la pagina ogni volta").

Esecuzione:

```bash
node verify_calendar_ajax.js
```

Atteso: il submit nativo viene prevenuto, la richiesta fetch porta
l'header giusto, e il DOM si aggiorna col contenuto della risposta.

## verify_calendar_location_reorder.js

Verifica `initCalendarLocationReorder()` in `dashboard.js` — i luoghi
di uno stesso giorno sono trascinabili (richiesta esplicita), e al
rilascio viene inviata una richiesta all'endpoint di riordino con gli
id nel nuovo ordine.

Esecuzione:

```bash
node verify_calendar_location_reorder.js
```

Atteso: la richiesta fetch parte verso
`/viaggi/<id>/calendario/<giorno>/luoghi/riordina` con `location_ids`.

## verify_da_indossare_filter.js

Verifica il filtro "Da indossare" in `isItemRowVisible()` —
"da_indossare" è un vero `Item.status` (non più un valore sentinella
a parte, vedi TripItem.status in models.py): un oggetto pronto SOLO
indossandolo ha `data-status="da_indossare"`, un oggetto "in valigia"
ha `data-status="conservato"` — i due filtri sono ora reciprocamente
esclusivi per costruzione, senza bisogno di alcun caso speciale nel
filtro JS.

Esecuzione:

```bash
node verify_da_indossare_filter.js
```
