# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.21.0 — 8 dicembre 2026 — Miniature: liste con foto molto più veloci

### Corretto: lentezza nelle pagine con molte foto

Le foto degli oggetti si vedono quasi sempre in un riquadrino, ma al
telefono arrivava ogni volta il file originale, anche di diversi
megabyte l'uno. Ora negli elenchi (viaggio, catalogo, Calendario, scelta
del modello) arriva una miniatura di pochi kilobyte; l'originale si
scarica solo quando tocchi la foto per ingrandirla. Lo stesso vale per
le copertine caricate a mano, negli elenchi dei viaggi.

- Non c'è nulla da fare sulle foto già caricate: la miniatura viene
  creata la prima volta che serve (quindi la PRIMA apertura di ogni
  pagina dopo l'aggiornamento è ancora lenta, dalla seconda no).
- Le foto in formato HEIC dell'iPhone, che fuori da Safari non si
  vedevano, ora hanno un'anteprima su qualunque browser.
- Le miniature stanno in `data/thumb-cache/`, non entrano nel backup
  (si ricreano da sole) e la cartella si può cancellare quando vuoi.

Vedi `CONTEXT.md`, sezione 4.57, per i dettagli tecnici.
