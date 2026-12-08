const { JSDOM } = require("jsdom");
const fs = require("fs");
const src = fs.readFileSync("/home/claude/valigia/valigia/app/static/js/dashboard.js", "utf8");

// "Da indossare" è un vero Item.status (non più un flag/sentinel a
// parte) — vedi TripItem.status in models.py: un oggetto pronto SOLO
// indossandolo ha data-status="da_indossare", mai "conservato".
const html = `<!doctype html><html><body>
  <div class="search-field"><input type="text" data-item-search value=""></div>
  <div data-status-pills>
    <button class="status-pill is-active" data-status-filter="">Tutti</button>
    <button class="status-pill" data-status-filter="conservato">In valigia</button>
    <button class="status-pill" data-status-filter="da_indossare">Da indossare</button>
  </div>
  <div class="category-tabs" data-category-tabs>
    <button type="button" class="category-tab active" data-category-tab="all">Tutti</button>
  </div>
  <div class="category-section category-panel" data-category-panel="1">
    <div class="item-list" data-reorderable>
      <div class="item-row" data-item-name="Occhiali" data-status="da_indossare" data-worn="true" data-luggage-types=""></div>
      <div class="item-row" data-item-name="Sciarpa" data-status="conservato" data-worn="false" data-luggage-types="cabina"></div>
      <div class="item-row" data-item-name="Passaporto" data-status="da_comprare" data-worn="false" data-luggage-types=""></div>
    </div>
  </div>
</body></html>`;

const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://localhost/viaggi/7" });
dom.window.requestAnimationFrame = (cb) => cb();
dom.window.eval(src);

function visible() {
  return Array.from(dom.window.document.querySelectorAll(".item-row"))
    .filter((el) => !el.classList.contains("is-filtered-out"))
    .map((el) => el.dataset.itemName);
}

dom.window.eval("initItemFilters();");
console.log("--- nessun filtro ---", visible());

dom.window.document.querySelector('[data-status-filter="da_indossare"]').click();
console.log("--- Da indossare ---", visible());

dom.window.document.querySelector('[data-status-filter="conservato"]').click();
console.log("--- In valigia (conservato, NON da_indossare) ---", visible());
