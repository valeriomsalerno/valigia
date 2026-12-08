# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.20.0 — 8 dicembre 2026 — Backup automatico ogni giorno

### Nuovo: il backup si fa da solo

Una volta al giorno il container crea da solo un backup completo (lo
stesso `.zip` della pagina Backup: database, foto, copertine, catalogo
di base) in `data/backups/`, e tiene gli ultimi 14. Non serve più
configurare nulla sul computer che ospita l'app.

- Il primo backup parte un paio di minuti dopo l'avvio; i successivi
  quando l'ultimo ha più di un giorno (riavviare il container non ne
  crea di nuovi e non fa saltare il turno).
- Nel file `.env` puoi cambiare ogni quante ore
  (`VALIGIA_BACKUP_OGNI_ORE`, `0` per spegnerlo) e quanti tenerne
  (`VALIGIA_BACKUP_CONSERVA`).

**Attenzione:** questi backup stanno sullo stesso disco dell'app. Ti
proteggono da un errore o da un aggiornamento andato male, non dalla
rottura del disco: ogni tanto copia la cartella `data/backups/` altrove
(un disco esterno, iCloud Drive…).

Vedi `CONTEXT.md`, sezione 4.56, per i dettagli tecnici.
