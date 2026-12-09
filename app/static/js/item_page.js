/* =============================================================================
   Pagina di un oggetto del catalogo (v3.28.0)
   =============================================================================
   1. Riquadri foto da riempire prima di salvare (pagina Nuovo oggetto):
      file dal telefono, foto trovata online, foto incollata.
   2. Righe "Modelli" da aggiungere e togliere nella pagina Nuovo oggetto.
   3. La finestra "Cerca una foto online" (catalog/_photo_picker.html),
      in due modi:
      - "submit" (oggetto o modello già salvato): la foto scelta parte
        subito verso il server, che la scarica e la conserva;
      - "fill" (oggetto nuovo): la scelta resta nel riquadro e parte col
        resto del modulo, premendo "Salva oggetto".
   ============================================================================= */
(function () {
  const csrfToken = () => document.querySelector('meta[name="csrf-token"]')?.content || "";
  const refreshIcons = () => { if (window.lucide) window.lucide.createIcons(); };

  /* ---------------------------------------------------------------------------
     Riquadri foto (modo "fill")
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

  function slotSetUrl(slot, url, thumb) {
    slot.querySelector("[data-photo-slot-file]").value = "";
    slot.querySelector("[data-photo-slot-url]").value = url;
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
    slotShow(slot, chosen ? URL.createObjectURL(chosen) : "");
  }

  document.addEventListener("click", (e) => {
    const choose = e.target.closest("[data-photo-slot-choose]");
    if (choose) {
      choose.closest("[data-photo-slot]").querySelector("[data-photo-slot-file]").click();
      return;
    }
    const clear = e.target.closest("[data-photo-slot-clear]");
    if (clear) {
      const slot = clear.closest("[data-photo-slot]");
      slot.querySelector("[data-photo-slot-file]").value = "";
      slot.querySelector("[data-photo-slot-url]").value = "";
      slotShow(slot, "");
    }
  });
  document.addEventListener("change", (e) => {
    if (e.target.matches("[data-photo-slot-file]")) slotSetFile(e.target.closest("[data-photo-slot]"), null);
  });

  /* ---------------------------------------------------------------------------
     Righe "Modelli" della pagina Nuovo oggetto
     --------------------------------------------------------------------------- */
  const list = document.querySelector("[data-new-variant-list]");
  const template = document.querySelector("[data-new-variant-template]");
  if (list && template) {
    let next = list.querySelectorAll("[data-new-variant-row]").length;
    document.querySelector("[data-add-variant-row]")?.addEventListener("click", () => {
      const html = template.innerHTML.replace(/__i__/g, String(next++));
      list.insertAdjacentHTML("beforeend", html);
      refreshIcons();
      list.lastElementChild?.querySelector("[data-variant-description]")?.focus();
    });
    list.addEventListener("click", (e) => {
      const remove = e.target.closest("[data-remove-variant-row]");
      if (!remove) return;
      const row = remove.closest("[data-new-variant-row]");
      // L'ultima riga rimasta si svuota invece di sparire: resta il posto dove scrivere.
      if (list.querySelectorAll("[data-new-variant-row]").length > 1) {
        row.remove();
      } else {
        row.querySelectorAll("input").forEach((input) => {
          if (input.type === "number") input.value = "1";
          else input.value = "";
        });
        slotShow(row.querySelector("[data-photo-slot]"), "");
      }
    });
  }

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
    if (button.dataset.pickerQuery) return button.dataset.pickerQuery.trim();
    const itemName = document.querySelector('[name="item_title"]')?.value.trim() || "";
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

  function submitForm(action, fields) {
    const form = document.createElement("form");
    form.method = "post";
    form.action = action;
    form.style.display = "none";
    Object.entries(Object.assign({ csrf_token: csrfToken() }, fields)).forEach(([name, value]) => {
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = name;
      input.value = value;
      form.appendChild(input);
    });
    document.body.appendChild(form);
    form.submit();
  }

  function useUrl(url, thumb) {
    if (!url) return;
    if (trigger.dataset.pickerMode === "submit") {
      setStatus("Scarico la foto…");
      results.querySelectorAll("button").forEach((b) => { b.disabled = true; });
      submitForm(trigger.dataset.pickerAction, { indirizzo: url });
      return;
    }
    slotSetUrl(trigger.closest("[data-photo-slot]"), url, thumb);
    dialog.close();
  }

  function useFile(file) {
    if (trigger.dataset.pickerMode === "submit") {
      const input = document.querySelector(trigger.dataset.pickerFileInput);
      const dt = new DataTransfer();
      dt.items.add(file);
      input.files = dt.files;
      setStatus("Carico la foto…");
      input.form.requestSubmit();
      return;
    }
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
