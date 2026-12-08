# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.15.0 — 16 settembre 2026 — Modelli condivisi, meteo unificato, più luoghi

### Corretto: bug grave — si potevano selezionare più modelli di quanti se ne possiedono

Se un oggetto ha più modelli (es. camicie di colori diversi) e una
regola "un uso al giorno", ora la disponibilità è condivisa tra tutti
i modelli invece che calcolata separatamente per ciascuno — 2 camicie
in totale restano 2, qualunque combinazione di colori si scelga.

### Novità: meteo più completo e sempre visibile

Le ore non sono più nascoste dietro un clic, e ogni ora mostra insieme
temperatura percepita, probabilità di pioggia e indice UV.

### Novità: più luoghi nello stesso giorno

Per le giornate in cui si visitano più città, ora si possono aggiungere
più luoghi allo stesso giorno, uno alla volta.

### Novità: nel Calendario, solo i vestiti di default

Gli altri oggetti restano disponibili in un elenco a parte, per non
affollare la vista principale. Puoi marcare quali categorie sono
"vestiti" dalla pagina Categorie.

Vedi `CONTEXT.md`, sezione 4.51, per i dettagli tecnici completi.
