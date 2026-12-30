(() => {
  const root = document.documentElement;
  const sidebar = document.querySelector("#portal-sidebar");
  const menuButton = document.querySelector(".portal-menu-button");
  const scrim = document.querySelector(".portal-scrim");
  const preferencesForm = document.querySelector("[data-preferences-form]");
  const status = document.querySelector("[data-save-status]");
  const mobileNavigation = window.matchMedia("(max-width: 760px)");

  const setDrawer = (open) => {
    if (!sidebar || !menuButton || !scrim) return;
    const isOpen = mobileNavigation.matches && open;
    sidebar.classList.toggle("is-open", isOpen);
    sidebar.inert = mobileNavigation.matches && !isOpen;
    menuButton.setAttribute("aria-expanded", String(isOpen));
    menuButton.setAttribute("aria-label", isOpen ? "Close workspace navigation" : "Open workspace navigation");
    scrim.hidden = !isOpen;
    if (isOpen) sidebar.querySelector("a")?.focus();
  };

  setDrawer(false);
  mobileNavigation.addEventListener("change", () => setDrawer(false));
  menuButton?.addEventListener("click", () => {
    setDrawer(menuButton.getAttribute("aria-expanded") !== "true");
  });
  scrim?.addEventListener("click", () => {
    setDrawer(false);
    menuButton?.focus();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && menuButton?.getAttribute("aria-expanded") === "true") {
      setDrawer(false);
      menuButton.focus();
    }
  });

  const savePreferences = async (darkMode, fontScale) => {
    if (!preferencesForm) return;
    const darkField = preferencesForm.elements.namedItem("dark_mode");
    const scaleField = preferencesForm.elements.namedItem("font_scale");
    const previous = {
      darkMode: root.dataset.theme === "dark" ? "1" : "0",
      fontScale: root.dataset.fontScale || "md",
    };
    darkField.value = darkMode;
    scaleField.value = fontScale;
    root.dataset.theme = darkMode === "1" ? "dark" : "light";
    root.dataset.fontScale = fontScale;
    document.querySelector("[data-dark-mode-toggle]")?.setAttribute("aria-pressed", String(darkMode === "1"));
    document.querySelectorAll("[data-font-step]").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.fontStep === fontScale));
    });
    if (status) status.textContent = "Saving display preferences…";
    try {
      const response = await fetch(preferencesForm.action, {
        method: "POST",
        body: new FormData(preferencesForm),
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      if (!response.ok) throw new Error("Preference update was rejected.");
      await response.json();
      if (status) status.textContent = "Display preferences saved.";
    } catch (error) {
      root.dataset.theme = previous.darkMode === "1" ? "dark" : "light";
      root.dataset.fontScale = previous.fontScale;
      document.querySelector("[data-dark-mode-toggle]")?.setAttribute("aria-pressed", String(previous.darkMode === "1"));
      document.querySelectorAll("[data-font-step]").forEach((button) => {
        button.setAttribute("aria-pressed", String(button.dataset.fontStep === previous.fontScale));
      });
      if (status) status.textContent = "Could not save preferences. Please try again.";
    }
  };

  document.querySelector("[data-dark-mode-toggle]")?.addEventListener("click", () => {
    const darkMode = root.dataset.theme === "dark" ? "0" : "1";
    const scale = root.dataset.fontScale || "md";
    savePreferences(darkMode, scale);
  });
  document.querySelectorAll("[data-font-step]").forEach((button) => {
    button.addEventListener("click", () => {
      const darkMode = root.dataset.theme === "dark" ? "1" : "0";
      savePreferences(darkMode, button.dataset.fontStep);
    });
  });
})();

