const SYMBOLS_POLL_MS = 5000;
const SELECTED_POLL_MS = 1000;
const POSITIONS_POLL_MS = 5000;
const MARKET_PREVIEW_MAX_AGE_MS = 10000;
const LIMIT_PREVIEW_MAX_AGE_MS = 20000;
const MARKET_STALE_DRIFT_PCT = 0.15;

const state = {
  tab: "hot",
  selectedSymbol: null,
  selectedRowSymbol: null,
  side: "long",
  orderType: "Market",
  calc: null,
  selectedFundingRate: 0,
  selectedMarket: null,
  lastSelectedMarketUpdateAt: null,
  symbols: [],
  defaults: {
    account_size: 1000,
    account_mode: "account",
    risk_pct: 1,
    risk_usd: 10,
    risk_mode: "pct",
    mode: "futures",
    max_leverage: 25,
  },
  inputModes: {
    stop: "sb",
    target: "rr",
  },
  previewMeta: {
    symbol: null,
    mode: null,
    orderType: null,
    entry: null,
    createdAt: null,
    stale: false,
    driftPct: 0,
    staleReason: "",
  },
  pollers: {
    symbols: null,
    selected: null,
    positions: null,
  },
  inFlight: {
    preview: false,
  },
  expandedPositions: new Set(),
};

const $ = (id) => document.getElementById(id);

const app = $("app");
const symbolsList = $("symbolsList");
const positionsList = $("positionsList");
const calcContent = $("calcContent");
const calcStatus = $("calcStatus");
const selectedSymbolLine = $("selectedSymbolLine");
const selectedLiveBadge = $("selectedLiveBadge");
let tradeColumnObserver = null;

const api = {
  async get(path) {
    const r = await fetch(path);
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "Request failed");
    return data;
  },
  async post(path, body) {
    const r = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "Request failed");
    return data;
  },
};

function toast(msg, type = "info") {
  const container = document.getElementById("toastContainer");
  if (!container) return;

  const t = document.createElement("div");
  t.className = `toast-msg ${type}`;
  t.innerText = msg;

  t.addEventListener("click", () => {
    t.classList.add("fade-out");
    setTimeout(() => t.remove(), 300);
  });

  container.appendChild(t);
  setTimeout(() => {
    if (t.parentElement) {
      t.classList.add("fade-out");
      setTimeout(() => t.remove(), 300);
    }
  }, 4000);
}

function num(v, d = 4) {
  const n = Number(v || 0);
  return Number.isFinite(n) ? n.toFixed(d) : "-";
}

function compact(n) {
  const x = Number(n || 0);
  const abs = Math.abs(x);
  if (abs >= 1e9) return `${(x / 1e9).toFixed(1)}B`;
  if (abs >= 1e6) return `${(x / 1e6).toFixed(1)}M`;
  if (abs >= 1e3) return `${(x / 1e3).toFixed(1)}K`;
  return `${x.toFixed(0)}`;
}

function fundingFeeEstimate(calc, fundingRate) {
  if (!calc || fundingRate === null || fundingRate === undefined) return null;
  return calc.position_value * fundingRate;
}

function getReferenceEntry() {
  if (state.orderType === "Limit") {
    return Number($("limitPrice").value || 0);
  }
  return Number(state.selectedMarket?.price || state.calc?.entry || 0);
}

function syncHybridInputUI() {
  const stopIsSb = state.inputModes.stop === "sb";
  const targetIsRr = state.inputModes.target === "rr";
  $("stopInputLabel").textContent = stopIsSb ? "SB% (Stoploss-buffer)" : "Stop Loss";
  $("targetInputLabel").textContent = targetIsRr ? "Risk:Reward" : "Take Profit";
  $("stopModeBtn").textContent = stopIsSb ? "Use Stop Loss" : "Use SB%";
  $("targetModeBtn").textContent = targetIsRr ? "Use Take Profit" : "Use RR";

  const stopInput = $("sbPct");
  const targetInput = $("rr");
  if (stopIsSb) {
    stopInput.type = "number";
    stopInput.step = "0.1";
    stopInput.placeholder = "1";
  } else {
    stopInput.type = "number";
    stopInput.step = "any";
    stopInput.placeholder = "Enter stop loss price";
  }

  if (targetIsRr) {
    targetInput.type = "text";
    targetInput.placeholder = "1, 2, 1+2";
  } else {
    targetInput.type = "number";
    targetInput.step = "any";
    targetInput.placeholder = "Enter take profit price";
  }
}

function syncSettingsHybridInputUI() {
  const accountIsMargin = state.defaults.account_mode === "margin";
  const riskIsUsd = state.defaults.risk_mode === "usd";

  $("defaultAccountLabel").textContent = accountIsMargin ? "Margin Allocation ($)" : "Default Account Size";
  $("defaultAccountModeBtn").textContent = accountIsMargin ? "Use Account Size" : "Use Margin Allocation";

  $("defaultRiskLabel").textContent = riskIsUsd ? "Default Risk $" : "Default Risk %";
  $("defaultRiskModeBtn").textContent = riskIsUsd ? "Use % Risk" : "Use $ USD";

  if (riskIsUsd) {
    $("defaultRiskVal").value = (state.defaults.risk_usd || 10).toString();
  } else {
    $("defaultRiskVal").value = (state.defaults.risk_pct || 1).toString();
  }
}

