/**
 * app.js
 * ======
 * Comportamenti globali condivisi da tutte le pagine:
 *   - inizializzazione delle icone Lucide
 *   - helper per chiamate fetch() con il token CSRF già impostato
 *   - apertura/chiusura del menu utente nella barra di navigazione
 *   - notifica "toast" per segnalare errori di salvataggio
 */

// Token CSRF letto dal tag <meta> generato in base.html, usato da tutte le
// chiamate fetch() che modificano dati (vedi dashboard.js).
window.CSRF_TOKEN = document.querySelector('meta[name="csrf-token"]')?.content || "";

/**
 * Wrapper attorno a fetch() che imposta automaticamente Content-Type JSON
 * e l'header CSRF richiesto da Flask-WTF per le richieste non GET.
 *
 * IMPORTANTE: non lascia MAI la Promise "rifiutata" (rejected): un errore
 * di rete o una risposta non-JSON (es. una pagina di errore HTML) vengono
 * convertiti in un normale `{ ok: false, error: "..." }`, così chi chiama
 * questa funzione può sempre gestire l'esito con un solo `.then()`, senza
 * rischiare che un fallimento passi completamente inosservato (bug reale:
 * un valore inserito in uno stepper poteva sembrare salvato mentre la
 * richiesta era in realtà fallita in silenzio — vedi CHANGELOG).
 */
