/**
 * dashboard.js
 * ============
 * Interazioni "al volo" del workspace di un viaggio:
 *   - steppers di quantità per valigia, stepper "obiettivo", stepper
 *     "quante ne mancano da comprare" — tutti "robusti": una risposta
 *     del server superata da una più recente viene ignorata, e un
 *     salvataggio fallito ripristina l'ultimo valore confermato invece
 *     di lasciare sullo schermo un numero che in realtà non è stato
 *     salvato (bug reale corretto in questa versione, vedi CHANGELOG)
 *   - stato (colore della riga) interamente automatico, in base
 *     all'obiettivo e alla somma nelle valigie — niente più check manuale
 *   - avviso quando la somma nelle valigie supera l'obiettivo
 *   - lista della spesa aggiornata all'istante, senza ricaricare la pagina
 *   - switch per nascondere gli oggetti già "in valigia" (verdi)
 *   - riordino trascinabile degli oggetti dentro ciascuna categoria
 *   - schede principali Valigia / Lista della spesa (client-side)
 *   - sotto-schede per categoria dentro il pannello Valigia
 *   - apertura del pannello di dettaglio di un oggetto
 *
 * Tutte le chiamate di scrittura passano da window.apiFetch (app.js), che
 * aggiunge automaticamente il token CSRF e non lascia mai un fallimento
 * di rete passare inosservato.
 */

function updateHeaderStats(stats) {
  if (!stats) return;
  const set = (sel, value) => {
    document.querySelectorAll(sel).forEach((el) => (el.textContent = value));
  };
  set("[data-stat=conservati]", stats.conservati);
  set("[data-stat=da_indossare]", stats.da_indossare);
  set("[data-stat=da_comprare]", stats.da_comprare);
  set("[data-stat=da_preparare]", stats.da_preparare);
  set("[data-stat=totale]", stats.totale);
  set("[data-stat=percentuale]", stats.percentuale_pronta + "%");

  const bar = document.querySelector("[data-progress-fill]");
  if (bar) bar.style.width = stats.percentuale_pronta + "%";

  (stats.luggages || []).forEach((lug) => {
    document
      .querySelectorAll(`[data-packed-luggage="${lug.trip_luggage_id}"]`)
      .forEach((el) => (el.textContent = lug.packed_qty));
    document
      .querySelectorAll(`[data-weight-luggage="${lug.trip_luggage_id}"]`)
      .forEach((el) => (el.textContent = (lug.total_weight_grams / 1000).toFixed(2).replace(".", ",") + " kg"));
  });

  // I due pallini rossi "da comprare". I numeri arrivano GIÀ contati dal
  // server con la stessa regola usata al caricamento della pagina (vedi
  // utils.py::shopping_badge_counts):
  //   spesa_totale  -> menu in alto: tutti i viaggi, tutti i collaboratori
  //   spesa_viaggio -> scheda "Lista della spesa" di QUESTO viaggio
  // Bug reale corretto: entrambi venivano sovrascritti con
  // stats.da_comprare ("i MIEI oggetti da comprare in questo viaggio"),
  // quindi dopo pochi secondi mostravano un numero diverso da quello
  // con cui la pagina si era caricata.
  const setBadge = (selector, value) => {
    // Tutti, non il primo: il contatore della spesa compare sia nel menu
    // in alto sia nella barra in basso dei telefoni (v3.25.0).
    if (value === undefined || value === null) return;
    document.querySelectorAll(selector).forEach((badge) => {
      if (value > 0) {
        badge.textContent = value;
        badge.style.display = "inline-flex";
      } else {
        badge.style.display = "none";
      }
    });
  };
  setBadge("[data-nav-shopping-badge]", stats.spesa_totale);
  setBadge("[data-main-tab-shopping-badge]", stats.spesa_viaggio);
}

/** Applica alla riga lo stato/etichetta/avviso restituiti dal server dopo un salvataggio. */
function applyRowUpdate(row, payload) {
  if (!row) return;
  row.dataset.status = payload.status;
  row.dataset.overflow = payload.is_overflowing ? "true" : "false";
  if (payload.indossato_qty !== undefined) {
    row.dataset.worn = payload.indossato_qty > 0 ? "true" : "false";
  }
  const label = row.querySelector("[data-status-label]");
  if (label) label.textContent = payload.status_label;

  const missingStepper = row.querySelector(".missing-stepper");
  if (missingStepper) {
    missingStepper.dataset.active = payload.missing_qty > 0 ? "true" : "false";
    const input = missingStepper.querySelector("input");
    if (input) input.value = payload.missing_qty;
  }

  // Lo stato/quantità di QUESTA riga sono appena cambiati (potrebbe
  // essere appena diventata "conservato", "da comprare", ecc.): se un
  // filtro attivo (pillola di stato, toggle "nascondi già in
  // valigia/non necessari"...) dipende da questo, va rivalutato SUBITO
  // — non aspettare la prossima interazione con quel filtro. Chiama la
  // stessa funzione unificata di dashboard.js (vedi applyItemFilters):
  // ricalcola anche la visibilità dei pannelli-categoria, cosa che il
  // vecchio applyHideCompletedToRow per-riga non faceva nemmeno.
  if (typeof applyItemFilters === "function") applyItemFilters();
}

/**
 * Inizializza un gruppo di stepper (+/- e campo numerico) protetto da:
 *  - UNA richiesta alla volta per stepper, sempre con l'ULTIMO valore:
 *    tocchi rapidi su +/- vengono raggruppati (si aspetta un attimo che
 *    l'utente finisca) e, se una richiesta è ancora in viaggio, la
 *    successiva parte solo quando quella è tornata. Così il server non
 *    può mai ricevere "7" prima di "6" e salvare il numero sbagliato, e
 *    dieci tocchi non diventano dieci salvataggi (ognuno dei quali
 *    ricalcola tutte le statistiche del viaggio);
 *  - ripristino automatico dell'ultimo valore CONFERMATO dal server in
 *    caso di errore, così un salvataggio fallito non lascia mai un
 *    numero sullo schermo che in realtà non è stato salvato;
 *  - notifica visibile (toast) se un salvataggio non riesce.
 */
function initRobustStepper(container, { url, buildBody, onSuccess, min = 0, max = 999 }) {
  const input = container.querySelector("input");
  if (!input) return;

  const TAP_PAUSE_MS = 250;
  let confirmedValue = input.value;
  let inFlight = false;
  let queuedValue; // undefined = niente in attesa
  let tapTimer = null;

  const send = (value) => {
    if (inFlight) {
      queuedValue = value; // sostituisce un eventuale valore più vecchio ancora in attesa
      return;
    }
    inFlight = true;
    apiFetch(url, {
      method: "POST",
      body: JSON.stringify(buildBody(value)),
    }).then((payload) => {
      inFlight = false;
      const hasNewer = queuedValue !== undefined;

      if (!payload.ok) {
        if (!hasNewer) {
          input.value = confirmedValue;
          showToast(payload.error || "Salvataggio non riuscito: riprova.");
        }
      } else if (payload.queued) {
        // Offline: il valore scritto resta (non si annulla), ma non
        // conosciamo ancora il vero stato calcolato dal server (colore,
        // statistiche, avvisi) — resta "in sospeso" finché non
        // sincronizza (vedi offline.js).
        confirmedValue = value;
        container.classList.add("is-pending-sync");
      } else {
        container.classList.remove("is-pending-sync");
        if (hasNewer) {
          // L'utente ha già scritto un valore più recente: si prende
          // nota di cosa il server ha salvato, senza riscrivere il campo.
          confirmedValue = value;
        } else {
          const result = onSuccess(payload, value);
          confirmedValue = result === undefined ? value : result;
        }
      }

      if (hasNewer) {
        const next = queuedValue;
        queuedValue = undefined;
        send(next);
      }
    });
  };

  const clamp = (raw) => Math.max(min, Math.min(max, Number(raw || 0)));

  container.querySelectorAll("button[data-step]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const next = clamp(Number(input.value || 0) + Number(btn.dataset.step));
      input.value = next;
      clearTimeout(tapTimer);
      tapTimer = setTimeout(() => {
        tapTimer = null;
        send(next);
      }, TAP_PAUSE_MS);
    });
  });

  input.addEventListener("change", () => {
    const next = clamp(input.value);
    input.value = next;
    clearTimeout(tapTimer);
    tapTimer = null;
    send(next);
  });

  // Se si lascia la pagina nel mezzo della breve attesa dopo un tocco,
  // il valore parte subito invece di andare perso.
  window.addEventListener("pagehide", () => {
    if (tapTimer === null) return;
    clearTimeout(tapTimer);
    tapTimer = null;
    send(clamp(input.value));
  });
}

/** Applica/rimuove l'avviso "valigia sbagliata" su uno specifico stepper,
    creando o togliendo l'icona al volo (nessun reload della pagina). */
function applyMismatchWarning(stepper, isMismatched, message) {
  stepper.classList.toggle("has-mismatch", isMismatched);
  const baseTitle = stepper.dataset.baseTitle ?? stepper.title;
  stepper.dataset.baseTitle = baseTitle;

  let flag = stepper.querySelector(".mismatch-flag");
  if (isMismatched) {
    stepper.title = message ? `${baseTitle} — attenzione: ${message}` : baseTitle;
    if (!flag) {
      flag = document.createElement("i");
      flag.setAttribute("data-lucide", "alert-triangle");
      flag.className = "icon mismatch-flag";
      stepper.appendChild(flag);
      if (window.lucide) window.lucide.createIcons();
    }
  } else {
    stepper.title = baseTitle;
    if (flag) flag.remove();
  }
  const row = stepper.closest(".item-row");
  if (row) row.dataset.mismatch = row.querySelector(".qty-stepper.has-mismatch") ? "true" : "false";
}

function initQuantitySteppers() {
  // ":not(.qty-stepper--variant-luggage)" è FONDAMENTALE: quello stepper
  // condivide la stessa classe base "qty-stepper" e lo stesso attributo
  // "data-trip-luggage-id" di questo selettore — senza l'esclusione,
  // ENTRAMBI i gestori si attaccavano agli stessi pulsanti +/-: uno
  // apriva correttamente la finestra di scelta modello, l'altro (questo)
  // chiamava IN PARALLELO l'endpoint sbagliato (/api/quantita, pensato
  // per oggetti SENZA modelli), aggiornando il numero mostrato senza
  // toccare i modelli veri (bug reale segnalato: "il conteggio si
  // aggiorna ma i modelli restano al numero originario").
  document.querySelectorAll(".qty-stepper[data-trip-luggage-id]:not(.qty-stepper--variant-luggage)").forEach((stepper) => {
    const tripItemId = stepper.dataset.tripItemId;
    const tripLuggageId = stepper.dataset.tripLuggageId;
    const row = stepper.closest(".item-row");

    initRobustStepper(stepper, {
      url: "/api/quantita",
      buildBody: (value) => ({
        trip_item_id: Number(tripItemId),
        trip_luggage_id: Number(tripLuggageId),
        quantity: Number(value),
      }),
      onSuccess: (payload, value) => {
        applyRowUpdate(row, payload);
        updateHeaderStats(payload.stats);
        const isMismatched = !!(payload.mismatches && payload.mismatches[tripLuggageId]);
        applyMismatchWarning(stepper, isMismatched, payload.mismatch_message);
        return payload.quantities[tripLuggageId] ?? value;
      },
    });
  });
}

