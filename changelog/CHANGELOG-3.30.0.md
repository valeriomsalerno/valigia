# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.30.0 — 18 dicembre 2026 — Il viaggio sul telefono: due righe per oggetto

Nessuna modifica al database. Per tornare indietro: etichetta
`stabile-3.28.1` (ultima versione installata prima di questa).

### Più oggetti nello schermo

Sul telefono ogni oggetto del viaggio occupa due righe invece di
quasi metà schermo:

- **prima riga**: nome, stato (colorato), carrello e dettagli;
- **seconda riga**: obiettivo, una casella per ogni valigia e indosso,
  con − e + più grandi di prima.

I nomi delle colonne (Obiettivo, Cabina, Stiva, Indosso) sono scritti una
volta sola in cima alla categoria e restano visibili mentre scorri. Con
più di tre valigie le caselle vanno a capo e tengono il loro nome.

- Gli oggetti **Non necessario** stanno su una riga sola: **Imposta** apre
  i contatori, che restano aperti finché non tocchi **Chiudi**.
- Il carrello, finché non manca niente, è solo un pulsante +: al primo
  tocco compaiono il numero e il −.
- "Oltre l'obiettivo" diventa una piccola icona di avviso.

Sul computer la riga resta com'era.

### Piccole correzioni

- La casella "indosso" aveva un bordo quasi nero: il colore che doveva
  usare non esisteva. Corretto, insieme a due casi uguali (la maniglia
  per allargare le colonne e i pulsanti "pubblico").
