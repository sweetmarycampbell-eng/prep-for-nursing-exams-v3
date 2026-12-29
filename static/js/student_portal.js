(() => {
  const csrf = document.querySelector('[data-preferences-form] input[name="csrf_token"]')?.value || "";
  const send = async (url, body = {}) => {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body),
      credentials: "same-origin"
    });
    if (!response.ok) throw new Error("The request could not be completed.");
    return response;
  };

  document.querySelectorAll("[data-dismiss-nudge]").forEach((button) => {
    button.addEventListener("click", async () => {
      const card = button.closest("[data-nudge]");
      if (!card) return;
      try {
        await send(`/student/nudges/${encodeURIComponent(card.dataset.nudgeId)}/dismiss`);
        card.remove();
      } catch {
        button.textContent = "!";
        button.setAttribute("aria-label", "Could not dismiss this nudge");
      }
    });
  });

  document.querySelectorAll("[data-plan-task]").forEach((checkbox) => {
    const key = `prepfornursingexams-plan-${checkbox.dataset.planTask}`;
    try {
      checkbox.checked = localStorage.getItem(key) === "1";
      checkbox.addEventListener("change", () => {
        localStorage.setItem(key, checkbox.checked ? "1" : "0");
      });
    } catch {
      checkbox.addEventListener("change", () => {});
    }
  });

  document.querySelectorAll("[data-flip-card]").forEach((card) => {
    card.addEventListener("click", () => {
      const flipped = card.classList.toggle("is-flipped");
      card.setAttribute("aria-pressed", String(flipped));
    });
  });

  const copyButton = document.querySelector("[data-copy-referral]");
  if (copyButton) {
    copyButton.addEventListener("click", async () => {
      const link = document.querySelector("#referral-link");
      const status = document.querySelector("[data-copy-toast]");
      if (!link || !status) return;
      try {
        await navigator.clipboard.writeText(link.value);
        status.textContent = "Referral link copied.";
      } catch {
        link.select();
        const copied = document.execCommand("copy");
        status.textContent = copied ? "Referral link copied." : "Select and copy the link.";
      }
    });
  }

  const dialog = document.querySelector("[data-flag-dialog]");
  const flagForm = document.querySelector("[data-flag-form]");
  document.querySelectorAll("[data-open-flag]").forEach((button) => {
    button.addEventListener("click", () => {
      if (!dialog || !flagForm) return;
      flagForm.action = `/student/questions/${encodeURIComponent(button.dataset.openFlag)}/flag`;
      dialog.showModal();
    });
  });
  document.querySelectorAll("[data-close-dialog]").forEach((button) => {
    button.addEventListener("click", () => dialog?.close());
  });
})();
