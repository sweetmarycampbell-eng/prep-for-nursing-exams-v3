(() => {
  const canvases = [...document.querySelectorAll(
    "canvas[data-score-trend], canvas[data-pacing], canvas[data-fatigue]"
  )];
  if (!canvases.length) return;

  const charts = [];
  const parseData = (canvas, key) => JSON.parse(canvas.dataset[key] || "[]");
  const renderCharts = () => {
    charts.splice(0).forEach((chart) => chart.destroy());
    const styles = getComputedStyle(document.documentElement);
    const accent = styles.getPropertyValue("--track-accent").trim();
    const muted = styles.getPropertyValue("--color-text-muted").trim();
    const border = styles.getPropertyValue("--color-border").trim();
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
      const target = trend.find((row) =>
        row.target_score_pct !== null
        && row.target_score_pct !== undefined
        && String(row.target_score_pct).trim() !== ""
        && Number.isFinite(Number(row.target_score_pct))
      );
      const datasets = [
        {
          label: "Practice score %",
          data: trend.map((row) => row.score_pct),
          borderColor: accent,
          backgroundColor: accent,
          tension: 0.25,
        },
      ];
      if (target) {
        datasets.push({
          label: "Target cutoff %",
          data: trend.map(() => Number(target.target_score_pct)),
          borderColor: muted,
          backgroundColor: "transparent",
          borderDash: [6, 4],
          borderWidth: 2,
          pointRadius: 0,
          pointHoverRadius: 0,
          spanGaps: true,
          fill: false,
        });
      }
      charts.push(new Chart(canvas, {
        type: "line",
        data: {
          labels: trend.map((row) => `${row.date} · ${row.title}`),
          datasets,
        },
        options: {
          ...baseOptions,
          scales: {
            ...baseOptions.scales,
            x: {
              ...baseOptions.scales.x,
              ticks: {
                ...baseOptions.scales.x.ticks,
                autoSkip: true,
                maxTicksLimit: 8,
                maxRotation: 0,
                minRotation: 0,
                callback(value) {
                  const label = String(this.getLabelForValue(value));
                  return label.length > 24 ? `${label.slice(0, 21)}…` : label;
                },
              },
            },
          },
        },
      }));
    });

    document.querySelectorAll("canvas[data-pacing]").forEach((canvas) => {
      const points = parseData(canvas, "pacing");
      const groups = ["fast_right", "slow_right", "fast_wrong", "slow_wrong"];
      charts.push(new Chart(canvas, {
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
      }));
    });

    document.querySelectorAll("canvas[data-fatigue]").forEach((canvas) => {
      const fatigue = parseData(canvas, "fatigue");
      charts.push(new Chart(canvas, {
        type: "line",
        data: {
          labels: fatigue.map((row) => row.quartile),
          datasets: [{ label: "Accuracy %", data: fatigue.map((row) => row.accuracy_pct), borderColor: accent, backgroundColor: accent, tension: 0.25, spanGaps: false }],
        },
        options: baseOptions,
      }));
    });
  };

  renderCharts();
  new MutationObserver((mutations) => {
    if (mutations.some((mutation) => mutation.attributeName === "data-theme")) renderCharts();
  }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
})();
