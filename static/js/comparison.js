/**
 * SkillMirror — Before-and-After Performance Comparison Controller
 * Works independently for both English Speaking (/progress) and
 * Interview Preparation (/interview/progress). Fetches real SQLite
 * comparisons per time period and renders grouped Chart.js bar charts.
 */

document.addEventListener("DOMContentLoaded", () => {
  const esc = (v) =>
    String(v ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");

  const fmtSigned = (n) => (n > 0 ? `+${n}` : `${n}`);

  const formatDelta = (delta, pct) => {
    if (delta === null || delta === undefined) return "—";
    const base = fmtSigned(delta);
    return pct !== null && pct !== undefined ? `${base} (${fmtSigned(pct)}%)` : base;
  };

  document.querySelectorAll(".comparison-widget").forEach((widget) => {
    const apiUrl = widget.dataset.api;
    const kind = widget.dataset.kind || "english";
    const bodyEl = widget.querySelector(".cmp-body");
    const initScript = widget.querySelector(".cmp-initial-json");
    const pills = widget.querySelectorAll(".period-pill");
    let chartInstance = null;

    const renderChart = (data) => {
      if (chartInstance) {
        chartInstance.destroy();
        chartInstance = null;
      }
      const canvas = widget.querySelector(".cmp-chart-canvas");
      if (!canvas || typeof Chart === "undefined" || !data || !data.has_comparison) return;

      chartInstance = new Chart(canvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: data.metrics.map((m) => m.label),
          datasets: [
            {
              label: "First Session",
              data: data.metrics.map((m) => m.before ?? 0),
              backgroundColor: "rgba(148, 163, 184, 0.45)",
              borderColor: "rgba(148, 163, 184, 0.78)",
              borderWidth: 1,
              borderRadius: 8,
              maxBarThickness: 36,
            },
            {
              label: "Latest Session",
              data: data.metrics.map((m) => m.after ?? 0),
              backgroundColor: kind === "interview" ? "rgba(34, 211, 238, 0.8)" : "rgba(99, 102, 241, 0.82)",
              borderColor: kind === "interview" ? "#22d3ee" : "#818cf8",
              borderWidth: 1,
              borderRadius: 8,
              maxBarThickness: 36,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          scales: {
            y: {
              min: 0,
              max: 10,
              ticks: { stepSize: 2, color: "#94a3b8" },
              grid: { color: "rgba(148, 163, 184, 0.12)" },
            },
            x: {
              ticks: { color: "#cbd5e1", font: { size: 11 } },
              grid: { display: false },
            },
          },
          plugins: {
            legend: {
              position: "bottom",
              labels: { color: "#cbd5e1", boxWidth: 12, usePointStyle: true },
            },
            tooltip: {
              backgroundColor: "rgba(15, 23, 42, 0.94)",
              borderColor: "rgba(129, 140, 248, 0.35)",
              borderWidth: 1,
              padding: 10,
              cornerRadius: 10,
            },
          },
        },
      });
    };

    const renderBody = (data) => {
      if (!bodyEl) return;
      if (!data || !data.has_comparison) {
        if (chartInstance) {
          chartInstance.destroy();
          chartInstance = null;
        }
        bodyEl.innerHTML = `<div class="chart-empty cmp-empty glass-panel">${esc(
          (data && data.message) || "Not enough evaluated sessions in this period yet."
        )}</div>`;
        return;
      }

      const noun = kind === "interview" ? "Mock" : "Session";
      const chartTitle = kind === "interview" ? "First vs. Latest Mock" : "First vs. Latest Skills";
      const chartSub =
        kind === "interview" ? "Technical, Communication & Problem-Solving" : "English Speaking comparison chart";

      const bestHtml = data.biggest_improvement
        ? `<h3>${esc(data.biggest_improvement.label)}</h3>
           <p>${esc(data.biggest_improvement.before)} &rarr; ${esc(data.biggest_improvement.after)} (<strong>${esc(
             fmtSigned(data.biggest_improvement.delta)
           )}</strong>${
             data.biggest_improvement.pct !== null ? `, ${esc(fmtSigned(data.biggest_improvement.pct))}%` : ""
           })</p>`
        : `<p class="empty-note">No positive delta yet in this period.</p>`;

      const attentionHtml =
        Array.isArray(data.needs_attention) && data.needs_attention.length > 0
          ? `<div class="weak-chips">${data.needs_attention
              .map(
                (i) =>
                  `<span class="weak-chip">${esc(i.label)}: ${esc(i.after)}/10${
                    i.delta !== null && i.delta < 0 ? ` (${esc(i.delta)})` : ""
                  }</span>`
              )
              .join("")}</div>`
          : `<p class="empty-note">All tracked skills are above 6.0 and holding steady!</p>`;

      const rowsHtml = data.metrics
        .map((m) => {
          const fillCls =
            m.trend === "up" ? "fill-strong" : m.trend === "down" ? "fill-focus" : "fill-developing";
          const pctW = Math.round((m.after || 0) * 10);
          return `
            <div class="cmp-metric-row glass-panel">
              <div class="cmp-metric-top">
                <strong>${esc(m.label)}</strong>
                <span class="delta-badge delta-${esc(m.trend)}">${esc(formatDelta(m.delta, m.pct))}</span>
              </div>
              <div class="cmp-score-pair">
                <span>Before: <strong>${m.before !== null ? esc(m.before) : "—"}</strong></span>
                <span class="cmp-sep">&rarr;</span>
                <span>After: <strong>${m.after !== null ? esc(m.after) : "—"}</strong></span>
              </div>
              <div class="score-track"><div class="score-fill ${fillCls}" style="width: ${pctW}%;"></div></div>
            </div>`;
        })
        .join("");

      bodyEl.innerHTML = `
        <div class="cmp-overview-grid">
          <div class="cmp-session-box glass-panel">
            <span class="detail-label">First ${noun} (#${esc(data.first.id)})</span>
            <div class="cmp-big-num">${esc(data.first.overall)}<small>/10</small></div>
            <span class="cmp-date">${esc(data.first.date_label)}</span>
          </div>
          <div class="cmp-arrow-box" aria-hidden="true">
            <span class="cmp-delta-pill delta-${esc(data.overall.trend)}">${esc(
              formatDelta(data.overall.delta, data.overall.pct)
            )}</span>
            <span class="cmp-arrow-line">&rarr;</span>
          </div>
          <div class="cmp-session-box cmp-latest glass-panel">
            <span class="detail-label">Latest ${noun} (#${esc(data.latest.id)})</span>
            <div class="cmp-big-num">${esc(data.latest.overall)}<small>/10</small></div>
            <span class="cmp-date">${esc(data.latest.date_label)}</span>
          </div>
        </div>
        <div class="cmp-highlights-grid">
          <div class="cmp-highlight-card cmp-best glass-panel">
            <span class="detail-label">Biggest Improvement</span>
            ${bestHtml}
          </div>
          <div class="cmp-highlight-card cmp-focus glass-panel">
            <span class="detail-label">Still Needs Attention</span>
            ${attentionHtml}
          </div>
        </div>
        <div class="skills-layout cmp-layout">
          <div class="chart-card glass-panel">
            <div class="chart-card-head"><div><h3>${chartTitle}</h3><p>${chartSub}</p></div></div>
            <div class="chart-canvas-wrap chart-radar"><canvas class="cmp-chart-canvas"></canvas></div>
          </div>
          <div class="cmp-rows-list">${rowsHtml}</div>
        </div>`;

      renderChart(data);
    };

    // Initial chart render from server-embedded real SQLite JSON
    if (initScript) {
      try {
        const initData = JSON.parse(initScript.textContent);
        renderChart(initData);
      } catch (err) {
        // Ignore malformed init payload gracefully.
      }
    }

    // Time-period filter switching
    pills.forEach((pill) => {
      pill.addEventListener("click", async () => {
        const period = pill.dataset.period || "all";
        pills.forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        if (!apiUrl) return;

        try {
          const res = await fetch(`${apiUrl}?period=${encodeURIComponent(period)}`, {
            cache: "no-store",
          });
          if (!res.ok) return;
          const fresh = await res.json();
          renderBody(fresh);
        } catch (err) {
          // Keep current state intact if request fails.
        }
      });
    });
  });
});
