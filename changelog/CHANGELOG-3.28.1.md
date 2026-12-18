# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.28.1 — 10 dicembre 2026 — La ricerca delle foto capisce l'italiano

Nessuna modifica al database: per tornare indietro basta reinstallare la
versione precedente (etichetta `stabile-3.28.0`).

### Cerca online trova le foto anche scrivendo in italiano

I due archivi gratuiti di foto descrivono le immagini quasi solo in
inglese: "calze di spugna" non trovava nulla, mentre "terry socks" trova
decine di foto. Ora la ricerca viene tradotta in inglese prima di
partire, e se anche così non trova niente prova con il solo nome
principale ("socks"). Scrivi come sempre in italiano: la traduzione non
si vede.

Le foto di un prodotto preciso (una marca, un modello) restano difficili
da trovare in questi archivi: per quelle c'è sempre **Incolla la foto
copiata** da Google Immagini.
