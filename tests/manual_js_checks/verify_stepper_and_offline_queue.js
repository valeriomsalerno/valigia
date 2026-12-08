/**
 * verify_stepper_and_offline_queue.js
 * ====================================
 * Verifica (a mano, con Node + jsdom — vedi README.md in questa cartella)
 * la parte JavaScript delle correzioni della v3.19.0:
 *
 *   A. initRobustStepper (dashboard.js): tocchi rapidi = UN salvataggio
 *      con l'ultimo valore; mai due richieste in volo insieme; un
 *      errore su un valore ormai superato non riporta indietro il campo.
 *   B. apiFetch (app.js): se il server rifiuta il token CSRF ne chiede
 *      uno nuovo e ritenta una volta sola.
 *   C. Coda offline (offline.js): una modifica esce dalla coda solo con
 *      una risposta definitiva del server (accettata o rifiutata);
 *      resta in coda con sessione scaduta o risposta non-JSON.
 *   D. Pallini "da comprare": usano i conteggi del server
 *      (spesa_totale / spesa_viaggio), non stats.da_comprare.
 *
 * Richiede `jsdom` e `fake-indexeddb` installati in una cartella a
 * parte (non sono dipendenze dell'app):
 *
 *     mkdir /tmp/jsenv && cd /tmp/jsenv && npm install jsdom fake-indexeddb
 *     NODE_PATH=/tmp/jsenv/node_modules node verify_stepper_and_offline_queue.js
 *
 * Atteso: una riga "ok" per ogni controllo e, alla fine, "TUTTO OK".
 */

const fs = require("fs");
const path = require("path");
const { JSDOM } = require("jsdom");
require("fake-indexeddb/auto");

const jsDir = path.join(__dirname, "..", "..", "app", "static", "js");
const read = (name) => fs.readFileSync(path.join(jsDir, name), "utf8");

let failures = 0;
function check(label, condition, detail = "") {
  if (condition) {
    console.log(`  ok   ${label}`);
  } else {
    failures += 1;
    console.log(`  NO   ${label} ${detail}`);
  }
}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Una pagina finta con uno stepper, i due pallini e gli script veri dell'app. */
function makePage() {
  const dom = new JSDOM(
    `<!doctype html><html><head><meta name="csrf-token" content="token-vecchio"></head><body>
      <span data-nav-shopping-badge style="display:none;"></span>
      <span data-main-tab-shopping-badge style="display:none;"></span>
      <span data-offline-badge-toggle style="display:none;"></span><div data-offline-badge-detail></div>
      <div class="qty-stepper" id="s">
        <button type="button" data-step="-1">−</button>
        <input type="number" value="0">
        <button type="button" data-step="1">+</button>
      </div>
    </body></html>`,
    { runScripts: "outside-only", url: "http://localhost/viaggi/7", pretendToBeVisual: true }
  );
  const { window } = dom;
  window.indexedDB = global.indexedDB;
  window.IDBKeyRange = global.IDBKeyRange;

  const calls = [];
  const responders = []; // funzioni (url, opts) => risposta | undefined, provate in ordine
  window.fetch = (url, opts = {}) => {
    const call = { url, opts, body: opts.body ? JSON.parse(opts.body) : null, token: (opts.headers || {})["X-CSRFToken"] };
    calls.push(call);
    for (const responder of responders) {
      const answer = responder(call);
      if (answer !== undefined) return answer;
    }
    return Promise.reject(new Error("nessuna risposta prevista per " + url));
  };
  const toasts = [];
  window.eval(read("app.js"));
  window.eval(read("offline.js"));
  window.eval(read("dashboard.js"));
  window.showToast = (message, kind) => toasts.push({ message, kind });
  return { window, calls, responders, toasts };
}

const json = (status, payload) => Promise.resolve({ status, ok: status < 400, json: () => Promise.resolve(payload) });
const html = (status) => Promise.resolve({ status, ok: status < 400, json: () => Promise.reject(new Error("non è JSON")) });

