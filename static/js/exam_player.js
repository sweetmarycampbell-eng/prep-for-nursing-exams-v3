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
  let saveChain = Promise.resolve(true);
  let finishing = false;
  let lastServerStatus = 0;
  let serverRemaining = player.dataset.remaining === "" ? null : Number(player.dataset.remaining);
  let serverRemainingSyncedAt = performance.now();
  let expiryCheckStarted = false;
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
    if (type === "ordered" && card.dataset.orderTouched !== "true") return null;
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
  const passagePane = player.querySelector("[data-passage-pane]");
  const mobileTabs = player.querySelector("[data-mobile-tabs]");
  const prevButton = player.querySelector("[data-prev-question]");
  const nextButton = player.querySelector("[data-next-question]");
  const setMobilePanel = (panel) => {
    workspace.dataset.mobilePanel = panel;
    player.querySelectorAll("[data-mobile-panel]").forEach((tab) => {
      tab.setAttribute("aria-selected", String(tab.dataset.mobilePanel === panel));
    });
  };
  const showPassage = (card) => {
    const passageId = card.dataset.passageId;
    const template = passageId
      ? [...player.querySelectorAll("[data-passage-template]")].find((item) => item.dataset.passageTemplate === passageId)
      : null;
    const available = Boolean(template && passage);
    workspace.classList.toggle("exam-workspace--single", !available);
    if (passagePane) passagePane.hidden = !available;
    if (mobileTabs) mobileTabs.hidden = !available;
    if (passage) passage.replaceChildren();
    if (!available) {
      setMobilePanel("question");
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
    if (prevButton) prevButton.disabled = activeIndex === 0;
    if (nextButton) nextButton.disabled = activeIndex === cards.length - 1;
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
    if (card.dataset.questionType === "ordered" && hasAnswer(initialAnswer)) card.dataset.orderTouched = "true";
    for (const button of card.querySelectorAll("[data-eliminate]")) {
      const selected = initialEliminated.includes(button.dataset.eliminate);
      button.setAttribute("aria-pressed", String(selected));
      button.textContent = selected ? "Unstrike" : "Strike";
      button.closest("[data-option-row]")?.classList.toggle("is-eliminated", selected);
    }
    if (card.dataset.initialFlagged === "1") {
      const index = cards.indexOf(card);
      if (navButtons[index]) navButtons[index].dataset.flagged = "true";
    }
  });

  const sendSave = async (card) => {
    if (!card || saving) {
      if (card) queuedCards.add(card);
      return false;
    }
    const pending = elapsed.get(card) || 0;
    const delta = Math.min(60, Math.floor(pending * 1000) / 1000);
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
      elapsed.set(card, Math.max(0, (elapsed.get(card) || 0) - delta));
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
  // Saves run one after another, so awaiting save() means this card's
  // latest answer has reached the server.
  const save = (card = currentCard()) => {
    if (!card) return Promise.resolve(false);
    window.clearTimeout(card._saveTimer);
    card._saveTimer = null;
    saveChain = saveChain.then(() => sendSave(card)).catch(() => false);
    return saveChain;
  };
  const flushSaves = async () => {
    cards.forEach((card) => { if (card._saveTimer) save(card); });
    return save(currentCard());
  };
  const scheduleSave = (card = currentCard()) => {
    window.clearTimeout(card._saveTimer);
    setNavigatorState(card, cards.indexOf(card));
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
  player.querySelectorAll("[data-open-current-issue]").forEach((button) => {
    button.addEventListener("click", () => openFlagDialog(currentCard()));
  });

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
      button.textContent = selected ? "Unstrike" : "Strike";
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

  const touchOrder = (card) => {
    card.dataset.orderTouched = "true";
    const confirm = card.querySelector("[data-confirm-order]");
    const status = card.querySelector("[data-order-status]");
    if (confirm) confirm.hidden = true;
    if (status) status.textContent = "Order saved.";
  };
  player.querySelectorAll("[data-confirm-order]").forEach((button) => {
    button.addEventListener("click", () => {
      const card = button.closest("[data-question-card]");
      touchOrder(card);
      scheduleSave(card);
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
      touchOrder(list.closest("[data-question-card]"));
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
      touchOrder(list.closest("[data-question-card]"));
      scheduleSave(list.closest("[data-question-card]"));
    });
    list.addEventListener("dragend", () => { dragSource = null; });
  });

  const goTo = async (index) => {
    if (index < 0 || index >= cards.length || index === activeIndex) return;
    await flushSaves();
    render(index);
  };
  player.querySelector("[data-exit-exam]")?.addEventListener("click", async (event) => {
    event.preventDefault();
    const destination = event.currentTarget.href;
    if (!window.confirm("Leave this attempt? Your answers are saved as you go, and you can resume it from history.")) {
      return;
    }
    const saved = await flushSaves();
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

  const finishDialog = document.querySelector("[data-finish-dialog]");
  const confirmFinish = (submitAll) => {
    const advances = !submitAll && player.dataset.hasNextSection === "true";
    const locked = player.dataset.lockedSections === "true";
    const scope = advances && locked ? cards.filter((card) => card.dataset.sectionOrder === player.dataset.currentSection) : cards;
    const unanswered = scope.filter((card) => !hasAnswer(answerFor(card))).length;
    const where = advances && locked ? "in this section" : "in this exam";
    const warning = unanswered
      ? "You have " + unanswered + " unanswered question" + (unanswered === 1 ? "" : "s") + " " + where + "."
      : "";
    const title = advances ? "Finish this section?" : "Submit this exam?";
    const body = advances
      ? (locked ? "You will move to the next section and cannot return to this one." : "You will move to the next section.")
      : "This submits your exam for scoring. You cannot change your answers afterwards.";
    if (!finishDialog || typeof finishDialog.showModal !== "function") {
      return Promise.resolve(window.confirm([title, warning, body].filter(Boolean).join("\n\n")));
    }
    const warningBox = finishDialog.querySelector("[data-finish-warning]");
    const confirmButton = finishDialog.querySelector("[data-finish-confirm]");
    const cancelButton = finishDialog.querySelector("[data-finish-cancel]");
    finishDialog.querySelector("[data-finish-title]").textContent = title;
    finishDialog.querySelector("[data-finish-body]").textContent = body;
    warningBox.textContent = warning;
    warningBox.hidden = !warning;
    confirmButton.textContent = advances ? "Go to next section" : "Submit exam";
    return new Promise((resolve) => {
      let confirmed = false;
      confirmButton.onclick = () => { confirmed = true; finishDialog.close(); };
      cancelButton.onclick = () => finishDialog.close();
      finishDialog.addEventListener("close", () => resolve(confirmed), { once: true });
      finishDialog.showModal();
    });
  };
  const finish = async (url) => {
    if (finishing) return;
    finishing = true;
    try {
      if (!(await confirmFinish(url === player.dataset.submitUrl))) return;
      const saved = await flushSaves();
      if (!saved && !window.confirm("Your latest answer could not be saved. Continue anyway?")) return;
      updateStatus("saving");
      const response = await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf, Accept: "application/json" },
        credentials: "same-origin", body: "{}"
      });
      const data = await response.json();
      if (response.status === 410 && data.result_url) return window.location.assign(data.result_url);
      if (!response.ok) throw new Error(data.error || "Could not finish this section.");
      if (data.result_url) return window.location.assign(data.result_url);
      if (data.next_url) return window.location.assign(data.next_url);
    } catch (error) {
      updateStatus("offline");
      console.warn(error.message);
    } finally {
      finishing = false;
    }
  };
  player.querySelector("[data-next-section]")?.addEventListener("click", () => finish(player.dataset.nextUrl));
  player.querySelector("[data-finish-form]")?.addEventListener("submit", (event) => {
    event.preventDefault();
    finish(player.dataset.submitUrl);
  });
  player.querySelectorAll("[data-check-answer]").forEach((button) => {
    button.addEventListener("click", async () => {
      const card = button.closest("[data-question-card]");
      const feedback = card.querySelector("[data-tutor-feedback]");
      if (button.disabled) return;
      if (card.dataset.questionType === "ordered") touchOrder(card);
      button.disabled = true;
      try {
        if (!(await save(card))) throw new Error("Your answer could not be saved. Please try again.");
        const response = await fetch(player.dataset.checkUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
          credentials: "same-origin",
          body: JSON.stringify({ question_id: Number(card.dataset.questionId) })
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || "Could not check the answer.");
        feedback.hidden = false;
        feedback.dataset.correct = String(data.is_correct);
        const heading = document.createElement("h3");
        heading.textContent = data.is_correct ? "Correct" : "Review this answer";
        const answer = document.createElement("div");
        answer.className = "answer-line rich-text";
        const answerLabel = document.createElement("strong");
        answerLabel.textContent = "Correct answer: ";
        const answerBody = document.createElement("span");
        answerBody.innerHTML = data.correct_answer_html || "";
        answer.append(answerLabel, answerBody);
        feedback.replaceChildren(heading, answer);
        const figure = card.querySelector('[data-content-figure="question"]');
        if (figure) {
          const copy = figure.cloneNode(true);
          copy.classList.add("content-figure--compact");
          copy.dataset.contentFigure = "feedback";
          feedback.append(copy);
        }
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
          content.className = "rich-text";
          content.innerHTML = html;
          section.append(title, content);
          feedback.append(section);
        }
      } catch (error) {
        console.warn(error.message);
        const message = document.createElement("p");
        message.textContent = error.message || "Could not check the answer.";
        delete feedback.dataset.correct;
        feedback.replaceChildren(message);
        feedback.hidden = false;
      } finally {
        button.disabled = false;
      }
    });
  });

  player.querySelectorAll("[data-mobile-panel]").forEach((button) => {
    button.addEventListener("click", () => setMobilePanel(button.dataset.mobilePanel));
  });
  setMobilePanel("question");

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

  const calc = player.querySelector("[data-calculator]");
  const calcToggle = player.querySelector("[data-calculator-toggle]");
  const calculator = window.ExamCalculator ? window.ExamCalculator.createCalculator() : null;
  const calcDisplay = player.querySelector("[data-calculator-display]");
  const showCalc = () => { if (calcDisplay && calculator) calcDisplay.textContent = calculator.display(); };
  const dockCalc = () => {
    calc.classList.remove("is-floating");
    calc.style.left = calc.style.top = "";
    workspace.classList.toggle("has-calculator", !calc.hidden);
  };
  const setCalcOpen = (open) => {
    if (!calc) return;
    calc.hidden = !open;
    calcToggle?.setAttribute("aria-expanded", String(open));
    dockCalc();
    if (open) calc.querySelector("[data-calc-key]")?.focus();
    else calcToggle?.focus();
  };
  calcToggle?.addEventListener("click", () => setCalcOpen(calc?.hidden));
  player.querySelector("[data-calculator-close]")?.addEventListener("click", () => setCalcOpen(false));
  if (calc && calculator) {
    calc.addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (!button) return;
      if (button.dataset.calcKey) calculator.press(button.dataset.calcKey);
      else if (button.hasAttribute("data-calc-clear")) calculator.clear();
      else if (button.hasAttribute("data-calc-equals")) calculator.equals();
      else return;
      showCalc();
    });
    calc.addEventListener("keydown", (event) => {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      if (event.key === "Escape") setCalcOpen(false);
      else if (/^[0-9.+\-*/]$/.test(event.key)) calculator.press(event.key);
      else if (event.key === "Backspace") calculator.backspace();
      else if (event.key === "=" || (event.key === "Enter" && event.target === calc)) calculator.equals();
      else return;
      event.preventDefault();
      showCalc();
    });
    const handle = calc.querySelector("[data-calculator-handle]");
    let drag = null;
    handle?.addEventListener("pointerdown", (event) => {
      if (event.target.closest("button") || event.pointerType === "touch") return;
      const rect = calc.getBoundingClientRect();
      drag = { x: event.clientX - rect.left, y: event.clientY - rect.top, startX: event.clientX, startY: event.clientY };
      handle.setPointerCapture(event.pointerId);
      event.preventDefault();
    });
    handle?.addEventListener("pointermove", (event) => {
      if (!drag) return;
      if (!calc.classList.contains("is-floating")) {
        if (Math.abs(event.clientX - drag.startX) + Math.abs(event.clientY - drag.startY) < 6) return;
        calc.classList.add("is-floating");
        workspace.classList.remove("has-calculator");
      }
      const left = Math.max(0, Math.min(window.innerWidth - calc.offsetWidth, event.clientX - drag.x));
      const top = Math.max(0, Math.min(window.innerHeight - calc.offsetHeight, event.clientY - drag.y));
      calc.style.left = left + "px";
      calc.style.top = top + "px";
    });
    const endDrag = () => { drag = null; };
    handle?.addEventListener("pointerup", endDrag);
    handle?.addEventListener("pointercancel", endDrag);
    window.addEventListener("resize", () => { if (calc.classList.contains("is-floating")) dockCalc(); });
  }

  document.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const target = event.target;
    if (document.querySelector("dialog[open]")) return;
    if (calc && calc.contains(target)) return;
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

  let lastElapsedTick = performance.now();
  window.setInterval(() => {
    const now = performance.now();
    const delta = Math.max(0, Math.min(1, (now - lastElapsedTick) / 1000));
    lastElapsedTick = now;
    const card = currentCard();
    elapsed.set(card, (elapsed.get(card) || 0) + delta);
    const seconds = elapsed.get(card) || 0;
    if (seconds >= 10 && !saving) save(card);
  }, 250);
  document.addEventListener("visibilitychange", () => { lastElapsedTick = performance.now(); });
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
  const tick = () => {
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
  };
  tick();
  window.setInterval(tick, 1000);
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