window.apiFetch = function apiFetch(url, options = {}) {
  const send = (isRetry) => {
    const opts = Object.assign({}, options);
    // Un modulo con file (FormData): il Content-Type lo mette il browser,
    // con il separatore delle parti; scritto qui a mano lo romperebbe.
    const isForm = typeof FormData !== "undefined" && options.body instanceof FormData;
    opts.headers = Object.assign(
      isForm
        ? { Accept: "application/json", "X-CSRFToken": window.CSRF_TOKEN }
        : { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": window.CSRF_TOKEN },
      options.headers || {}
    );
    return fetch(url, opts)
      .then((res) =>
        res.json().catch(() => ({ ok: false, error: "Risposta del server non valida." }))
      )
      .then((payload) => {
        // Il server ha rifiutato il token CSRF scritto in questa pagina
        // (pagina aperta da prima di un nuovo accesso, o servita dalla
        // copia offline): se ne chiede uno nuovo e si riprova UNA volta,
        // senza disturbare l'utente. Vedi __init__.py::
        // _register_api_friendly_auth_errors e /api/csrf-token.
        if (payload && payload.csrf && !isRetry) {
          return window.refreshCsrfToken().then((ok) => (ok ? send(true) : payload));
        }
        return payload;
      });
  };

  return send(false).catch(() => {
    // A differenza di una risposta del server che rifiuta l'azione
    // (dati non validi, permessi, ecc. — arriva comunque come JSON,
    // gestita sopra), qui `fetch` stesso non è nemmeno arrivato a
    // destinazione: quasi sempre significa "sei offline". Per le
    // azioni che lo supportano (vedi offline.js), la mettiamo in coda
    // invece di segnalare subito un fallimento.
    if (window.offlineQueue && window.offlineQueue.isEligible(url)) {
      return window.offlineQueue.enqueue(url, { method: options.method, body: options.body });
    }
    return { ok: false, error: "Errore di rete: controlla la connessione e riprova." };
  });
};

/**
 * Chiede al server un token CSRF valido per la sessione di ADESSO e lo
 * mette ovunque serva in pagina (variabile globale, <meta>, campi
 * nascosti dei form). Restituisce una Promise che vale:
 *   true    -> token aggiornato
 *   "auth"  -> non sei (più) autenticato: serve rifare l'accesso
 *   false   -> non è stato possibile (rete assente o risposta inattesa)
 * Non viene mai rifiutata.
 */
window.refreshCsrfToken = function refreshCsrfToken() {
  return fetch("/api/csrf-token", { headers: { Accept: "application/json" }, cache: "no-store" })
    .then((res) => res.json().then((data) => ({ status: res.status, data })))
    .then(({ status, data }) => {
      if (status === 401 || (data && data.auth)) return "auth";
      if (!data || !data.csrf_token) return false;
      window.CSRF_TOKEN = data.csrf_token;
      const meta = document.querySelector('meta[name="csrf-token"]');
      if (meta) meta.setAttribute("content", data.csrf_token);
      document.querySelectorAll('input[name="csrf_token"]').forEach((el) => (el.value = data.csrf_token));
      return true;
    })
    .catch(() => false);
};

/**
 * Piccola notifica temporanea in basso, per segnalare in modo visibile
 * (mai più silenzioso) che un salvataggio non è andato a buon fine.
 */
window.showToast = function showToast(message, kind = "error") {
  let wrap = document.querySelector("[data-toast-wrap]");
  if (!wrap) {
    wrap = document.createElement("div");
    wrap.setAttribute("data-toast-wrap", "");
    wrap.className = "toast-wrap";
    document.body.appendChild(wrap);
  }
  const toast = document.createElement("div");
  toast.className = `toast toast--${kind}`;
  toast.textContent = message;
  wrap.appendChild(toast);
  requestAnimationFrame(() => toast.classList.add("visible"));
  setTimeout(() => {
    toast.classList.remove("visible");
    setTimeout(() => toast.remove(), 300);
  }, 3500);
};

/**
 * "Esci": prima di inviare il form (POST, vedi auth/routes.py::logout)
 * si svuotano le pagine salvate dal service worker per l'uso offline.
 * Senza questo, su un dispositivo condiviso chi apre l'app DOPO il
 * logout poteva ancora sfogliare — a rete staccata — le pagine salvate
 * dall'utente precedente. Se ci sono modifiche fatte offline non ancora
 * sincronizzate lo si dice, perché uscendo non potrebbero più arrivare
 * al server a nome di chi le ha fatte.
 */
function initLogout() {
  document.querySelectorAll("form[data-logout-form]").forEach((form) => {
    let cleaned = false;
    form.addEventListener("submit", (e) => {
      if (cleaned) return;
      e.preventDefault();

      const clearCaches = () =>
        window.caches
          ? caches.keys().then((keys) => Promise.all(keys.map((k) => caches.delete(k)))).catch(() => {})
          : Promise.resolve();
      const timeout = new Promise((resolve) => setTimeout(resolve, 1500));
      const pending = window.offlineQueue ? window.offlineQueue.count() : Promise.resolve(0);

      pending.then((n) => {
        if (n > 0) {
          const msg =
            `Modifiche fatte offline non ancora sincronizzate: ${n}. ` +
            "Uscendo adesso andranno perse. Uscire comunque?";
          if (!window.confirm(msg)) return;
        }
        const clearQueue = n > 0 && window.offlineQueue.clear ? window.offlineQueue.clear() : Promise.resolve();
        Promise.race([Promise.all([clearCaches(), clearQueue]), timeout]).then(() => {
          cleaned = true;
          form.submit();
        });
      });
    });
  });
}

function initIcons() {
  if (window.lucide) {
    window.lucide.createIcons();
  }
}

/**
 * Gestione generica dei menu a tendina (menu utente, menu "Catalogo").
 * Markup atteso:
 *   <div class="dropdown" data-dropdown>
 *     <button data-dropdown-toggle>...</button>
 *     <div class="dropdown-menu" data-dropdown-menu>...</div>
 *   </div>
 */
function initDropdowns() {
  const dropdowns = document.querySelectorAll("[data-dropdown]");
  const closeAllSubmenus = () => {
    document.querySelectorAll("[data-submenu].open").forEach((s) => s.classList.remove("open"));
    document.querySelectorAll("[data-submenu-toggle].open").forEach((b) => b.classList.remove("open"));
  };

  dropdowns.forEach((dropdown) => {
    const toggle = dropdown.querySelector("[data-dropdown-toggle]");
    const menu = dropdown.querySelector("[data-dropdown-menu]");
    if (!toggle || !menu) return;

    toggle.addEventListener("click", (e) => {
      e.stopPropagation();
      const isOpen = menu.classList.contains("open");
      dropdowns.forEach((d) => d.querySelector("[data-dropdown-menu]")?.classList.remove("open"));
      closeAllSubmenus();
      menu.classList.toggle("open", !isOpen);
    });
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest("[data-dropdown]")) {
      document.querySelectorAll("[data-dropdown-menu]").forEach((m) => m.classList.remove("open"));
      closeAllSubmenus();
    }
  });
}

