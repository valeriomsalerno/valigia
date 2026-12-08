const { JSDOM } = require("jsdom");
const fs = require("fs");
const src = fs.readFileSync("/home/claude/valigia/valigia/app/static/js/dashboard.js", "utf8");

const dom = new JSDOM(`<!doctype html><html><body>
  <div class="item-row" data-status="da_comprare" data-luggage-types="">
    <span data-status-label></span>
  </div>
</body></html>`, { runScripts: "outside-only" });

dom.window.requestAnimationFrame = (cb) => cb();
dom.window.eval(src);

const row = dom.window.document.querySelector(".item-row");
try {
  dom.window.eval(`applyRowUpdate(document.querySelector(".item-row"), {status: "conservato", status_label: "In valigia", is_overflowing: false});`);
  console.log("OK: applyRowUpdate non ha lanciato eccezioni");
  console.log("nuovo stato riga:", row.dataset.status);
} catch (e) {
  console.log("FALLITO:", e.message);
  process.exit(1);
}