/** Steppers per MODELLO specifico (oggetti con Item.has_variants, es. camicie/pantaloni di taglio diverso). */
function initTargetStepper() {
  document.querySelectorAll(".qty-stepper--target").forEach((stepper) => {
    const tripItemId = stepper.dataset.tripItemId;
    const row = stepper.closest(".item-row");

    initRobustStepper(stepper, {
      url: "/api/obiettivo",
      buildBody: (value) => ({ trip_item_id: Number(tripItemId), target_qty: value === "" ? null : Number(value) }),
      onSuccess: (payload) => {
        applyRowUpdate(row, payload);
        updateHeaderStats(payload.stats);
        return payload.target_qty ?? "";
      },
    });
  });
}

function initMissingStepper() {
  document.querySelectorAll(".missing-stepper").forEach((stepper) => {
    const tripItemId = stepper.dataset.tripItemId;
    const row = stepper.closest(".item-row");

    initRobustStepper(stepper, {
      url: "/api/mancante",
      buildBody: (value) => ({ trip_item_id: Number(tripItemId), missing_qty: Number(value) }),
      onSuccess: (payload, value) => {
        applyRowUpdate(row, payload);
        updateHeaderStats(payload.stats);
        refreshShoppingPanel();
        return payload.missing_qty ?? value;
      },
    });
  });
}

/** Stepper "indosso direttamente" — quante unità, non un semplice sì/no
    (non si possono indossare 13 paia di boxer contemporaneamente). */
function initWornStepper() {
  document.querySelectorAll(".qty-stepper--worn").forEach((stepper) => {
    const tripItemId = stepper.dataset.tripItemId;
    const row = stepper.closest(".item-row");

    initRobustStepper(stepper, {
      url: "/api/indossato",
      buildBody: (value) => ({ trip_item_id: Number(tripItemId), quantity: Number(value) }),
      onSuccess: (payload, value) => {
        applyRowUpdate(row, payload);
        updateHeaderStats(payload.stats);
        return payload.indossato_qty ?? value;
      },
    });
  });
}

/** Simboli delle valigie per le righe del viaggio (vedi
    data-luggage-symbols in workspace.html): ogni utente sceglie il suo
    per tipologia, quindi non possono essere già nel foglio dei disegni.
    Si costruiscono qui, una volta sola, dalla libreria Lucide (più le
    icone "lab"), e tutti i contatori li richiamano con <use>. */
function initLuggageSymbols() {
  const holder = document.querySelector("[data-luggage-symbols]");
  const sprite = document.getElementById("i-target")?.parentNode;
  if (!holder || !sprite || !window.lucide) return;
  let names = [];
  try { names = JSON.parse(holder.dataset.luggageSymbols || "[]"); } catch (_) { return; }
  const NS = "http://www.w3.org/2000/svg";
  const pascal = (name) => String(name).split(/[-_\s]+/).map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join("");
  const lab = window.LUCIDE_LAB_ICONS || {};
  names.forEach((name) => {
    const id = `i-lug-${name}`;
    if (document.getElementById(id)) return;
    const node = window.lucide.icons[pascal(name)] || lab[pascal(name)] || window.lucide.icons.Briefcase;
    if (!node) return;
    const symbol = document.createElementNS(NS, "symbol");
    symbol.setAttribute("id", id);
    symbol.setAttribute("viewBox", "0 0 24 24");
    node.forEach(([tag, attrs]) => {
      const el = document.createElementNS(NS, tag);
      Object.entries(attrs || {}).forEach(([k, v]) => { if (k !== "key") el.setAttribute(k, v); });
      symbol.appendChild(el);
    });
    sprite.appendChild(symbol);
  });
}

/** Il segnale accanto al carrello: al tocco dice a cosa si riferisce
    (prima c'era solo un title, che sul telefono non compare mai). Copre
    i due avvisi della riga: oltre l'obiettivo e valigia diversa da
    quella prevista (sul telefono il triangolino sul contatore non c'è:
    copriva il +; la casella resta colorata d'ambra). */
function initWarningExplain() {
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-overflow-explain]");
    if (!btn) return;
    const row = btn.closest(".item-row");
    if (!row) return;
    const num = (input) => Number(input && input.value) || 0;
    const parts = [];
    if (row.dataset.overflow === "true") {
      const target = num(row.querySelector(".qty-stepper--target input"));
      const packed = Array.from(row.querySelectorAll(".qty-groups .qty-stepper:not(.qty-stepper--target) input"))
        .reduce((sum, input) => sum + num(input), 0);
      parts.push(`tra valigie e indosso ne hai ${packed}, l'obiettivo è ${target}`);
    }
    row.querySelectorAll(".qty-stepper.has-mismatch").forEach((stepper) => {
      const title = stepper.title || "";
      const label = stepper.querySelector(".qty-label")?.textContent.trim() || "una valigia";
      const reason = title.includes("attenzione: ") ? title.split("attenzione: ").pop().replace(`${row.dataset.itemName} `, "") : "";
      parts.push(`è in ${label}, ma ${reason || "la valigia prevista è un'altra"}`);
    });
    if (!parts.length) return;
    if (window.showToast) window.showToast(`${row.dataset.itemName}: ${parts.join("; ")}.`, "info");
  });
}

/** Sul telefono le righe "Non necessario" mostrano solo il nome (vedi
    .row-expand-btn in style.css). "Imposta" apre i contatori di quella
    riga e li lascia aperti: se si chiudessero quando l'obiettivo torna
    a zero, i pulsanti sparirebbero sotto il dito. */
function initRowExpand() {
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-row-expand]");
    if (!btn) return;
    const row = btn.closest(".item-row");
    if (!row) return;
    const open = row.classList.toggle("is-open");
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    btn.textContent = open ? "Chiudi" : "Imposta";
  });
}

function initDetailPanel() {
  const overlay = document.querySelector("[data-detail-overlay]");
  const panel = document.querySelector("[data-detail-panel]");
  const inner = document.querySelector("[data-detail-panel-inner]");
  if (!overlay || !panel || !inner) return;

  const tripId = panel.dataset.tripId;

  const closePanel = () => {
    overlay.classList.remove("open");
    panel.classList.remove("open");
  };

  overlay.addEventListener("click", closePanel);
  panel.addEventListener("click", (e) => {
    if (e.target.closest("[data-detail-close]")) closePanel();
  });

  // [data-luggage-detail-trigger] ha role="button"/tabindex: Invio e
  // Spazio devono attivarlo come un vero pulsante da tastiera.
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const trigger = e.target.closest("[data-luggage-detail-trigger]");
    if (!trigger) return;
    e.preventDefault();
    trigger.click();
  });

  document.addEventListener("click", (e) => {
    const luggageTrigger = e.target.closest("[data-luggage-detail-trigger]");
    if (luggageTrigger) {
      const tripLuggageId = luggageTrigger.dataset.tripLuggageId;
      inner.innerHTML = '<p class="text-muted">Caricamento…</p>';
      overlay.classList.add("open");
      panel.classList.add("open");

      fetch(`/viaggi/${tripId}/valigia/${tripLuggageId}/dettaglio`)
        .then((res) => (res.ok ? res.text() : Promise.reject()))
        .then((html) => {
          inner.innerHTML = html;
          if (window.lucide) window.lucide.createIcons();
        })
        .catch(() => {
          inner.innerHTML = '<p class="text-muted">Non è stato possibile caricare i dettagli. Riprova.</p>';
        });
      return;
    }

    const btn = e.target.closest(".info-btn, .item-name-btn");
    if (!btn) return;
    const row = btn.closest(".item-row");
    if (!row) return;
    const tripItemId = row.dataset.tripItemId;
    inner.innerHTML = '<p class="text-muted">Caricamento…</p>';
    overlay.classList.add("open");
    panel.classList.add("open");

    fetch(`/viaggi/${tripId}/dettaglio/${tripItemId}`)
      .then((res) => (res.ok ? res.text() : Promise.reject()))
      .then(fillPanel)
      .catch(() => {
        inner.innerHTML = '<p class="text-muted">Non è stato possibile caricare i dettagli. Riprova.</p>';
      });
  });

  function fillPanel(html) {
    inner.innerHTML = html;
    if (window.lucide) window.lucide.createIcons();
    if (window.initItemEditor) window.initItemEditor(inner);
  }

  // "Salva" del pannello (v3.32.0): nota del viaggio, chi compra e tutto
  // l'oggetto (campi, modelli, foto) in una sola richiesta. Il token di
  // sicurezza viaggia nell'intestazione (apiFetch), non nel modulo: se
  // la pagina è aperta da tanto quello del modulo è scaduto, e il
  // rinnovo automatico di apiFetch aggiorna solo l'intestazione.
  inner.addEventListener("submit", (e) => {
    const form = e.target.closest("[data-panel-item-form]");
    if (!form) return;
    e.preventDefault();
    const button = form.querySelector("[data-panel-save]");
    if (button) { button.disabled = true; button.textContent = "Salvataggio…"; }
    const data = new FormData(form);
    data.delete("csrf_token");
    apiFetch(form.action, { method: "POST", body: data }).then((payload) => {
      if (payload && payload.ok) {
        // La riga può cambiare in tutto (nome, foto, categoria, modelli
        // al posto delle quantità): si ricarica la lista, che torna nello
        // stesso punto (initWorkspaceScrollRestore) e mostra "salvato".
        closePanel();
        window.location.reload();
        return;
      }
      if (payload && payload.html) {
        fillPanel(payload.html);
        inner.querySelector(".form-errors")?.scrollIntoView({ block: "center" });
      } else if (button) {
        button.disabled = false;
        button.textContent = "Salva";
      }
      showToast((payload && payload.error) || "Salvataggio non riuscito: riprova.");
    });
  });
}

/** Schede principali Valigia / Lista della spesa, senza ricaricare la pagina. */
function initMainTabs() {
  const tabsWrap = document.querySelector("[data-main-tabs]");
  if (!tabsWrap) return;

  const buttons = tabsWrap.querySelectorAll("[data-main-tab-btn]");
  const panels = document.querySelectorAll("[data-main-tab-panel]");

  const activate = (name) => {
    buttons.forEach((b) => b.classList.toggle("active", b.dataset.mainTabBtn === name));
    panels.forEach((p) => p.classList.toggle("is-hidden", p.dataset.mainTabPanel !== name));
  };

  buttons.forEach((btn) => {
    btn.addEventListener("click", () => {
      activate(btn.dataset.mainTabBtn);
      history.replaceState(null, "", btn.dataset.mainTabBtn === "spesa" ? "#spesa" : " ");
    });
  });

  if (window.location.hash === "#spesa") activate("spesa");
}