async function partA() {
  console.log("A. Stepper: una richiesta alla volta, sempre con l'ultimo valore");
  const { window, calls, responders, toasts } = makePage();
  const stepper = window.document.getElementById("s");
  const input = stepper.querySelector("input");
  const plus = stepper.querySelector('[data-step="1"]');

  const pending = [];
  responders.push((call) => {
    if (call.url !== "/api/prova") return undefined;
    return new Promise((resolve) => pending.push({ call, resolve }));
  });
  const succeeded = [];
  window.eval(`initRobustStepper(document.getElementById("s"), {
    url: "/api/prova",
    buildBody: (value) => ({ quantity: Number(value) }),
    onSuccess: (payload, value) => { window.__ok.push(value); return payload.quantity; },
  });`.replace("window.__ok", "window.__ok = window.__ok || [], window.__ok"));
  window.__ok = succeeded;

  for (let i = 0; i < 5; i += 1) plus.click();
  check("il campo mostra subito 5", input.value === "5", `(mostra ${input.value})`);
  check("durante i tocchi non parte nessuna richiesta", calls.length === 0, `(${calls.length})`);
  await sleep(320);
  check("dopo la pausa parte UNA richiesta, con 5", calls.length === 1 && calls[0].body.quantity === 5, JSON.stringify(calls.map((c) => c.body)));

  // Altri tocchi mentre la prima è ancora in viaggio.
  plus.click();
  plus.click();
  await sleep(320);
  check("con una richiesta in volo non ne parte una seconda", calls.length === 1, `(${calls.length})`);

  pending[0].resolve({ status: 200, ok: true, json: () => Promise.resolve({ ok: true, quantity: 5 }) });
  await sleep(20);
  check("tornata la prima, parte la seconda con l'ULTIMO valore (7)", calls.length === 2 && calls[1].body.quantity === 7, JSON.stringify(calls.map((c) => c.body)));
  check("la risposta superata non riscrive il campo", input.value === "7", `(mostra ${input.value})`);

  // La seconda fallisce mentre l'utente ha già scritto 8: il campo non torna indietro.
  plus.click();
  await sleep(320);
  pending[1].resolve({ status: 500, ok: false, json: () => Promise.resolve({ ok: false, error: "errore" }) });
  await sleep(20);
  check("un errore su un valore superato non annulla quello nuovo", input.value === "8" && toasts.length === 0, `(mostra ${input.value}, toast ${toasts.length})`);
  check("...e il valore nuovo viene inviato", calls.length === 3 && calls[2].body.quantity === 8);

  // L'ultima fallisce e non c'è nulla di più recente: si torna all'ultimo valore CONFERMATO (5).
  pending[2].resolve({ status: 400, ok: false, json: () => Promise.resolve({ ok: false, error: "Quantità non valida." }) });
  await sleep(20);
  check("errore senza valori più recenti: ripristina l'ultimo confermato e avvisa", input.value === "5" && toasts.length === 1, `(mostra ${input.value}, toast ${toasts.length})`);
  check("onSuccess chiamata solo per risposte non superate", succeeded.length === 0, JSON.stringify(succeeded));
  window.close();
}

async function partB() {
  console.log("B. apiFetch: token CSRF rifiutato -> rinnovo e un solo nuovo tentativo");
  const { window, calls, responders } = makePage();
  responders.push((call) => {
    if (call.url === "/api/csrf-token") return json(200, { ok: true, csrf_token: "token-nuovo" });
    if (call.url === "/api/mancante") {
      return call.token === "token-nuovo" ? json(200, { ok: true, missing_qty: 2 }) : json(400, { ok: false, csrf: true, error: "Sessione da rinnovare" });
    }
    return undefined;
  });
  const payload = await window.apiFetch("/api/mancante", { method: "POST", body: JSON.stringify({ trip_item_id: 1, missing_qty: 2 }) });
  check("la chiamata alla fine riesce", payload.ok === true && payload.missing_qty === 2, JSON.stringify(payload));
  check("sequenza: tentativo, rinnovo, nuovo tentativo", calls.map((c) => c.url).join(" > ") === "/api/mancante > /api/csrf-token > /api/mancante");
  check("il token nuovo è anche nella pagina", window.document.querySelector('meta[name="csrf-token"]').content === "token-nuovo");

  // Se anche col token nuovo il server rifiuta, non si entra in un ciclo.
  calls.length = 0;
  responders.unshift((call) => (call.url === "/api/quantita" ? json(400, { ok: false, csrf: true, error: "no" }) : undefined));
  const again = await window.apiFetch("/api/quantita", { method: "POST", body: "{}" });
  check("al secondo rifiuto si ferma (nessun ciclo)", again.ok === false && calls.filter((c) => c.url === "/api/quantita").length === 2);
  window.close();
}

