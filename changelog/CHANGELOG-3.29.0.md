# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.29.0 — 18 dicembre 2026 — Pagina oggetto con un solo "Salva", ordine del catalogo nei viaggi

Una piccola modifica al database (la versione delle foto), applicata da
sola all'avvio con una copia di sicurezza prima. Per tornare indietro:
etichetta `stabile-3.28.1` più la copia in `data/backups/` (vedi sotto).

### La pagina di un oggetto si salva tutta insieme

Nome, regole, foto e **modelli** si cambiano nella stessa pagina e si
salvano con **Salva oggetto**. Non ci sono più la pagina "Modifica
modello", il pulsante "Aggiungi modello" a parte e i pulsanti foto che
salvavano da soli: ogni modello è una riga con nome, peso, quanti ne
hai e la sua foto, modificabile sul posto.

- **Aggiungi un modello** aggiunge una riga; il cestino su un modello
  già salvato lo segna da eliminare (con **Annulla**), e lo elimina
  davvero solo quando salvi.
- Dopo il salvataggio torni sempre al catalogo, sulla riga dell'oggetto
  (o al viaggio, se venivi da lì). Prima, dalla pagina di un modello,
  salvare ti lasciava sulla stessa pagina e ogni salvataggio aggiungeva
  una pagina alla cronologia: per uscire bisognava tornare indietro più
  volte.

### Le foto cambiate si vedono subito

Il telefono tiene le foto in memoria per un giorno: cambiandone una
continuavi a vedere la vecchia. Ora ogni foto nuova ha un indirizzo
nuovo e compare subito, nel catalogo e nei viaggi.

### Riordinare il catalogo aggiorna i viaggi

Trascinando gli oggetti nel **Catalogo**, il nuovo ordine arriva subito
in tutti i viaggi non ancora conclusi. Riordinare dentro un viaggio
resta una cosa di quel viaggio soltanto. I viaggi conclusi restano
come sono. "Ricalcola" non tocca più l'ordine.

### Per tornare indietro

`git checkout stabile-3.28.1 && docker compose up -d --build`. La
versione precedente ignora la colonna nuova, quindi funziona anche sul
database aggiornato.