function payloadFromForm() {
  const mode = $("tradeMode").value;
  const entry = getReferenceEntry();
  if (!entry || entry <= 0) {
    throw new Error("Live/entry price unavailable");
  }

  let sbPct;
  if (state.inputModes.stop === "sb") {
    sbPct = Number($("sbPct").value);
  } else {
    const stopLoss = Number($("sbPct").value);
    if (!stopLoss || stopLoss <= 0) throw new Error("Enter a valid stop loss price");
    const isLong = (mode === "spot") || state.side === "long";
    if (isLong && stopLoss >= entry) throw new Error("Stop loss must be below entry for long");
    if (!isLong && stopLoss <= entry) throw new Error("Stop loss must be above entry for short");
    sbPct = Math.abs(entry - stopLoss) / entry * 100;
  }

  let rr;
  if (state.inputModes.target === "rr") {
    rr = $("rr").value?.trim() || null;
  } else {
    const takeProfit = Number($("rr").value);
    if (!takeProfit || takeProfit <= 0) throw new Error("Enter a valid take profit price");
    const isLong = (mode === "spot") || state.side === "long";
    if (isLong && takeProfit <= entry) throw new Error("Take profit must be above entry for long");
    if (!isLong && takeProfit >= entry) throw new Error("Take profit must be below entry for short");
    const slDist = entry * (sbPct / 100);
    if (!slDist) throw new Error("Stop loss distance must be greater than 0");
    rr = String(Math.abs(takeProfit - entry) / slDist);
  }

  return {
    symbol: state.selectedSymbol,
    side: mode === "spot" ? "long" : state.side,
    order_type: state.orderType,
    mode,
    limit_price: $("limitPrice").value ? Number($("limitPrice").value) : null,
    sb_pct: sbPct,
    rr,
    account_size: Number(state.defaults.account_size),
    account_mode: state.defaults.account_mode,
    risk_pct: Number(state.defaults.risk_pct),
    risk_usd: Number(state.defaults.risk_usd),
    risk_mode: state.defaults.risk_mode,
    max_leverage: $("tradeMode").value === "futures" ? Number(state.defaults.max_leverage) : null,
  };
}

function clearPreviewMeta() {
  state.previewMeta = {
    symbol: null,
    mode: null,
    orderType: null,
    entry: null,
    createdAt: null,
    stale: false,
    driftPct: 0,
    staleReason: "",
  };
}

function setCalcStatus(message, tone = "muted") {
  calcStatus.textContent = message;
  calcStatus.className = "calc-status";
  if (tone === "fresh") calcStatus.classList.add("fresh");
  if (tone === "stale") calcStatus.classList.add("stale");
  if (tone === "muted") calcStatus.classList.add("muted-line");
}

function updateSelectedHeader() {
  if (!state.selectedSymbol) {
    selectedSymbolLine.textContent = "Select a symbol";
    selectedLiveBadge.className = "live-badge hidden";
    return;
  }

  const livePrice = state.selectedMarket?.price;
  const fallbackPrice = state.calc?.entry;
  const priceText = livePrice ?? fallbackPrice;
  selectedSymbolLine.textContent = `${state.selectedSymbol} ${priceText ? `$${num(priceText, 6)}` : "-"}`;
}

function setLiveBadge(status) {
  if (!state.selectedSymbol) {
    selectedLiveBadge.className = "live-badge hidden";
    return;
  }
  selectedLiveBadge.textContent = status === "stale" ? "STALE" : "LIVE";
  selectedLiveBadge.className = `live-badge ${status}`;
}

function syncLeftPanelHeightToRight() {
  if (!app.classList.contains("mode-2")) return;
  const discover = $("discover");
  const tradeColumn = $("tradeColumn");
  if (!discover || !tradeColumn) return;

  if (window.innerWidth <= 760) {
    discover.style.height = "";
    return;
  }
  discover.style.height = `${tradeColumn.offsetHeight}px`;
}

function setSelectedRowActive() {
  document.querySelectorAll(".symbol-item").forEach((row) => {
    row.classList.toggle("active", row.dataset.symbol === state.selectedRowSymbol);
  });
}