/** Sotto-schede per categoria dentro il pannello Valigia. */
function initCategoryTabs() {
  const tabsWrap = document.querySelector("[data-category-tabs]");
  if (!tabsWrap) return;

  const buttons = tabsWrap.querySelectorAll("[data-category-tab]");
  const panels = document.querySelectorAll("[data-category-panel]");

  // "Tutti" è la scheda attiva di default al caricamento della pagina.
  const initialActive = tabsWrap.querySelector(".category-tab.active");
  document.body.dataset.viewingAllCategories =
    initialActive && initialActive.dataset.categoryTab === "all" ? "true" : "false";

  buttons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = btn.dataset.categoryTab;
      buttons.forEach((b) => b.classList.toggle("active", b === btn));
      panels.forEach((p) => p.classList.toggle("is-hidden", id !== "all" && p.dataset.categoryPanel !== id));
      // Il nome della categoria sopra ogni tabella si vede solo quando
      // sono visibili PIÙ categorie insieme ("Tutti"): con una sola
      // categoria attiva sarebbe ridondante (la scheda lo dice già).
      document.body.dataset.viewingAllCategories = id === "all" ? "true" : "false";
    });
  });
}

/* =============================================================================
   Lista della spesa: aggiornamento live (senza ricaricare la pagina)
   ============================================================================= */
function refreshShoppingPanel() {
  const tabsWrap = document.querySelector("[data-main-tabs]");
  const list = document.querySelector("[data-shopping-panel-list]");
  const tripId = tabsWrap ? tabsWrap.dataset.tripId : null;
  if (!list || !tripId) return;

  fetch(`/viaggi/${tripId}/spesa-frammento`)
    .then((res) => (res.ok ? res.text() : Promise.reject()))
    .then((html) => {
      list.innerHTML = html;
      if (window.lucide) window.lucide.createIcons();
      applyShoppingSearchFilter(); // riapplica un'eventuale ricerca già in corso
    })
    .catch(() => {
      // Un mancato aggiornamento del frammento non è critico: alla
      // prossima apertura della scheda i dati saranno comunque corretti
      // (il server è sempre la fonte di verità).
    });
}

/** Ricerca client-side, come nel pannello Valigia: filtra le righe della
    lista della spesa per nome, senza bisogno del server. */
function applyShoppingSearchFilter() {
  const input = document.querySelector("[data-shopping-search]");
  const list = document.querySelector("[data-shopping-panel-list]");
  if (!input || !list) return;
  const query = input.value.trim().toLowerCase();

  list.querySelectorAll(".shopping-row").forEach((row) => {
    const name = (row.querySelector(".name")?.textContent || "").toLowerCase();
    row.classList.toggle("is-hidden-by-search", query !== "" && !name.includes(query));
  });

  // Nasconde anche il gruppo per acquirente se, dopo il filtro, non ha più righe visibili.
  list.querySelectorAll(".category-section").forEach((section) => {
    const hasVisible = Array.from(section.querySelectorAll(".shopping-row")).some(
      (row) => !row.classList.contains("is-hidden-by-search")
    );
    section.classList.toggle("is-hidden-by-search", !hasVisible);
  });
}

/* =============================================================================
   Filtri della lista "Valigia" nel workspace di un viaggio — TUTTI
   client-side e si COMBINANO tra loro (una riga è visibile solo se
   soddisfa ognuno dei filtri attivi): ricerca testuale, pillole di
   stato (In valigia/Da comprare/Da preparare/Non necessario), pillole
   di tipologia valigia (Cabina/Stiva/Zaino), e gli switch "Nascondi
   già in valigia"/"Nascondi non necessari". Prima le pillole di stato
   erano link a pagina intera — un giro completo al server ad ogni
   click (bug reale segnalato: "devono precaricarsi senza aggiornare
   tutta la pagina") — ed ogni filtro toggleava la propria classe CSS
   in modo indipendente, ricalcolando la visibilità dei pannelli
   categoria solo in base a SE STESSO. Un'unica funzione valuta ora
   tutti i filtri insieme, per riga: se in futuro se ne aggiunge un
   altro, va solo inserito un controllo qui dentro — non serve toccare
   gli altri, né duplicare il ricalcolo dei pannelli-categoria.
   ============================================================================= */
function isItemRowVisible(row) {
  const search = document.querySelector("[data-item-search]");
  const query = search ? search.value.trim().toLowerCase() : "";
  if (query !== "" && !(row.dataset.itemName || "").toLowerCase().includes(query)) return false;

  const activeStatusBtn = document.querySelector("[data-status-pills] .status-pill.is-active");
  const statusFilter = activeStatusBtn ? activeStatusBtn.dataset.statusFilter : "";
  if (statusFilter && row.dataset.status !== statusFilter) return false;

  const activeLuggageBtn = document.querySelector("[data-luggage-type-pills] .status-pill.is-active");
  const luggageFilter = activeLuggageBtn ? activeLuggageBtn.dataset.luggageTypeFilter : "";
  if (luggageFilter) {
    const types = (row.dataset.luggageTypes || "").split(",").filter(Boolean);
    if (!types.includes(luggageFilter)) return false;
  }

  const hideCompleted = document.querySelector("[data-hide-completed]");
  if (hideCompleted && hideCompleted.checked && row.dataset.status === "conservato") return false;
  const hideUnnecessary = document.querySelector("[data-hide-unnecessary]");
  if (hideUnnecessary && hideUnnecessary.checked && row.dataset.status === "non_necessario") return false;

  return true;
}

function applyItemFilters() {
  const list = document.querySelector("[data-item-search], [data-status-pills]");
  if (!list && !document.querySelector(".item-list")) return;

  document.querySelectorAll(".item-list .item-row").forEach((row) => {
    row.classList.toggle("is-filtered-out", !isItemRowVisible(row));
  });

  document.querySelectorAll(".category-panel").forEach((panel) => {
    const hasVisible = Array.from(panel.querySelectorAll(".item-row")).some(
      (row) => !row.classList.contains("is-filtered-out")
    );
    panel.classList.toggle("is-hidden-by-filters", !hasVisible);
  });

  // Se la ricerca testuale trova qualcosa fuori dalla categoria
  // attualmente selezionata, passa automaticamente a "Tutti" — non
  // deve succedere per gli altri filtri (stato/valigia), che
  // l'utente sceglie deliberatamente, senza aspettarsi un cambio di
  // scheda a sorpresa.
  const search = document.querySelector("[data-item-search]");
  if (search && search.value.trim() !== "") {
    const tuttiBtn = document.querySelector('[data-category-tab="all"]');
    if (tuttiBtn && !tuttiBtn.classList.contains("active")) tuttiBtn.click();
  }

  updateFiltersCount();
}

/* =============================================================================
   Pannello "Filtri" del viaggio (v3.26.0)
   =============================================================================
   Stato, tipologia di valigia e i due interruttori stanno dietro un
   pulsante: da telefono occupavano quasi una schermata prima del primo
   oggetto. Aperto di partenza sugli schermi larghi, chiuso sui telefoni;
   il numero sul pulsante dice quanti filtri sono attivi anche a pannello
   chiuso (altrimenti oggetti "spariti" senza un motivo visibile). La
   ricerca testuale non conta: è sempre in vista.
   ============================================================================= */
function activeFiltersCount() {
  let n = 0;
  const status = document.querySelector("[data-status-pills] .status-pill.is-active");
  if (status && status.dataset.statusFilter) n += 1;
  const luggage = document.querySelector("[data-luggage-type-pills] .status-pill.is-active");
  if (luggage && luggage.dataset.luggageTypeFilter) n += 1;
  document.querySelectorAll("[data-hide-completed], [data-hide-unnecessary]").forEach((t) => {
    if (t.checked) n += 1;
  });
  return n;
}

function updateFiltersCount() {
  const badge = document.querySelector("[data-filters-count]");
  if (!badge) return;
  const n = activeFiltersCount();
  badge.textContent = n > 0 ? String(n) : "";
  badge.style.display = n > 0 ? "inline-flex" : "none";
  const reset = document.querySelector("[data-filters-reset]");
  if (reset) reset.style.display = n > 0 ? "" : "none";
}

function initFiltersPanel() {
  const panel = document.querySelector("[data-filters-panel]");
  const toggle = document.querySelector("[data-filters-toggle]");
  if (!panel || !toggle) return;

  const setOpen = (open) => {
    panel.hidden = !open;
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
  };
  setOpen(window.matchMedia("(min-width: 861px)").matches);
  toggle.addEventListener("click", () => setOpen(panel.hidden));

  const reset = panel.querySelector("[data-filters-reset]");
  if (reset) {
    reset.addEventListener("click", () => {
      document.querySelector('[data-status-pills] [data-status-filter=""]')?.click();
      document.querySelector('[data-luggage-type-pills] [data-luggage-type-filter=""]')?.click();
      document.querySelectorAll("[data-hide-completed], [data-hide-unnecessary]").forEach((t) => {
        if (t.checked) {
          t.checked = false;
          t.dispatchEvent(new Event("change", { bubbles: true }));
        }
      });
    });
  }
  updateFiltersCount();
}

/* =============================================================================
   Il viaggio si riapre com'era (v3.26.0)
   =============================================================================
   Aprendo un oggetto nel catalogo e tornando al viaggio, la pagina si
   ricaricava con categoria "Tutti" e filtri azzerati: la posizione di
   scorrimento salvata (initWorkspaceScrollRestore) puntava allora a
   un'altra riga, perché la lista sotto era diversa. Ora categoria,
   filtri e ricerca vengono ricordati per quel viaggio, in questa scheda
   del browser, e rimessi PRIMA che lo scorrimento venga ripristinato
   (quello avviene al frame successivo, vedi requestAnimationFrame lì).
   La scheda Lista/Spesa non si ricorda: decide l'indirizzo (#spesa).
   ============================================================================= */