(() => {
  const presetsElement = document.querySelector("[data-subject-presets]");
  let presets = {};
  try {
    presets = presetsElement ? JSON.parse(presetsElement.textContent || "{}") : {};
  } catch (error) {
    console.error("Could not read the track subject presets.", error);
  }

  const setSubjectOptions = (select, track, includeAll, selected = select.value) => {
    const subjects = Object.keys(presets[track] || {});
    select.replaceChildren();
    for (const subject of subjects) {
      select.add(new Option(subject, subject));
    }
    if (includeAll) select.add(new Option("All Subjects", "__all__"));
    if (subjects.includes(selected) || (includeAll && selected === "__all__")) {
      select.value = selected;
    } else if (subjects.length) {
      select.value = subjects[0];
    }
  };

  const questionForm = document.querySelector("[data-question-form]");
  if (questionForm) {
    const track = questionForm.querySelector("#question-track");
    const subject = questionForm.querySelector("#question-subject");
    const type = questionForm.querySelector("#question-type");
    const optionsEditor = questionForm.querySelector("[data-options-editor]");
    const optionList = questionForm.querySelector(".admin-option-list");
    const optionTemplate = questionForm.querySelector("[data-option-template]");
    const passageSelect = questionForm.querySelector("[data-passage-select]");

    const filterPassages = () => {
      if (!passageSelect) return;
      for (const option of passageSelect.options) {
        if (!option.value) continue;
        const visible = option.dataset.track === track.value && option.dataset.subject === subject.value;
        option.hidden = !visible;
        option.disabled = !visible;
        if (!visible && option.selected) passageSelect.value = "";
      }
    };

    const updateQuestionType = () => {
      const currentType = type.value;
      optionsEditor.hidden = !["mcq", "sata", "ordered"].includes(currentType);
      questionForm.querySelector("[data-fill-blank-fields]").hidden = currentType !== "fill_blank";
      questionForm.querySelector("[data-hotspot-fields]").hidden = currentType !== "hotspot";
      for (const row of optionList.querySelectorAll("[data-option-row]")) {
        const choice = row.querySelector("[data-correct-choice]");
        choice.type = currentType === "mcq" ? "radio" : "checkbox";
        const orderField = row.querySelector(".admin-order-field");
        orderField.hidden = currentType !== "ordered";
      }
    };

    track.addEventListener("change", () => {
      setSubjectOptions(subject, track.value, false);
      document.documentElement.dataset.track = track.value;
      filterPassages();
    });
    subject.addEventListener("change", filterPassages);
    document.documentElement.dataset.track = track.value;
    filterPassages();
    type.addEventListener("change", updateQuestionType);
    updateQuestionType();

    questionForm.querySelector("[data-add-option]")?.addEventListener("click", () => {
      const used = new Set([...optionList.querySelectorAll('input[name="option_key"]')].map((input) => input.value));
      const key = "ABCDEFGHIJKLMNOPQRSTUVWXYZ".split("").find((letter) => !used.has(letter));
      if (!key) return;
      const row = optionTemplate.content.firstElementChild.cloneNode(true);
      row.querySelector('input[name="option_key"]').value = key;
      row.querySelector("[data-correct-choice]").value = key;
      row.querySelector("[data-correct-choice] + span").textContent = key;
      optionList.append(row);
      updateQuestionType();
      row.querySelector('textarea[name="option_text"]')?.focus();
    });
    optionList.addEventListener("click", (event) => {
      const remove = event.target.closest("[data-remove-option]");
      if (!remove) return;
      const rows = optionList.querySelectorAll("[data-option-row]");
      if (rows.length <= 2) return;
      remove.closest("[data-option-row]").remove();
    });
  }

  const examForm = document.querySelector("[data-exam-form]");
  if (examForm) {
    const track = examForm.querySelector("#exam-track");
    const kind = examForm.querySelector("#exam-kind");
    const subject = examForm.querySelector("#exam-subject");
    const fields = {
      ladder_order: examForm.querySelector('[data-autofill="ladder_order"]'),
      title: examForm.querySelector('[data-autofill="title"]'),
      slug: examForm.querySelector('[data-autofill="slug"]'),
      duration: examForm.querySelector('[data-autofill="duration"]'),
    };
    const isNew = examForm.dataset.isNew === "true";
    const refreshSubjects = () => {
      const allSubjects = ["full_simulation", "diagnostic"].includes(kind.value);
      setSubjectOptions(subject, track.value, allSubjects);
      document.documentElement.dataset.track = track.value;
    };
    const updateSuggestions = async () => {
      if (!isNew) return;
      const query = new URLSearchParams({
        track: track.value,
        subject: subject.value,
        exam_kind: kind.value,
      });
      try {
        const response = await fetch(`${examForm.dataset.nextLadderUrl}?${query}`, {
          credentials: "same-origin",
          headers: { Accept: "application/json" },
        });
        if (!response.ok) throw new Error("Could not load the next exam suggestion.");
        const data = await response.json();
        const values = {
          ladder_order: data.next_ladder_order,
          title: data.suggested_title,
          slug: data.suggested_slug,
          duration: data.suggested_duration,
        };
        for (const [key, field] of Object.entries(fields)) {
          if (!field) continue;
          if (!field.value || field.value === field.dataset.autofillValue) {
            field.value = values[key];
            field.dataset.autofillValue = String(values[key]);
          }
        }
      } catch (error) {
        console.error(error);
      }
    };
    for (const field of Object.values(fields)) {
      field?.addEventListener("input", () => {
        if (field.value !== field.dataset.autofillValue) delete field.dataset.autofillValue;
      });
    }
    track.addEventListener("change", () => {
      refreshSubjects();
      updateSuggestions();
    });
    kind.addEventListener("change", () => {
      refreshSubjects();
      updateSuggestions();
    });
    subject.addEventListener("change", updateSuggestions);
    refreshSubjects();
    updateSuggestions();
  }

  document.querySelectorAll("[data-auto-grow]").forEach((textarea) => {
    const grow = () => {
      textarea.style.height = "auto";
      textarea.style.height = `${textarea.scrollHeight}px`;
    };
    textarea.addEventListener("input", grow);
    grow();
  });

  const renderPlainText = (target, value) => {
    target.replaceChildren();
    for (const paragraph of value.split(/\n\s*\n+/)) {
      const p = document.createElement("p");
      for (const [index, line] of paragraph.split("\n").entries()) {
        if (index) p.append(document.createElement("br"));
        p.append(document.createTextNode(line));
      }
      target.append(p);
    }
  };
  document.querySelectorAll("[data-preview-source]").forEach((textarea) => {
    const preview = textarea.parentElement.querySelector(".admin-student-preview");
    const update = () => renderPlainText(preview, textarea.value);
    textarea.addEventListener("input", update);
    update();
  });
  document.querySelectorAll("[data-preview-toggle]").forEach((button) => {
    button.addEventListener("click", () => {
      const preview = document.getElementById(button.dataset.previewToggle);
      if (!preview) return;
      preview.hidden = !preview.hidden;
      button.textContent = preview.hidden ? "Show live student preview" : "Hide live student preview";
    });
  });
  document.querySelectorAll("[data-format], [data-symbol]").forEach((button) => {
    button.addEventListener("click", () => {
      const field = document.getElementById(button.dataset.target);
      if (!field) return;
      const start = field.selectionStart;
      const end = field.selectionEnd;
      const selectedText = field.value.slice(start, end);
      let insertion;
      if (button.dataset.symbol) {
        insertion = button.dataset.symbol;
      } else {
        const tag = button.dataset.format;
        insertion = `<${tag}>${selectedText || "text"}</${tag}>`;
      }
      field.setRangeText(insertion, start, end, "select");
      field.focus();
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
  });

  const hotspotForm = questionForm?.querySelector("[data-hotspot-fields]");
  if (hotspotForm) {
    const fileInput = hotspotForm.querySelector('input[type="file"]');
    let selector = hotspotForm.querySelector("[data-hotspot-selector]");
    let image = selector?.querySelector("[data-hotspot-image]");
    let selection = selector?.querySelector("[data-hotspot-selection]");
    let activePointer = null;
    let startPoint = null;
    let previewUrl = null;
    const coordinateFields = {
      x: hotspotForm.querySelector('[name="hotspot_x"]'),
      y: hotspotForm.querySelector('[name="hotspot_y"]'),
      width: hotspotForm.querySelector('[name="hotspot_width"]'),
      height: hotspotForm.querySelector('[name="hotspot_height"]'),
    };
    const clamp = (number) => Math.min(100, Math.max(0, number));
    const updateBox = (x1, y1, x2, y2) => {
      const left = Math.min(x1, x2);
      const top = Math.min(y1, y2);
      const width = Math.abs(x2 - x1);
      const height = Math.abs(y2 - y1);
      selection.style.left = `${left}%`;
      selection.style.top = `${top}%`;
      selection.style.width = `${width}%`;
      selection.style.height = `${height}%`;
      coordinateFields.x.value = left.toFixed(3);
      coordinateFields.y.value = top.toFixed(3);
      coordinateFields.width.value = width.toFixed(3);
      coordinateFields.height.value = height.toFixed(3);
    };
    const pointFromEvent = (event) => {
      const bounds = image.getBoundingClientRect();
      return {
        x: clamp(((event.clientX - bounds.left) / bounds.width) * 100),
        y: clamp(((event.clientY - bounds.top) / bounds.height) * 100),
      };
    };
    const installSelectorEvents = () => {
      selector.addEventListener("pointerdown", (event) => {
        if (!image || !image.naturalWidth) return;
        event.preventDefault();
        activePointer = event.pointerId;
        selector.setPointerCapture(activePointer);
        startPoint = pointFromEvent(event);
        updateBox(startPoint.x, startPoint.y, startPoint.x, startPoint.y);
      });
      selector.addEventListener("pointermove", (event) => {
        if (event.pointerId !== activePointer || !startPoint) return;
        const point = pointFromEvent(event);
        updateBox(startPoint.x, startPoint.y, point.x, point.y);
      });
      const finish = (event) => {
        if (event.pointerId !== activePointer) return;
        activePointer = null;
        startPoint = null;
      };
      selector.addEventListener("pointerup", finish);
      selector.addEventListener("pointercancel", finish);
    };
    const createSelector = (src) => {
      selector = document.createElement("div");
      selector.className = "hotspot-selector";
      selection = document.createElement("div");
      selection.className = "hotspot-selection";
      selection.dataset.hotspotSelection = "";
      image = document.createElement("img");
      image.alt = "Uploaded hotspot question image";
      image.draggable = false;
      image.dataset.hotspotImage = "";
      image.src = src;
      selector.append(image, selection);
      const before = fileInput.closest("label");
      before.before(selector);
      installSelectorEvents();
    };
    if (selector) installSelectorEvents();
    fileInput?.addEventListener("change", () => {
      const file = fileInput.files?.[0];
      if (!file) return;
      // The content security policy allows data: images but not blob: URLs.
      const reader = new FileReader();
      reader.addEventListener("load", () => {
        previewUrl = reader.result;
        if (!selector) createSelector(previewUrl);
        else image.src = previewUrl;
      });
      reader.readAsDataURL(file);
    });
  }

  const bulkForm = document.querySelector("#question-bulk-form");
  if (bulkForm) {
    const rows = [...document.querySelectorAll("[data-row-select]")];
    const selectAll = document.querySelector("[data-select-all]");
    selectAll?.addEventListener("change", () => {
      rows.forEach((checkbox) => { checkbox.checked = selectAll.checked; });
    });
    rows.forEach((checkbox) => checkbox.addEventListener("change", () => {
      if (selectAll) selectAll.checked = rows.length > 0 && rows.every((item) => item.checked);
    }));
    bulkForm.addEventListener("submit", (event) => {
      const button = event.submitter;
      if (!rows.some((checkbox) => checkbox.checked)) {
        event.preventDefault();
        window.alert("Select at least one question first.");
        return;
      }
      if (button?.dataset.confirm && !window.confirm(button.dataset.confirm)) event.preventDefault();
    });
  }

  document.addEventListener("submit", (event) => {
    const form = event.target.closest("form[data-confirm]");
    if (form && !window.confirm(form.dataset.confirm)) event.preventDefault();
  });
})();