function evaluatePreviewStaleness() {
  if (!state.previewMeta.createdAt || !state.previewMeta.symbol || !state.calc) {
    if (state.selectedSymbol) setLiveBadge(state.lastSelectedMarketUpdateAt ? "live" : "stale");
    return false;
  }

  const now = Date.now();
  const age = now - state.previewMeta.createdAt;
  let stale = false;
  let staleReason = "";
  let driftPct = 0;

  if (state.previewMeta.orderType === "Market") {
    if (state.selectedMarket?.price && state.previewMeta.entry) {
      driftPct = Math.abs(state.selectedMarket.price - state.previewMeta.entry) / state.previewMeta.entry * 100;
    }
    if (age > MARKET_PREVIEW_MAX_AGE_MS) {
      stale = true;
      staleReason = "Preview older than 10s";
    }
    if (driftPct >= MARKET_STALE_DRIFT_PCT) {
      stale = true;
      staleReason = `Market moved ${driftPct.toFixed(2)}%`;
    }
  } else {
    if (age > LIMIT_PREVIEW_MAX_AGE_MS) {
      stale = true;
      staleReason = "Limit preview older than 20s";
    }
  }

  state.previewMeta.stale = stale;
  state.previewMeta.driftPct = driftPct;
  state.previewMeta.staleReason = staleReason;

  if (stale) {
    setCalcStatus(`${staleReason}, refresh required`, "stale");
    setLiveBadge("stale");
  } else {
    setCalcStatus("Preview synced to live market", "fresh");
    setLiveBadge(state.lastSelectedMarketUpdateAt ? "live" : "stale");
  }
  return stale;
}

function markPreviewFresh(calc) {
  state.previewMeta = {
    symbol: state.selectedSymbol,
    mode: $("tradeMode").value,
    orderType: state.orderType,
    entry: Number(calc?.entry || 0),
    createdAt: Date.now(),
    stale: false,
    driftPct: 0,
    staleReason: "",
  };
  evaluatePreviewStaleness();
}

function renderCalc(calc) {
  if (!calc) {
    calcContent.className = "metrics empty";
    calcContent.innerHTML = "";
    setCalcStatus("No preview yet.", "muted");
    syncLeftPanelHeightToRight();
    return;
  }

  const mode = $("tradeMode").value;
  const fundingRate = state.selectedMarket?.fundingRate ?? state.selectedFundingRate;
  const fundingRatePct = Number(fundingRate || 0) * 100;
  const fundingFee = fundingFeeEstimate(calc, fundingRate);

  const metric = (label, value, extraClass = "") =>
    `<div class="metric${extraClass ? ` ${extraClass}` : ""}"><div class="k">${label}</div><div class="v">${value}</div></div>`;

  calcContent.className = "metrics";
  if (mode === "spot") {
    const targetRisk = Number(calc.risk_usd || 0);
    const targetReward = Number(calc.reward_usd || 0);
    const requiredCost = Number(calc.required_cost ?? calc.position_value ?? 0);
    const allocatedCapital = Number(calc.allocated_capital ?? 0);
    const availableBalance = Number(calc.available_balance ?? 0);
    const capitalGap = Number(calc.capital_shortfall ?? 0);
    const balanceGap = Number(calc.balance_shortfall ?? 0);
    const remainingAllocated = Number(calc.remaining_allocated ?? 0);
    const remainingBalance = Number(calc.remaining_balance ?? 0);
    const feasible = Boolean(calc.spot_feasible);
    calcContent.innerHTML = [
      metric("Price", state.selectedMarket?.price ? `$${num(state.selectedMarket.price, 6)}` : "-", ""),
      metric("Entry", `$${num(calc.entry, 6)}`),
      metric("TP", calc.tp ? `$${num(calc.tp, 6)}` : "-"),
      metric("SL", `$${num(calc.sl, 6)}`),
      metric("Target Risk", `$${num(targetRisk, 2)}`),
      metric("Target Reward", `$${num(targetReward, 2)}`),
      metric("Required Cost", `$${num(requiredCost, 2)}`),
      metric("Quantity", `${num(calc.qty, 6)}`),
      metric("Allocated Capital", `$${num(allocatedCapital, 2)}`),
      metric("Available Balance", `$${num(availableBalance, 2)}`),
      metric(capitalGap > 0 ? "Capital Gap" : "Remaining Capital", `$${num(capitalGap > 0 ? capitalGap : remainingAllocated, 2)}`),
      metric(balanceGap > 0 ? "Balance Gap" : "Wallet Remaining", `$${num(balanceGap > 0 ? balanceGap : remainingBalance, 2)}`),
    ].join("");
    if (feasible) {
      setCalcStatus("Spot trade feasible within allocated capital and wallet balance", "fresh");
    } else if (capitalGap > 0) {
      setCalcStatus(
        `Allocated capital too low: required $${num(requiredCost, 2)}, short by $${num(capitalGap, 2)}`,
        "stale",
      );
    } else {
      setCalcStatus(
        `Wallet balance too low: required $${num(requiredCost, 2)}, short by $${num(balanceGap, 2)}`,
        "stale",
      );
    }
  } else {
    const availMargin = calc.available_margin != null
      ? `$${num(calc.available_margin, 2)}`
      : "-";
    const totalFees = calc.total_fees != null
      ? `$${num(calc.total_fees, 4)}`
      : "-";
    calcContent.innerHTML = [
      // Row 1: Available Margin | Entry
      metric("Avail. Margin", availMargin),
      metric("Entry", `$${num(calc.entry, 6)}`),
      // Row 2: TP | SL
      metric("TP", calc.tp ? `$${num(calc.tp, 6)}` : "-"),
      metric("SL", `$${num(calc.sl, 6)}`),
      // Row 3: Risk | Reward
      metric("Risk", `$${num(calc.actual_risk_usd, 2)}`),
      metric("Reward", calc.reward_usd ? `$${num(calc.reward_usd, 2)}` : "-"),
      // Row 4: Qty | Margin
      metric("Qty", `${num(calc.qty, 6)}`),
      metric("Margin", `$${num(calc.margin, 2)}${calc.available_margin && calc.margin > calc.available_margin ? ' <span class="margin-warn" title="Margin exceeds available balance">⚠</span>' : ''}`),
      // Row 5: Leverage | Funding Rate
      metric("Leverage", `${calc.leverage}x${calc.leverage_adjusted ? ' <span class="lev-adj-badge" title="Auto-bumped to fit your balance">⚡</span>' : ''} <span class="lev-max">(max ${calc.max_leverage ?? "-"}x)</span>`),
      metric("Funding Rate", `${num(fundingRatePct, 4)}%`),
      // Row 6: Est. Funding Fee | Total Fees (open+close)
      metric("Est. Funding Fee/interval", fundingFee !== null ? `$${num(fundingFee, 4)}` : "-"),
      metric("Total Fees (open+close)", totalFees),
    ].join("");
  }

  evaluatePreviewStaleness();
  if (mode === "spot") {
    if (calc.spot_feasible) {
      setLiveBadge(state.lastSelectedMarketUpdateAt ? "live" : "stale");
    } else {
      setLiveBadge("stale");
    }
  }
  syncLeftPanelHeightToRight();
}

