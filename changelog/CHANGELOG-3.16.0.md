# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.16.0 — 17 settembre 2026 — Corretto per davvero il limite di utilizzo

### Corretto: si potevano ancora selezionare più oggetti di quanti se ne possiedono

Il tentativo precedente limitava solo gli oggetti con una regola di
quantità specifica. Ora il limite si applica sempre, per qualunque
oggetto: se possiedi 2 camicie, puoi usarle al massimo in 2 giorni
diversi, indipendentemente da come viene calcolata la quantità
suggerita. Se un tentativo di selezione viene rifiutato, ora te lo
segnaliamo.

### Novità: ordina i luoghi quando ne visiti più di uno nello stesso giorno

Trascina per riordinarli, come già per categorie e oggetti.

### Corretto: le "x" per togliere oggetti e luoghi si confondevano

Ora sono visivamente diverse: quella per un luogo ha un'icona diversa,
un'etichetta testuale ed è colorata di rosso.

### Migliorata la veste grafica del Calendario

Più aria tra le sezioni, etichette che aiutano a orientarsi, e una
zona dedicata per meteo e luoghi — senza cambiare l'aspetto generale
del sito.

Vedi `CONTEXT.md`, sezione 4.52, per i dettagli tecnici completi.
