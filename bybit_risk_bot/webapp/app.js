const SYMBOLS_POLL_MS = 5000;
const SELECTED_POLL_MS = 1000;
const POSITIONS_POLL_MS = 5000;
const MARKET_PREVIEW_MAX_AGE_MS = 10000;
const LIMIT_PREVIEW_MAX_AGE_MS = 20000;
const MARKET_STALE_DRIFT_PCT = 0.15;

const state = {
  tab: "gainers",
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
    risk_pct: 1,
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

function toast(msg) {
  if (window.Telegram?.WebApp?.showPopup) {
    window.Telegram.WebApp.showPopup({ title: "Mini Trader", message: msg, buttons: [{ type: "ok" }] });
    return;
  }
  alert(msg);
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
    risk_pct: Number(state.defaults.risk_pct),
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
    calcContent.innerHTML = [
      metric("Entry", `$${num(calc.entry, 6)}`, "metric-wide"),
      metric("TP", calc.tp ? `$${num(calc.tp, 6)}` : "-"),
      metric("SL", `$${num(calc.sl, 6)}`),
      metric("Risk", `$${num(calc.risk_usd, 2)}`),
      metric("Reward", calc.reward_usd ? `$${num(calc.reward_usd, 2)}` : "-"),
      metric("Qty", `${num(calc.qty, 6)}`),
      metric("Margin", `$${num(calc.margin, 2)}`),
      metric("Leverage", `${calc.leverage}x (max ${calc.max_leverage ?? "-"}x)`),
      metric("Funding Rate", `${num(fundingRatePct, 4)}%`),
      metric("Est. Funding Fee/interval", fundingFee !== null ? `$${num(fundingFee, 4)}` : "-"),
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
    el.className = "position-item";
    el.innerHTML = `
      <div class="pos-head">
        <strong>#${String(p.id).padStart(2, "0")} ${p.symbol} ${p.side.toUpperCase()}</strong>
        <span>${p.mode}</span>
      </div>
      <div class="meta">Entry $${num(p.entry, 6)} | Qty ${num(p.qty, 6)} | Live ${p.livePrice ? "$" + num(p.livePrice, 6) : "-"}</div>
      <div class="meta">SL ${p.sl ? "$" + num(p.sl, 6) : "-"} | TP ${p.tp ? "$" + num(p.tp, 6) : "-"}</div>
      <div class="pos-actions">
        <button data-act="be">BE</button>
        <button data-act="tp50">TP50</button>
        <button data-act="close">Close</button>
      </div>
    `;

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
    loadSymbols({ silent: true }).catch(() => {});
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
    refreshSelectedSymbolMarket({ silent: true }).catch(() => {});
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
    loadPositions().catch(() => {});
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

  const body = { ...payloadFromForm(), confirm_risk: true };
  try {
    const data = await api.post("/api/orders/place", body);
    const warningText = Array.isArray(data.warnings) && data.warnings.length
      ? `\n\n${data.warnings.join("\n")}`
      : "";
    toast(`Order placed (#${String(data.position_id).padStart(2, "0")})${warningText}`);
    await loadPositions();
    await refreshSelectedSymbolMarket({ silent: true });
    const previewOk = await previewCalc();
    if (!previewOk) {
      clearPreviewMeta();
      renderCalc(null);
    }
  } catch (err) {
    toast(err.message);
  }
}

async function loadDefaults() {
  try {
    const s = await api.get("/api/settings");
    state.defaults.account_size = s.account_size;
    state.defaults.risk_pct = s.risk_pct;
    state.defaults.mode = s.mode;
    state.defaults.max_leverage = s.max_leverage ?? 25;
    $("tradeMode").value = s.mode;
    $("marketModeLabel").textContent = `Mode: ${s.mode}`;

    $("defaultAccountSize").value = s.account_size;
    $("defaultRiskPct").value = s.risk_pct;
    $("defaultTradeMode").value = s.mode;
    $("defaultMaxLeverage").value = state.defaults.max_leverage;
    updateTradeModeUI();
    updateDefaultModeUI();
  } catch (err) {
    toast(err.message);
  }
}

async function saveDefaults() {
  const body = {
    account_size: Number($("defaultAccountSize").value),
    risk_pct: Number($("defaultRiskPct").value),
    mode: $("defaultTradeMode").value,
    max_leverage: Number($("defaultMaxLeverage").value),
  };
  await api.post("/api/settings", body);
  state.defaults.account_size = body.account_size;
  state.defaults.risk_pct = body.risk_pct;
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
        previewCalc({ silent: true, source: "live" }).catch(() => {});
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
  $("builderSettingsBtn").addEventListener("click", () => $("settingsModal").classList.remove("hidden"));
  $("closeSettingsBtn").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
  $("settingsBackdrop").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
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
  if (window.Telegram?.WebApp) {
    window.Telegram.WebApp.ready();
    window.Telegram.WebApp.expand();
  }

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
