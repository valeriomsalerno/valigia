const { JSDOM } = require("jsdom");
const fs = require("fs");
const src = fs.readFileSync("/home/claude/valigia/valigia/app/static/js/dashboard.js", "utf8");

const html = `<!doctype html><html><body>
  <div data-calendar-root data-trip-id="9">
    <div class="calendar-days">
      <div class="card">
        <div class="calendar-locations-list" data-locations-list data-day="2026-09-20">
          <div class="calendar-location-block" data-location-id="101">
            <span class="drag-handle"><i data-lucide="grip-vertical"></i></span> Prima
          </div>
          <div class="calendar-location-block" data-location-id="102">
            <span class="drag-handle"><i data-lucide="grip-vertical"></i></span> Seconda
          </div>
        </div>
      </div>
    </div>
  </div>
</body></html>`;

const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://localhost/viaggi/9/calendario" });
const { window } = dom;
window.CSRF_TOKEN = "faketoken";
window.lucide = { createIcons: () => {} };
window.PointerEvent = window.Event;

let capturedBody = null;
window.fetch = (url, options) => {
  capturedBody = JSON.parse(options.body);
  console.log("fetch verso:", url);
  return Promise.resolve({ ok: true, json: () => Promise.resolve({ ok: true }) });
};

dom.window.eval(src);
dom.window.eval("initCalendarLocationReorder();");

const container = dom.window.document.querySelector("[data-locations-list]");
const rows = Array.from(container.querySelectorAll(".calendar-location-block"));
console.log("ordine iniziale:", rows.map((r) => r.dataset.locationId));

// Simula il drop invertendo manualmente l'ordine nel DOM e richiamando onDrop
// indirettamente: qui verifichiamo solo che initDragReorder abbia agganciato
// correttamente i drag-handle (pointerdown) e che onDrop chiami l'endpoint giusto
// quando i grip vengono trascinati - testiamo l'evento pointerdown minimo.
const handle = rows[0].querySelector(".drag-handle");
const downEvt = new window.Event("pointerdown", { bubbles: true, cancelable: true });
downEvt.pointerId = 1;
downEvt.clientY = 10;
handle.dispatchEvent(downEvt);

const upEvt = new window.Event("pointerup", { bubbles: true, cancelable: true });
upEvt.pointerId = 1;
dom.window.document.dispatchEvent(upEvt);

setTimeout(() => {
  console.log("richiesta fetch inviata:", capturedBody !== null);
  if (capturedBody) console.log("location_ids inviati:", capturedBody.location_ids);
  process.exit(0);
}, 50);
