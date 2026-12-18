# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.32.0 — 18 dicembre 2026 — Un solo modulo per l'oggetto, elenchi compatti

Nessuna modifica al database. Per tornare indietro: etichetta
`stabile-3.31.0`.

### Tutto l'oggetto in una schermata

La pagina dell'oggetto e il pannello (i) del viaggio mostrano lo stesso
modulo, con tutto in vista: foto, nome, categoria, icona, quantità nei
nuovi viaggi (il numero compare accanto solo quando serve), valigia
prevista, peso, note e modelli. Un solo "Salva", sempre in fondo allo
schermo.

- Nel pannello (i) si salvano insieme la nota del viaggio, chi lo compra
  e l'oggetto. Se c'è un errore il pannello resta aperto con quanto hai
  scritto.
- Nella pagina dell'oggetto Duplica, Archivia, Elimina e lo storico nei
  viaggi stanno sotto, in "Altro". "Salva e avanti" passa al successivo.
- I modelli hanno i nomi delle colonne (Modello, Peso, Ne hai) sopra la
  prima riga.

### Elenchi compatti sul telefono

Catalogo, valigie e categorie occupano due righe per elemento invece di
una scheda per ogni campo: un oggetto del catalogo passa da circa 190 a
65 pixel. I valori mancanti non si scrivono più come lineette. Sul
computer non cambia niente.

### Lista del viaggio

- I nomi delle colonne non restano più fermi in cima: bastano i simboli
  nei contatori.
- L'avviso si apre solo dal segnale accanto al carrello, anche quando
  l'oggetto è in una valigia diversa da quella prevista; il triangolino
  sopra il + del contatore non c'è più.
- Trascinando una riga, iOS non seleziona più il testo.