function initWorkspaceViewState() {
  const marker = document.querySelector("[data-main-tabs]");
  if (!marker || !marker.dataset.tripId || !document.querySelector("[data-filters-panel]")) return;
  const key = `valigia-view-trip-${marker.dataset.tripId}`;

  const read = () => {
    const activeCat = document.querySelector("[data-category-tabs] .category-tab.active");
    const status = document.querySelector("[data-status-pills] .status-pill.is-active");
    const luggage = document.querySelector("[data-luggage-type-pills] .status-pill.is-active");
    const search = document.querySelector("[data-item-search]");
    return {
      cat: activeCat ? activeCat.dataset.categoryTab : "all",
      status: status ? status.dataset.statusFilter : "",
      luggage: luggage ? luggage.dataset.luggageTypeFilter : "",
      hideCompleted: !!document.querySelector("[data-hide-completed]")?.checked,
      hideUnnecessary: !!document.querySelector("[data-hide-unnecessary]")?.checked,
      search: search ? search.value : "",
    };
  };

  // localStorage e non sessionStorage (v3.27.0): vedi initWorkspaceScrollRestore.
  const saved = readWorkspaceMemory(key);
  if (saved) {
    const clickIfPresent = (selector) => {
      const el = document.querySelector(selector);
      if (el) el.click();
    };
    if (saved.status) clickIfPresent(`[data-status-pills] [data-status-filter="${CSS.escape(saved.status)}"]`);
    if (saved.luggage) clickIfPresent(`[data-luggage-type-pills] [data-luggage-type-filter="${CSS.escape(saved.luggage)}"]`);
    [["[data-hide-completed]", saved.hideCompleted], ["[data-hide-unnecessary]", saved.hideUnnecessary]].forEach(([sel, on]) => {
      const t = document.querySelector(sel);
      if (t && on && !t.checked) {
        t.checked = true;
        t.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
    const search = document.querySelector("[data-item-search]");
    if (search && saved.search && !search.value) {
      search.value = saved.search;
      search.dispatchEvent(new Event("input", { bubbles: true }));
    }
    if (saved.cat && saved.cat !== "all" && !(search && search.value.trim())) {
      clickIfPresent(`[data-category-tabs] [data-category-tab="${CSS.escape(String(saved.cat))}"]`);
    }
  }

  onWorkspaceLeave(() => saveWorkspaceMemory(key, read()));
}

/* =============================================================================
   Schermo sempre acceso mentre si fa la valigia (v3.27.0)
   =============================================================================
   Dal menu ⋯ del viaggio. Con lo schermo acceso iOS non mette l'app in
   pausa e non la chiude: la pagina resta viva, aggiornata e ferma dove
   la si era lasciata. La scelta si ricorda sul telefono e vale solo
   sulla pagina di un viaggio aperta davanti agli occhi (il sistema
   rilascia il blocco quando si cambia app, e qui lo si richiede al
   ritorno). Per la batteria: dopo 30 minuti senza tocchi lo schermo può
   di nuovo spegnersi; un tocco lo tiene acceso per altri 30.
   Il pulsante resta nascosto sui browser che non lo permettono.
   ============================================================================= */
function initWakeLock() {
  const btn = document.querySelector("[data-wake-lock-toggle]");
  if (!btn || !("wakeLock" in navigator)) return;
  const KEY = "valigia-schermo-acceso";
  const IDLE_MS = 30 * 60 * 1000;
  const label = btn.querySelector("[data-wake-lock-label]");
  const indicator = document.querySelector("[data-wake-lock-indicator]");
  let lock = null;
  let pending = false;
  let lastTouch = Date.now();

  const wanted = () => localStorage.getItem(KEY) === "1";
  const render = () => {
    if (label) label.textContent = wanted() ? "Lascia spegnere lo schermo" : "Tieni lo schermo acceso";
    if (indicator) indicator.style.display = lock ? "" : "none";
  };
  const acquire = () => {
    if (!wanted() || lock || pending || document.visibilityState !== "visible") return;
    if (Date.now() - lastTouch > IDLE_MS) return;
    pending = true;
    navigator.wakeLock.request("screen")
      .then((l) => {
        lock = l;
        l.addEventListener("release", () => {
          if (lock === l) lock = null;
          render();
        });
        render();
      })
      .catch(() => {})
      .finally(() => { pending = false; });
  };
  const release = () => {
    const l = lock;
    lock = null;
    if (l) l.release().catch(() => {});
    render();
  };

  btn.style.display = "";
  btn.addEventListener("click", () => {
    lastTouch = Date.now();
    if (wanted()) {
      localStorage.removeItem(KEY);
      release();
      if (window.showToast) window.showToast("Lo schermo può di nuovo spegnersi.", "success");
    } else {
      localStorage.setItem(KEY, "1");
      acquire();
      if (window.showToast) window.showToast("Lo schermo resta acceso finché sei su questo viaggio.", "success");
    }
    render();
  });

  const touched = () => {
    lastTouch = Date.now();
    acquire();
  };
  ["touchstart", "click", "keydown"].forEach((ev) => document.addEventListener(ev, touched, { passive: true }));
  window.addEventListener("scroll", touched, { passive: true });
  document.addEventListener("visibilitychange", acquire);
  setInterval(() => {
    if (lock && Date.now() - lastTouch > IDLE_MS) release();
  }, 60000);
  render();
  acquire();
}

/** Un solo gruppo di pillole "single-select" (stato oppure tipologia
    valigia): click su una le rende tutte non attive tranne quella
    cliccata, poi riapplica i filtri. */
function initPillGroup(containerSelector, pillSelector) {
  const container = document.querySelector(containerSelector);
  if (!container) return;
  container.querySelectorAll(pillSelector).forEach((btn) => {
    btn.addEventListener("click", () => {
      container.querySelectorAll(".status-pill").forEach((b) => b.classList.remove("is-active"));
      btn.classList.add("is-active");
      applyItemFilters();
    });
  });
}

function initItemFilters() {
  const search = document.querySelector("[data-item-search]");
  if (search) search.addEventListener("input", applyItemFilters);

  initPillGroup("[data-status-pills]", "[data-status-filter]");
  initPillGroup("[data-luggage-type-pills]", "[data-luggage-type-filter]");

  document.querySelectorAll("[data-hide-completed], [data-hide-unnecessary]").forEach((toggle) => {
    toggle.addEventListener("change", applyItemFilters);
  });

  applyItemFilters();
}

function initShoppingSearch() {
  const input = document.querySelector("[data-shopping-search]");
  if (!input) return;
  input.addEventListener("input", applyShoppingSearchFilter);
}

/** Pulsante "Acquistato" e riassegnazione dentro il pannello Lista della
    spesa: delega sul contenitore, così sopravvive ai refresh del frammento. */
function initShoppingPanelActions() {
  const panel = document.querySelector('[data-main-tab-panel="spesa"]');
  if (!panel) return;

  panel.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-mark-purchased]");
    if (!btn) return;
    const tripItemId = Number(btn.dataset.markPurchased);
    btn.disabled = true;

    // /api/acquistato (non /api/mancante): "Acquistato" vale anche per le
    // voci degli ALTRI collaboratori del viaggio — chi compra una cosa
    // per un'altra persona deve poterla spuntare.
    apiFetch("/api/acquistato", {
      method: "POST",
      body: JSON.stringify({ trip_item_id: tripItemId }),
    }).then((payload) => {
      btn.disabled = false;
      if (!payload.ok) {
        showToast(payload.error || "Operazione non riuscita: riprova.");
        return;
      }
      if (payload.queued) {
        // Offline: verrà inviato al ritorno della connessione (vedi offline.js).
        const shoppingRow = btn.closest(".shopping-row");
        if (shoppingRow) shoppingRow.classList.add("is-pending-sync");
        btn.disabled = true;
        return;
      }
      updateHeaderStats(payload.stats);
      // La riga nel pannello Valigia esiste solo se la voce è MIA.
      const row = document.querySelector(`.item-row[data-trip-item-id="${tripItemId}"]`);
      if (row && payload.is_mine) applyRowUpdate(row, payload);
      refreshShoppingPanel();
    });
  });

  panel.addEventListener("change", (e) => {
    const select = e.target.closest("[data-reassign-buyer]");
    if (!select) return;
    apiFetch("/api/assegna-acquisto", {
      method: "POST",
      body: JSON.stringify({
        trip_item_id: Number(select.dataset.reassignBuyer),
        assigned_buyer_id: select.value || null,
      }),
    }).then((payload) => {
      if (!payload.ok) {
        showToast(payload.error || "Riassegnazione non riuscita: riprova.");
        return;
      }
      refreshShoppingPanel();
    });
  });
}

/* =============================================================================
   Riordino trascinabile degli oggetti dentro una categoria (Pointer Events:
   stessa API per mouse, touch e penna, funziona anche su iOS/iPadOS).
   Spostare in un'ALTRA categoria resta possibile solo dal Catalogo.
   ============================================================================= */
/**
 * Riordino generico per trascinamento (tocco/mouse), usato da:
 * - lista oggetti nel workspace di un viaggio (righe .item-row)
 * - tabella oggetti del catalogo (righe <tr>)
 * - liste di riordino nelle impostazioni (righe <li>)
 * Un'unica implementazione condivisa invece di una per ciascun
 * contesto: stessa sensazione al tocco ovunque nell'app, un solo
 * punto da correggere se serve un aggiustamento in futuro.
 *
 * @param {string} containerSelector - contenitori (es. ".item-list[data-reorderable]")
 * @param {string} rowSelector - selettore delle righe trascinabili DENTRO il contenitore
 * @param {string} handleSelector - selettore della maniglia di trascinamento DENTRO ogni riga
 * @param {(rows: Element[]) => void} onDrop - richiamata a rilascio avvenuto, con le righe nel NUOVO ordine
 */
