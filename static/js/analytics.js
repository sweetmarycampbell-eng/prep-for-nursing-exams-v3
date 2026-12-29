(() => {
  const root = document.documentElement;
  const styles = getComputedStyle(root);
  const accent = styles.getPropertyValue("--track-accent").trim();
  const muted = styles.getPropertyValue("--portal-muted").trim();
  const border = styles.getPropertyValue("--portal-border").trim();
  const parseData = (canvas, key) => JSON.parse(canvas.dataset[key] || "[]");
  const baseOptions = {
    responsive: true,
    maintainAspectRatio: false,
    plugins: { legend: { labels: { color: muted } } },
    scales: {
      x: { ticks: { color: muted }, grid: { color: border } },
      y: { ticks: { color: muted }, grid: { color: border }, suggestedMin: 0, suggestedMax: 100 },
    },
  };
  document.querySelectorAll("canvas[data-score-trend]").forEach((canvas) => {
    const trend = parseData(canvas, "scoreTrend");
    const target = trend.length ? trend.map((row) => row.target_score_pct) : [];
    new Chart(canvas, {
      type: "line",
      data: {
        labels: trend.map((row) => `${row.date} · ${row.title}`),
        datasets: [
          { label: "Practice score %", data: trend.map((row) => row.score_pct), borderColor: accent, backgroundColor: accent, tension: 0.25 },
          { label: "Target cutoff %", data: target, borderColor: muted, borderDash: [6, 4], pointRadius: 0 },
        ],
      },
      options: baseOptions,
    });
  });
  document.querySelectorAll("canvas[data-pacing]").forEach((canvas) => {
    const points = parseData(canvas, "pacing");
    const groups = ["fast_right", "slow_right", "fast_wrong", "slow_wrong"];
    new Chart(canvas, {
      type: "scatter",
      data: {
        datasets: groups.map((group, index) => ({
          label: ["Strength", "Time sink", "Rushed / careless", "Content gap"][index],
          data: points.filter((point) => point.quadrant === group).map((point) => ({ x: point.time_sec, y: point.correct ? 1 : 0 })),
          backgroundColor: index === 0 || index === 3 ? accent : muted,
        })),
      },
      options: {
        ...baseOptions,
        scales: {
          x: { title: { display: true, text: "Seconds spent", color: muted }, ticks: { color: muted }, grid: { color: border } },
          y: { min: -0.1, max: 1.1, ticks: { color: muted, callback: (value) => value === 1 ? "Correct" : value === 0 ? "Incorrect" : "" }, grid: { color: border } },
        },
      },
    });
  });
  document.querySelectorAll("canvas[data-fatigue]").forEach((canvas) => {
    const fatigue = parseData(canvas, "fatigue");
    new Chart(canvas, {
      type: "line",
      data: {
        labels: fatigue.map((row) => row.quartile),
        datasets: [{ label: "Accuracy %", data: fatigue.map((row) => row.accuracy_pct), borderColor: accent, backgroundColor: accent, tension: 0.25, spanGaps: false }],
      },
      options: baseOptions,
    });
  });
})();
