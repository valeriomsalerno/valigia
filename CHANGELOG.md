# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.22.0 — 9 dicembre 2026 — L'app non gira più come amministratore del container

### Sicurezza

Dentro il container l'app girava con i permessi massimi (utente root).
Ora gira come utente `valigia`, che può scrivere solo nella cartella dei
dati: se qualcuno trovasse una falla nell'app non potrebbe, per esempio,
modificarne il codice.

- Non c'è nulla da fare: al primo avvio il container assegna da solo la
  cartella `data` al nuovo utente. Nel log compare la riga
  `Utente: valigia (privilegi ridotti)`.
- Anche i comandi lanciati a mano (`docker compose exec valigia flask …`)
  lavorano come quell'utente.
- Se la cartella dei dati non fosse scrivibile dal nuovo utente, l'app
  parte comunque come prima e lo segnala nel log. Per forzare il vecchio
  comportamento: `VALIGIA_RESTA_ROOT=1` nel file `.env`.

Da questa versione GitHub prova anche l'immagine Docker vera (avvio,
utente, backup, riavvio) a ogni modifica.

Vedi `CONTEXT.md`, sezione 4.58, per i dettagli tecnici.
