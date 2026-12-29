(() => {
  document.querySelectorAll("[data-distractor-details]").forEach((details) => {
    let loaded = false;
    details.addEventListener("toggle", async () => {
      if (!details.open || loaded) return;
      const target = details.querySelector("[data-distractor-results]");
      target.textContent = "Loading submitted responses…";
      let response;
      try {
        response = await fetch(details.dataset.distractorUrl, { headers: { Accept: "application/json" } });
      } catch {
        target.textContent = "Could not load distractor data. Check your connection and try again.";
        return;
      }
      if (!response.ok) {
        target.textContent = "Could not load distractor data.";
        return;
      }
      let data;
      try {
        data = await response.json();
      } catch {
        target.textContent = "The distractor response could not be read.";
        return;
      }
      if (!data.options.length) {
        target.textContent = "No response options or submitted responses are available.";
        loaded = true;
        return;
      }
      const list = document.createElement("ul");
      data.options.forEach((option) => {
        const row = document.createElement("li");
        row.textContent = `${option.option_key}: ${option.count} responses${option.pct === null ? "" : ` (${option.pct}%)`}`;
        list.append(row);
      });
      target.replaceChildren(list);
      loaded = true;
    });
  });
})();
