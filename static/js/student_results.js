(() => {
  const dialog = document.querySelector("[data-result-flag-dialog]");
  const form = document.querySelector("[data-result-flag-form]");
  document.querySelectorAll("[data-result-flag]").forEach((button) => {
    button.addEventListener("click", () => {
      if (!dialog || !form) return;
      form.action = `/student/questions/${encodeURIComponent(button.dataset.resultFlag)}/flag`;
      dialog.showModal();
    });
  });
  document.querySelectorAll("[data-close-result-flag]").forEach((button) => {
    button.addEventListener("click", () => dialog?.close());
  });
})();
