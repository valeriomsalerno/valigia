# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.14.0 — 16 settembre 2026 — Calendario in tempo reale, luogo e meteo

### Corretto: testo tagliato nelle card del Calendario

Il nome di un oggetto (o di un modello) troppo lungo veniva troncato
con "...". Ora va semplicemente a capo.

### Corretto: aggiungere/togliere oggetti dal Calendario ricaricava la pagina

Ora tutto avviene all'istante, senza alcun ricaricamento — anche
impostare il luogo di un giorno.

### Novità: luogo e meteo per ogni giorno del viaggio

Puoi ora impostare dove ti troverai in ciascun giorno e vedere subito
le previsioni: probabilità di pioggia ora per ora, indice UV e
temperatura percepita. Il luogo è condiviso tra tutti i collaboratori
del viaggio (il meteo non dipende da chi lo guarda). Le previsioni
arrivano da Open-Meteo, un servizio gratuito che non richiede alcuna
registrazione né chiave API.

Vedi `CONTEXT.md`, sezione 4.50, per i dettagli tecnici completi.