function updateTradeModeUI() {
  const isSpot = $("tradeMode").value === "spot";
  const shortBtn = document.querySelector('[data-side="short"]');
  const longBtn = document.querySelector('[data-side="long"]');
  if (shortBtn) {
    shortBtn.disabled = isSpot;
    shortBtn.classList.toggle("hidden", isSpot);
  }
  if (isSpot && state.side !== "long") {
    state.side = "long";
  }
  document.querySelectorAll("[data-side]").forEach((btn) => btn.classList.remove("active"));
  if (longBtn) longBtn.classList.toggle("active", state.side === "long");
  if (!isSpot && shortBtn) shortBtn.classList.toggle("active", state.side === "short");
}

function updateDefaultModeUI() {
  const isSpot = $("defaultTradeMode").value === "spot";
  $("defaultMaxLeverageRow").classList.toggle("hidden", isSpot);
}

function renderSymbols(items) {
  state.symbols = items || [];
  symbolsList.innerHTML = "";
  if (!items?.length) {
    symbolsList.innerHTML = `<div class="empty">No symbols</div>`;
    syncLeftPanelHeightToRight();
    return;
  }

  items.forEach((it) => {
    const pct = Number(it.price24hPcnt || 0) * 100;
    const row = document.createElement("div");
    row.className = "symbol-item";
    row.dataset.symbol = it.symbol;
    row.innerHTML = `
      <div>
        <strong>${it.symbol}</strong>
        <div class="meta">Price $${num(it.lastPrice, 6)} | Vol ${compact(it.turnover24h)}</div>
        <div class="meta">${$("tradeMode").value === "futures" ? `Funding ${num((it.fundingRate || 0) * 100, 4)}%` : ""}</div>
      </div>
      <div class="${pct >= 0 ? "gain" : "loss"}">${pct.toFixed(2)}%</div>
    `;
    row.addEventListener("click", async () => {
      state.selectedSymbol = it.symbol;
      state.selectedRowSymbol = it.symbol;
      state.selectedFundingRate = Number(it.fundingRate || 0);
      state.selectedMarket = {
        symbol: it.symbol,
        price: Number(it.lastPrice || 0),
        price24hPcnt: Number(it.price24hPcnt || 0),
        turnover24h: Number(it.turnover24h || 0),
        fundingRate: Number(it.fundingRate || 0),
      };
      state.lastSelectedMarketUpdateAt = Date.now();
      updateSelectedHeader();
      setSelectedRowActive();
      startSelectedSymbolPolling();
      await previewCalc();
    });
    symbolsList.appendChild(row);
  });
  setSelectedRowActive();
  syncLeftPanelHeightToRight();
}

