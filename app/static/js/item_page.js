/* =============================================================================
   Editor di un oggetto (catalog/_item_editor.html): pagina del catalogo e
   pannello (i) del viaggio (v3.28.0, un solo "Salva" dalla v3.29.0,
   anche nel pannello dalla v3.32.0)
   =============================================================================
   Tutto quello che si cambia nella pagina parte insieme premendo "Salva
   oggetto" (vedi app/catalog/editor.py):
   1. riquadri foto (oggetto e modelli): file dal telefono, foto trovata
      online, foto incollata, oppure "togli la foto";
   2. righe "Modelli": aggiungere righe nuove, togliere un modello (quello
      già salvato viene solo segnato, e si può annullare);
   2b. regola quantità: accanto alla tendina il solo numero che serve;
   3. la finestra "Cerca una foto online" (catalog/_photo_picker.html):
      la foto scelta resta nel riquadro e parte col resto del modulo.
   ============================================================================= */
(function () {
  const refreshIcons = () => { if (window.lucide) window.lucide.createIcons(); };

  /* ---------------------------------------------------------------------------
     Riquadri foto
     --------------------------------------------------------------------------- */
  function slotShow(slot, src) {
    const preview = slot.querySelector("[data-photo-slot-preview]");
    const clear = slot.querySelector("[data-photo-slot-clear]");
    preview.innerHTML = "";
    if (src) {
      const img = document.createElement("img");
      img.src = src;
      img.alt = "";
      img.referrerPolicy = "no-referrer";
      preview.appendChild(img);
      preview.classList.add("has-photo");
    } else {
      preview.innerHTML = '<i data-lucide="image" class="icon"></i>';
      preview.classList.remove("has-photo");
      refreshIcons();
    }
    if (clear) clear.style.display = src ? "" : "none";
  }

  // Il campo "togli la foto" esiste solo per una foto già salvata: a "1"
  // la toglie al salvataggio, e si azzera appena se ne sceglie un'altra.
  function slotMarkRemoved(slot, removed) {
    const flag = slot.querySelector("[data-photo-slot-remove]");
    if (flag) flag.value = removed ? "1" : "";
  }

  function slotSetUrl(slot, url, thumb) {
    slot.querySelector("[data-photo-slot-file]").value = "";
    slot.querySelector("[data-photo-slot-url]").value = url;
    slotMarkRemoved(slot, false);
    slotShow(slot, thumb || url);
  }

  function slotSetFile(slot, file) {
    const input = slot.querySelector("[data-photo-slot-file]");
    if (file) {
      const dt = new DataTransfer();
      dt.items.add(file);
      input.files = dt.files;
    }
    slot.querySelector("[data-photo-slot-url]").value = "";
    const chosen = input.files && input.files[0];
    if (chosen) slotMarkRemoved(slot, false);
    slotShow(slot, chosen ? URL.createObjectURL(chosen) : "");
  }

  function slotClear(slot) {
    slot.querySelector("[data-photo-slot-file]").value = "";
    slot.querySelector("[data-photo-slot-url]").value = "";
    slotMarkRemoved(slot, true);
    slotShow(slot, "");
  }

  document.addEventListener("click", (e) => {
    const choose = e.target.closest("[data-photo-slot-choose]");
    if (choose) {
      choose.closest("[data-photo-slot]").querySelector("[data-photo-slot-file]").click();
      return;
    }
    const clear = e.target.closest("[data-photo-slot-clear]");
    if (clear) slotClear(clear.closest("[data-photo-slot]"));
  });
  document.addEventListener("change", (e) => {
    if (e.target.matches("[data-photo-slot-file]")) slotSetFile(e.target.closest("[data-photo-slot]"), null);
  });

  /* ---------------------------------------------------------------------------
     Righe "Modelli"
     --------------------------------------------------------------------------- */
  // Tutto con eventi sul documento, non sugli elementi trovati al
  // caricamento: l'editor arriva anche DOPO, dentro il pannello (i) del
  // viaggio (v3.32.0), e lì i gestori agganciati all'avvio non c'erano.
  const editorOf = (el) => el.closest("[data-item-editor]");

  document.addEventListener("click", (e) => {
    const add = e.target.closest("[data-add-variant-row]");
    if (add) {
      const editor = editorOf(add);
      const list = editor?.querySelector("[data-new-variant-list]");
      const template = editor?.querySelector("[data-new-variant-template]");
      if (!list || !template) return;
      // Il numero della prossima riga nuova: dopo un modulo ripresentato
      // con errori le righe possono avere numeri sparsi (0, 3...).
      const next = Number(list.dataset.nextKey || list.querySelectorAll("[data-new-variant-row]").length);
      list.dataset.nextKey = String(next + 1);
      list.insertAdjacentHTML("beforeend", template.innerHTML.replace(/__i__/g, String(next)));
      refreshIcons();
      list.lastElementChild?.querySelector("[data-variant-description]")?.focus();
      return;
    }
    const undo = e.target.closest("[data-undo-remove-variant]");
    if (undo) {
      const row = undo.closest("[data-new-variant-row]");
      row.querySelector("[data-variant-delete]").value = "";
      row.classList.remove("is-removed");
      return;
    }
    const remove = e.target.closest("[data-remove-variant-row]");
    if (!remove) return;
    const row = remove.closest("[data-new-variant-row]");
    if (row.hasAttribute("data-saved-variant")) {
      // Un modello già salvato si elimina solo premendo "Salva".
      row.querySelector("[data-variant-delete]").value = "1";
      row.classList.add("is-removed");
      return;
    }
    row.remove();
  });

  /* ---------------------------------------------------------------------------
     Regola quantità: accanto alla tendina solo il numero che le serve
     --------------------------------------------------------------------------- */
  function syncRule(editor) {
    const select = editor.querySelector("[data-rule-select]");
    if (!select) return;
    editor.querySelectorAll("[data-rule-row] [data-rule]").forEach((el) => {
      el.hidden = el.dataset.rule !== select.value;
    });
  }
  document.addEventListener("change", (e) => {
    if (e.target.matches("[data-rule-select]")) syncRule(editorOf(e.target));
  });

  /** Da chiamare quando un editor compare nella pagina (al caricamento,
      e dal pannello (i) del viaggio dopo averlo riempito). */
  window.initItemEditor = (root) => {
    (root || document).querySelectorAll("[data-item-editor]").forEach(syncRule);
  };
  window.initItemEditor(document);

  /* ---------------------------------------------------------------------------
     Finestra "Cerca una foto online"
     --------------------------------------------------------------------------- */
  const dialog = document.querySelector("[data-photo-picker-dialog]");
  if (!dialog) return;
  const queryInput = dialog.querySelector("[data-picker-query-input]");
  const status = dialog.querySelector("[data-picker-status]");
  const results = dialog.querySelector("[data-picker-results]");
  const urlInput = dialog.querySelector("[data-picker-url]");
  const google = dialog.querySelector("[data-picker-google]");
  let trigger = null;
  let sequence = 0;

  const setStatus = (text) => { status.textContent = text || ""; };

  function initialQuery(button) {
    const itemName = editorOf(button)?.querySelector('[name="item_title"]')?.value.trim() || "";
    const row = button.closest("[data-new-variant-row]");
    const variant = row?.querySelector("[data-variant-description]")?.value.trim() || "";
    return [itemName, variant].filter(Boolean).join(" ");
  }

  function updateGoogleLink() {
    google.href = "https://www.google.com/search?tbm=isch&q=" + encodeURIComponent(queryInput.value.trim());
  }

  function search() {
    const q = queryInput.value.trim();
    updateGoogleLink();
    if (!q) {
      setStatus("Scrivi cosa cercare.");
      return;
    }
    const mine = ++sequence;
    setStatus("Cerco…");
    results.innerHTML = "";
    fetch("/catalogo/foto-online?q=" + encodeURIComponent(q), { headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then((res) => (res.ok ? res.json() : Promise.reject()))
      .then((data) => {
        if (mine !== sequence) return;
        const found = data.risultati || [];
        if (!found.length) {
          setStatus("Nessuna foto trovata. Prova con meno parole, in inglese, oppure con Google Immagini qui sotto.");
        } else {
          setStatus(`${found.length} foto: tocca quella giusta.` + (data.errori && data.errori.length ? ` (${data.errori.join(", ")} non ha risposto)` : ""));
        }
        found.forEach((r) => {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "photo-picker-result";
          b.title = [r.titolo, r.fonte].filter(Boolean).join(" — ");
          const img = document.createElement("img");
          img.src = r.anteprima;
          img.alt = r.titolo || "";
          img.loading = "lazy";
          img.referrerPolicy = "no-referrer";
          img.addEventListener("error", () => b.remove());
          b.appendChild(img);
          b.addEventListener("click", () => useUrl(r.indirizzo, r.anteprima));
          results.appendChild(b);
        });
      })
      .catch(() => {
        if (mine === sequence) setStatus("La ricerca non ha funzionato. Riprova, oppure usa Google Immagini qui sotto.");
      });
  }

  function useUrl(url, thumb) {
    if (!url) return;
    slotSetUrl(trigger.closest("[data-photo-slot]"), url, thumb);
    dialog.close();
  }

  function useFile(file) {
    slotSetFile(trigger.closest("[data-photo-slot]"), file);
    dialog.close();
  }

  async function paste() {
    if (!navigator.clipboard || !navigator.clipboard.read) {
      setStatus("Questo browser non permette di incollare: usa l'indirizzo dell'immagine qui sotto.");
      return;
    }
    try {
      const items = await navigator.clipboard.read();
      for (const item of items) {
        const type = item.types.find((t) => t.startsWith("image/"));
        if (type) {
          const blob = await item.getType(type);
          const ext = { "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/heic": "heic" }[type] || "png";
          useFile(new File([blob], `incollata.${ext}`, { type }));
          return;
        }
      }
      // Negli appunti c'è un indirizzo, non una foto ("Copia link" invece di "Copia").
      for (const item of items) {
        if (item.types.includes("text/plain")) {
          const text = (await (await item.getType("text/plain")).text()).trim();
          if (/^https?:\/\//i.test(text)) {
            useUrl(text, text);
            return;
          }
        }
      }
      setStatus('Negli appunti non c\'è una foto. Tieni premuta la foto e scegli "Copia", poi riprova.');
    } catch (err) {
      setStatus("Non è stato possibile leggere gli appunti. Riprova, e se compare il pulsante \"Incolla\" toccalo.");
    }
  }

  document.addEventListener("click", (e) => {
    const button = e.target.closest("[data-photo-picker]");
    if (!button) return;
    trigger = button;
    queryInput.value = initialQuery(button);
    urlInput.value = "";
    results.innerHTML = "";
    setStatus("");
    updateGoogleLink();
    dialog.showModal();
    if (queryInput.value) search();
    else queryInput.focus();
  });
  dialog.querySelector("[data-picker-form]").addEventListener("submit", (e) => {
    e.preventDefault();
    search();
  });
  queryInput.addEventListener("input", updateGoogleLink);
  dialog.querySelector("[data-picker-close]").addEventListener("click", () => dialog.close());
  dialog.querySelector("[data-picker-paste]").addEventListener("click", paste);
  dialog.querySelector("[data-picker-use-url]").addEventListener("click", () => useUrl(urlInput.value.trim(), urlInput.value.trim()));
  // Tocco fuori dalla finestra: si chiude.
  dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
})();
