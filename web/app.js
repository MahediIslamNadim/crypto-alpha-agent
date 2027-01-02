(() => {
  "use strict";

  const state = {
    signals: [],
    wallets: [],
    ws: null,
    wsRetryTimer: null,
    wsPingTimer: null,
    chart: null,
    series: null,
    paperChart: null,
    paperSeries: null,
  };

  const $ = (id) => document.getElementById(id);

  function showToast(msg, durationMs = 2800) {
    const el = $("toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.remove("hidden");
    window.setTimeout(() => el.classList.add("hidden"), durationMs);
  }

  function escapeHtml(val) {
    return String(val ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function fmtUsd(num) {
    if (num === null || num === undefined || Number.isNaN(Number(num))) return "—";
    const n = Number(num);
    if (n >= 1_000_000) return `$${(n / 1_000_000).toFixed(2)}M`;
    if (n >= 1_000) return `$${(n / 1_000).toFixed(1)}K`;
    return `$${n.toFixed(n < 1 ? 6 : 2)}`;
  }

  function fmtPct(num) {
    if (num === null || num === undefined || Number.isNaN(Number(num))) return "—";
    const n = Number(num);
    return `${n >= 0 ? "+" : ""}${n.toFixed(1)}%`;
  }

  function scoreBadgeClass(score) {
    const s = Number(score || 0);
    if (s >= 80) return "badge-high";
    if (s >= 60) return "badge-mid";
    return "badge-low";
  }

  function openAuthModal(errMsg = "") {
    const modal = $("auth-modal");
    const err = $("auth-error");
    modal.classList.remove("hidden");
    if (errMsg) {
      err.textContent = errMsg;
      err.classList.remove("hidden");
    } else {
      err.classList.add("hidden");
    }
  }

  function closeAuthModal() {
    $("auth-modal").classList.add("hidden");
  }

  async function apiFetch(url, options = {}) {
    const opts = {
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        ...(options.headers || {}),
      },
      ...options,
    };
    const resp = await fetch(url, opts);
    if (resp.status === 401) {
      openAuthModal("Session expired or access token required.");
      throw new Error("Unauthorized");
    }
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const body = await resp.json();
        detail = body.detail || detail;
      } catch (_) {
        // Ignore non-JSON error bodies.
      }
      throw new Error(detail);
    }
    return resp.json();
  }

  // TradingView Lightweight Charts initialization (with offline SVG fallback).
  function initChart() {
    const container = $("tv-chart");
    if (!container) return;

    if (window.LightweightCharts && typeof window.LightweightCharts.createChart === "function") {
      container.innerHTML = "";
      state.chart = window.LightweightCharts.createChart(container, {
        width: container.clientWidth || 800,
        height: 280,
        layout: {
          background: { color: "#0e1420" },
          textColor: "#8ea0b8",
        },
        grid: {
          vertLines: { color: "#1c2638" },
          horzLines: { color: "#1c2638" },
        },
        rightPriceScale: { borderColor: "#243047" },
        timeScale: { borderColor: "#243047" },
      });
      state.series = state.chart.addAreaSeries({
        lineColor: "#22d3ee",
        topColor: "rgba(34, 211, 238, 0.35)",
        bottomColor: "rgba(34, 211, 238, 0.02)",
        lineWidth: 2,
      });
      window.addEventListener("resize", () => {
        if (state.chart && container.clientWidth > 0) {
          state.chart.applyOptions({ width: container.clientWidth });
        }
      });
    } else {
      container.innerHTML =
        '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#8ea0b8;">TradingView Lightweight Charts offline fallback active.</div>';
    }
  }

  function updateChartFromSignals(signals) {
    if (!state.series || !signals.length) return;
    const sorted = [...signals].sort((a, b) => Number(a.created_at) - Number(b.created_at));
    const dedup = new Map();
    for (const s of sorted) {
      const t = Number(s.created_at) || Math.floor(Date.now() / 1000);
      dedup.set(t, Number(s.conviction_score || 0));
    }
    const points = Array.from(dedup.entries())
      .sort((a, b) => a[0] - b[0])
      .map(([time, value]) => ({ time, value }));
    if (points.length === 1) {
      points.unshift({ time: points[0].time - 300, value: Math.max(0, points[0].value - 5) });
    }
    state.series.setData(points);
    if (state.chart) state.chart.timeScale().fitContent();
    $("chart-caption").textContent = `Showing conviction trend across ${signals.length} signal(s)`;
  }

  async function loadHealth() {
    try {
      const data = await fetch("/api/health").then((r) => r.json());
      $("health-version").textContent = `v${data.version || "—"}`;
    } catch (_) {
      $("health-version").textContent = "offline";
    }
  }

  function renderSignals() {
    const tbody = $("signals-tbody");
    $("signal-count").textContent = `${state.signals.length} signal(s)`;
    $("kpi-signals").textContent = String(state.signals.length);

    if (state.signals.length) {
      const avg =
        state.signals.reduce((acc, s) => acc + Number(s.conviction_score || 0), 0) /
        state.signals.length;
      $("kpi-conviction").textContent = `${avg.toFixed(1)}/100`;
    } else {
      $("kpi-conviction").textContent = "—";
    }

    if (!state.signals.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="empty-cell">No matching signals found.</td></tr>';
      return;
    }

    tbody.innerHTML = state.signals
      .map((s) => {
        const badgeCls = scoreBadgeClass(s.conviction_score);
        const tokenRef = escapeHtml(s.token_address || s.symbol);
        return `
          <tr>
            <td><strong>${escapeHtml(s.symbol)}</strong></td>
            <td><span class="badge">${escapeHtml(String(s.chain || "").toUpperCase())}</span></td>
            <td>${escapeHtml(s.signal_type)}</td>
            <td class="mono">${fmtUsd(s.entry_price)}</td>
            <td>${fmtUsd(s.liquidity_usd)}</td>
            <td><span class="badge ${badgeCls}">${Number(s.conviction_score || 0)}</span></td>
            <td>${escapeHtml(s.verdict)}</td>
            <td>
              <button
                type="button"
                class="btn btn-secondary audit-btn"
                data-signal-id="${Number(s.id)}"
                data-chain="${escapeHtml(s.chain)}"
                data-token="${tokenRef}"
                data-symbol="${escapeHtml(s.symbol)}"
              >
                Deep Audit
              </button>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll(".audit-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        openAuditDrawer(
          btn.dataset.signalId,
          btn.dataset.chain,
          btn.dataset.token,
          btn.dataset.symbol
        );
      });
    });

    updateChartFromSignals(state.signals);
  }

  async function loadSignals() {
    const chain = $("filter-chain").value;
    const verdict = $("filter-verdict").value;
    const minScore = $("filter-score").value;
    const params = new URLSearchParams();
    if (chain) params.set("chain", chain);
    if (verdict) params.set("verdict", verdict);
    if (minScore) params.set("min_score", minScore);
    const data = await apiFetch(`/api/signals?${params.toString()}`);
    state.signals = data.signals || [];
    renderSignals();
  }

  async function openAuditDrawer(signalId, chain, tokenRef, symbol) {
    $("audit-drawer-backdrop").classList.remove("hidden");
    $("audit-drawer").classList.remove("hidden");
    $("drawer-title").textContent = `${symbol || tokenRef} Security Audit`;
    $("drawer-subtitle").textContent = `${String(chain || "").toUpperCase()} • ${tokenRef}`;
    $("drawer-content").innerHTML = '<p class="muted">Loading audit &amp; thesis...</p>';

    try {
      const [audit, detail] = await Promise.all([
        apiFetch(`/api/audit/${encodeURIComponent(chain)}/${encodeURIComponent(tokenRef)}`),
        signalId ? apiFetch(`/api/signals/${encodeURIComponent(signalId)}`) : Promise.resolve(null),
      ]);

      const secBlock =
        audit.source === "token_audits"
          ? `
            <div class="audit-grid">
              <div class="audit-item"><span>Honeypot</span><strong class="${audit.is_honeypot ? "text-red" : "text-green"}">${audit.is_honeypot ? "YES (DANGER)" : "NO"}</strong></div>
              <div class="audit-item"><span>Security Score</span><strong>${escapeHtml(audit.security_score)}/100</strong></div>
              <div class="audit-item"><span>Buy / Sell Tax</span><strong>${audit.buy_tax ?? "—"}% / ${audit.sell_tax ?? "—"}%</strong></div>
              <div class="audit-item"><span>LP Locked</span><strong>${audit.lp_locked_pct ?? "—"}%</strong></div>
              <div class="audit-item"><span>Top-10 Holders</span><strong>${audit.top10_holder_pct ?? "—"}%</strong></div>
              <div class="audit-item"><span>Source</span><strong>${escapeHtml(audit.source)}</strong></div>
            </div>
          `
          : `
            <div class="audit-grid">
              <div class="audit-item"><span>Conviction Score</span><strong>${escapeHtml(audit.conviction_score)}/100</strong></div>
              <div class="audit-item"><span>Verdict</span><strong>${escapeHtml(audit.verdict)}</strong></div>
              <div class="audit-item"><span>Entry Price</span><strong class="mono">${fmtUsd(audit.entry_price)}</strong></div>
              <div class="audit-item"><span>Source</span><strong>${escapeHtml(audit.source)}</strong></div>
            </div>
          `;

      const outcome = detail && detail.outcome ? detail.outcome : null;
      const outcomeBlock = outcome
        ? `
          <div class="audit-grid">
            <div class="audit-item"><span>Max Gain</span><strong class="text-green">${fmtPct(outcome.max_gain_pct)}</strong></div>
            <div class="audit-item"><span>Max Drawdown</span><strong class="text-red">${fmtPct(outcome.max_drawdown_pct)}</strong></div>
          </div>
        `
        : "";

      const thesis = (detail && detail.ai_summary_bn) || audit.ai_summary_bn || "No thesis available.";
      $("drawer-content").innerHTML = `
        ${secBlock}
        ${outcomeBlock}
        <h3>AI Analyst Thesis (বাংলা)</h3>
        <div class="thesis-box">${escapeHtml(thesis)}</div>
      `;
    } catch (err) {
      $("drawer-content").innerHTML = `<p class="error-text">${escapeHtml(err.message)}</p>`;
    }
  }

  function closeAuditDrawer() {
    $("audit-drawer-backdrop").classList.add("hidden");
    $("audit-drawer").classList.add("hidden");
  }

  async function loadStats() {
    const lookback = $("stats-lookback").value;
    const url = lookback ? `/api/stats?lookback_days=${encodeURIComponent(lookback)}` : "/api/stats";
    const stats = await apiFetch(url);
    const winRate =
      stats.overall_win_rate_24h_pct !== undefined && stats.overall_win_rate_24h_pct !== null
        ? `${Number(stats.overall_win_rate_24h_pct).toFixed(1)}%`
        : "—";
    $("kpi-winrate").textContent = winRate;

    $("analytics-kpis").innerHTML = `
      <div class="card kpi-card"><span class="kpi-label">Total Tracked</span><strong class="kpi-value">${escapeHtml(stats.total_signals ?? stats.tracked_count ?? 0)}</strong></div>
      <div class="card kpi-card"><span class="kpi-label">24h Win Rate</span><strong class="kpi-value accent">${winRate}</strong></div>
      <div class="card kpi-card"><span class="kpi-label">Avg Max Gain</span><strong class="kpi-value text-green">${fmtPct(stats.avg_max_gain_pct)}</strong></div>
      <div class="card kpi-card"><span class="kpi-label">Avg Drawdown</span><strong class="kpi-value text-red">${fmtPct(stats.avg_max_drawdown_pct)}</strong></div>
    `;

    const strategies = stats.by_strategy || stats.strategies || [];
    const tbody = $("analytics-tbody");
    if (!Array.isArray(strategies) || !strategies.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty-cell">No strategy breakdown available yet.</td></tr>';
      return;
    }
    tbody.innerHTML = strategies
      .map(
        (row) => `
          <tr>
            <td><strong>${escapeHtml(row.signal_type || row.strategy || "—")}</strong></td>
            <td>${escapeHtml(row.count ?? row.total ?? 0)}</td>
            <td>${row.win_rate_24h_pct !== undefined ? `${Number(row.win_rate_24h_pct).toFixed(1)}%` : "—"}</td>
            <td class="text-green">${fmtPct(row.avg_max_gain_pct)}</td>
            <td class="text-red">${fmtPct(row.avg_max_drawdown_pct)}</td>
          </tr>
        `
      )
      .join("");
  }

  async function loadWallets() {
    const data = await apiFetch("/api/wallets");
    state.wallets = data.wallets || [];
    $("wallet-count").textContent = `${state.wallets.length} wallet(s)`;
    $("kpi-wallets").textContent = String(state.wallets.length);
    const tbody = $("wallets-tbody");
    if (!state.wallets.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty-cell">No smart-money wallets tracked yet.</td></tr>';
      return;
    }
    tbody.innerHTML = state.wallets
      .map(
        (w) => `
          <tr>
            <td><span class="badge">${escapeHtml(String(w.chain || "").toUpperCase())}</span></td>
            <td class="mono">${escapeHtml(w.wallet_address)}</td>
            <td>${escapeHtml(w.label)}</td>
            <td>${w.is_excluded ? '<span class="badge badge-low">Excluded</span>' : '<span class="badge badge-high">Active</span>'}</td>
            <td>
              <button
                type="button"
                class="btn btn-danger delete-wallet-btn"
                data-chain="${escapeHtml(w.chain)}"
                data-address="${escapeHtml(w.wallet_address)}"
              >
                Delete
              </button>
            </td>
          </tr>
        `
      )
      .join("");

    tbody.querySelectorAll(".delete-wallet-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(
            `/api/wallets/${encodeURIComponent(btn.dataset.chain)}/${encodeURIComponent(btn.dataset.address)}`,
            { method: "DELETE" }
          );
          showToast("Wallet removed.");
          await loadWallets();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  async function loadSettings() {
    const data = await apiFetch("/api/settings");
    const cfg = data.settings || {};
    const form = $("settings-form");
    const numericFields = [
      "pump_pct",
      "dump_pct",
      "pump_window_min",
      "min_quote_vol",
      "min_liquidity_usd",
      "cooldown_min",
    ];
    for (const key of numericFields) {
      if (form.elements[key] && cfg[key] !== undefined) {
        form.elements[key].value = cfg[key];
      }
    }
    const secretKeys = ["gemini_api_key", "telegram_bot_token", "goplus_api_key", "llm_api_key"];
    for (const key of secretKeys) {
      const badge = $(`status-${key}`);
      if (badge) {
        badge.textContent = cfg[key] === "***configured***" ? "configured" : "";
      }
      if (form.elements[key]) {
        form.elements[key].value = "";
      }
    }
  }

  function connectWebSocket() {
    if (state.ws) {
      state.ws.close();
      state.ws = null;
    }
    if (state.wsPingTimer) {
      window.clearInterval(state.wsPingTimer);
      state.wsPingTimer = null;
    }

    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}/ws/signals`;
    const ws = new WebSocket(wsUrl);
    state.ws = ws;

    const pill = $("ws-status");
    ws.addEventListener("open", () => {
      pill.textContent = "WS: Live";
      pill.classList.remove("status-offline");
      pill.classList.add("status-online");
      state.wsPingTimer = window.setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) ws.send("ping");
      }, 25000);
    });

    ws.addEventListener("message", (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "signal") {
          state.signals.unshift(msg);
          if (state.signals.length > 200) state.signals.pop();
          renderSignals();
          showToast(`New signal: ${msg.symbol || "TOKEN"} (${msg.conviction_score ?? msg.score ?? "—"})`);
        }
      } catch (_) {
        // Ignore malformed frames.
      }
    });

    ws.addEventListener("close", () => {
      pill.textContent = "WS: Offline";
      pill.classList.remove("status-online");
      pill.classList.add("status-offline");
      if (state.wsPingTimer) {
        window.clearInterval(state.wsPingTimer);
        state.wsPingTimer = null;
      }
      if (!state.wsRetryTimer) {
        state.wsRetryTimer = window.setTimeout(() => {
          state.wsRetryTimer = null;
          connectWebSocket();
        }, 5000);
      }
    });
  }


  function initPaperChart() {
    const container = $("paper-equity-chart");
    if (!container) return;

    if (window.LightweightCharts && typeof window.LightweightCharts.createChart === "function") {
      container.innerHTML = "";
      state.paperChart = window.LightweightCharts.createChart(container, {
        width: container.clientWidth || 800,
        height: 260,
        layout: {
          background: { color: "#0e1420" },
          textColor: "#8ea0b8",
        },
        grid: {
          vertLines: { color: "#1c2638" },
          horzLines: { color: "#1c2638" },
        },
        rightPriceScale: { borderColor: "#243047" },
        timeScale: { borderColor: "#243047" },
      });
      state.paperSeries = state.paperChart.addAreaSeries({
        lineColor: "#10b981",
        topColor: "rgba(16, 185, 129, 0.35)",
        bottomColor: "rgba(16, 185, 129, 0.02)",
        lineWidth: 2,
      });
      window.addEventListener("resize", () => {
        if (state.paperChart && container.clientWidth > 0) {
          state.paperChart.applyOptions({ width: container.clientWidth });
        }
      });
    } else {
      container.innerHTML =
        '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#8ea0b8;">Equity Curve offline fallback active.</div>';
    }
  }

  async function loadPaperTrading() {
    const statusFilter = $("paper-status-filter") ? $("paper-status-filter").value : "";
    const tradesUrl = statusFilter
      ? `/api/paper-trades?status=${encodeURIComponent(statusFilter)}`
      : "/api/paper-trades";

    const [tradesResp, report] = await Promise.all([
      apiFetch(tradesUrl),
      apiFetch("/api/paper-trades/report"),
    ]);

    const pfText =
      report.profit_factor === null || report.profit_factor === undefined
        ? "∞"
        : Number(report.profit_factor).toFixed(2);

    const kpis = $("paper-kpis");
    if (kpis) {
      kpis.innerHTML = `
        <div class="card kpi-card"><span class="kpi-label">Ending Equity</span><strong class="kpi-value accent">${fmtUsd(report.ending_equity_usd)}</strong></div>
        <div class="card kpi-card"><span class="kpi-label">Total Return</span><strong class="kpi-value ${Number(report.total_return_pct) >= 0 ? "text-green" : "text-red"}">${fmtPct(report.total_return_pct)}</strong></div>
        <div class="card kpi-card"><span class="kpi-label">Win Rate</span><strong class="kpi-value">${Number(report.win_rate_pct || 0).toFixed(1)}%</strong></div>
        <div class="card kpi-card"><span class="kpi-label">Profit Factor</span><strong class="kpi-value">${pfText}</strong></div>
        <div class="card kpi-card"><span class="kpi-label">Max Drawdown</span><strong class="kpi-value text-red">${fmtPct(report.max_drawdown_pct)}</strong></div>
      `;
    }

    if (state.paperSeries && Array.isArray(report.equity_curve) && report.equity_curve.length) {
      const pts = report.equity_curve.map((pt) => ({
        time: Number(pt.timestamp),
        value: Number(pt.equity_usd),
      }));
      if (pts.length === 1) {
        pts.unshift({ time: pts[0].time - 300, value: Number(report.starting_equity_usd || 10000) });
      }
      state.paperSeries.setData(pts);
      if (state.paperChart) state.paperChart.timeScale().fitContent();
      $("paper-chart-caption").textContent = `Equity progression across ${report.closed_trades} closed trade(s)`;
    }

    const trades = tradesResp.trades || [];
    const tbody = $("paper-tbody");
    if (!tbody) return;
    if (!trades.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="empty-cell">No paper trades recorded yet.</td></tr>';
      return;
    }
    tbody.innerHTML = trades
      .map((t) => {
        const pnlCls = Number(t.pnl_usd || 0) >= 0 ? "text-green" : "text-red";
        const statusCls = t.status === "OPEN" ? "badge-mid" : "badge-high";
        return `
          <tr>
            <td><strong>${escapeHtml(t.symbol)}</strong></td>
            <td><span class="badge">${escapeHtml(String(t.chain || "").toUpperCase())}</span></td>
            <td><span class="badge ${statusCls}">${escapeHtml(t.status)}</span></td>
            <td class="mono">${fmtUsd(t.entry_price)}</td>
            <td class="mono">${fmtUsd(t.exit_price ?? t.highest_price)}</td>
            <td class="mono">${fmtUsd(t.stop_loss_price)} / ${fmtUsd(t.take_profit_price)}</td>
            <td class="${pnlCls}">${fmtUsd(t.pnl_usd)} (${fmtPct(t.pnl_pct)})</td>
            <td>${escapeHtml(t.exit_reason || "ACTIVE")}</td>
          </tr>
        `;
      })
      .join("");
  }

  function healthBadgeClass(stateVal) {
    const s = String(stateVal || "").toUpperCase();
    if (s === "CLOSED" || s === "HEALTHY") return "badge-high";
    if (s === "HALF_OPEN" || s === "DEGRADED") return "badge-mid";
    return "badge-low";
  }

  async function loadSourceHealth() {
    const tbody = $("sources-tbody");
    if (!tbody) return;
    const data = await apiFetch("/api/monitoring/sources");
    const statusBadge = $("ops-health-status");
    if (statusBadge) {
      statusBadge.textContent = String(data.status || "HEALTHY");
      statusBadge.className = `badge ${healthBadgeClass(data.status)}`;
    }
    const kpiEl = $("ops-health-kpis");
    if (kpiEl) {
      kpiEl.innerHTML = `
        <div class="card kpi-card"><span class="kpi-label">Tracked Sources</span><strong class="kpi-value">${Number(data.total_sources || 0)}</strong></div>
        <div class="card kpi-card"><span class="kpi-label">Open Circuits</span><strong class="kpi-value ${Number(data.open_circuits || 0) > 0 ? "text-red" : ""}">${Number(data.open_circuits || 0)}</strong></div>
        <div class="card kpi-card"><span class="kpi-label">Half-Open</span><strong class="kpi-value">${Number(data.half_open_circuits || 0)}</strong></div>
        <div class="card kpi-card"><span class="kpi-label">Overall Status</span><strong class="kpi-value">${escapeHtml(data.status || "HEALTHY")}</strong></div>
      `;
    }
    const sources = data.sources || [];
    if (!sources.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="empty-cell">No upstream source telemetry recorded yet.</td></tr>';
      return;
    }
    tbody.innerHTML = sources
      .map(
        (src) => `
        <tr>
          <td><strong>${escapeHtml(src.source)}</strong></td>
          <td><span class="badge ${healthBadgeClass(src.state)}">${escapeHtml(src.state)}</span></td>
          <td>${Number(src.success_rate_pct || 0).toFixed(1)}%</td>
          <td class="mono">${Number(src.avg_latency_ms || 0).toFixed(1)} / ${Number(src.p95_latency_ms || 0).toFixed(1)}</td>
          <td>${Number(src.total_failures || 0)} (streak ${Number(src.consecutive_failures || 0)})</td>
          <td class="mono">${Number(src.cooldown_remaining_sec || 0).toFixed(0)}s</td>
          <td>
            <button type="button" class="btn btn-secondary reset-source-btn" data-source="${escapeHtml(src.source)}">
              Reset Circuit
            </button>
          </td>
        </tr>
      `
      )
      .join("");
    tbody.querySelectorAll(".reset-source-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/monitoring/sources/${encodeURIComponent(btn.dataset.source)}/reset`, {
            method: "POST",
          });
          showToast(`Circuit reset for ${btn.dataset.source}.`);
          await loadSourceHealth();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  function renderRiskDecision(decision) {
    const box = $("risk-result");
    if (!box) return;
    const approved = Boolean(decision.approved);
    box.classList.remove("hidden", "risk-approved", "risk-rejected");
    box.classList.add(approved ? "risk-approved" : "risk-rejected");
    const notes = [...(decision.blocked_by || []), ...(decision.reasons || [])];
    const notesHtml = notes.length
      ? `<ul class="risk-notes">${notes.map((n) => `<li>${escapeHtml(n)}</li>`).join("")}</ul>`
      : "";
    box.innerHTML = `
      <div class="risk-result-header">
        <strong>${escapeHtml(decision.symbol)} (${escapeHtml(String(decision.chain || "").toUpperCase())})</strong>
        <span class="badge ${approved ? "badge-high" : "badge-low"}">${approved ? "APPROVED" : "REJECTED"}</span>
      </div>
      <div class="risk-grid">
        <div class="risk-metric"><span class="kpi-label">Recommended Size</span><strong>${fmtUsd(decision.recommended_size_usd)}</strong></div>
        <div class="risk-metric"><span class="kpi-label">Quantity</span><strong class="mono">${Number(decision.recommended_qty || 0).toFixed(4)}</strong></div>
        <div class="risk-metric"><span class="kpi-label">Risk Amount</span><strong>${fmtUsd(decision.risk_amount_usd)}</strong></div>
        <div class="risk-metric"><span class="kpi-label">Reward : Risk</span><strong>${Number(decision.reward_risk_ratio || 0).toFixed(2)}x</strong></div>
        <div class="risk-metric"><span class="kpi-label">Half-Kelly</span><strong>${Number(decision.kelly_adjusted_pct || 0).toFixed(2)}%</strong></div>
        <div class="risk-metric"><span class="kpi-label">Vol Scale</span><strong>${Number(decision.volatility_scale || 0).toFixed(2)}x</strong></div>
        <div class="risk-metric"><span class="kpi-label">Chain Capacity Left</span><strong>${fmtUsd(decision.remaining_chain_capacity_usd)}</strong></div>
      </div>
      ${notesHtml}
    `;
  }

  async function loadMutes() {
    const tbody = $("mutes-tbody");
    if (!tbody) return;
    const data = await apiFetch("/api/mutes");
    const mutes = data.mutes || [];
    if ($("mute-count")) $("mute-count").textContent = `${mutes.length} muted`;
    if (!mutes.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty-cell">No active muted tokens.</td></tr>';
      return;
    }
    tbody.innerHTML = mutes
      .map((m) => {
        const exp = m.expires_at ? new Date(Number(m.expires_at) * 1000).toLocaleString() : "—";
        return `
          <tr>
            <td><span class="badge">${escapeHtml(String(m.chain || "").toUpperCase())}</span></td>
            <td><strong>${escapeHtml(m.symbol)}</strong></td>
            <td>${escapeHtml(m.reason || "—")}</td>
            <td class="mono">${escapeHtml(exp)}</td>
            <td>
              <button
                type="button"
                class="btn btn-danger unmute-btn"
                data-chain="${escapeHtml(m.chain)}"
                data-symbol="${escapeHtml(m.symbol)}"
              >
                Unmute
              </button>
            </td>
          </tr>
        `;
      })
      .join("");
    tbody.querySelectorAll(".unmute-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(
            `/api/mutes/${encodeURIComponent(btn.dataset.chain)}/${encodeURIComponent(btn.dataset.symbol)}`,
            { method: "DELETE" }
          );
          showToast(`Unmuted ${btn.dataset.symbol}.`);
          await loadMutes();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  async function downloadExport(url) {
    const resp = await fetch(url, { credentials: "same-origin" });
    if (resp.status === 401) {
      openAuthModal("Session expired or access token required.");
      throw new Error("Unauthorized");
    }
    if (!resp.ok) {
      throw new Error(`Export failed (HTTP ${resp.status})`);
    }
    const blob = await resp.blob();
    const disp = resp.headers.get("Content-Disposition") || "";
    const match = disp.match(/filename="([^"]+)"/);
    const filename = match ? match[1] : "crypto_alpha_export";
    const objUrl = window.URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.URL.revokeObjectURL(objUrl);
    showToast(`Downloaded ${filename}`);
  }

  async function bootstrapData() {
    await Promise.all([
      loadSignals(),
      loadStats(),
      loadPaperTrading(),
      loadWallets(),
      loadSettings(),
      loadSourceHealth(),
      loadMutes(),
    ]);
    connectWebSocket();
  }

  function bindEvents() {
    // Tabs
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((t) => {
          t.classList.remove("active");
          t.setAttribute("aria-selected", "false");
        });
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
        tab.classList.add("active");
        tab.setAttribute("aria-selected", "true");
        const panel = $(`tab-${tab.dataset.tab}`);
        if (panel) panel.classList.add("active");
      });
    });

    $("filter-score").addEventListener("input", (e) => {
      $("filter-score-val").textContent = e.target.value;
    });
    $("apply-filters-btn").addEventListener("click", () => loadSignals().catch((e) => showToast(e.message)));
    $("refresh-btn").addEventListener("click", () => bootstrapData().catch(() => {}));
    $("stats-lookback").addEventListener("change", () => loadStats().catch((e) => showToast(e.message)));

    $("drawer-close").addEventListener("click", closeAuditDrawer);
    $("audit-drawer-backdrop").addEventListener("click", closeAuditDrawer);

    $("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const token = $("token-input").value.trim();
      try {
        await fetch("/api/auth/login", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ token }),
        }).then(async (resp) => {
          if (!resp.ok) throw new Error("Invalid access token.");
          return resp.json();
        });
        $("token-input").value = "";
        closeAuthModal();
        showToast("Signed in successfully.");
        await bootstrapData();
      } catch (err) {
        openAuthModal(err.message);
      }
    });

    $("logout-btn").addEventListener("click", async () => {
      await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" }).catch(() => {});
      if (state.ws) state.ws.close();
      openAuthModal();
    });

    if ($("paper-status-filter")) {
      $("paper-status-filter").addEventListener("change", () =>
        loadPaperTrading().catch((e) => showToast(e.message))
      );
    }
    if ($("paper-sim-form")) {
      $("paper-sim-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          const resp = await apiFetch("/api/paper-trades/simulate", {
            method: "POST",
            body: JSON.stringify({
              chain: $("paper-chain").value,
              symbol: $("paper-symbol").value.trim().toUpperCase(),
              entry_price: Number($("paper-price").value),
              conviction_score: 90,
              verdict: "BUY_ALPHA",
            }),
          });
          if (resp.opened) {
            showToast(`Simulated entry opened for ${resp.trade.symbol}.`);
          } else {
            showToast("Trade skipped (duplicate open position or max limit reached).");
          }
          $("paper-symbol").value = "";
          $("paper-price").value = "";
          await loadPaperTrading();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    }

    $("wallet-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await apiFetch("/api/wallets", {
          method: "POST",
          body: JSON.stringify({
            chain: $("wallet-chain").value,
            wallet_address: $("wallet-address").value.trim(),
            label: $("wallet-label").value.trim() || "watchlist",
          }),
        });
        $("wallet-address").value = "";
        $("wallet-label").value = "";
        showToast("Wallet added to watchlist.");
        await loadWallets();
      } catch (err) {
        showToast(`Error: ${err.message}`);
      }
    });

    if ($("refresh-sources-btn")) {
      $("refresh-sources-btn").addEventListener("click", () =>
        loadSourceHealth()
          .then(() => showToast("Source health refreshed."))
          .catch((e) => showToast(`Error: ${e.message}`))
      );
    }

    if ($("risk-size-form")) {
      $("risk-size-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          const volRaw = $("risk-vol").value.trim();
          const payload = {
            equity_usd: Number($("risk-equity").value),
            chain: $("risk-chain").value,
            symbol: $("risk-symbol").value.trim().toUpperCase(),
            entry_price: Number($("risk-entry").value),
            stop_loss_price: Number($("risk-sl").value),
            take_profit_price: Number($("risk-tp").value),
            conviction_score: Number($("risk-score").value),
          };
          if (volRaw !== "") payload.volatility_24h_pct = Number(volRaw);
          const decision = await apiFetch("/api/risk/size-position", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          renderRiskDecision(decision);
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    }

    if ($("mute-form")) {
      $("mute-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await apiFetch("/api/mutes", {
            method: "POST",
            body: JSON.stringify({
              chain: $("mute-chain").value,
              symbol: $("mute-symbol").value.trim().toUpperCase(),
              duration_hours: Number($("mute-hours").value || 24),
              reason: $("mute-reason").value.trim(),
            }),
          });
          $("mute-symbol").value = "";
          $("mute-reason").value = "";
          showToast("Token muted.");
          await loadMutes();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    }

    document.querySelectorAll(".export-btn").forEach((btn) => {
      btn.addEventListener("click", () =>
        downloadExport(btn.dataset.exportUrl).catch((err) => showToast(`Error: ${err.message}`))
      );
    });

    $("settings-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const form = e.target;
      const values = {};
      const numericFields = [
        "pump_pct",
        "dump_pct",
        "pump_window_min",
        "min_quote_vol",
        "min_liquidity_usd",
        "cooldown_min",
      ];
      for (const key of numericFields) {
        const raw = form.elements[key].value;
        if (raw !== "") values[key] = Number(raw);
      }
      const secretKeys = ["gemini_api_key", "telegram_bot_token", "goplus_api_key", "llm_api_key"];
      for (const key of secretKeys) {
        const raw = form.elements[key].value.trim();
        if (raw) values[key] = raw;
      }
      try {
        await apiFetch("/api/settings", {
          method: "PUT",
          body: JSON.stringify({ values }),
        });
        showToast("Settings saved securely.");
        await loadSettings();
      } catch (err) {
        showToast(`Error: ${err.message}`);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", async () => {
    bindEvents();
    initChart();
    initPaperChart();
    await loadHealth();
    try {
      await bootstrapData();
    } catch (_) {
      // Auth modal already shown on 401.
    }
  });
})();
