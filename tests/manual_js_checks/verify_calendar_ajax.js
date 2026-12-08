const { JSDOM } = require("jsdom");
const fs = require("fs");

const src = fs.readFileSync("/home/claude/valigia/valigia/app/static/js/dashboard.js", "utf8");

const html = `<!doctype html><html><body>
  <div data-calendar-root data-trip-id="7">
    <div class="calendar-days">
      <form data-calendar-ajax-form method="post" action="/viaggi/7/calendario/assegna">
        <input type="hidden" name="day" value="2026-09-20">
        <button type="submit">Aggiungi</button>
      </form>
    </div>
  </div>
</body></html>`;

const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://localhost/viaggi/7/calendario" });
const { window } = dom;
window.CSRF_TOKEN = "faketoken";
window.lucide = { createIcons: () => {} };

let capturedRequest = null;
window.fetch = (url, options) => {
  capturedRequest = { url, options };
  return Promise.resolve({
    ok: true,
    text: () => Promise.resolve('<div class="calendar-days"><p>Aggiornato!</p></div>'),
  });
};

dom.window.eval(src);
dom.window.eval("initCalendarAjax();");

const form = dom.window.document.querySelector("[data-calendar-ajax-form]");
const evt = new window.Event("submit", { bubbles: true, cancelable: true });
form.dispatchEvent(evt);

console.log("evento default prevenuto:", evt.defaultPrevented);
console.log("richiesta fetch verso:", capturedRequest && capturedRequest.url);
console.log("header X-Requested-With:", capturedRequest && capturedRequest.options.headers["X-Requested-With"]);

setTimeout(() => {
  console.log("contenuto aggiornato:", dom.window.document.querySelector("[data-calendar-root]").innerHTML.includes("Aggiornato!"));
  process.exit(0);
}, 50);
