# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.27.0 — 9 dicembre 2026 — Il viaggio resta dove l'hai lasciato

Nessuna modifica al database: per tornare indietro basta reinstallare la
versione precedente (etichetta `stabile-3.26.1`).

### L'app riparte dove eri

Quando lo schermo si spegne, iOS a volte chiude l'app; riaprendola si
tornava alla Home e all'inizio della lista. Ora:

- riaprendo l'app dalla schermata Home torni all'ultima pagina aperta
  nelle ultime 12 ore (anche nella scheda Spesa);
- nel viaggio ritrovi la stessa altezza nella lista, la stessa categoria
  e gli stessi filtri, anche dopo che iOS ha chiuso l'app.

Il tocco su "Valigia" in alto, dentro l'app, porta sempre alla Home.

### Schermo sempre acceso

Nel menu **⋯** del viaggio, **Tieni lo schermo acceso**: mentre fai la
valigia lo schermo non si spegne, quindi l'app non va in pausa. Un
piccolo sole accanto ai tre puntini dice che è attivo. Vale finché sei
sul viaggio; dopo 30 minuti senza tocchi lo schermo può di nuovo
spegnersi, per la batteria. Compare solo se il telefono lo permette.

### Più spazio sul telefono

- Tolta la barra di navigazione in basso (tutto resta nel menu in alto,
  compreso "Prossimo viaggio").
- La barra in alto non resta più fissa: scorre via con la pagina. Per
  tornare su, un tocco sull'ora in cima allo schermo.

Vedi `CONTEXT.md`, sezione 4.64.
