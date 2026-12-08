# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.12.1 — 16 settembre 2026 — Corretto un bug grave, rifinito il Calendario

### Corretto: bug grave — "Errore di comunicazione con il server" su qualunque quantità

Un riferimento dimenticato in un refactor precedente faceva fallire
silenziosamente l'aggiornamento di qualsiasi quantità nel workspace
di un viaggio (quantità, mancante, indossato, modelli), mostrando un
messaggio fuorviante che sembrava un problema di rete.

### Corretto: spaziatura tra le pillole "Filtra per valigia" e i giorni del Calendario

Aggiunto lo spazio mancante tra le due righe di pillole nel workspace,
e tra i blocchi-giorno nel Calendario (la classe CSS usata per quello
spazio non esisteva proprio).

### Novità: nel Calendario si possono aggiungere più oggetti per giorno

Il modulo "aggiungi" ora permette di selezionare più oggetti insieme,
invece di un invio per ciascuno.

### Novità: nel Calendario, gli oggetti con modelli richiedono di specificare quale

Se un oggetto ha dei modelli (es. più paia di pantaloni), il Calendario
ora chiede quale modello specifico si assegna a un giorno.

Vedi `CONTEXT.md`, sezione 4.48, per i dettagli tecnici completi.