function initDragReorder(containerSelector, rowSelector, handleSelector, onDrop) {
  document.querySelectorAll(containerSelector).forEach((container) => {
    let dragRow = null;
    let placeholder = null;
    let pointerId = null;
    let grabOffset = 0;    // distanza tra il dito e il bordo alto della riga
    let lastY = 0;         // ultima posizione del dito (coordinate della finestra)
    let scrollFrame = null;

    const rowsInOrder = () => Array.from(container.querySelectorAll(rowSelector));

    const makePlaceholder = (row) => {
      const el = document.createElement(row.tagName);
      el.className = "drag-reorder-placeholder";
      el.style.height = `${row.offsetHeight}px`;
      if (row.tagName === "TR") {
        const td = document.createElement("td");
        td.colSpan = row.children.length;
        el.appendChild(td);
      }
      return el;
    };

    /**
     * Mette la riga sotto il dito e il segnaposto al punto giusto.
     *
     * La posizione si ricalcola ogni volta dalla riga REALE (dov'è
     * adesso, meno lo spostamento già applicato), non dal punto di
     * presa: con lo scorrimento automatico la pagina si muove mentre il
     * dito sta fermo, e con il segnaposto che passa sopra la riga anche
     * la riga stessa scende. In entrambi i casi uno spostamento
     * calcolato una volta sola la faceva restare lontano dal dito
     * (già prima: "lo vedo molto sotto al mouse").
     */
    const placeAt = (clientY) => {
      const target = rowsInOrder().find((row) => {
        if (row === dragRow) return false;
        const box = row.getBoundingClientRect();
        return clientY < box.top + box.height / 2;
      });
      if (target) {
        if (placeholder.nextElementSibling !== target) container.insertBefore(placeholder, target);
      } else if (container.lastElementChild !== placeholder) {
        container.appendChild(placeholder);
      }

      // Dopo il segnaposto: spostandolo sopra la riga, la riga scende.
      const current = Number(dragRow.dataset.dragShift || 0);
      const naturalTop = dragRow.getBoundingClientRect().top - current;
      // Dentro la lista: fuori verrebbe tagliata dal suo riquadro e il
      // dito trascinerebbe una riga invisibile.
      const box = container.getBoundingClientRect();
      const wanted = Math.min(Math.max(clientY - grabOffset, box.top), box.bottom - dragRow.offsetHeight);
      const shift = wanted - naturalTop;
      dragRow.dataset.dragShift = String(shift);
      dragRow.style.transform = `translateY(${shift}px)`;
    };

    /**
     * Scorrimento automatico: con il dito vicino al bordo alto o basso
     * dello schermo la pagina scorre da sola, più veloce quanto più ci
     * si avvicina al bordo. Senza, per spostare un oggetto di molte
     * posizioni bisognava lasciarlo, scorrere e riprenderlo più volte.
     */
    const EDGE = 90;          // px dal bordo in cui parte lo scorrimento
    const MAX_SPEED = 900;    // px al secondo, con il dito sul bordo
    const viewport = () => {
      const vv = window.visualViewport;
      return vv ? { top: vv.offsetTop, bottom: vv.offsetTop + vv.height } : { top: 0, bottom: window.innerHeight };
    };
    // Direzione e forza (da -1 a 1): più ci si avvicina al bordo, più forte.
    const edgePull = () => {
      const { top, bottom } = viewport();
      const strength = (d) => Math.min(1, Math.max(0, (EDGE - d) / EDGE)) ** 2;
      const box = container.getBoundingClientRect();
      // Non oltre la lista: lì la riga uscirebbe dal suo riquadro e
      // sparirebbe, e non c'è comunque un posto dove lasciarla.
      if (lastY - top < EDGE) return box.top < top + EDGE / 2 ? -strength(lastY - top) : 0;
      if (bottom - lastY < EDGE) return box.bottom > bottom - EDGE / 2 ? strength(bottom - lastY) : 0;
      return 0;
    };
    let lastFrame = 0;
    const autoScroll = (now) => {
      scrollFrame = null;
      if (dragRow === null) return;
      const pull = edgePull();
      if (pull === 0) return;
      // A tempo, non a fotogrammi: su uno schermo a 120 Hz andrebbe al doppio.
      const dt = lastFrame ? Math.min(50, now - lastFrame) : 16;
      lastFrame = now;
      const before = window.scrollY;
      window.scrollBy(0, Math.sign(pull) * Math.max(1, Math.round(Math.abs(pull) * MAX_SPEED * dt / 1000)));
      if (window.scrollY !== before) placeAt(lastY);
      scrollFrame = requestAnimationFrame(autoScroll);
    };
    const startAutoScroll = () => {
      if (scrollFrame !== null || edgePull() === 0) return;
      lastFrame = 0;
      scrollFrame = requestAnimationFrame(autoScroll);
    };
    const stopAutoScroll = () => {
      if (scrollFrame !== null) cancelAnimationFrame(scrollFrame);
      scrollFrame = null;
    };

    const onPointerMove = (e) => {
      if (dragRow === null || e.pointerId !== pointerId) return;
      e.preventDefault();
      lastY = e.clientY;
      placeAt(lastY);
      startAutoScroll();
    };

    const onPointerUp = (e) => {
      if (dragRow === null || e.pointerId !== pointerId) return;
      document.removeEventListener("pointermove", onPointerMove);
      document.removeEventListener("pointerup", onPointerUp);
      document.removeEventListener("pointercancel", onPointerUp);
      stopAutoScroll();
      document.body.classList.remove("is-reordering");

      container.insertBefore(dragRow, placeholder);
      placeholder.remove();
      dragRow.classList.remove("is-dragging");
      dragRow.style.transform = "";
      dragRow.style.width = "";
      delete dragRow.dataset.dragShift;

      const finishedRows = rowsInOrder();
      dragRow = null;
      pointerId = null;
      onDrop(finishedRows);
    };

    container.querySelectorAll(handleSelector).forEach((handle) => {
      // Su iOS la selezione del testo e il menu "Copia" partono dal
      // touchstart, non dal pointerdown: fermarli qui (passive: false,
      // altrimenti preventDefault viene ignorato).
      handle.addEventListener("touchstart", (e) => { if (e.cancelable) e.preventDefault(); }, { passive: false });
      handle.addEventListener("pointerdown", (e) => {
        const row = handle.closest(rowSelector);
        if (!row) return;
        e.preventDefault();

        dragRow = row;
        pointerId = e.pointerId;
        grabOffset = e.clientY - row.getBoundingClientRect().top;
        document.body.classList.add("is-reordering");
        if (window.getSelection) window.getSelection().removeAllRanges();
        lastY = e.clientY;
        row.dataset.dragShift = "0";

        placeholder = makePlaceholder(row);
        row.after(placeholder);

        row.style.width = `${row.offsetWidth}px`;
        row.classList.add("is-dragging");

        document.addEventListener("pointermove", onPointerMove, { passive: false });
        document.addEventListener("pointerup", onPointerUp);
        document.addEventListener("pointercancel", onPointerUp);
      });
    });
  });
}

/**
 * Finestra di scelta del modello per gli oggetti con Item.has_variants:
 * lo stepper per valigia (identico nell'aspetto a un oggetto normale)
 * non incrementa direttamente al clic su +/- — apre questa finestra,
 * dove si sceglie ESPLICITAMENTE quale modello si sta aggiungendo o
 * togliendo. Senza questo passaggio, il peso di un modello non
 * risultava MAI legato a una valigia specifica (bug reale segnalato:
 * "il peso della valigia non cambia aggiungendo oggetti con modelli").
 */
