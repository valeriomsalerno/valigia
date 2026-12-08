const { JSDOM } = require("jsdom");
const fs = require("fs");

const src = fs.readFileSync("/home/claude/valigia/valigia/app/static/js/dashboard.js", "utf8");

const html = `<!doctype html><html><body>
  <div class="search-field"><input type="text" data-item-search value=""></div>
  <div data-status-pills>
    <button class="status-pill is-active" data-status-filter="">Tutti</button>
    <button class="status-pill" data-status-filter="conservato">In valigia</button>
    <button class="status-pill" data-status-filter="da_comprare">Da comprare</button>
  </div>
  <div data-luggage-type-pills>
    <button class="status-pill is-active" data-luggage-type-filter="">Tutte</button>
    <button class="status-pill" data-luggage-type-filter="cabina">Cabina</button>
    <button class="status-pill" data-luggage-type-filter="stiva">Stiva</button>
  </div>
  <div class="category-tabs" data-category-tabs>
    <button type="button" class="category-tab active" data-category-tab="all">Tutti</button>
  </div>
  <div class="category-section category-panel" data-category-panel="1">
    <div class="item-list" data-reorderable>
      <div class="item-row" data-item-name="Pantaloni" data-status="conservato" data-luggage-types="cabina"></div>
      <div class="item-row" data-item-name="Camicia" data-status="da_comprare" data-luggage-types=""></div>
      <div class="item-row" data-item-name="Zaino trekking" data-status="conservato" data-luggage-types="stiva,zaino"></div>
    </div>
  </div>
</body></html>`;

const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://localhost/viaggi/7" });
const { window } = dom;
window.requestAnimationFrame = (cb) => cb();
dom.window.eval(src);

function visible() {
  return Array.from(dom.window.document.querySelectorAll(".item-row"))
    .filter((el) => !el.classList.contains("is-filtered-out"))
    .map((el) => el.dataset.itemName);
}

dom.window.eval("initItemFilters();");
console.log("--- nessun filtro ---");
console.log(visible());

dom.window.document.querySelector('[data-status-filter="conservato"]').click();
console.log("\n--- stato: In valigia ---");
console.log(visible());

dom.window.document.querySelector('[data-luggage-type-filter="cabina"]').click();
console.log("\n--- stato: In valigia + valigia: Cabina (combinati) ---");
console.log(visible());

dom.window.document.querySelector('[data-status-filter=""]').click();
dom.window.document.querySelector('[data-luggage-type-filter=""]').click();
const search = dom.window.document.querySelector("[data-item-search]");
search.value = "zaino";
dom.window.eval("applyItemFilters();");
console.log("\n--- ricerca: 'zaino' (nessun altro filtro) ---");
console.log(visible());

process.exit(0);