function renderPositions(items) {
  positionsList.innerHTML = "";
  if (!items?.length) {
    positionsList.innerHTML = `<div class="empty">No open positions.</div>`;
    return;
  }

  items.forEach((p) => {
    const el = document.createElement("div");
    el.className = "pos-accordion";

    let pnlText = "";
    let pnlClass = "";
    let valueUsdt = p.qty * p.entry;

    if (p.livePrice) {
      let pnl = p.side === "long"
        ? (p.livePrice - p.entry) * p.qty
        : (p.entry - p.livePrice) * p.qty;
      let pnlPct = (pnl / valueUsdt) * 100;
      pnlClass = pnl >= 0 ? "gain" : "loss";
      pnlText = `${pnl >= 0 ? '+' : ''}${num(pnl, 2)} (${num(pnlPct, 2)}%)`;
    }

    // Calculate TP potential profit and SL potential loss
    const tpProfit = p.tp
      ? (p.side === "long" ? (p.tp - p.entry) * p.qty : (p.entry - p.tp) * p.qty)
      : null;
    const slLoss = p.sl
      ? (p.side === "long" ? (p.entry - p.sl) * p.qty : (p.sl - p.entry) * p.qty)
      : null;

    el.innerHTML = `
      <div class="pos-header">
        <div class="pos-header-left">
          <strong>${p.symbol}</strong>
          <span class="pos-badge ${p.side}">${p.side}</span>
          <span class="pos-header-details">| Qty: ${num(p.qty, 4)} | Entry: $${num(p.entry, 6)}</span>
        </div>
        <div class="pos-header-right">
          <span class="pos-unrealized ${pnlClass}">${pnlText}</span>
          <span class="pos-arrow">🔽</span>
        </div>
      </div>
      <div class="pos-body">
        <div class="pos-grid">
          <div class="pos-col-item"><div class="k">Quantity</div><div class="v">${num(p.qty, 6)}</div></div>
          <div class="pos-col-item"><div class="k">Value (USDT)</div><div class="v">${num(valueUsdt, 2)}</div></div>
          <div class="pos-col-item"><div class="k">Entry Price</div><div class="v">${num(p.entry, 6)}</div></div>
          <div class="pos-col-item"><div class="k">Mark Price</div><div class="v">${p.livePrice ? num(p.livePrice, 6) : "-"}</div></div>
        </div>
        <div class="pos-tpsl-bar" title="Click to edit TP/SL">
          <div class="tpsl-side">
            <span class="tpsl-label">TP</span>
            <strong class="tpsl-price">${p.tp ? "$" + num(p.tp, 6) : "-"}</strong>
            ${tpProfit !== null ? `<span class="tpsl-pnl gain">(+$${num(tpProfit, 2)})</span>` : ""}
          </div>
          <div class="tpsl-side tpsl-side-right">
            <span class="tpsl-label">SL</span>
            <strong class="tpsl-price">${p.sl ? "$" + num(p.sl, 6) : "-"}</strong>
            ${slLoss !== null ? `<span class="tpsl-pnl loss">(-$${num(slLoss, 2)})</span>` : ""}
          </div>
        </div>
        <div class="tpsl-combined-edit hidden">
          <div class="tpsl-inputs-row">
            <div class="tpsl-input-group">
              <label class="tpsl-input-label">TP</label>
              <input type="number" class="tpsl-input" data-edit="tp" value="${p.tp || ""}" step="0.000001" placeholder="Take Profit" />
            </div>
            <div class="tpsl-input-group">
              <label class="tpsl-input-label">SL</label>
              <input type="number" class="tpsl-input" data-edit="sl" value="${p.sl || ""}" step="0.000001" placeholder="Stop Loss" />
            </div>
            <button class="tpsl-save-btn">✓</button>
            <button class="tpsl-cancel-btn">✕</button>
          </div>
        </div>
        <div class="action-row">
          <button data-act="be" class="secondary">BE</button>
          <button data-act="tp50" class="secondary">TP50</button>
          <button data-act="close" class="primary">Close</button>
        </div>
      </div>
    `;

    if (state.expandedPositions.has(p.id)) {
      el.classList.add("expanded");
    }

    el.querySelector('.pos-header').addEventListener("click", () => {
      const isExpanded = el.classList.toggle("expanded");
      if (isExpanded) {
        state.expandedPositions.add(p.id);
      } else {
        state.expandedPositions.delete(p.id);
        // Close edit panel when collapsing
        el.querySelector(".tpsl-combined-edit")?.classList.add("hidden");
      }
      syncLeftPanelHeightToRight();
    });

    // ── TP/SL: click bar to open BOTH inputs simultaneously ───────────────────
    const tpslBar = el.querySelector(".pos-tpsl-bar");
    const combinedEdit = el.querySelector(".tpsl-combined-edit");
    const tpInput = combinedEdit.querySelector('[data-edit="tp"]');
    const slInput = combinedEdit.querySelector('[data-edit="sl"]');
    const saveBtn = combinedEdit.querySelector(".tpsl-save-btn");
    const cancelBtn = combinedEdit.querySelector(".tpsl-cancel-btn");

    tpslBar.addEventListener("click", (e) => {
      e.stopPropagation();
      const isOpen = !combinedEdit.classList.contains("hidden");
      if (isOpen) {
        combinedEdit.classList.add("hidden");
      } else {
        combinedEdit.classList.remove("hidden");
        tpInput.focus();
      }
      syncLeftPanelHeightToRight();
    });

    cancelBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      combinedEdit.classList.add("hidden");
      syncLeftPanelHeightToRight();
    });

    saveBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const newTp = parseFloat(tpInput.value) || null;
      const newSl = parseFloat(slInput.value) || null;
      if (!newTp && !newSl) {
        toast("Enter at least one value (TP or SL)", "error");
        return;
      }
      const body = {};
      if (newTp && newTp > 0) body.tp = newTp;
      if (newSl && newSl > 0) body.sl = newSl;
      try {
        await api.post(`/api/positions/${p.id}/edit`, body);
        const parts = [];
        if (body.tp) parts.push(`TP → $${body.tp}`);
        if (body.sl) parts.push(`SL → $${body.sl}`);
        toast(parts.join("  |  "), "success");
        // Auto-close edit row after 2 seconds, then refresh
        setTimeout(async () => {
          combinedEdit.classList.add("hidden");
          syncLeftPanelHeightToRight();
          await loadPositions();
        }, 2000);
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // Enter key fires save from either input
    [tpInput, slInput].forEach((inp) => {
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") saveBtn.click();
        if (e.key === "Escape") cancelBtn.click();
      });
    });


    el.querySelector('[data-act="be"]').addEventListener("click", async () => {
      await api.post(`/api/positions/${p.id}/be`, {});
      toast("SL moved to BE");
      await loadPositions();
    });

    el.querySelector('[data-act="tp50"]').addEventListener("click", async () => {
      await api.post(`/api/positions/${p.id}/partial-close`, { percent: 50 });
      toast("Closed 50%");
      await loadPositions();
    });

    el.querySelector('[data-act="close"]').addEventListener("click", async () => {
      await api.post(`/api/positions/${p.id}/close`, {});
      toast("Position closed");
      await loadPositions();
    });

    positionsList.appendChild(el);
  });
  syncLeftPanelHeightToRight();
}

