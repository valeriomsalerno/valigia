# Changelog — Valigia

Questo file descrive SOLO la versione corrente. Ad ogni nuova versione, il
contenuto di questo file viene prima copiato in `changelog/CHANGELOG-<versione
precedente>.md` (invariato, come archivio storico) e poi sostituito con le
note della nuova versione. Vedi `changelog/README.md` per la convenzione
completa e `CONTEXT.md` per lo stato tecnico dettagliato del progetto.

---

## v3.19.0 — 8 dicembre 2026 — Viaggi conclusi congelati, lista della spesa affidabile, sicurezza, backup completo

Versione di revisione generale: nessuna schermata nuova, ma molte cose
che non funzionavano come dovevano ora funzionano, e l'app è molto più
veloce. Lo schema del database viene aggiornato da solo al primo avvio
(con una copia di sicurezza automatica prima di farlo).

### Da sapere quando aggiorni

- **Potresti dover rifare l'accesso una volta.** Succede solo se nel
  tuo `.env` la `SECRET_KEY` era rimasta al valore di esempio: l'app ora
  rifiuta quel valore (è pubblico) e ne genera uno suo.
- **Le password nuove devono avere almeno 8 caratteri.** Quelle già in
  uso continuano a funzionare.
- **I viaggi già conclusi vengono congelati** alla prima apertura
  dell'app (vedi sotto): da quel momento restano com'erano.
- **"Esci" svuota le pagine salvate per l'uso offline** su quel
  dispositivo: al prossimo accesso basta riaprirle (o ripremere
  "Prepara per l'uso offline").

### Nuovo: i viaggi conclusi restano com'erano

Dal giorno dopo il ritorno, la lista di un viaggio viene congelata:

- gli oggetti che aggiungi al catalogo non ci entrano più (prima
  comparivano anche nei viaggi di mesi fa, come "da preparare");
- se rinomini un oggetto, ne cambi il peso o la categoria, o lo elimini
  dal catalogo, nel viaggio concluso resta quello di allora — nome,
  peso, categoria, modelli portati;
- lo stesso vale per le valigie: eliminare una valigia che hai usato in
  un viaggio concluso la toglie dal tuo elenco, non dalla storia di quel
  viaggio.

Un viaggio concluso è in sola lettura per quantità e valigie (restano
attive lista della spesa e note). Per riaprirlo, sposta la data di
ritorno a oggi o più avanti.

Vale anche per il Calendario: in un viaggio concluso mostra cosa avevi
assegnato a ciascun giorno, con i nomi di allora, e non si modifica più
(i luoghi sì). Il dettaglio di una valigia mostra il contenuto di allora.

### Corretto: la lista della spesa

- **"Da comprare" non cambia più da solo.** Segnavi 3 pezzi da comprare,
  ne mettevi 1 in valigia e sulla lista ne restava 1; riportando la
  valigia a 0 la voce spariva del tutto.
- **"Acquistato" funziona anche sulle voci degli altri.** Chi partecipa
  al viaggio può spuntare un acquisto fatto per un'altra persona (prima
  il pulsante rispondeva "Non hai accesso a questo oggetto").
- **I pallini rossi mostrano sempre lo stesso numero.** Quello del menu
  e quello della scheda cambiavano valore pochi secondi dopo l'apertura
  della pagina.
- **Togliere una condivisione non lascia più oggetti "fantasma".** La
  lista di quella persona resta conservata (la ritrova se ricondividi il
  viaggio), ma non compare più nella tua lista della spesa, nei
  conteggi e nel peso delle valigie condivise.

### Corretto: modifiche fatte offline che andavano perse

- Una pagina rimasta aperta più di un'ora rifiutava ogni salvataggio
  ("Risposta del server non valida"): il caso normale per l'app sul
  telefono, e certo per le pagine consultate in volo.
- Al ritorno della connessione le modifiche in coda venivano eliminate
  anche quando il server le rifiutava, e l'app annunciava comunque
  "sincronizzate". Ora una modifica esce dalla coda solo se è stata
  davvero salvata; se serve rifare l'accesso resta lì e te lo dice.
- Offline le icone non comparivano (venivano scaricate ogni volta da un
  sito esterno): ora fanno parte dell'app.

### Corretto: altro

- **Tocchi rapidi su + e −**: potevano salvare un numero diverso da
  quello mostrato, e ogni tocco faceva ricalcolare tutto il viaggio.
  Ora parte un solo salvataggio, con l'ultimo valore.
- **Copertina**: una ricerca che non trovava nulla cancellava la foto
  caricata a mano. E mete come "Rio de Janeiro" o "Grand Canyon"
  venivano cercate come "Rio d" e "Gr".
- **Categorie**: creare o rinominare una categoria con un nome già usato
  portava alla pagina "Qualcosa è andato storto"; si poteva anche
  salvarne una senza nome.
- **Valigie predefinite** tolte da un viaggio non vengono più riaggiunte
  alla riapertura.

### Sicurezza

- Le foto degli oggetti erano visibili a qualunque utente cambiando un
  numero nell'indirizzo: ora solo al proprietario e a chi condivide un
  viaggio con lui.
- Il link di accesso non può più rimandare a un altro sito dopo il
  login, e un indirizzo costruito ad arte non può più far eseguire
  codice dalla pagina di modifica di un modello.
- Blocco temporaneo dopo 5 tentativi di accesso falliti; la nuova
  password deve essere diversa dalla precedente.
- "Esci" richiede un clic vero (non basta più aprire un indirizzo).
- Flask, Werkzeug e python-dotenv aggiornati a versioni senza
  vulnerabilità note; `.env` e la cartella dati non finiscono più dentro
  l'immagine Docker.

### Backup

- **Il backup ora è davvero completo**: un file `.zip` con database,
  foto degli oggetti, copertine caricate e catalogo di base
  personalizzato (prima foto e copertine restavano fuori). Il ripristino
  accetta sia lo `.zip` sia i vecchi `.db`.
- **Backup programmati**: nuovo comando `flask backup`. Il `cp` del file
  del database suggerito finora nel README poteva produrre copie
  incomplete o illeggibili: se lo usi in un cron, sostituiscilo (vedi
  README, "Backup automatici periodici").
- Copia di sicurezza automatica del database prima di ogni
  aggiornamento che ne modifica la struttura.

### Velocità

Con un centinaio di oggetti e 8 viaggi: la Home passa da circa 2.000
interrogazioni al database a 76, l'elenco viaggi da 2.000 a 73, un
viaggio da 480 a 27, ogni tocco su + / − da 350 a 25.

Vedi `CONTEXT.md`, sezione 4.55, per i dettagli tecnici completi.
