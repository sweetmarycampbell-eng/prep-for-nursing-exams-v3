(() => {
  // Admin editor: preview, removal and required alt text.
  document.querySelectorAll("[data-image-fields]").forEach((box) => {
    const form = box.closest("form");
    const input = box.querySelector("[data-image-input]");
    const preview = box.querySelector("[data-image-preview]");
    const remove = box.querySelector("[data-image-remove]");
    const alt = box.querySelector("[data-image-alt]");
    const hint = box.querySelector("[data-image-alt-hint]");
    const general = box.querySelector("[data-image-general]");
    const note = box.querySelector("[data-image-hotspot-note]");
    const type = box.hasAttribute("data-image-for-question") ? form.querySelector("#question-type") : null;
    const hotspotRemove = type ? form.querySelector('[data-hotspot-fields] [name="remove_image"]') : null;
    const stored = preview.dataset.originalSrc || "";

    const sync = () => {
      const hotspot = Boolean(type && type.value === "hotspot");
      general.hidden = hotspot;
      input.disabled = hotspot;
      if (remove) remove.disabled = hotspot;
      if (hotspotRemove) hotspotRemove.disabled = !hotspot;
      if (note) note.hidden = !hotspot;
      hint.textContent = hotspot ? "(optional)" : "(required with an image)";
      const chosen = Boolean(input.files && input.files.length);
      const kept = Boolean(stored) && !(remove && remove.checked);
      alt.required = !hotspot && (chosen || kept);
      if (!chosen) {
        if (stored) preview.src = stored;
        else preview.removeAttribute("src");
        preview.hidden = !kept;
      }
    };
    input.addEventListener("change", () => {
      const file = input.files && input.files[0];
      input.setCustomValidity(file && file.size > 5 * 1024 * 1024 ? "Choose an image of 5 MB or less." : "");
      if (file) {
        if (remove) remove.checked = false;
        const reader = new FileReader();
        reader.addEventListener("load", () => {
          if (input.files[0] !== file) return;
          preview.src = reader.result;
          preview.hidden = false;
        });
        reader.readAsDataURL(file);
      }
      sync();
    });
    if (remove) remove.addEventListener("change", sync);
    if (type) type.addEventListener("change", sync);
    sync();
  });

  // Student pages: enlarge in a dialog so the exam page is never left.
  let dialog = null;
  let large = null;
  let caption = null;
  let zoom = null;
  const setZoom = (on) => {
    dialog.classList.toggle("is-zoomed", on);
    zoom.textContent = on ? "Fit to screen" : "Zoom in";
    zoom.setAttribute("aria-pressed", String(on));
  };
  const build = () => {
    dialog = document.createElement("dialog");
    dialog.className = "figure-lightbox";
    dialog.setAttribute("aria-label", "Enlarged image");
    const bar = document.createElement("div");
    bar.className = "figure-lightbox__bar";
    zoom = document.createElement("button");
    zoom.type = "button";
    zoom.addEventListener("click", () => setZoom(!dialog.classList.contains("is-zoomed")));
    const close = document.createElement("button");
    close.type = "button";
    close.textContent = "Close";
    close.autofocus = true;
    close.addEventListener("click", () => dialog.close());
    bar.append(zoom, close);
    const stage = document.createElement("div");
    stage.className = "figure-lightbox__stage";
    large = document.createElement("img");
    large.addEventListener("click", () => setZoom(!dialog.classList.contains("is-zoomed")));
    stage.append(large);
    caption = document.createElement("p");
    dialog.append(bar, stage, caption);
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog || event.target === stage) dialog.close();
    });
    document.body.append(dialog);
  };
  document.addEventListener("click", (event) => {
    const opener = event.target instanceof Element ? event.target.closest("[data-figure-open]") : null;
    if (!opener) return;
    const source = opener.querySelector("img");
    if (!dialog) build();
    if (typeof dialog.showModal !== "function") return;
    large.src = source.currentSrc || source.src;
    large.alt = source.alt;
    const text = opener.closest("figure").querySelector("figcaption");
    caption.textContent = text ? text.textContent : "";
    caption.hidden = !text;
    setZoom(false);
    dialog.showModal();
  });
})();