async function loadSymbols(options = {}) {
  const { silent = false } = options;
  const mode = $("tradeMode").value;
  const search = $("symbolSearch").value.trim();
  const q = new URLSearchParams({ tab: state.tab, mode });
  if (search) q.set("search", search);

  try {
    const data = await api.get(`/api/symbols?${q.toString()}`);
    renderSymbols(data.items);
  } catch (err) {
    if (!silent) throw err;
    toast("Watchlist refresh failed");
  }
}

async function refreshSelectedSymbolMarket(options = {}) {
  const { silent = false } = options;
  if (!state.selectedSymbol) return;

  try {
    const data = await api.get(`/api/market/${state.selectedSymbol}?mode=${$("tradeMode").value}`);
    state.selectedMarket = data;
    state.selectedFundingRate = Number(data.fundingRate || 0);
    state.lastSelectedMarketUpdateAt = Date.now();
    updateSelectedHeader();
    if (state.orderType === "Market") {
      await previewCalc({ silent: true, source: "live" });
    } else {
      evaluatePreviewStaleness();
    }
  } catch (err) {
    state.lastSelectedMarketUpdateAt = null;
    updateSelectedHeader();
    if (state.previewMeta.createdAt) {
      state.previewMeta.stale = true;
      state.previewMeta.staleReason = "Live market unavailable";
      setCalcStatus("Preview stale: live market unavailable", "stale");
    }
    setLiveBadge("stale");
    if (!silent) throw err;
  }
}

function startSymbolsPolling() {
  stopSymbolsPolling();
  state.pollers.symbols = window.setInterval(() => {
    loadSymbols({ silent: true }).catch(() => { });
  }, SYMBOLS_POLL_MS);
}

function stopSymbolsPolling() {
  if (state.pollers.symbols) {
    window.clearInterval(state.pollers.symbols);
    state.pollers.symbols = null;
  }
}

function startSelectedSymbolPolling() {
  stopSelectedSymbolPolling();
  if (!state.selectedSymbol) return;
  state.pollers.selected = window.setInterval(() => {
    refreshSelectedSymbolMarket({ silent: true }).catch(() => { });
  }, SELECTED_POLL_MS);
}

function stopSelectedSymbolPolling() {
  if (state.pollers.selected) {
    window.clearInterval(state.pollers.selected);
    state.pollers.selected = null;
  }
}

function startPositionsPolling() {
  stopPositionsPolling();
  state.pollers.positions = window.setInterval(() => {
    loadPositions().catch(() => { });
  }, POSITIONS_POLL_MS);
}

function stopPositionsPolling() {
  if (state.pollers.positions) {
    window.clearInterval(state.pollers.positions);
    state.pollers.positions = null;
  }
}

async function previewCalc(options = {}) {
  const { silent = false, source = "manual" } = options;
  if (!state.selectedSymbol) {
    if (!silent) toast("Select a symbol first");
    return false;
  }
  if (state.inFlight.preview) return false;

  const body = payloadFromForm();
  state.inFlight.preview = true;
  try {
    const data = await api.post("/api/calc/preview", body);
    state.calc = data.calc;
    updateSelectedHeader();
    markPreviewFresh(state.calc);
    renderCalc(state.calc);
    if (source === "live" && state.orderType === "Market") {
      setCalcStatus("Calculator auto-synced to live market", "fresh");
    }
    return true;
  } catch (err) {
    state.calc = null;
    clearPreviewMeta();
    renderCalc(null);
    if (!silent) toast(err.message);
    return false;
  } finally {
    state.inFlight.preview = false;
  }
}

