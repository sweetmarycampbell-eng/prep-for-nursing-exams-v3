(() => {
  const form = document.querySelector("[data-public-free-test]");
  if (!form) return;

  const saveTimers = new Map();
  const dirtyCards = new Set();
  const versions = new Map();
  const inFlight = new Map();
  const setStatus = (text) => {
    const status = form.querySelector("[data-public-test-save-status]");
    if (status) status.textContent = text;
  };
  const answerFor = (card) => {
    const id = card.dataset.publicQuestionId;
    const type = card.dataset.questionType;
    if (type === "mcq") return card.querySelector(`input[name="answer_${id}"]:checked`)?.value ?? null;
    if (type === "sata") return [...card.querySelectorAll(`input[name="answer_${id}"]:checked`)].map((input) => input.value);
    if (type === "fill_blank") return card.querySelector(`input[name="answer_${id}"]`)?.value ?? null;
    if (type === "ordered") {
      return [...card.querySelectorAll(`select[name^="answer_${id}_"]`)].map((select) => select.value);
    }
    return null;
  };
  const save = (card) => {
    if (inFlight.has(card)) return inFlight.get(card);
    const csrf = form.querySelector('[name="csrf_token"]')?.value;
    const token = form.querySelector('[name="attempt_token"]')?.value;
    if (!csrf || !token) return Promise.resolve(false);
    const version = versions.get(card) || 0;
    setStatus("Saving progress…");
    const promise = (async () => {
      try {
        const response = await fetch(form.dataset.saveUrl, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrf,
            Accept: "application/json"
          },
          body: JSON.stringify({
            attempt_token: token,
            question_id: Number(card.dataset.publicQuestionId),
            answer: answerFor(card)
          })
        });
        if (!response.ok) throw new Error("Progress could not be saved.");
        if ((versions.get(card) || 0) === version) dirtyCards.delete(card);
        setStatus("Progress saved.");
        return true;
      } catch {
        setStatus("Progress will be submitted with your answers.");
        return false;
      } finally {
        inFlight.delete(card);
        if ((versions.get(card) || 0) !== version) scheduleSave(card);
      }
    })();
    inFlight.set(card, promise);
    return promise;
  };
  const scheduleSave = (card) => {
    if (!card) return;
    versions.set(card, (versions.get(card) || 0) + 1);
    dirtyCards.add(card);
    window.clearTimeout(saveTimers.get(card));
    saveTimers.set(card, window.setTimeout(() => {
      saveTimers.delete(card);
      save(card);
    }, 400));
  };
  form.addEventListener("change", (event) => {
    scheduleSave(event.target.closest("[data-public-question-id]"));
  });
  form.addEventListener("input", (event) => {
    if (event.target.matches('input[type="text"]')) {
      scheduleSave(event.target.closest("[data-public-question-id]"));
    }
  });

  const timer = document.querySelector("[data-public-test-timer]");
  if (!timer) return;
  const output = timer.querySelector("[data-timer-value]");
  const deadline = Date.parse(timer.dataset.deadline);
  if (!output || !Number.isFinite(deadline)) return;

  let submitted = false;
  const submitAtDeadline = async () => {
    let failed = false;
    while (dirtyCards.size && !failed) {
      const batch = [...dirtyCards];
      for (const card of batch) {
        window.clearTimeout(saveTimers.get(card));
        saveTimers.delete(card);
      }
      const outcomes = await Promise.all(batch.map(save));
      failed = outcomes.some((saved) => !saved);
    }
    form.requestSubmit();
  };
  const update = () => {
    const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
    const minutes = Math.floor(remaining / 60);
    const seconds = String(remaining % 60).padStart(2, "0");
    output.textContent = `${minutes}:${seconds}`;
    if (remaining === 0 && !submitted) {
      submitted = true;
      submitAtDeadline();
      return;
    }
    window.setTimeout(update, 1000);
  };
  update();
})();
