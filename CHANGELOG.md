# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.26.0 — 9 dicembre 2026 — Navigazione più semplice

Nessuna modifica al database: per tornare alla versione precedente basta
reinstallarla (etichetta `stabile-3.25.0` su GitHub).

### Le sezioni di un viaggio sempre a un tocco

In tutte le pagine di un viaggio c'è la stessa riga di schede:
**Lista**, **Spesa**, **Calendario**, **Valigie**. Le azioni meno
frequenti stanno nel menu **⋯** accanto: Modifica viaggio, Condividi
(solo per chi ha creato il viaggio), Nuovo oggetto, Ricalcola quantità,
Tutti i viaggi. Prima Calendario e Valigie erano pulsantini in alto, e
da lì si tornava solo con "Torna al viaggio".

### Filtri del viaggio raccolti

Sopra la lista restano la ricerca e le categorie. Stato, tipologia di
valigia e i due interruttori stanno dietro il pulsante **Filtri**: sul
telefono è chiuso di partenza (prima i filtri occupavano quasi una
schermata), sul computer aperto. Il numero sul pulsante dice quanti
filtri sono attivi, anche a pannello chiuso; **Azzera filtri** li toglie
tutti.

### Il viaggio si riapre com'era

Aprendo un oggetto nel catalogo e tornando al viaggio, ritrovi la stessa
categoria, gli stessi filtri e la stessa posizione nella lista. Prima la
pagina ripartiva da "Tutti" e senza filtri, e il punto ritrovato non era
quello giusto.

### Ricerca rapida

La lente in alto, in ogni pagina, cerca insieme viaggi, oggetti del tuo
catalogo (anche per nome di un modello, anche tra gli archiviati) e
valigie, mentre scrivi. Gli accenti non contano ("caffe" trova "Caffè").
Dal computer si apre anche premendo **/**.

### Impostazioni in una pagina

Il menu utente ha ora solo Profilo, Impostazioni ed Esci. Le
impostazioni sono in un'unica pagina, raggruppate in Il tuo account,
Aspetto e (per l'amministratore) Amministrazione.

Vedi `CONTEXT.md`, sezione 4.62.
