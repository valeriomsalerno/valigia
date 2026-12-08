# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.23.0 — 9 dicembre 2026 — Il database controlla da solo che i dati siano coerenti

### Da sapere quando aggiorni

Al primo avvio il database viene riordinato (migrazione 28), dopo la
solita copia di sicurezza automatica in `data/backups/`. Nel log deve
comparire una riga `Schema v28: ricostruite … tabelle`. Se invece
compare `Schema v28 NON applicato` o `Controllo dei riferimenti tra
tabelle: NON attivato`, l'app funziona esattamente come prima: non è
stato modificato nulla, e il motivo è scritto in quella riga.

### Robustezza

Fino a oggi era solo il codice dell'app a garantire che, per esempio,
una quantità in valigia appartenesse a un oggetto e a una valigia
esistenti; il database accettava qualunque cosa. Ora è il database
stesso a rifiutare un dato che punta a qualcosa che non esiste: un
errore nel codice non può più lasciare in giro dati "orfani".

Per poterlo fare, questa versione:

- elimina due tabelle rimaste dalle primissime versioni dell'app, non
  più usate da anni (i loro dati erano già stati trasferiti allora);
- ricostruisce le tabelle che versioni precedenti avevano creato senza
  dichiarare i collegamenti con le altre;
- toglie le poche righe che puntavano a dati inesistenti (invisibili
  nell'app; ognuna è elencata nel log).

### Corretto

Attivando il controllo sono emersi due difetti veri, ora corretti:

- eliminando un viaggio, i luoghi del suo Calendario restavano nel
  database per sempre;
- eliminando un modello di un oggetto, le sue assegnazioni ai giorni
  del Calendario restavano nel database (ora spariscono; in un viaggio
  concluso restano, con il nome di allora).

Per spegnere il controllo in caso di problemi:
`VALIGIA_CONTROLLO_RIFERIMENTI=0` nel file `.env`, poi riavvia.

Vedi `CONTEXT.md`, sezione 4.59, per i dettagli tecnici.