// Sottomenu ad accordion dentro un dropdown (es. Impostazioni nel menu
// utente): si apre/chiude IN LINEA, senza toccare o chiudere il
// dropdown che lo contiene (a differenza di un [data-dropdown]
// annidato, che verrebbe chiuso dalla logica sopra pensata per un solo
// livello — per questo è un meccanismo volutamente separato).
function initDropdownSubmenus() {
  document.querySelectorAll("[data-submenu-toggle]").forEach((btn) => {
    const submenu = btn.nextElementSibling;
    if (!submenu || !submenu.hasAttribute("data-submenu")) return;
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const isOpen = submenu.classList.contains("open");
      submenu.classList.toggle("open", !isOpen);
      btn.classList.toggle("open", !isOpen);
    });
  });
}

// Invia automaticamente il form del selettore viaggio al cambio selezione.
function initTripSwitcher() {
  const select = document.querySelector("[data-trip-switcher]");
  if (!select) return;
  select.addEventListener("change", () => {
    select.closest("form").submit();
  });
}

/**
 * Menu di navigazione mobile a comparsa (hamburger). Sopra la soglia
 * di 860px il pulsante è nascosto via CSS e questo codice non ha effetto.
 */
function initMobileNavToggle() {
  const toggle = document.querySelector("[data-nav-toggle]");
  const nav = document.querySelector("[data-topnav]");
  if (!toggle || !nav) return;

  toggle.addEventListener("click", (e) => {
    e.stopPropagation();
    nav.classList.toggle("open");
  });

  // Chiude il pannello quando si tocca un link (la navigazione avviene comunque).
  nav.querySelectorAll("a").forEach((link) => {
    link.addEventListener("click", () => nav.classList.remove("open"));
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest("[data-topnav]") && !e.target.closest("[data-nav-toggle]")) {
      nav.classList.remove("open");
    }
  });
}

/**
 * Precarica in background la pagina di ogni viaggio elencato in questa
 * pagina (Home, Tutti i viaggi), così il service worker le mette in
 * cache automaticamente (vedi app/__init__.py::_register_service_worker)
 * e restano consultabili offline anche se non le hai aperte
 * singolarmente di recente — non serve più "aver già aperto il
 * viaggio" per vederlo offline (bug segnalato).
 *
 * Volutamente delicato: solo se online, un piccolo ritardo per non
 * competere con il caricamento della pagina corrente, e le richieste
 * in sequenza (non tutte insieme) per non sovraccaricare il server.
 */
/**
 * Precarica ESPLICITAMENTE (su richiesta dell'utente, mai da sola) le
 * pagine principali dell'app nella cache del service worker, per l'uso
 * offline. Prima partiva in automatico ogni volta che si apriva Home o
 * Viaggi — cambiato su richiesta esplicita: un precaricamento
 * automatico e silenzioso consuma dati e batteria anche quando non
 * serve (es. si sta solo controllando velocemente qualcosa, non ci si
 * sta preparando per un volo).
 */