function initVariantModal() {
  const overlay = document.querySelector("[data-variant-modal-overlay]");
  if (!overlay) return;
  const titleEl = overlay.querySelector("[data-variant-modal-title]");
  const subtitleEl = overlay.querySelector("[data-variant-modal-subtitle]");
  const listEl = overlay.querySelector("[data-variant-modal-list]");
  let currentStepper = null;

  // Guardia di sequenza per TUTTO l'oggetto (non solo per singolo
  // modello): modificare due modelli diversi molto vicini nel tempo fa
  // partire due richieste separate, che possono tornare in ordine
  // diverso — senza questo controllo, la risposta più VECCHIA poteva
  // sovrascrivere per ultima lo stato generale dell'oggetto (colore,
  // avviso "oltre l'obiettivo") con dati ormai superati (bug reale
  // segnalato: l'avviso restava acceso anche dopo essere tornati nel
  // range consentito). Una per trip_item_id, condivisa da tutte le
  // righe/valigie di quello stesso oggetto.
  const itemSeq = new Map();
  function nextItemSeq(tripItemId) {
    const n = (itemSeq.get(tripItemId) || 0) + 1;
    itemSeq.set(tripItemId, n);
    return n;
  }
  function isLatestItemSeq(tripItemId, mySeq) {
    return itemSeq.get(tripItemId) === mySeq;
  }

  const closeModal = () => {
    overlay.style.display = "none";
    currentStepper = null;
  };
  overlay.querySelectorAll("[data-variant-modal-close]").forEach((btn) => btn.addEventListener("click", closeModal));
  overlay.addEventListener("click", (e) => { if (e.target === overlay) closeModal(); });

  /**
   * Una riga = un modello, per LA VALIGIA che era aperta nel momento in
   * cui la finestra è stata mostrata. `stepperRef`, `tripItemId` e
   * `tripLuggageId` sono catturati QUI (parametri fissi della riga),
   * non riletti da `currentStepper` dentro la risposta del server: se
   * nel frattempo la finestra viene chiusa e riaperta per un'ALTRA
   * valigia, `currentStepper` cambia, ma una risposta arrivata in
   * ritardo per QUESTA riga deve continuare ad aggiornare la valigia a
   * cui si riferiva DAVVERO — altrimenti un salvataggio in corso su
   * "Cabina" poteva ritrovarsi applicato a "Stiva" se nel frattempo si
   * era passati all'altra finestra (bug reale segnalato: valori
   * comparivano senza che l'utente li avesse scelti).
   */
  function buildRow(v, stepperRef, tripItemId, tripLuggageId) {
    const row = document.createElement("div");
    row.className = "variant-modal-row";

    const info = document.createElement("div");
    info.className = "variant-modal-row-info";

    // Miniatura del modello, se ne ha una caricata — stesso pattern di
    // `.item-photo-thumb` già usato per l'oggetto (catalogo, workspace):
    // stessa classe, stesso overlay di zoom (delega eventi in app.js su
    // [data-photo-zoom-trigger]), niente di nuovo da agganciare qui.
    // Prima di questa correzione l'anteprima semplicemente non compariva
    // MAI in questa finestra, perché `v` non portava alcuna informazione
    // sulla foto (bug reale segnalato: zoom assente per gli oggetti coi
    // modelli, funzionante solo per gli oggetti semplici).
    if (v.has_photo && v.photo_url) {
      const thumb = document.createElement("div");
      thumb.className = "item-photo-thumb";
      const img = document.createElement("img");
      // Nel riquadro la miniatura; l'originale solo quando si ingrandisce
      // (vedi initPhotoZoom in app.js e app/thumbnails.py).
      img.src = v.photo_thumb_url || v.photo_url;
      img.dataset.fullSrc = v.photo_url;
      img.loading = "lazy";
      img.alt = `Foto di ${v.description}`;
      img.setAttribute("data-photo-zoom-trigger", "");
      thumb.appendChild(img);
      info.appendChild(thumb);
    }

    const text = document.createElement("div");
    const strong = document.createElement("strong");
    strong.textContent = v.description;
    const span = document.createElement("span");
    text.appendChild(strong);
    text.appendChild(span);
    info.appendChild(text);

    const stepper = document.createElement("div");
    stepper.className = "qty-stepper";
    const minusBtn = document.createElement("button");
    minusBtn.type = "button"; minusBtn.textContent = "−"; minusBtn.setAttribute("aria-label", "Diminuisci");
    const input = document.createElement("input");
    input.type = "number"; input.inputMode = "numeric"; input.min = "0"; input.readOnly = true; input.tabIndex = -1;
    input.value = String(v.qty_here);
    const plusBtn = document.createElement("button");
    plusBtn.type = "button"; plusBtn.textContent = "+"; plusBtn.setAttribute("aria-label", "Aumenta");
    stepper.appendChild(minusBtn);
    stepper.appendChild(input);
    stepper.appendChild(plusBtn);

    row.appendChild(info);
    row.appendChild(stepper);

    // "Quante ne puoi mettere QUI" dipende da quante sono già nelle
    // ALTRE valigie (v.qty_elsewhere) — si ricalcola SEMPRE con la
    // risposta del server dopo ogni salvataggio, mai lasciato "vecchio".
    function refreshLabel() {
      const maxHere = Math.max(0, v.owned_qty - v.qty_elsewhere);
      const pesoLabel = v.weight_grams ? `${v.weight_grams} g · ` : "";
      const altrove = v.qty_elsewhere > 0 ? ` (${v.qty_elsewhere} già in un'altra valigia)` : "";
      span.textContent = `${pesoLabel}possiedi ${v.owned_qty} in totale${altrove} · qui al massimo ${maxHere}`;
      minusBtn.disabled = Number(input.value) <= 0;
      plusBtn.disabled = Number(input.value) >= maxHere;
      return maxHere;
    }
    let maxHere = refreshLabel();

    // Un contatore PER RIGA: se due richieste per QUESTA stessa riga
    // sono in volo insieme (clic ripetuti veloci) e tornano in ordine
    // diverso da come sono partite, solo la risposta della richiesta
    // PIÙ RECENTE viene applicata — le altre vengono scartate in
    // silenzio (bug reale corretto: uno stato finale incoerente dopo
    // clic multipli ravvicinati).
    let requestSeq = 0;
    let pending = false;

    const send = (value) => {
      value = Math.max(0, Math.min(maxHere, value));
      if (value === Number(input.value) && !pending) return;
      input.value = String(value);
      minusBtn.disabled = true;
      plusBtn.disabled = true;

      const mySeq = ++requestSeq;
      const myItemSeq = nextItemSeq(tripItemId);
      pending = true;

      apiFetch("/api/variante", {
        method: "POST",
        body: JSON.stringify({
          trip_item_id: Number(tripItemId),
          item_variant_id: v.id,
          trip_luggage_id: Number(tripLuggageId),
          quantity: value,
        }),
      }).then((payload) => {
        if (mySeq !== requestSeq) return; // superata da un clic più recente sulla STESSA riga
        pending = false;

        if (!payload || typeof payload !== "object" || !payload.ok) {
          showToast((payload && payload.error) || "Errore di comunicazione con il server: riprova.");
          // Il valore mostrato torna a riflettere l'ultimo dato certo
          // (quanto risulta già confermato altrove, cioè v.qty_here).
          input.value = String(v.qty_here);
          refreshLabel();
          return;
        }
        if (!payload.variant_quantities) {
          showToast("Risposta incompleta dal server: ricarica la pagina per essere sicuro che tutto sia allineato.");
          return;
        }

        v.qty_here = value;

        // Il TOTALE per questo modello, in TUTTE le valigie, secondo il
        // server: da qui si ricava "qui al massimo" per QUESTA riga.
        const freshByLuggage = payload.variant_quantities[v.id] || {};
        const freshTotal = Object.values(freshByLuggage).reduce((a, b) => a + b, 0);
        v.qty_elsewhere = freshTotal - value;
        maxHere = refreshLabel();

        // Lo stato GENERALE dell'oggetto (colore, avviso "oltre
        // l'obiettivo", statistiche) si applica SOLO se questa è
        // ancora la risposta più recente per l'INTERO oggetto — non
        // solo per questa riga — altrimenti una risposta più vecchia
        // per un ALTRO modello potrebbe sovrascrivere per ultima uno
        // stato nel frattempo già aggiornato correttamente.
        if (isLatestItemSeq(tripItemId, myItemSeq)) {
          const itemRow = stepperRef.closest(".item-row");
          if (itemRow) applyRowUpdate(itemRow, payload);
          updateHeaderStats(payload.stats);

          const totals = payload.variant_luggage_totals || {};
          const mainInput = stepperRef.querySelector("input");
          if (mainInput) mainInput.value = totals[tripLuggageId] ?? 0;
        }

        // Propaga il nuovo totale a TUTTI gli stepper di questo stesso
        // oggetto — INCLUSO quello appena usato (stepperRef): il suo
        // "dataset.variants" andava aggiornato anche per SÉ STESSO,
        // non solo per gli altri, altrimenti riaprire la finestra per
        // la STESSA valigia rileggeva ancora i dati del primo
        // caricamento della pagina, mai aggiornati — un salvataggio
        // sembrava "non prendere mai" (bug reale segnalato: azzerare
        // tutto e riaprire la finestra mostrava sempre i numeri
        // vecchi). Così ogni riapertura, per QUALUNQUE valigia, parte
        // sempre dal dato più fresco noto.
        document.querySelectorAll(
          `.qty-stepper--variant-luggage[data-trip-item-id="${tripItemId}"]`
        ).forEach((sibling) => {
          try {
            const siblingVariants = JSON.parse(sibling.dataset.variants || "[]");
            const siblingLuggageId = sibling.dataset.tripLuggageId;
            const match = siblingVariants.find((sv) => sv.id === v.id);
            if (match) {
              match.qty_here = freshByLuggage[siblingLuggageId] || 0;
              match.qty_elsewhere = freshTotal - match.qty_here;
              sibling.dataset.variants = JSON.stringify(siblingVariants);
            }
          } catch (e) {
            /* ignorato: si riallinea comunque al prossimo caricamento pagina */
          }
        });
      }).catch(() => {
        if (mySeq !== requestSeq) return;
        pending = false;
        showToast("Errore di comunicazione con il server: controlla la connessione e riprova.");
        input.value = String(v.qty_here);
        refreshLabel();
      });
    };

    minusBtn.addEventListener("click", () => send(Number(input.value || 0) - 1));
    plusBtn.addEventListener("click", () => send(Number(input.value || 0) + 1));

    return row;
  }

  function renderList(variants, stepperRef, tripItemId, tripLuggageId) {
    listEl.innerHTML = "";
    if (!variants.length) {
      const empty = document.createElement("p");
      empty.className = "text-muted text-sm";
      empty.textContent = "Nessun modello definito per questo oggetto: aggiungine uno dalla pagina del catalogo.";
      listEl.appendChild(empty);
      return;
    }
    variants.forEach((v) => listEl.appendChild(buildRow(v, stepperRef, tripItemId, tripLuggageId)));
  }

  document.querySelectorAll(".variant-modal-trigger").forEach((btn) => {
    btn.addEventListener("click", () => {
      const stepper = btn.closest(".qty-stepper--variant-luggage");
      if (!stepper) return;
      currentStepper = stepper;
      const tripItemId = stepper.dataset.tripItemId;
      const tripLuggageId = stepper.dataset.tripLuggageId;
      titleEl.textContent = stepper.dataset.itemName || "";
      subtitleEl.textContent = `In "${stepper.dataset.luggageName || ""}" — scegli quale modello aggiungere o togliere`;
      let variants = [];
      try {
        variants = JSON.parse(stepper.dataset.variants || "[]");
      } catch (e) {
        variants = [];
      }
      renderList(variants, stepper, tripItemId, tripLuggageId);
      overlay.style.display = "flex";
    });
  });
}

/**
 * Trascinamento a mano della larghezza delle colonne (solo vista
 * testo — con le icone le colonne sono già strette per definizione,
 * regolarle non avrebbe senso). Ogni intestazione resizabile ha un
 * "col-resize-handle" sul proprio bordo destro: trascinarlo sposta
 * larghezza SOLO tra la colonna corrente e quella immediatamente a
 * destra (come un foglio di calcolo), mai le altre — così il totale
 * resta sempre 100% senza dover ricalcolare tutto ad ogni trascinamento.
 * Il risultato si salva da solo al rilascio, per tabella, e resta
 * come default finché non lo si ritocca di nuovo.
 */
/**
 * Spunta "includi nel catalogo pubblico esportabile" — presente nelle
 * tabelle di Oggetti, Categorie e Valigie, sempre con lo stesso
 * comportamento (un'unica funzione, non una per pagina).
 */
function initPublicToggles() {
  document.querySelectorAll("[data-public-toggle]").forEach((checkbox) => {
    checkbox.addEventListener("change", () => {
      const tipo = checkbox.dataset.tipo;
      const id = Number(checkbox.dataset.id);
      const isPublic = checkbox.checked;
      checkbox.disabled = true;
      apiFetch("/api/pubblico", {
        method: "POST",
        body: JSON.stringify({ tipo, id, is_public: isPublic }),
      }).then((payload) => {
        checkbox.disabled = false;
        if (!payload || !payload.ok) {
          checkbox.checked = !isPublic; // torna indietro se non salvato
          showToast((payload && payload.error) || "Non salvato: riprova.");
        }
      }).catch(() => {
        checkbox.disabled = false;
        checkbox.checked = !isPublic;
        showToast("Errore di comunicazione con il server: controlla la connessione e riprova.");
      });
    });
  });
}

/**
 * Attiva/disattiva la "modalità modifica tabella": i separatori tra le
 * colonne (normalmente invisibili — brutti da vedere sempre, come
 * segnalato) compaiono SOLO mentre questa modalità è attiva, tramite
 * una classe sul <body> che il CSS usa per mostrarli. Resta attiva
 * finché l'utente non preme ESPLICITAMENTE "Fine modifica" — un
 * singolo trascinamento NON la chiude da solo (bug reale corretto:
 * prima si usciva in automatico dopo ogni trascinamento, impedendo di
 * regolare più colonne una dopo l'altra senza riattivarla ogni volta).
 */
function initColumnEditToggle() {
  document.querySelectorAll("[data-column-edit-toggle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (document.body.classList.contains("editing-table-columns")) {
        exitColumnEditMode();
        return;
      }
      document.body.classList.add("editing-table-columns");
      document.querySelectorAll("[data-column-edit-toggle]").forEach((b) => {
        b.classList.add("is-active");
        b.innerHTML = '<i data-lucide="check" class="icon"></i> Fine modifica';
      });
      if (window.lucide) window.lucide.createIcons();
    });
  });
}

function exitColumnEditMode() {
  document.body.classList.remove("editing-table-columns");
  document.querySelectorAll("[data-column-edit-toggle]").forEach((btn) => {
    btn.classList.remove("is-active");
    btn.innerHTML = '<i data-lucide="columns-3" class="icon"></i> Modifica tabella';
  });
  if (window.lucide) window.lucide.createIcons();
}

/**
 * Trascinamento a mano della larghezza delle colonne (solo vista
 * testo — con le icone le colonne sono già strette per definizione,
 * regolarle non avrebbe senso). Ogni intestazione resizabile ha un
 * "col-resize-handle" sul proprio bordo destro: trascinarlo sposta
 * larghezza SOLO tra la colonna corrente e quella immediatamente a
 * destra (come un foglio di calcolo), mai le altre — così il totale
 * resta sempre 100% senza dover ricalcolare tutto ad ogni trascinamento.
 * Il risultato si salva da solo al rilascio, per tabella, e resta
 * come default finché non lo si ritocca di nuovo.
 *
 * IMPORTANTE: la geometria si legge e si scrive SEMPRE sulle <th>
 * (mai su <col>/<colgroup>) — un elemento <col> non è renderizzato
 * come un riquadro normale e `getBoundingClientRect()` su di esso
 * torna quasi sempre {width:0} in ogni browser comune. Un tentativo
 * precedente basato su <colgroup> calcolava quindi percentuali vicine
 * a zero ad OGNI trascinamento (mai un caso limite: sempre), il
 * server le rifiutava (fuori dal range 4%-90%) e nulla veniva mai
 * salvato — bug reale segnalato ("non salva un cazzo", "si prende
 * solo un click e mostra l'errore"). Con `table-layout:fixed`,
 * impostare la larghezza sulle <th> della PRIMA riga basta a
 * controllare tutta la colonna, in ogni riga della tabella.
 *
 * Una pagina come Catalogo → Oggetti mostra UNA tabella per categoria,
 * ma tutte condividono la STESSA chiave ("catalog-items") e quindi le
 * STESSE larghezze salvate: trascinare in UNA di queste applica ORA
 * subito il risultato anche a TUTTE LE ALTRE tabelle con la stessa
 * chiave, in pagina — non solo a quella su cui si è trascinato
 * (bug reale segnalato: "la modifica dev'essere valida per tutte le
 * categorie e applicata subito", prima serviva ricaricare la pagina).
 */
