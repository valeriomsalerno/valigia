# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.24.0 — 9 dicembre 2026 — Verifica in due passaggi

### Nuovo: accesso con il codice del telefono

Dal menu **Impostazioni → Verifica in due passaggi** ogni utente può
chiedere che, oltre alla password, per entrare serva un codice a 6 cifre
generato da un'app di autenticazione (Google Authenticator, Microsoft
Authenticator, Password di iPhone, 1Password…). Se qualcuno scoprisse la
password, senza il telefono non entrerebbe comunque.

- **È facoltativa** e ognuno la attiva per sé: chi non la attiva entra
  come prima.
- **Attivazione:** si inquadra un codice QR con l'app e si conferma con
  il primo codice. Vengono poi mostrati **10 codici di riserva**, una
  volta sola: vanno salvati, servono a entrare quando il telefono non
  c'è (ognuno vale una volta).
- **Telefono perso e codici di riserva persi:** un amministratore può
  spegnere la verifica dalla pagina Utenti (clic sull'etichetta "Due
  passaggi"). Se a restare fuori è l'amministratore:
  `docker compose exec valigia flask disattiva-due-passaggi <utente>`
  (anche `flask reset-admin-password` la spegne).
- I codici sbagliati contano per il blocco dopo troppi tentativi, come
  le password sbagliate. Attivare, disattivare e rigenerare i codici di
  riserva richiede la password.

Il codice QR viene disegnato dall'app stessa: la chiave non passa da
nessun servizio esterno.

Vedi `CONTEXT.md`, sezione 4.60, per i dettagli tecnici.
