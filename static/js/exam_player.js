(() => {
  const player = document.querySelector("[data-exam-player]");
  if (!player) return;
  const cards = [...player.querySelectorAll("[data-question-card]")];
  if (!cards.length) return;

  const csrf = player.dataset.csrf;
  const state = document.querySelector("[data-exam-save-status]");
  const progress = document.querySelector("[data-progress-label]");
  const timer = document.querySelector("[data-exam-timer]");
  const passage = document.querySelector("[data-active-passage]");
  const workspace = player.querySelector(".exam-workspace");
  const navButtons = [...player.querySelectorAll("[data-goto-question]")];
  const elapsed = new Map(cards.map((card) => [card, 0]));
  const queuedCards = new Set();
  let activeIndex = 0;
  let saving = false;
  let lastServerStatus = 0;
  let serverRemaining = player.dataset.remaining === "" ? null : Number(player.dataset.remaining);
  let serverRemainingSyncedAt = performance.now();
  let expiryCheckStarted = false;
  let calcAccumulator = null;
  let calcOperator = null;
  let calcWaiting = true;
  let calcValue = "0";
  let dragSource = null;

  const updateStatus = (value) => {
    if (!state) return;
    state.textContent = value === "saving" ? "Saving..." : value === "offline" ? "Offline" : "Saved";
    state.dataset.state = value;
  };
  const currentCard = () => cards[activeIndex];
  const parseInitial = (card, key, fallback) => {
    try {
      return card.dataset[key] ? JSON.parse(card.dataset[key]) : fallback;
    } catch {
      return fallback;
    }
  };
  const hasAnswer = (answer) => {
    if (answer === null || answer === undefined) return false;
    if (typeof answer === "string") return answer.trim().length > 0;
    if (Array.isArray(answer) || typeof answer === "object") return Object.keys(answer).length > 0;
    return true;
  };
  const answerFor = (card) => {
    const type = card.dataset.questionType;
    if (type === "mcq") return card.querySelector('input[type="radio"]:checked')?.value ?? null;
    if (type === "sata") return [...card.querySelectorAll('input[type="checkbox"]:checked')].map((input) => input.value).sort();
    if (type === "fill_blank") return card.querySelector("[data-fill-answer]")?.value ?? null;
    if (type === "ordered") return [...card.querySelectorAll("[data-ordered-key]")].map((item) => item.dataset.orderedKey);
    if (type === "hotspot") {
      const pin = card.querySelector("[data-hotspot-pin]");
      if (!pin || !pin.style.left || !pin.style.top) return null;
      return { x: Number.parseFloat(pin.style.left), y: Number.parseFloat(pin.style.top) };
    }
    return null;
  };
  const eliminatedFor = (card) => [...card.querySelectorAll('[data-eliminate][aria-pressed="true"]')].map((button) => button.dataset.eliminate);
  const setNavigatorState = (card, index) => {
    const answer = answerFor(card);
    const button = navButtons[index];
    if (button) {
      button.dataset.answered = String(hasAnswer(answer));
      button.dataset.flagged = String(card.dataset.initialFlagged === "1");
    }
  };
  const setFlagButton = (card) => {
    const button = player.querySelector("[data-toggle-flag]");
    const flagged = card.dataset.initialFlagged === "1";
    if (!button) return;
    button.setAttribute("aria-pressed", String(flagged));
    button.textContent = flagged ? "Flagged for review" : "Flag for review";
  };
  const showPassage = (card) => {
    if (!passage) return;
    passage.replaceChildren();
    const passageId = card.dataset.passageId;
    const template = passageId
      ? [...card.querySelectorAll("[data-passage-template]")].find((item) => item.dataset.passageTemplate === passageId)
      : null;
    if (!template) {
      const empty = document.createElement("p");
      empty.className = "portal-muted";
      empty.textContent = "No passage attached to this question.";
      passage.append(empty);
      return;
    }
    passage.append(template.content.cloneNode(true));
  };
  const render = (index) => {
    activeIndex = Math.max(0, Math.min(cards.length - 1, index));
    cards.forEach((card, cardIndex) => {
      card.hidden = cardIndex !== activeIndex;
      setNavigatorState(card, cardIndex);
    });
    navButtons.forEach((button, buttonIndex) => button.setAttribute("aria-current", String(buttonIndex === activeIndex)));
    if (progress) progress.textContent = `Question ${activeIndex + 1} of ${cards.length}`;
    setFlagButton(currentCard());
    showPassage(currentCard());
  };

  cards.forEach((card) => {
    const initialAnswer = parseInitial(card, "initialAnswer", null);
    const initialEliminated = parseInitial(card, "initialEliminated", []);
    if (card.dataset.questionType === "fill_blank" && initialAnswer !== null) {
      const input = card.querySelector("[data-fill-answer]");
      if (input) input.value = initialAnswer;
    }
    for (const button of card.querySelectorAll("[data-eliminate]")) {
      const selected = initialEliminated.includes(button.dataset.eliminate);
      button.setAttribute("aria-pressed", String(selected));
      button.closest("[data-option-row]")?.classList.toggle("is-eliminated", selected);
    }
    if (card.dataset.initialFlagged === "1") {
      const index = cards.indexOf(card);
      if (navButtons[index]) navButtons[index].dataset.flagged = "true";
    }
  });

  const save = async (card = currentCard()) => {
    if (!card || saving) {
      if (card) queuedCards.add(card);
      return false;
    }
    const pending = elapsed.get(card) || 0;
    const delta = Math.min(60, Math.floor(pending));
    const confidence = card.querySelector("[data-confidence]")?.value || null;
    const body = {
      question_id: Number(card.dataset.questionId),
      answer: answerFor(card),
      is_eliminated: eliminatedFor(card),
      confidence_level: confidence,
      time_delta_sec: delta
    };
    saving = true;
    updateStatus("saving");
    try {
      const response = await fetch(player.dataset.answerUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf, Accept: "application/json" },
        credentials: "same-origin",
        body: JSON.stringify(body),
        keepalive: true
      });
      if (response.status === 410) {
        const data = await response.json();
        window.location.assign(data.result_url || window.location.href);
        return false;
      }
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        if (response.status === 409) throw new Error(data.error || "This section is locked.");
        throw new Error(data.error || "Could not save your answer.");
      }
      elapsed.set(card, Math.max(0, pending - delta));
      card.dataset.initialFlagged = card.dataset.initialFlagged || "0";
      setNavigatorState(card, cards.indexOf(card));
      updateStatus("saved");
      return true;
    } catch (error) {
      updateStatus("offline");
      if (error.message && error.message !== "Failed to fetch") console.warn(error.message);
      return false;
    } finally {
      saving = false;
      if (queuedCards.size) {
        const queued = [...queuedCards];
        queuedCards.clear();
        window.setTimeout(() => queued.forEach((queuedCard) => save(queuedCard)), 100);
      }
    }
  };
  const scheduleSave = (card = currentCard()) => {
    window.clearTimeout(card._saveTimer);
    card._saveTimer = window.setTimeout(() => save(card), 350);
  };

  const openFlagDialog = (card) => {
    const dialog = document.querySelector("[data-player-flag-dialog]");
    const form = document.querySelector("[data-player-flag-form]");
    if (!dialog || !form || !card) return;
    form.action = `/student/questions/${encodeURIComponent(card.dataset.questionId)}/flag`;
    dialog.showModal();
  };
  document.querySelector("[data-close-player-flag]")?.addEventListener("click", () => {
    document.querySelector("[data-player-flag-dialog]")?.close();
  });
  player.querySelector("[data-open-current-issue]")?.addEventListener("click", () => openFlagDialog(currentCard()));

  player.querySelector("[data-toggle-flag]")?.addEventListener("click", async () => {
    const card = currentCard();
    const desired = card.dataset.initialFlagged !== "1";
    try {
      const response = await fetch(player.dataset.flagUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        credentials: "same-origin",
        body: JSON.stringify({ question_id: Number(card.dataset.questionId), is_flagged: desired })
      });
      if (response.status === 410) {
        const data = await response.json();
        window.location.assign(data.result_url || window.location.href);
        return;
      }
      if (!response.ok) throw new Error("Could not update the review flag.");
      const data = await response.json();
      card.dataset.initialFlagged = data.is_flagged ? "1" : "0";
      navButtons[activeIndex].dataset.flagged = String(data.is_flagged);
      setFlagButton(card);
    } catch (error) {
      updateStatus("offline");
      console.warn(error.message);
    }
  });

  player.querySelectorAll("[data-eliminate]").forEach((button) => {
    button.addEventListener("click", () => {
      const selected = button.getAttribute("aria-pressed") !== "true";
      button.setAttribute("aria-pressed", String(selected));
      button.closest("[data-option-row]")?.classList.toggle("is-eliminated", selected);
      scheduleSave(button.closest("[data-question-card]"));
    });
  });
  player.querySelectorAll(".exam-options input, [data-fill-answer], [data-confidence]").forEach((input) => {
    input.addEventListener("change", () => scheduleSave(input.closest("[data-question-card]")));
    input.addEventListener("input", () => {
      if (input.matches("[data-fill-answer]")) scheduleSave(input.closest("[data-question-card]"));
    });
  });

  player.querySelectorAll("[data-hotspot]").forEach((area) => {
    const image = area.querySelector("img");
    const pin = area.querySelector("[data-hotspot-pin]");
    image?.addEventListener("click", (event) => {
      const bounds = image.getBoundingClientRect();
      if (!bounds.width || !bounds.height) return;
      const x = Math.min(100, Math.max(0, ((event.clientX - bounds.left) / bounds.width) * 100));
      const y = Math.min(100, Math.max(0, ((event.clientY - bounds.top) / bounds.height) * 100));
      pin.style.left = `${x.toFixed(3)}%`;
      pin.style.top = `${y.toFixed(3)}%`;
      scheduleSave(area.closest("[data-question-card]"));
    });
  });

  player.querySelectorAll("[data-ordered-list]").forEach((list) => {
    list.addEventListener("click", (event) => {
      const button = event.target.closest("[data-move]");
      if (!button) return;
      const item = button.closest("li");
      if (button.dataset.move === "up" && item.previousElementSibling) {
        list.insertBefore(item, item.previousElementSibling);
      } else if (button.dataset.move === "down" && item.nextElementSibling) {
        list.insertBefore(item.nextElementSibling, item);
      }
      scheduleSave(list.closest("[data-question-card]"));
    });
    list.addEventListener("dragstart", (event) => {
      const item = event.target.closest("[data-ordered-key]");
      if (!item) return;
      dragSource = item;
      event.dataTransfer.effectAllowed = "move";
    });
    list.addEventListener("dragover", (event) => {
      if (dragSource && event.target.closest("[data-ordered-key]")) event.preventDefault();
    });
    list.addEventListener("drop", (event) => {
      const target = event.target.closest("[data-ordered-key]");
      if (!dragSource || !target || dragSource === target) return;
      event.preventDefault();
      const rect = target.getBoundingClientRect();
      list.insertBefore(dragSource, event.clientY < rect.top + rect.height / 2 ? target : target.nextElementSibling);
      dragSource = null;
      scheduleSave(list.closest("[data-question-card]"));
    });
    list.addEventListener("dragend", () => { dragSource = null; });
  });

  const goTo = async (index) => {
    if (index < 0 || index >= cards.length || index === activeIndex) return;
    await save(currentCard());
    render(index);
  };
  player.querySelector("[data-exit-exam]")?.addEventListener("click", async (event) => {
    event.preventDefault();
    const destination = event.currentTarget.href;
    if (!window.confirm("Leave this attempt? Your answers are saved as you go, and you can resume it from history.")) {
      return;
    }
    const saved = await save(currentCard());
    if (saved) window.location.assign(destination);
  });
  player.querySelector("[data-prev-question]")?.addEventListener("click", () => goTo(activeIndex - 1));
  player.querySelector("[data-next-question]")?.addEventListener("click", () => goTo(activeIndex + 1));
  navButtons.forEach((button) => button.addEventListener("click", () => goTo(Number(button.dataset.gotoQuestion))));
  const navigatorToggle = player.querySelector("[data-navigator-toggle]");
  const navigatorGrid = player.querySelector("[data-navigator-grid]");
  navigatorToggle?.addEventListener("click", () => {
    const opening = navigatorGrid.hidden;
    navigatorGrid.hidden = !opening;
    navigatorToggle.setAttribute("aria-expanded", String(opening));
  });
  render(0);

  player.querySelector("[data-next-section]")?.addEventListener("click", async () => {
    await save(currentCard());
    updateStatus("saving");
    try {
      const response = await fetch(player.dataset.nextUrl, {
        method: "POST", headers: { "X-CSRFToken": csrf, Accept: "application/json" }, credentials: "same-origin"
      });
      const data = await response.json();
      if (response.status === 410 && data.result_url) return window.location.assign(data.result_url);
      if (!response.ok) throw new Error(data.error || "Could not continue to the next section.");
      if (data.result_url) return window.location.assign(data.result_url);
      if (data.next_url) return window.location.assign(data.next_url);
    } catch (error) {
      updateStatus("offline");
      console.warn(error.message);
    }
  });

  player.querySelector("[data-finish-form]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!window.confirm(event.currentTarget.dataset.confirm)) return;
    await save(currentCard());
    const form = event.currentTarget;
    const response = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      credentials: "same-origin",
      headers: { Accept: "application/json" }
    });
    if (!response.ok) {
      updateStatus("offline");
      return;
    }
    const data = await response.json();
    window.location.assign(data.result_url);
  });

  player.querySelectorAll("[data-check-answer]").forEach((button) => {
    button.addEventListener("click", async () => {
      const card = button.closest("[data-question-card]");
      await save(card);
      try {
        const response = await fetch(player.dataset.checkUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
          credentials: "same-origin",
          body: JSON.stringify({ question_id: Number(card.dataset.questionId) })
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || "Could not check the answer.");
        const feedback = card.querySelector("[data-tutor-feedback]");
        feedback.hidden = false;
        feedback.dataset.correct = String(data.is_correct);
        const heading = document.createElement("h3");
        heading.textContent = data.is_correct ? "Correct" : "Review this answer";
        const answer = document.createElement("p");
        answer.textContent = `Correct answer: ${JSON.stringify(data.correct_answer)}`;
        feedback.replaceChildren(heading, answer);
        for (const [label, html] of [
          ["Concept", data.rationale_concept],
          ["Rationale", data.rationale_steps],
          ["Distractor notes", data.distractor_notes],
          ["Memory cue", data.mnemonic]
        ]) {
          if (!html) continue;
          const section = document.createElement("section");
          const title = document.createElement("h4");
          title.textContent = label;
          const content = document.createElement("div");
          content.innerHTML = html;
          section.append(title, content);
          feedback.append(section);
        }
      } catch (error) {
        updateStatus("offline");
        console.warn(error.message);
      }
    });
  });

  player.querySelectorAll("[data-mobile-panel]").forEach((button) => {
    button.addEventListener("click", () => {
      workspace.dataset.mobilePanel = button.dataset.mobilePanel;
      player.querySelectorAll("[data-mobile-panel]").forEach((tab) => {
        tab.setAttribute("aria-selected", String(tab === button));
      });
    });
  });
  workspace.dataset.mobilePanel = "question";

  const playerDarkToggle = player.querySelector("[data-player-dark-toggle]");
  playerDarkToggle?.addEventListener("click", () => {
    document.querySelector("[data-dark-mode-toggle]")?.click();
  });
  if (playerDarkToggle) {
    const syncDarkToggle = () => playerDarkToggle.setAttribute(
      "aria-pressed",
      String(document.documentElement.dataset.theme === "dark")
    );
    new MutationObserver(syncDarkToggle).observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"]
    });
  }

  player.querySelector("[data-calculator-toggle]")?.addEventListener("click", (event) => {
    const calc = player.querySelector("[data-calculator]");
    if (!calc) return;
    calc.hidden = !calc.hidden;
    event.currentTarget.setAttribute("aria-expanded", String(!calc.hidden));
    if (!calc.hidden) calc.querySelector("button")?.focus();
  });
  const calcDisplay = player.querySelector("[data-calculator-display]");
  const showCalc = () => { if (calcDisplay) calcDisplay.textContent = calcValue; };
  const applyCalc = (operator, left, right) => {
    if (operator === "+") return left + right;
    if (operator === "−") return left - right;
    if (operator === "×") return left * right;
    if (operator === "÷") return right === 0 ? NaN : left / right;
    return right;
  };
  player.querySelectorAll("[data-calc-key]").forEach((button) => {
    button.addEventListener("click", () => {
      const key = button.dataset.calcKey;
      if ("0123456789.".includes(key) && key.length === 1) {
        if (calcWaiting) {
          calcValue = key === "." ? "0." : key;
          calcWaiting = false;
        } else if (key !== "." || !calcValue.includes(".")) calcValue += key;
      } else {
        const operator = key === "÷" ? "÷" : key === "×" ? "×" : key === "−" ? "−" : key;
        if (calcAccumulator !== null && calcOperator && !calcWaiting) {
          calcAccumulator = applyCalc(calcOperator, calcAccumulator, Number(calcValue));
          calcValue = Number.isFinite(calcAccumulator) ? String(calcAccumulator) : "Error";
        } else if (calcAccumulator === null) calcAccumulator = Number(calcValue);
        calcOperator = operator;
        calcWaiting = true;
      }
      showCalc();
    });
  });
  player.querySelector("[data-calc-equals]")?.addEventListener("click", () => {
    if (calcAccumulator !== null && calcOperator && Number.isFinite(Number(calcValue))) {
      calcAccumulator = applyCalc(calcOperator, calcAccumulator, Number(calcValue));
      calcValue = Number.isFinite(calcAccumulator) ? String(calcAccumulator) : "Error";
      calcOperator = null;
      calcWaiting = true;
      showCalc();
    }
  });
  player.querySelector("[data-calc-clear]")?.addEventListener("click", () => {
    calcValue = "0"; calcAccumulator = null; calcOperator = null; calcWaiting = true; showCalc();
  });
  player.querySelector('[data-calc-key="⌫"]')?.addEventListener("click", () => {
    if (!calcWaiting && calcValue.length > 1) calcValue = calcValue.slice(0, -1);
    else calcValue = "0";
    showCalc();
  });

  document.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const target = event.target;
    if (target instanceof HTMLElement && (target.matches("input,textarea,select") || target.isContentEditable)) return;
    const key = event.key.toLowerCase();
    if (["1", "2", "3", "4", "a", "b", "c", "d"].includes(key)) {
      const keys = ["1", "2", "3", "4"].includes(key) ? ["A", "B", "C", "D"] : ["a", "b", "c", "d"].map((item) => item.toUpperCase());
      const optionKey = keys[Number.isInteger(Number(key)) ? Number(key) - 1 : key.charCodeAt(0) - 97];
      const input = currentCard().querySelector(`.exam-options input[value="${optionKey}"]`);
      if (input) { input.checked = input.type === "radio" ? true : !input.checked; input.dispatchEvent(new Event("change", { bubbles: true })); }
    } else if (key === "n" || key === "arrowright") { event.preventDefault(); goTo(activeIndex + 1); }
    else if (key === "p" || key === "arrowleft") { event.preventDefault(); goTo(activeIndex - 1); }
    else if (key === "f") player.querySelector("[data-toggle-flag]")?.click();
    else if (key === "enter" && event.target === document.body) {
      const check = currentCard().querySelector("[data-check-answer]");
      if (check) check.click(); else goTo(activeIndex + 1);
    }
  });

  window.setInterval(() => {
    const card = currentCard();
    elapsed.set(card, (elapsed.get(card) || 0) + 1);
    const seconds = elapsed.get(card) || 0;
    if (seconds >= 10) save(card);
  }, 1000);
  window.addEventListener("online", () => save(currentCard()));
  window.setInterval(async () => {
    const now = Date.now();
    if (now - lastServerStatus < 15000) return;
    lastServerStatus = now;
    try {
      const response = await fetch(player.dataset.statusUrl, { credentials: "same-origin", headers: { Accept: "application/json" } });
      if (response.status === 410) {
        const data = await response.json();
        return window.location.assign(data.result_url);
      }
      if (!response.ok) return;
      const data = await response.json();
      serverRemaining = data.remaining_seconds;
      serverRemainingSyncedAt = performance.now();
    } catch {
      updateStatus("offline");
    }
  }, 15000);
  window.setInterval(() => {
    if (!timer || serverRemaining === null || Number.isNaN(serverRemaining)) return;
    const remaining = Math.max(0, Math.ceil(serverRemaining - (performance.now() - serverRemainingSyncedAt) / 1000));
    timer.textContent = `${String(Math.floor(remaining / 60)).padStart(2, "0")}:${String(remaining % 60).padStart(2, "0")}`;
    timer.classList.toggle("is-urgent", remaining <= 60);
    if (remaining === 0 && !expiryCheckStarted) {
      expiryCheckStarted = true;
      lastServerStatus = 0;
      fetch(player.dataset.statusUrl, { credentials: "same-origin" })
        .then((response) => response.status === 410 ? response.json() : null)
        .then((data) => { if (data?.result_url) window.location.assign(data.result_url); })
        .catch(() => updateStatus("offline"))
        .finally(() => { expiryCheckStarted = false; });
    }
  }, 1000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden" && player.dataset.mode === "simulation") {
      fetch(player.dataset.proctorUrl, {
        method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        credentials: "same-origin", body: JSON.stringify({ event: "tab_switch" }), keepalive: true
      }).catch(() => updateStatus("offline"));
    }
  });
  let enteredFullscreen = Boolean(document.fullscreenElement);
  document.addEventListener("fullscreenchange", () => {
    if (player.dataset.mode !== "simulation" || player.dataset.fullscreen !== "true") return;
    if (document.fullscreenElement) enteredFullscreen = true;
    else if (enteredFullscreen) {
      fetch(player.dataset.proctorUrl, {
        method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        credentials: "same-origin", body: JSON.stringify({ event: "fullscreen_exit" }), keepalive: true
      }).catch(() => updateStatus("offline"));
    }
  });
  if (player.dataset.mode === "simulation" && player.dataset.fullscreen === "true" && document.documentElement.requestFullscreen) {
    window.setTimeout(() => {
      if (window.confirm("This exam can use fullscreen to reduce distractions. Enter fullscreen now?")) {
        document.documentElement.requestFullscreen().catch(() => {
          if (state) {
            state.textContent = "Fullscreen unavailable; continue in this window.";
            state.dataset.state = "offline";
          }
        });
      }
    }, 100);
  }
})();