function prepareOfflineCache(button, statusEl) {
  if (!navigator.onLine) {
    statusEl.textContent = "Sei offline: connettiti prima di preparare le pagine.";
    return;
  }
  button.disabled = true;
  statusEl.textContent = "Preparo l'elenco delle pagine…";

  fetch("/api/pagine-offline")
    .then((res) => res.json())
    .then((payload) => {
      if (!payload.ok || !payload.urls || !payload.urls.length) {
        statusEl.textContent = "Non ci sono pagine da preparare.";
        button.disabled = false;
        return;
      }
      const urls = payload.urls;
      let done = 0;
      statusEl.textContent = `Scarico 0 di ${urls.length}…`;

      urls
        .reduce(
          (chain, url) =>
            chain.then(() =>
              fetch(url)
                .catch(() => {}) // una singola pagina non raggiungibile non deve fermare le altre
                .finally(() => {
                  done += 1;
                  statusEl.textContent = `Scarico ${done} di ${urls.length}…`;
                })
            ),
          Promise.resolve()
        )
        .then(() => {
          statusEl.textContent = `Fatto: ${urls.length} pagine salvate per l'uso offline.`;
          // Il pulsante sta nel menu utente: chiuso il menu, l'esito resta visibile.
          if (window.showToast) window.showToast(statusEl.textContent, "success");
          button.disabled = false;
        });
    })
    .catch(() => {
      statusEl.textContent = "Errore durante la preparazione. Riprova.";
      if (window.showToast) window.showToast(statusEl.textContent);
      button.disabled = false;
    });
}

function initOfflinePrepareButton() {
  const button = document.querySelector("[data-prepare-offline-btn]");
  const statusEl = document.querySelector("[data-prepare-offline-status]");
  if (!button || !statusEl) return;
  button.addEventListener("click", () => prepareOfflineCache(button, statusEl));
}

/**
 * Visualizzatore a schermo intero per le foto di oggetti/modelli —
 * un'unica implementazione condivisa da Catalogo e schermata del
 * viaggio (vedi il markup in base.html). Usa la delega degli eventi
 * (un solo ascoltatore su `document`, non uno per ogni miniatura):
 * funziona anche per miniature aggiunte DOPO il caricamento della
 * pagina (es. dentro un pannello caricato via AJAX), non solo quelle
 * già presenti all'avvio.
 */
function initPhotoZoom() {
  const overlay = document.querySelector("[data-photo-zoom-overlay]");
  if (!overlay) return;
  const img = overlay.querySelector("[data-photo-zoom-img]");
  const closeBtn = overlay.querySelector("[data-photo-zoom-close]");

  const close = () => {
    overlay.style.display = "none";
    img.src = "";
  };
  closeBtn.addEventListener("click", close);
  overlay.addEventListener("click", (e) => { if (e.target === overlay) close(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && overlay.style.display !== "none") close();
  });

  document.addEventListener("click", (e) => {
    const trigger = e.target.closest("[data-photo-zoom-trigger]");
    if (!trigger) return;
    e.preventDefault();
    // data-full-src: nel riquadro c'è la miniatura, ingrandendo si
    // carica l'originale (senza, lo zoom mostrerebbe 200 pixel sgranati).
    img.src = trigger.dataset.fullSrc || trigger.currentSrc || trigger.src;
    img.alt = trigger.alt || "";
    overlay.style.display = "flex";
  });
}

/**
 * Ricerca rapida (v3.26.0, pagina /cerca): i risultati si aggiornano
 * mentre si scrive, chiedendo al server solo il frammento HTML dei
 * risultati. Senza JavaScript il modulo funziona lo stesso, inviandolo.
 * Un contatore scarta le risposte arrivate fuori ordine: chi scrive
 * veloce non deve veder comparire i risultati di una parola vecchia.
 */
function initQuickSearch() {
  const form = document.querySelector("[data-quick-search]");
  if (!form) return;
  const input = form.querySelector("input[name=q]");
  const results = document.querySelector("[data-quick-search-results]");
  if (!input || !results) return;

  let timer = null;
  let sequence = 0;
  const run = () => {
    const q = input.value.trim();
    const mine = ++sequence;
    const url = new URL(form.action, window.location.origin);
    if (q) url.searchParams.set("q", q);
    history.replaceState(null, "", url.pathname + url.search);
    url.searchParams.set("frammento", "1");
    fetch(url, { headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then((res) => (res.ok ? res.text() : Promise.reject()))
      .then((html) => {
        if (mine !== sequence) return;
        results.innerHTML = html;
        initIcons();
      })
      .catch(() => {});
  };
  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(run, 180);
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    clearTimeout(timer);
    run();
  });
  // In fondo al testo già scritto (tornando indietro dalla pagina di un risultato).
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}

