# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.18.0 — 17 settembre 2026 — "Da indossare" è un vero stato

### Corretto: gli oggetti "da indossare" comparivano come "In valigia"

Prima erano colorati di verde e inclusi nella ricerca "In valigia"
pur non essendoci nulla nella valigia. Ora hanno un vero stato a
parte, colorato di azzurro chiaro ovunque nel viaggio (righe, carta
d'imbarco, storico di un oggetto), ed escluso dalla ricerca "In
valigia".

### Corretto: il numero di modelli disponibili nel Calendario era sbagliato

Un oggetto con più modelli (es. una camicia in due colori) mostrava
la quantità totale di tutti i modelli insieme, invece di quella
specifica di ciascun modello — e restava selezionabile anche quando
quello specifico modello non ne aveva più. Ora ogni modello ha la
propria disponibilità, indipendente dagli altri.

Vedi `CONTEXT.md`, sezione 4.54, per i dettagli tecnici completi.