async function placeOrder() {
  if (!state.selectedSymbol) {
    toast("Select a symbol first");
    return;
  }

  if (state.orderType === "Limit" && !$("limitPrice").value) {
    toast("Enter a limit price first");
    return;
  }

  const needsPreview = !state.previewMeta.createdAt || state.previewMeta.symbol !== state.selectedSymbol;
  const isStale = evaluatePreviewStaleness();
  if (needsPreview || isStale) {
    const refreshed = await previewCalc();
    if (refreshed) {
      toast("Market moved. Preview refreshed. Review and click Place Order again.");
    }
    return;
  }

  if ($("tradeMode").value === "spot" && state.calc && !state.calc.spot_feasible) {
    if (Number(state.calc.capital_shortfall || 0) > 0) {
      toast(
        `Allocated capital too low. Required $${num(state.calc.required_cost, 2)}, allocated $${num(state.calc.allocated_capital, 2)}.`,
      );
    } else {
      toast(
        `Wallet balance too low. Required $${num(state.calc.required_cost, 2)}, available $${num(state.calc.available_balance, 2)}.`,
      );
    }
    return;
  }

  // ── Hard block: futures margin check ─────────────────────────────────────────
  if ($("tradeMode").value === "futures" && state.calc) {
    const marginNeeded = Number(state.calc.margin || 0);
    const marginAvail = Number(state.calc.available_margin || 0);
    if (marginAvail > 0 && marginNeeded > marginAvail) {
      toast(
        `❌ Insufficient margin. Need $${num(marginNeeded, 2)} but only $${num(marginAvail, 2)} available. Reduce risk or position size.`,
        "error",
      );
      return;
    }
  }

  const body = { ...payloadFromForm(), confirm_risk: true };
  try {
    const data = await api.post("/api/orders/place", body);
    const warningText = Array.isArray(data.warnings) && data.warnings.length
      ? `\n\n${data.warnings.join("\n")}`
      : "";
    toast(`Order #${String(data.position_id).padStart(2, "0")} placed!${warningText}`, "success");
    // Immediately show position in the list
    await loadPositions();
    // Resume live market updates & preview normally
    await refreshSelectedSymbolMarket({ silent: true });
    const previewOk = await previewCalc({ silent: true, source: "live" });
    if (!previewOk) {
      clearPreviewMeta();
      renderCalc(null);
    }
    // After 3s Bybit will have the final fill price — sync it once
    setTimeout(() => loadPositions().catch(() => { }), 3000);
  } catch (err) {
    toast(err.message, "error");
  }
}

async function loadDefaults() {
  try {
    const s = await api.get("/api/settings");
    state.defaults.account_size = s.account_size || 1000;
    state.defaults.account_mode = s.account_mode || "account";
    state.defaults.risk_pct = s.risk_pct || 1;
    state.defaults.risk_usd = s.risk_usd || 10;
    state.defaults.risk_mode = s.risk_mode || "pct";
    state.defaults.mode = s.mode || "futures";
    state.defaults.max_leverage = s.max_leverage ?? 25;
    $("tradeMode").value = s.mode;
    $("marketModeLabel").textContent = `Mode: ${s.mode}`;

    $("defaultAccountSize").value = state.defaults.account_size;
    $("defaultTradeMode").value = state.defaults.mode;
    $("defaultMaxLeverage").value = state.defaults.max_leverage;

    syncSettingsHybridInputUI();
    updateTradeModeUI();
    updateDefaultModeUI();
  } catch (err) {
    toast(err.message);
  }
}

async function saveDefaults() {
  const riskVal = Number($("defaultRiskVal").value) || 0;

  if (state.defaults.risk_mode === "usd") state.defaults.risk_usd = riskVal || state.defaults.risk_usd;
  else state.defaults.risk_pct = riskVal || state.defaults.risk_pct;

  const body = {
    account_size: Number($("defaultAccountSize").value),
    account_mode: state.defaults.account_mode,
    risk_pct: state.defaults.risk_pct,
    risk_usd: state.defaults.risk_usd,
    risk_mode: state.defaults.risk_mode,
    mode: $("defaultTradeMode").value,
    max_leverage: Number($("defaultMaxLeverage").value),
  };
  await api.post("/api/settings", body);
  state.defaults.account_size = body.account_size;
  state.defaults.account_mode = body.account_mode;
  state.defaults.risk_pct = body.risk_pct;
  state.defaults.risk_usd = body.risk_usd;
  state.defaults.risk_mode = body.risk_mode;
  state.defaults.mode = body.mode;
  state.defaults.max_leverage = body.max_leverage;

  $("tradeMode").value = body.mode;
  $("marketModeLabel").textContent = `Mode: ${body.mode}`;
  updateTradeModeUI();
  updateDefaultModeUI();
  $("settingsModal").classList.add("hidden");
  toast("Defaults saved");
}

async function loadPositions() {
  const data = await api.get("/api/positions");
  renderPositions(data.items);
}