/** Sul computer, "/" apre la ricerca da qualunque pagina (se non si sta già scrivendo in un campo). */
function initSearchShortcut() {
  const link = document.querySelector("[data-topbar-search]");
  if (!link) return;
  document.addEventListener("keydown", (e) => {
    if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
    const el = document.activeElement;
    if (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))) return;
    if (document.querySelector("[data-quick-search]")) return;
    e.preventDefault();
    window.location.href = link.href;
  });
}

/**
 * Un segno immediato al tocco di un link (v3.26.1). Da telefono ogni
 * pagina è un caricamento completo: fra il tocco e la pagina nuova
 * passava fino a un secondo senza alcun segnale, e sembrava che il tocco
 * non fosse arrivato. Ora una barra sottile parte subito in cima.
 * Esclusi: link gestiti dal JavaScript (preventDefault), nuove schede,
 * download, salti dentro la stessa pagina. Si spegne tornando indietro
 * (pagina ripresa dalla cache del browser) e comunque dopo 10 secondi,
 * per i link che scaricano un file senza cambiare pagina.
 */
function initPageLoadingBar() {
  const bar = document.createElement("div");
  bar.className = "page-loading-bar";
  bar.setAttribute("aria-hidden", "true");
  document.body.appendChild(bar);
  let timer = null;
  const stop = () => {
    clearTimeout(timer);
    bar.classList.remove("is-loading");
  };
  const start = () => {
    stop();
    void bar.offsetWidth; // riparte da zero anche se era già in corsa
    bar.classList.add("is-loading");
    timer = setTimeout(stop, 10000);
  };

  // Si decide un istante DOPO: un gestore registrato più tardi sul
  // documento può ancora annullare il tocco, e la barra resterebbe accesa.
  document.addEventListener("click", (e) => setTimeout(() => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const link = e.target.closest && e.target.closest("a[href]");
    if (!link || link.hasAttribute("download") || (link.target && link.target !== "_self")) return;
    const url = new URL(link.href, window.location.href);
    if (url.origin !== window.location.origin) return;
    if (url.hash && url.pathname === window.location.pathname && url.search === window.location.search) return;
    start();
  }, 0));
  document.addEventListener("submit", (e) => setTimeout(() => {
    if (!e.defaultPrevented && !(e.target.target && e.target.target !== "_self")) start();
  }, 0));
  window.addEventListener("pageshow", stop);
  // Su iOS gli stili :active (il pulsante che si "abbassa") valgono solo
  // se la pagina ascolta i tocchi.
  document.addEventListener("touchstart", () => {}, { passive: true });
}

/**
 * Ricorda l'ultima pagina aperta (v3.27.0), per farci ripartire l'app
 * quando iOS la riapre da capo (vedi lo script in testa a base.html).
 * Salvata anche quando lo schermo si spegne o l'app va in secondo piano
 * ("visibilitychange"): è l'ultimo segnale che iOS manda prima di poter
 * chiudere l'app, "beforeunload" in quel caso non arriva mai.
 */
function initRememberPage() {
  if (!document.body.hasAttribute("data-remember-page")) return;
  const save = () => {
    try {
      localStorage.setItem("valigia-ultima-pagina", JSON.stringify({
        url: location.pathname + location.search + location.hash,
        t: Date.now(),
      }));
    } catch (e) { /* memoria piena o non disponibile: pazienza */ }
  };
  save();
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") save();
  });
  window.addEventListener("pagehide", save);
  window.addEventListener("hashchange", save);
}

document.addEventListener("DOMContentLoaded", () => {
  initIcons();
  initRememberPage();
  initPageLoadingBar();
  initQuickSearch();
  initSearchShortcut();
  initLogout();
  initDropdowns();
  initDropdownSubmenus();
  initTripSwitcher();
  initMobileNavToggle();
  initOfflinePrepareButton();
  initPhotoZoom();
});