function initColumnResize() {
  document.querySelectorAll("table[data-resizable-table]").forEach((table) => {
    const wrapper = table.closest("[data-column-style]");
    // Con le icone attive non si trascina nulla: le maniglie restano
    // presenti nel markup ma inerti (nessun listener), per semplicità.
    if (wrapper && wrapper.dataset.columnStyle === "icons") return;

    const tableKey = table.dataset.resizableTable;
    // Non tutte le tabelle hanno una prima colonna "di servizio" NON
    // regolabile (nel catalogo è il trascina-riordina, larghezza fissa
    // 30px) — quante colonne INIZIALI saltare, prima di quella salvata,
    // si legge da questo attributo (0 = tutte regolabili, come le
    // Valigie; 1 = la prima esclusa, come il Catalogo).
    const resizeStartIndex = Number(table.dataset.resizeStartIndex || 0);
    const headerRow = table.querySelector("thead tr");
    if (!headerRow) return;
    const ths = Array.from(headerRow.children);

    const pctWidth = (el) => {
      const rect = el.getBoundingClientRect();
      const tableWidthPx = table.getBoundingClientRect().width;
      return tableWidthPx > 0 ? (rect.width / tableWidthPx) * 100 : 0;
    };

    table.querySelectorAll(".col-resize-handle").forEach((handle) => {
      const colIndex = Number(handle.dataset.colIndex);
      const currentTh = ths[colIndex];
      const nextTh = ths[colIndex + 1];
      if (!currentTh || !nextTh) return;

      let startX = 0;
      let startCurrentPct = 0;
      let startNextPct = 0;
      let dragging = false;

      handle.addEventListener("pointerdown", (e) => {
        // Punto di partenza SEMPRE dalla larghezza REALE renderizzata
        // in questo momento (che sia il default CSS o una larghezza
        // già salvata in precedenza) — mai da un valore "presunto".
        startCurrentPct = pctWidth(currentTh);
        startNextPct = pctWidth(nextTh);
        startX = e.clientX;
        dragging = true;
        handle.setPointerCapture(e.pointerId);
        handle.classList.add("is-resizing");
        e.preventDefault();
      });

      handle.addEventListener("pointermove", (e) => {
        if (!dragging || !handle.hasPointerCapture(e.pointerId)) return;
        const tableWidthPx = table.getBoundingClientRect().width;
        if (tableWidthPx <= 0) return;
        const deltaPct = ((e.clientX - startX) / tableWidthPx) * 100;
        const minPct = 4;
        let newCurrent = startCurrentPct + deltaPct;
        let newNext = startNextPct - deltaPct;
        if (newCurrent < minPct) { newNext -= (minPct - newCurrent); newCurrent = minPct; }
        if (newNext < minPct) { newCurrent -= (minPct - newNext); newNext = minPct; }
        currentTh.style.width = newCurrent + "%";
        nextTh.style.width = newNext + "%";
      });

      const finishDrag = (e) => {
        if (!dragging || !handle.hasPointerCapture(e.pointerId)) return;
        dragging = false;
        handle.releasePointerCapture(e.pointerId);
        handle.classList.remove("is-resizing");

        // Tutte le colonne resizabili (mai la prima, il trascina-riordina,
        // che resta fissa) vanno salvate insieme: sono le <th> da
        // ths[1] in poi, lette ORA dalla loro larghezza REALE renderizzata
        // (che sia stata appena cambiata o no, dato che il trascinamento
        // sposta sempre e solo DUE colonne, mai tutte).
        const widths = ths.slice(resizeStartIndex).map((th) => pctWidth(th));
        apiFetch("/api/colonne-larghezza", {
          method: "POST",
          body: JSON.stringify({ table: tableKey, widths }),
        }).then((payload) => {
          if (!payload || !payload.ok) {
            showToast((payload && payload.error) || "Larghezza non salvata: riprova.");
            return;
          }
          // Applica SUBITO lo stesso risultato a tutte le ALTRE tabelle
          // con la stessa chiave (es. le altre categorie di Catalogo →
          // Oggetti), senza dover ricaricare la pagina.
          document.querySelectorAll(`table[data-resizable-table="${tableKey}"]`).forEach((otherTable) => {
            if (otherTable === table) return;
            const otherHeaderRow = otherTable.querySelector("thead tr");
            if (!otherHeaderRow) return;
            const otherThs = Array.from(otherHeaderRow.children).slice(resizeStartIndex);
            otherThs.forEach((th, i) => {
              if (widths[i] !== undefined) th.style.width = widths[i] + "%";
            });
          });
          // NIENTE uscita automatica dalla modalità modifica qui: resta
          // attiva finché l'utente non preme "Fine modifica" di persona
          // (bug reale corretto: prima un singolo trascinamento chiudeva
          // subito la modalità, impedendo di regolare più colonne di
          // fila senza doverla riattivare ogni volta).
        }).catch(() => {
          showToast("Larghezza non salvata: controlla la connessione e riprova.");
        });
      };
      handle.addEventListener("pointerup", finishDrag);
      handle.addEventListener("pointercancel", finishDrag);
    });
  });
}

function initItemReordering() {
  initDragReorder(".item-list[data-reorderable]", ".item-row", ".drag-handle", (rows) => {
    const orderedTripItemIds = rows.map((row) => Number(row.dataset.tripItemId));
    apiFetch("/api/riordina-oggetti-viaggio", {
      method: "POST",
      body: JSON.stringify({ trip_item_ids: orderedTripItemIds }),
    }).then((payload) => {
      if (!payload.ok) showToast(payload.error || "Riordino non salvato: riprova.");
    });
  });
}

/**
 * Aggiorna periodicamente SOLO le statistiche (quantità/peso per
 * valigia) del workspace: serve soprattutto per le valigie CONDIVISE,
 * il cui contenuto può cambiare per mano di un altro collaboratore
 * senza che il proprio browser abbia modo di saperlo altrimenti. Si
 * ferma quando la scheda non è visibile, per non consumare risorse
 * inutilmente in background.
 */
function initLiveStatsPolling() {
  const tabsWrap = document.querySelector("[data-main-tabs]");
  const tripId = tabsWrap ? tabsWrap.dataset.tripId : null;
  if (!tripId) return;

  const POLL_MS = 8000;

  const poll = () => {
    if (document.visibilityState !== "visible") return;
    fetch(`/viaggi/${tripId}/stats-live`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : Promise.reject()))
      .then((payload) => {
        if (payload.ok) updateHeaderStats(payload.stats);
      })
      .catch(() => {});
  };

  // Esposta globalmente: dopo una sincronizzazione riuscita delle
  // modifiche fatte offline (vedi offline.js), i numeri mostrati vanno
  // aggiornati subito con quelli reali del server, non solo al prossimo
  // giro di polling.
  window.refreshLiveStats = poll;

  setInterval(poll, POLL_MS);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") poll(); // aggiorna subito al ritorno sulla scheda
  });
}

/*
 * Memoria del workspace di un viaggio (posizione, categoria, filtri):
 * in localStorage, valida 12 ore. Nata per "Torna al viaggio" da un
 * oggetto del catalogo (pagina intera, il workspace si ricarica da capo);
 * dalla v3.27.0 sopravvive anche alla chiusura dell'app da parte di iOS.
 */
const WORKSPACE_MEMORY_MS = 12 * 3600 * 1000;

/** Legge da localStorage un valore salvato con saveWorkspaceMemory, se non più vecchio di 12 ore. */
function readWorkspaceMemory(key) {
  try {
    const saved = JSON.parse(localStorage.getItem(key) || "null");
    if (saved && typeof saved.t === "number" && Date.now() - saved.t < WORKSPACE_MEMORY_MS) return saved;
  } catch (e) { /* valore rovinato: si riparte puliti */ }
  return null;
}

function saveWorkspaceMemory(key, data) {
  try {
    localStorage.setItem(key, JSON.stringify(Object.assign({ t: Date.now() }, data)));
  } catch (e) { /* memoria piena o non disponibile */ }
}

/** Ogni momento in cui la pagina potrebbe sparire senza preavviso (v3.27.0). */
function onWorkspaceLeave(save) {
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") save();
  });
  window.addEventListener("pagehide", save);
  window.addEventListener("beforeunload", save);
}

/**
 * Il viaggio riparte dal punto in cui lo si era lasciato. Prima (fino
 * alla v3.26) la posizione si salvava solo all'uscita dalla pagina
 * ("beforeunload") e in sessionStorage: andava bene per tornare da un
 * oggetto del catalogo, ma non per il caso d'uso vero — fare la valigia
 * col telefono che si spegne. A schermo spento iOS può chiudere l'app
 * senza mandare "beforeunload", e alla riapertura sessionStorage è
 * vuoto: si ripartiva dall'inizio della lista (bug segnalato).
 * Ora: localStorage, salvata anche mentre si scorre e quando lo schermo
 * si spegne, valida 12 ore, separata per Lista e Spesa.
 */
function initWorkspaceScrollRestore() {
  const marker = document.querySelector("[data-main-tabs]");
  if (!marker) return;
  const tripId = marker.dataset.tripId;
  if (!tripId) return;
  const key = `valigia-scroll-trip-${tripId}`;
  const currentTab = () => (window.location.hash === "#spesa" ? "spesa" : "valigia");

  const saved = readWorkspaceMemory(key);
  let userMoved = false;
  ["touchstart", "wheel", "keydown"].forEach((ev) =>
    window.addEventListener(ev, () => { userMoved = true; }, { passive: true, once: true }));
  if (saved && saved.tab === currentTab() && saved.y > 0) {
    // Un frame dopo, quando categoria e filtri sono stati rimessi
    // (initWorkspaceViewState) e la lista ha la sua altezza vera; e di
    // nuovo a pagina completa (immagini), se nel frattempo non si è toccato nulla.
    requestAnimationFrame(() => window.scrollTo(0, saved.y));
    window.addEventListener("load", () => {
      if (!userMoved) window.scrollTo(0, saved.y);
    }, { once: true });
  }

  const save = () => saveWorkspaceMemory(key, { y: Math.round(window.scrollY), tab: currentTab() });
  let timer = null;
  window.addEventListener("scroll", () => {
    clearTimeout(timer);
    timer = setTimeout(save, 400);
  }, { passive: true });
  onWorkspaceLeave(save);
}