function clearSelectedSymbolState() {
  state.selectedSymbol = null;
  state.selectedRowSymbol = null;
  state.selectedMarket = null;
  state.selectedFundingRate = 0;
  state.lastSelectedMarketUpdateAt = null;
  state.calc = null;
  clearPreviewMeta();
  stopSelectedSymbolPolling();
  setSelectedRowActive();
  updateSelectedHeader();
  renderCalc(null);
}

function bindSegButtons() {
  document.querySelectorAll("[data-side]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.disabled) return;
      state.side = btn.dataset.side;
      document.querySelectorAll("[data-side]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
    });
  });

  document.querySelectorAll("[data-order]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.orderType = btn.dataset.order;
      document.querySelectorAll("[data-order]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      $("limitPriceRow").classList.toggle("hidden", state.orderType !== "Limit");
      if (state.orderType === "Market" && state.selectedSymbol) {
        previewCalc({ silent: true, source: "live" }).catch(() => { });
      } else {
        evaluatePreviewStaleness();
      }
    });
  });
}

function bindTabs() {
  document.querySelectorAll("#rankTabs button").forEach((btn) => {
    btn.addEventListener("click", async () => {
      document.querySelectorAll("#rankTabs button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.tab = btn.dataset.tab;
      await loadSymbols();
    });
  });
}

function bindGeneral() {
  $("searchBtn").addEventListener("click", () => loadSymbols());
  $("symbolSearch").addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadSymbols().catch((err) => toast(err.message));
  });
  $("refreshBtn").addEventListener("click", async () => {
    await loadSymbols();
    await loadPositions();
    if (state.selectedSymbol) {
      await refreshSelectedSymbolMarket({ silent: true });
    }
  });
  $("stopModeBtn").addEventListener("click", () => {
    state.inputModes.stop = state.inputModes.stop === "sb" ? "sl" : "sb";
    syncHybridInputUI();
  });
  $("targetModeBtn").addEventListener("click", () => {
    state.inputModes.target = state.inputModes.target === "rr" ? "tp" : "rr";
    syncHybridInputUI();
  });
  $("previewBtn").addEventListener("click", previewCalc);
  $("placeBtn").addEventListener("click", placeOrder);
  $("reloadPositionsBtn").addEventListener("click", loadPositions);

  const clAll = $("closeAllPositionsBtn");
  if (clAll) {
    clAll.addEventListener("click", async () => {
      if (!confirm("Are you sure you want to close ALL open positions?\nThis will immediately close every trade on Bybit!")) return;
      try {
        await api.post("/api/positions/close-all", {});
        toast("All positions closed", "success");
        state.expandedPositions.clear();
        await loadPositions();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  $("builderSettingsBtn").addEventListener("click", () => {
    $("settingsModal").classList.remove("hidden");
    syncSettingsHybridInputUI();
  });
  $("closeSettingsBtn").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
  $("settingsBackdrop").addEventListener("click", () => $("settingsModal").classList.add("hidden"));

  $("defaultAccountModeBtn").addEventListener("click", () => {
    state.defaults.account_mode = state.defaults.account_mode === "account" ? "margin" : "account";
    syncSettingsHybridInputUI();
  });

  $("defaultRiskModeBtn").addEventListener("click", () => {
    const currentVal = Number($("defaultRiskVal").value);
    if (!isNaN(currentVal) && currentVal > 0) {
      if (state.defaults.risk_mode === "usd") state.defaults.risk_usd = currentVal;
      else state.defaults.risk_pct = currentVal;
    }
    state.defaults.risk_mode = state.defaults.risk_mode === "pct" ? "usd" : "pct";
    syncSettingsHybridInputUI();
  });

  $("saveDefaultsBtn").addEventListener("click", async () => {
    try {
      await saveDefaults();
      await loadSymbols();
      if (state.selectedSymbol) {
        await refreshSelectedSymbolMarket({ silent: true });
      }
    } catch (err) {
      toast(err.message);
    }
  });

  $("defaultTradeMode").addEventListener("change", updateDefaultModeUI);
  $("tradeMode").addEventListener("change", async () => {
    $("marketModeLabel").textContent = `Mode: ${$("tradeMode").value}`;
    clearSelectedSymbolState();
    updateTradeModeUI();
    await loadSymbols();
  });
}

async function init() {
  app.classList.add("mode-2");
  bindSegButtons();
  bindTabs();
  bindGeneral();
  $("limitPriceRow").classList.add("hidden");
  syncHybridInputUI();

  await loadDefaults();
  updateTradeModeUI();
  updateDefaultModeUI();
  updateSelectedHeader();
  renderCalc(null);
  await loadSymbols();
  await loadPositions();
  startSymbolsPolling();
  startPositionsPolling();
  syncLeftPanelHeightToRight();

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") $("settingsModal").classList.add("hidden");
  });
  window.addEventListener("resize", syncLeftPanelHeightToRight);
  const tradeColumn = $("tradeColumn");
  if (tradeColumn && "ResizeObserver" in window) {
    tradeColumnObserver = new ResizeObserver(syncLeftPanelHeightToRight);
    tradeColumnObserver.observe(tradeColumn);
  }
}

init().catch((e) => toast(e.message));