async function partC() {
  console.log("C. Coda offline: via dalla coda solo con una risposta definitiva");
  const { window, calls, responders, toasts } = makePage();
  let mode = "offline";
  responders.push((call) => {
    if (mode === "offline") return Promise.reject(new TypeError("Failed to fetch"));
    if (call.url === "/api/csrf-token") {
      return mode === "scaduta" ? json(401, { ok: false, auth: true }) : json(200, { ok: true, csrf_token: "token-nuovo" });
    }
    if (mode === "portale-wifi") return html(200);
    if (mode === "server-in-errore") return json(500, { ok: false, error: "boom" });
    if (mode === "online") {
      return call.body.trip_item_id === 2 ? json(403, { ok: false, error: "Non hai accesso a questo oggetto." }) : json(200, { ok: true });
    }
    return undefined;
  });

  for (const id of [1, 2, 3]) {
    const queued = await window.apiFetch("/api/quantita", { method: "POST", body: JSON.stringify({ trip_item_id: id, trip_luggage_id: 1, quantity: id }) });
    if (id === 1) check("offline: la modifica viene accodata", queued.ok === true && queued.queued === true, JSON.stringify(queued));
  }
  check("tre modifiche in coda", (await window.offlineQueue.count()) === 3);

  for (const stato of ["scaduta", "portale-wifi", "server-in-errore"]) {
    mode = stato;
    await window.offlineQueue.flush();
    check(`"${stato}": nessuna modifica persa`, (await window.offlineQueue.count()) === 3);
  }
  check("con la sessione scaduta l'utente viene avvisato (una volta)", toasts.filter((t) => /Accedi di nuovo/.test(t.message)).length === 1, JSON.stringify(toasts));
  check('mai annunciato "sincronizzate" a vuoto', !toasts.some((t) => /sincronizzate\.$/.test(t.message)));

  mode = "online";
  calls.length = 0;
  await window.offlineQueue.flush();
  await sleep(20);
  const sent = calls.filter((c) => c.url === "/api/quantita");
  check("tornati online: inviate tutte e tre, in ordine", sent.map((c) => c.body.trip_item_id).join(",") === "1,2,3");
  check("...con il token appena rinnovato", sent.every((c) => c.token === "token-nuovo"));
  check("coda vuota", (await window.offlineQueue.count()) === 0);
  check("il rifiuto del server viene detto, col motivo", toasts.some((t) => /non è stata accettata/.test(t.message) && /Non hai accesso/.test(t.message)), JSON.stringify(toasts));
  window.close();
}

async function partD() {
  console.log('D. Pallini "da comprare": conteggi del server');
  const { window } = makePage();
  const nav = window.document.querySelector("[data-nav-shopping-badge]");
  const tab = window.document.querySelector("[data-main-tab-shopping-badge]");
  window.eval(`updateHeaderStats({ da_comprare: 1, spesa_viaggio: 4, spesa_totale: 9, percentuale_pronta: 0, luggages: [] })`);
  check("menu in alto = spesa_totale", nav.textContent === "9" && nav.style.display === "inline-flex", nav.textContent);
  check("scheda del viaggio = spesa_viaggio", tab.textContent === "4" && tab.style.display === "inline-flex", tab.textContent);
  window.eval(`updateHeaderStats({ da_comprare: 3, spesa_viaggio: 0, spesa_totale: 5, percentuale_pronta: 0, luggages: [] })`);
  check("a zero il pallino della scheda si nasconde", tab.style.display === "none" && nav.textContent === "5");
  window.eval(`updateHeaderStats({ da_comprare: 3, percentuale_pronta: 0, luggages: [] })`);
  check("senza conteggi (risposta parziale) i pallini restano com'erano", nav.textContent === "5" && nav.style.display === "inline-flex");
  window.close();
}

(async () => {
  await partA();
  await partB();
  await partC();
  await partD();
  console.log(failures === 0 ? "\nTUTTO OK" : `\n${failures} CONTROLLI FALLITI`);
  process.exit(failures === 0 ? 0 : 1);
})();