/**
 * Versione GENERICA del meccanismo qui sopra, per qualunque altra
 * coppia "lista -> pagina di un elemento -> stessa lista" — tipicamente
 * il catalogo oggetti: "Modifica" un oggetto e poi "Salva oggetto"
 * deve riportare alla stessa altezza di scorrimento della lista da cui
 * si era partiti (bug reale segnalato), non solo al workspace di un
 * viaggio (che ha il proprio meccanismo qui sopra, INVARIATO: usa una
 * chiave per-viaggio invece che per-URL, perché "Torna al viaggio"
 * ignora deliberatamente eventuali filtri nell'URL di partenza — qui
 * invece la chiave è l'URL completo, perché il server (vedi
 * catalog/routes.py::_return_url) fa sempre tornare
 * l'utente ESATTAMENTE all'URL di partenza, querystring inclusa).
 */
function initGenericScrollRestore() {
  // Il workspace di un viaggio ha già il proprio meccanismo qui sopra,
  // più preciso per quel caso specifico: non serve raddoppiarlo qui.
  if (document.querySelector("[data-main-tabs]")) return;

  const key = `valigia-scroll-url-${location.pathname}${location.search}`;

  const saved = sessionStorage.getItem(key);
  if (saved !== null) {
    sessionStorage.removeItem(key);
    const y = parseInt(saved, 10);
    if (!Number.isNaN(y)) {
      requestAnimationFrame(() => window.scrollTo(0, y));
    }
  }

  window.addEventListener("beforeunload", () => {
    sessionStorage.setItem(key, String(window.scrollY));
  });
}

document.addEventListener("DOMContentLoaded", () => {
  initWorkspaceScrollRestore();
  initGenericScrollRestore();
  initQuantitySteppers();
  initVariantModal();
  initTargetStepper();
  initMissingStepper();
  initWornStepper();
  initDetailPanel();
  initRowExpand();
  initLuggageSymbols();
  initWarningExplain();
  initMainTabs();
  initCategoryTabs();
  initShoppingPanelActions();
  initShoppingSearch();
  initItemFilters();
  initFiltersPanel();
  initWorkspaceViewState();
  initWakeLock();
  initLiveStatsPolling();
  initItemReordering();
  initCatalogItemReordering();
  initCategoryReordering();
  initCalendarAjax();
  initColumnResize();
  initColumnEditToggle();
  initPublicToggles();
});

/**
 * Sposta un oggetto su/giù di una posizione DENTRO la sua categoria, nel
 * catalogo (Item.sort_order). A differenza del trascinamento nel
 * workspace di un viaggio (che cambia SOLO TripItem.sort_order per
 * quel viaggio), questo cambia l'ordine del catalogo — che i NUOVI
 * viaggi erediteranno da qui in poi (vedi sync_trip_items).
 */
/**
 * Sposta un oggetto DENTRO la sua categoria, nel catalogo
 * (Item.sort_order), trascinando la riga tramite la maniglia. A
 * differenza del trascinamento nel workspace di un viaggio (che
 * cambia SOLO TripItem.sort_order per quel viaggio), questo cambia
 * l'ordine del catalogo — che i NUOVI viaggi erediteranno da qui in
 * poi (vedi sync_trip_items).
 */
function initCatalogItemReordering() {
  initDragReorder("[data-reorderable-catalog]", "tr", ".drag-handle", (rows) => {
    const orderedItemIds = rows.map((row) => Number(row.dataset.itemId));
    apiFetch("/api/riordina-oggetti", {
      method: "POST",
      body: JSON.stringify({ item_ids: orderedItemIds }),
    }).then((payload) => {
      if (!payload.ok) showToast(payload.error || "Riordino non salvato: riprova.");
    });
  });
}

/**
 * Riordina le categorie del catalogo (Category.sort_order) trascinando
 * le righe della tabella in "Categorie" — un unico elenco piatto (a
 * differenza degli oggetti, non ci sono sotto-gruppi). Rispettato sia
 * dal Catalogo sia dal workspace di un viaggio, che ordinano già
 * entrambi per questo stesso campo (bug reale segnalato: non c'era
 * alcun modo di riordinarle manualmente).
 */
function initCategoryReordering() {
  initDragReorder("[data-reorderable-categories]", "tr", ".drag-handle", (rows) => {
    const orderedCategoryIds = rows.map((row) => Number(row.dataset.categoryId));
    apiFetch("/api/riordina-categorie", {
      method: "POST",
      body: JSON.stringify({ category_ids: orderedCategoryIds }),
    }).then((payload) => {
      if (!payload.ok) showToast(payload.error || "Riordino non salvato: riprova.");
    });
  });
}

/* =============================================================================
   Sezione "Calendario" del workspace di un viaggio: aggiungere/togliere
   un oggetto e impostare il luogo di un giorno avvengono TUTTI senza
   ricaricare la pagina (bug reale segnalato: "non ricaricare la
   pagina ogni volta che si aggiungono gli oggetti selezionati").

   I moduli restano normali <form method="post"> — funzionano comunque
   con un ricaricamento pagina per chi non ha JavaScript. Qui si
   intercetta il submit, si manda la STESSA richiesta via fetch con
   l'header X-Requested-With (letto lato server da
   trips/routes.py::_is_ajax_request), e si sostituisce l'intero
   contenuto di [data-calendar-root] con il frammento HTML fresco che
   il server restituisce in risposta — la stessa funzione Python che
   calcola la pagina intera (_build_calendar_days), non un ricalcolo a
   mano lato client: niente rischio che le due versioni (server e
   client) della logica "un uso al giorno" finiscano per disallinearsi.
   ============================================================================= */
function refreshCalendarRoot(html) {
  const root = document.querySelector("[data-calendar-root]");
  if (!root) return;
  root.innerHTML = html;
  if (window.lucide) window.lucide.createIcons();
  initCalendarLocationReorder();

  // Il server segnala qui (elemento nascosto, rimosso subito dopo)
  // quando una selezione non è stata aggiunta perché non ne hai più a
  // disposizione — bug reale segnalato: "non mi viene segnalato che
  // l'ho già usata". Prima c'era silenzio totale in quel caso.
  const toastEl = root.querySelector("[data-calendar-toast]");
  if (toastEl) {
    // Verde se è andato tutto bene, rosso (il predefinito) se qualcosa
    // non è stato aggiunto: prima era rosso anche "2 oggetti aggiunti".
    showToast(toastEl.textContent, toastEl.dataset.kind === "success" ? "success" : "error");
    toastEl.remove();
  }
}

/** Trascina per riordinare i luoghi di UN giorno (richiesta esplicita:
    "devo poter ordinare i luoghi... se ne ho più di uno") — va
    richiamata ad OGNI aggiornamento di [data-calendar-root] (non solo
    al caricamento pagina), perché initDragReorder attacca i listener
    direttamente agli elementi del DOM, che refreshCalendarRoot
    sostituisce per intero ad ogni azione. */
function initCalendarLocationReorder() {
  const tripId = document.querySelector("[data-calendar-root]")?.dataset.tripId;
  if (!tripId) return;
  initDragReorder("[data-locations-list]", ".calendar-location-block", ".drag-handle", (rows) => {
    const container = rows[0] && rows[0].closest("[data-locations-list]");
    if (!container) return;
    const day = container.dataset.day;
    const locationIds = rows.map((row) => Number(row.dataset.locationId));
    fetch(`/viaggi/${tripId}/calendario/${day}/luoghi/riordina`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": window.CSRF_TOKEN },
      body: JSON.stringify({ location_ids: locationIds }),
    }).catch(() => showToast("Impossibile salvare il nuovo ordine dei luoghi: riprova."));
  });
}

function submitCalendarAjaxForm(form, submitter) {
  const body = new FormData(form);
  // Il pulsante premuto (es. "Metti" / "Togli" nel riquadro Ogni giorno)
  // non entra da solo in un FormData costruito a mano: lo si aggiunge.
  if (submitter && submitter.name) body.append(submitter.name, submitter.value);
  fetch(form.action, {
    method: "POST",
    body,
    headers: { "X-Requested-With": "XMLHttpRequest" },
  })
    .then((res) => (res.ok ? res.text() : Promise.reject()))
    .then(refreshCalendarRoot)
    .catch(() => showToast("Errore di comunicazione con il server: controlla la connessione e riprova."));
}

function initCalendarAjax() {
  const root = document.querySelector("[data-calendar-root]");
  if (!root) return;
  const tripId = root.dataset.tripId;
  initCalendarLocationReorder();

  document.addEventListener("submit", (e) => {
    const form = e.target.closest("[data-calendar-ajax-form]");
    if (!form) return;
    e.preventDefault();
    submitCalendarAjaxForm(form, e.submitter);
  });

  // Ricerca di un luogo per un giorno (Open-Meteo Geocoding, gratuita
  // e senza chiave — vedi geocode_place in utils.py): si digita, dopo
  // una breve pausa arrivano i risultati, si clicca quello giusto per
  // salvarlo e richiedere subito le previsioni.
  let searchTimer = null;
  document.addEventListener("input", (e) => {
    const input = e.target.closest("[data-location-query]");
    if (!input) return;
    const wrapper = input.closest("[data-calendar-location-search]");
    const resultsEl = wrapper.querySelector("[data-location-results]");
    const query = input.value.trim();
    const day = wrapper.dataset.day;

    clearTimeout(searchTimer);
    if (query.length < 2) {
      resultsEl.innerHTML = "";
      return;
    }
    searchTimer = setTimeout(() => {
      fetch(`/viaggi/${tripId}/calendario/cerca-luogo?q=${encodeURIComponent(query)}`)
        .then((res) => res.json())
        .then((payload) => {
          const results = payload.results || [];
          resultsEl.innerHTML = "";
          if (!results.length) {
            resultsEl.innerHTML = '<p class="text-sm text-muted">Nessun risultato.</p>';
            return;
          }
          results.forEach((r) => {
            const label = [r.name, r.admin1, r.country].filter(Boolean).join(", ");
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "calendar-location-result";
            btn.textContent = label;
            btn.addEventListener("click", () => {
              const formData = new FormData();
              formData.set("csrf_token", window.CSRF_TOKEN);
              formData.set("place_name", label);
              formData.set("latitude", r.latitude);
              formData.set("longitude", r.longitude);
              fetch(`/viaggi/${tripId}/calendario/${day}/luogo`, {
                method: "POST",
                body: formData,
                headers: { "X-Requested-With": "XMLHttpRequest" },
              })
                .then((res) => (res.ok ? res.text() : Promise.reject()))
                .then(refreshCalendarRoot)
                .catch(() => showToast("Errore di comunicazione con il server: controlla la connessione e riprova."));
            });
            resultsEl.appendChild(btn);
          });
        })
        .catch(() => {
          resultsEl.innerHTML = '<p class="text-sm text-muted">Ricerca non riuscita.</p>';
        });
    }, 350);
  });
}
