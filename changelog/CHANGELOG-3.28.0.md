# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.28.0 — 9 dicembre 2026 — Oggetti completi e foto da internet

Nessuna modifica al database: per tornare indietro basta reinstallare la
versione precedente (etichetta `stabile-3.27.0`).

### Un oggetto nuovo si scrive tutto in una volta

La pagina **Nuovo oggetto** ha già foto e **Modelli**: li scegli prima di
salvare, senza dover salvare e riaprire. Dopo il salvataggio torni al
catalogo (o al viaggio da cui eri partito).

### Duplica

Nella pagina di un oggetto, **Duplica** apre un oggetto nuovo con già
tutte le informazioni di quello (nome con "(copia)", categoria, regole,
peso, note, modelli), tranne le foto. Niente viene salvato finché non
premi "Salva oggetto".

### Foto da internet

Accanto a ogni foto (oggetto e modelli, anche in un oggetto nuovo)
c'è **Cerca online**: cerchi, tocchi la foto e il server la scarica e
la conserva, come se l'avessi caricata tu. Se la ricerca non trova
quella giusta, la stessa finestra spiega come prenderla da Google
Immagini: tieni premuta la foto, "Copia", poi **Incolla la foto
copiata**. Oppure incolli l'indirizzo dell'immagine.

### Archiviare non tocca i viaggi già fatti

Archiviando un oggetto (per esempio l'iPhone vecchio) sparisce solo dai
viaggi **non ancora iniziati**. Nei viaggi già fatti e in quello in
corso resta com'era. Prima lo toglieva "Ricalcola", anche da un viaggio
in corso.

### Più veloce

- La pagina del viaggio è più leggera: le icone di ogni riga arrivano
  già disegnate, e aprire un pannello non ridisegna più tutte le icone
  della pagina.
- Le pagine arrivano senza gli spazi di formattazione.
- I caratteri sono serviti dall'app stessa, non più da Google.

Vedi `CONTEXT.md`, sezione 4.65.
