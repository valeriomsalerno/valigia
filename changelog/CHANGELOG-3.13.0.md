# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.13.0 — 16 settembre 2026 — Calendario: veste grafica e quantità

### Novità: Calendario più curato, con icone e quantità visibili

Il modulo per aggiungere oggetti a un giorno è ora una griglia di
schede con foto/icona di ciascun oggetto, invece di un elenco a
selezione semplice. Ogni oggetto mostra quante unità ne hai in
valigia (es. "2 camicie bianche").

### Novità: gli oggetti "usa e getta" spariscono dopo l'uso

Gli oggetti la cui quantità è calcolata sui giorni di viaggio (es. i
calzini) vengono ora esclusi automaticamente dai giorni ancora liberi
una volta assegnati a tanti giorni quante unità ne possiedi — non ha
senso riassegnare due calzini a un terzo giorno se non ne hai altri.
Gli oggetti riutilizzabili (una giacca, un caricabatterie) restano
invece assegnabili a tutti i giorni che vuoi.

Vedi `CONTEXT.md`, sezione 4.49, per i dettagli tecnici completi.
