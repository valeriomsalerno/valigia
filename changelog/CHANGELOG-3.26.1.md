# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.26.1 — 9 dicembre 2026 — Barra in alto e velocità

Nessuna modifica al database: per tornare indietro basta reinstallare la
versione precedente (etichetta `stabile-3.26.0`).

### Pulsanti in alto al centro, sul telefono

Su alcuni iPhone la capsula con ora, batteria e rete sta nell'angolo in
alto a destra e copriva il pulsante dell'utente, impossibile da premere.
Menu, ricerca e utente sono ora al centro della barra.

### Pagine più rapide

- Stili, script e icone non vengono più richiesti al server a ogni
  pagina: il telefono li tiene finché non esce una nuova versione.
- Al tocco di un link parte subito una barra sottile in cima, così si
  vede che la pagina sta arrivando.
- Il server annota nel log le pagine che impiega più di mezzo secondo a
  preparare ("Pagina lenta"), per capire dove si perde il tempo.

Vedi `CONTEXT.md`, sezione 4.63.
