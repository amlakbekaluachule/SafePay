/* SafePay live demo UI. Simulated stream scored by js/engine.js
 * (mirror of the backend rule scorer), optionally by a real SafePay API.
 */
(function () {
  "use strict";
  const E = window.SafePayEngine;
  const $ = (id) => document.getElementById(id);
  const fmt$ = (x) => "$" + x.toLocaleString("en-US", { maximumFractionDigits: x < 100 ? 2 : 0 });
  const pct = (x) => (x * 100).toFixed(1) + "%";

  const state = {
    seed: 42, rng: null, users: [], records: [], feedEls: new Map(),
    running: true, timer: null, simNow: null, seq: 0,
    threshold: 0.5, rate: 24, fraudMix: 0.12, amountScale: 1,
    selectedId: null, apiBase: null, apiFailures: 0,
    buckets: [], pulses: [], startedAt: Date.now(),
  };

  // ---------- simulation ----------
  function reset(seed) {
    state.seed = seed;
    state.rng = E.mulberry32(seed);
    state.users = E.makeUsers(state.rng, 28);
    state.simNow = new Date();
    state.simNow.setUTCHours(14, 0, 0, 0);
    E.seedHistory(state.rng, state.users, state.simNow);
    state.records = []; state.seq = 0; state.selectedId = null;
    state.buckets = []; state.pulses = []; state.startedAt = Date.now();
    $("feed").innerHTML = ""; state.feedEls.clear();
    // Warm-up burst so charts/metrics are meaningful immediately.
    for (let i = 0; i < 90; i++) step(true);
    renderAll();
    ticker("Stream seeded (seed " + seed + ") · 28 cardholders · a week of history each");
  }

  function advanceClock() {
    // Simulated minutes pass faster than real time.
    state.simNow = new Date(state.simNow.getTime() + (20 + state.rng() * 160) * 1000);
  }

  function nextTransaction(forcedPattern, forcedUser) {
    advanceClock();
    const user = forcedUser || E.pick(state.rng, state.users);
    let txn;
    if (forcedPattern) {
      txn = E.fraudTxn(state.rng, user, state.simNow, forcedPattern, state.amountScale);
    } else if (state.rng() < state.fraudMix) {
      const patterns = Object.keys(E.PATTERNS);
      txn = E.fraudTxn(state.rng, user, state.simNow, E.pick(state.rng, patterns), state.amountScale);
    } else {
      txn = E.legitTxn(state.rng, user, state.simNow, state.amountScale);
    }
    txn.id = "txn_" + (++state.seq).toString(36) + "_" + state.seed;
    txn.user = user;
    return txn;
  }

  async function scoreViaApi(txn) {
    const res = await fetch(state.apiBase.replace(/\/$/, "") + "/api/v1/predictions/", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        user_id: txn.user_id, card_id: txn.card_id, amount: txn.amount,
        currency: txn.currency, merchant_id: txn.merchant_id,
        merchant_category: txn.merchant_category, transaction_type: txn.transaction_type,
        location_country: txn.location_country, location_city: txn.location_city,
        ip_address: txn.ip_address, device_id: txn.device_id,
        threshold: state.threshold, include_explainability: true,
      }),
    });
    if (!res.ok) throw new Error("API " + res.status);
    const body = await res.json();
    const local = E.scoreTransaction(txn, txn.user.history, state.threshold);
    return {
      ...local,
      fraud_probability: body.fraud_probability,
      is_fraud: body.is_fraud,
      inference_time_ms: body.inference_time_ms,
      model_source: "SafePay API (" + (body.model_version || "live") + ")",
      api_transaction_id: body.transaction_id,
    };
  }

  async function step(warmup, forcedPattern, forcedUser) {
    const txn = nextTransaction(forcedPattern, forcedUser);
    let result = E.scoreTransaction(txn, txn.user.history, state.threshold);
    if (state.apiBase && !warmup) {
      try {
        result = await scoreViaApi(txn);
        state.apiFailures = 0;
        setApiStatus("Connected — scoring via " + state.apiBase, "ok");
      } catch (err) {
        state.apiFailures++;
        setApiStatus("API unreachable (" + err.message + ") — local engine scoring this transaction.", "err");
        if (state.apiFailures >= 3) {
          state.apiBase = null;
          $("statEngine").textContent = "Local mirror";
          $("statEngineSub").textContent = "rule scorer = backend fallback";
          setApiStatus("API unreachable 3× — disconnected, local engine active.", "err");
        }
      }
    }
    const record = {
      id: txn.id, txn, probability: result.fraud_probability,
      label: txn.label, pattern: txn.pattern, result,
      flagged: result.fraud_probability >= state.threshold,
    };
    state.records.push(record);
    if (state.records.length > 4000) state.records.splice(0, state.records.length - 4000);
    // History updates after scoring, exactly like the backend flow.
    txn.user.history.push({
      amount: txn.amount, merchant_category: txn.merchant_category,
      location_country: txn.location_country, timestamp: txn.timestamp,
    });
    if (txn.user.history.length > 600) txn.user.history.splice(0, 200);
    bucket(record);
    if (!warmup) { prependFeed(record); renderAll(); }
    return record;
  }

  function bucket(record) {
    const key = Math.floor(record.txn.timestamp.getTime() / (10 * 60e3));
    let b = state.buckets[state.buckets.length - 1];
    if (!b || b.key !== key) { b = { key, total: 0, flagged: 0 }; state.buckets.push(b); }
    b.total++; if (record.flagged) b.flagged++;
    if (state.buckets.length > 48) state.buckets.shift();
    const place = record.txn.place || E.COUNTRIES.find((c) => c.code === record.txn.location_country);
    if (place) state.pulses.push({ x: place.x, y: place.y, flagged: record.flagged, t: Date.now() });
    if (state.pulses.length > 140) state.pulses.splice(0, state.pulses.length - 140);
  }

  // ---------- feed ----------
  function riskClass(p) { return p >= 0.65 ? "high" : p >= 0.35 ? "mid" : "low"; }
  function prependFeed(record) {
    const li = document.createElement("li");
    li.className = "row-grid" + (record.flagged ? " flagged" : "");
    li.dataset.id = record.id;
    const t = record.txn;
    const time = t.timestamp.toISOString().slice(11, 16);
    li.innerHTML =
      '<span class="time">' + time + '</span>' +
      '<span class="who">' + t.user_id +
        (t.pattern ? '<span class="pattern-tag">' + E.PATTERNS[t.pattern].label + "</span>" : "") +
        "<small>" + t.location_city + ", " + t.location_country + "</small></span>" +
      '<span class="merch">' + t.merchant_category.replace(/_/g, " ") + "</span>" +
      '<span class="num amount">' + fmt$(t.amount) + "</span>" +
      '<span class="num risk ' + riskClass(record.probability) + '">' + record.probability.toFixed(2) + "</span>" +
      '<span class="verdict" title="' + (record.flagged ? "Flagged" : "Approved") + '">' +
        (record.flagged ? "🚨" : "✅") + "</span>";
    li.addEventListener("click", () => select(record.id));
    const feed = $("feed");
    feed.prepend(li);
    state.feedEls.set(record.id, li);
    while (feed.children.length > 80) {
      const last = feed.lastElementChild;
      state.feedEls.delete(last.dataset.id);
      last.remove();
    }
    if (record.flagged && record.label === 1) {
      ticker("🚨 Intercepted " + E.PATTERNS[record.pattern].label + " — " + fmt$(t.amount) +
             " on " + t.user_id + " (risk " + record.probability.toFixed(2) + ")");
    }
  }

  function refreshFeedFlags() {
    for (const record of state.records) {
      record.flagged = record.probability >= state.threshold;
      const li = state.feedEls.get(record.id);
      if (li) {
        li.classList.toggle("flagged", record.flagged);
        const v = li.querySelector(".verdict");
        if (v) v.textContent = record.flagged ? "🚨" : "✅";
      }
    }
  }

  // ---------- inspector ----------
  function select(id) {
    state.selectedId = id;
    document.querySelectorAll(".feed li.selected").forEach((el) => el.classList.remove("selected"));
    const li = state.feedEls.get(id);
    if (li) li.classList.add("selected");
    const record = state.records.find((r) => r.id === id);
    if (!record) return;
    const { txn, result } = record;
    $("inspectorId").textContent = id;
    const maxAbs = Math.max(...result.contributions.map((c) => Math.abs(c.contribution)), 0.01);
    const waterfall = result.contributions.map((c) => {
      const w = Math.abs(c.contribution) / maxAbs * 50;
      const left = c.contribution >= 0 ? 50 : 50 - w;
      return '<div class="wf-row"><span class="lbl" title="' + c.name + '">' + c.label + "</span>" +
        '<span class="wf-track"><span class="wf-bar ' + (c.contribution >= 0 ? "pos" : "neg") +
        '" style="left:' + left + "%;width:" + w + '%"></span></span>' +
        '<span class="wf-val">' + (c.contribution >= 0 ? "+" : "") + c.contribution.toFixed(3) + "</span></div>";
    }).join("");
    const featureRows = Object.entries(result.features).map(([k, v]) =>
      "<tr><td>" + k + "</td><td>" + (typeof v === "number" ? v.toFixed(3).replace(/\.?0+$/, "") : v) + "</td></tr>").join("");
    $("inspectorBody").innerHTML =
      '<div class="score-hero"><div class="score-ring" style="--p:' + Math.round(record.probability * 100) +
      '"><i>' + record.probability.toFixed(2) + '</i></div>' +
      '<div class="score-meta"><b>' + fmt$(txn.amount) + "</b> · " + txn.merchant_category.replace(/_/g, " ") +
      "<br>" + txn.user_id + " · " + txn.location_city + ", " + txn.location_country +
      "<br>Verdict at " + state.threshold.toFixed(2) + ": <b>" + (record.flagged ? "🚨 FLAG" : "✅ approve") + "</b>" +
      "<br>Ground truth: <b>" + (record.label ? "fraud" + (record.pattern ? " (" + E.PATTERNS[record.pattern].label + ")" : "") : "legit") + "</b>" +
      "<br>Latency " + result.inference_time_ms.toFixed(2) + " ms · " + result.model_source + "</div></div>" +
      "<h3 class='subhead'>Why this score? (base " + result.base.toFixed(2) + " + contributions)</h3>" +
      '<div class="waterfall">' + waterfall + "</div>" +
      "<h3 class='subhead'>Feature vector</h3><table class='feature-table'>" + featureRows + "</table>";
  }

  // ---------- charts ----------
  function setupCanvas(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth, h = canvas.height;
    canvas.width = w * dpr; canvas.height = h * dpr;
    canvas.style.height = h + "px";
    let ctx = canvas.getContext("2d");
    if (!ctx) {
      // No canvas support (e.g. headless DOM): charts become no-ops,
      // the rest of the demo keeps working.
      ctx = new Proxy({}, { get: () => () => {}, set: () => true });
      return { ctx, w: w || 600, h };
    }
    ctx.scale(dpr, dpr);
    return { ctx, w, h };
  }

  function drawMap() {
    const { ctx, w, h } = setupCanvas($("mapCanvas"));
    ctx.clearRect(0, 0, w, h);
    // Stylised dotted continents
    ctx.fillStyle = "rgba(52,211,153,.16)";
    const rng = E.mulberry32(7);
    const blobs = [[.22,.36,.13,.16],[.32,.68,.07,.14],[.50,.34,.09,.13],[.55,.58,.09,.16],
                   [.70,.38,.16,.18],[.80,.62,.07,.08],[.87,.79,.06,.07]];
    for (const [cx, cy, rx, ry] of blobs) {
      for (let i = 0; i < 260; i++) {
        const a = rng() * Math.PI * 2, r = Math.sqrt(rng());
        const x = (cx + Math.cos(a) * r * rx) * w, y = (cy + Math.sin(a) * r * ry) * h;
        ctx.fillRect(x, y, 2, 2);
      }
    }
    for (const c of E.COUNTRIES) {
      ctx.fillStyle = "rgba(231,246,238,.75)";
      ctx.beginPath(); ctx.arc(c.x * w, c.y * h, 2.4, 0, 7); ctx.fill();
      ctx.fillStyle = "rgba(159,199,178,.85)"; ctx.font = "10px system-ui";
      ctx.fillText(c.code, c.x * w + 5, c.y * h + 3);
    }
    const now = Date.now();
    state.pulses = state.pulses.filter((p) => now - p.t < 5200);
    for (const p of state.pulses) {
      const age = (now - p.t) / 5200;
      ctx.strokeStyle = p.flagged
        ? "rgba(244,63,94," + (1 - age) + ")" : "rgba(52,211,153," + (0.55 * (1 - age)) + ")";
      ctx.lineWidth = p.flagged ? 2 : 1;
      ctx.beginPath(); ctx.arc(p.x * w, p.y * h, 3 + age * (p.flagged ? 26 : 12), 0, 7); ctx.stroke();
    }
  }

  function drawHistogram() {
    const { ctx, w, h } = setupCanvas($("histCanvas"));
    ctx.clearRect(0, 0, w, h);
    const bins = 20, legit = new Array(bins).fill(0), fraud = new Array(bins).fill(0);
    for (const r of state.records) {
      const i = Math.min(bins - 1, Math.floor(r.probability * bins));
      (r.label ? fraud : legit)[i]++;
    }
    const max = Math.max(...legit.map((v, i) => v + fraud[i]), 1);
    const bw = w / bins;
    for (let i = 0; i < bins; i++) {
      const lh = legit[i] / max * (h - 22), fh = fraud[i] / max * (h - 22);
      ctx.fillStyle = "#10b981"; ctx.fillRect(i * bw + 1, h - 18 - lh, bw - 2, lh);
      ctx.fillStyle = "#f43f5e"; ctx.fillRect(i * bw + 1, h - 18 - lh - fh, bw - 2, fh);
    }
    const tx = state.threshold * w;
    ctx.strokeStyle = "#fbbf24"; ctx.setLineDash([5, 4]); ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(tx, 4); ctx.lineTo(tx, h - 18); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = "#9fc7b2"; ctx.font = "10px system-ui";
    ctx.fillText("0", 2, h - 5); ctx.fillText("fraud probability →", w / 2 - 42, h - 5);
    ctx.fillText("1", w - 10, h - 5);
  }

  function drawSeries() {
    const { ctx, w, h } = setupCanvas($("seriesCanvas"));
    ctx.clearRect(0, 0, w, h);
    const data = state.buckets.slice(-36);
    if (!data.length) return;
    const max = Math.max(...data.map((b) => b.total), 1);
    const bw = w / 36;
    data.forEach((b, i) => {
      const th = b.total / max * (h - 24), fh = b.flagged / max * (h - 24);
      ctx.fillStyle = "rgba(16,185,129,.75)";
      ctx.fillRect(i * bw + 1, h - 18 - th, bw - 2, th);
      ctx.fillStyle = "#f43f5e";
      ctx.fillRect(i * bw + 1, h - 18 - fh, bw - 2, fh);
    });
    ctx.fillStyle = "#9fc7b2"; ctx.font = "10px system-ui";
    ctx.fillText("simulated time → (10-min buckets)", 2, h - 5);
  }

  function drawPR() {
    const { ctx, w, h } = setupCanvas($("prCanvas"));
    ctx.clearRect(0, 0, w, h);
    const pad = 34, iw = w - pad - 12, ih = h - 34;
    ctx.strokeStyle = "rgba(159,199,178,.35)"; ctx.lineWidth = 1;
    ctx.strokeRect(pad, 8, iw, ih);
    ctx.fillStyle = "#9fc7b2"; ctx.font = "10px system-ui";
    ctx.fillText("recall →", pad + iw / 2 - 22, h - 6);
    ctx.save(); ctx.translate(11, 8 + ih / 2); ctx.rotate(-Math.PI / 2);
    ctx.fillText("precision", -24, 0); ctx.restore();
    const points = [];
    for (let t = 0.03; t <= 0.98; t += 0.01) {
      const m = E.metricsAt(state.records, t);
      points.push({ t, ...m });
    }
    ctx.strokeStyle = "#34d399"; ctx.lineWidth = 2.5; ctx.beginPath();
    points.forEach((p, i) => {
      const x = pad + p.recall * iw, y = 8 + (1 - p.precision) * ih;
      i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
    });
    ctx.stroke();
    const cur = E.metricsAt(state.records, state.threshold);
    const cx = pad + cur.recall * iw, cy = 8 + (1 - cur.precision) * ih;
    ctx.fillStyle = "#fbbf24"; ctx.beginPath(); ctx.arc(cx, cy, 6, 0, 7); ctx.fill();
    ctx.fillStyle = "#e7f6ee"; ctx.font = "bold 11px system-ui";
    ctx.fillText("t=" + state.threshold.toFixed(2), Math.min(cx + 10, w - 52), Math.max(cy - 8, 14));
    // Best-F1 marker
    const best = points.reduce((a, b) => (b.f1 > a.f1 ? b : a), points[0]);
    if (best) {
      const bx = pad + best.recall * iw, by = 8 + (1 - best.precision) * ih;
      ctx.strokeStyle = "#22d3ee"; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(bx, by, 7, 0, 7); ctx.stroke();
      ctx.fillStyle = "#22d3ee"; ctx.font = "10px system-ui";
      ctx.fillText("best F1 @ " + best.t.toFixed(2), Math.min(bx + 10, w - 86), by + 16);
    }
  }

  // ---------- stats / ticker ----------
  function renderStats() {
    const records = state.records;
    const m = E.metricsAt(records, state.threshold);
    const flagged = records.filter((r) => r.flagged);
    const intercepted = records.filter((r) => r.flagged && r.label === 1)
      .reduce((s, r) => s + r.txn.amount, 0);
    const avgLatency = records.length
      ? records.slice(-200).reduce((s, r) => s + r.result.inference_time_ms, 0) / Math.min(records.length, 200) : 0;
    $("statTotal").textContent = records.length.toLocaleString();
    $("statRate").textContent = state.rate + " / min simulated";
    $("statFlagged").textContent = flagged.length.toLocaleString();
    $("statFlaggedRate").textContent = pct(records.length ? flagged.length / records.length : 0) + " of stream";
    $("statIntercepted").textContent = fmt$(intercepted);
    $("statPR").textContent = pct(m.precision) + " / " + pct(m.recall);
    $("statF1").textContent = "F1 " + m.f1.toFixed(3) + " at t=" + state.threshold.toFixed(2);
    $("statLatency").textContent = avgLatency.toFixed(2) + " ms";
    $("confusion").innerHTML =
      '<div class="tp"><b>' + m.tp + "</b><span>caught fraud</span></div>" +
      '<div class="fp"><b>' + m.fp + "</b><span>false alarms</span></div>" +
      '<div class="fn"><b>' + m.fn + "</b><span>missed fraud</span></div>" +
      '<div class="tn"><b>' + m.tn + "</b><span>approved legit</span></div>";
  }

  let tickerItems = [];
  function ticker(msg) {
    tickerItems.unshift(msg);
    tickerItems = tickerItems.slice(0, 8);
    const text = tickerItems.join(" &nbsp;·&nbsp; ");
    $("ticker").innerHTML = text + " &nbsp;·&nbsp; " + text;
  }

  function renderAll() {
    renderStats(); drawMap(); drawHistogram(); drawSeries(); drawPR();
  }

  // ---------- controls ----------
  function schedule() {
    clearInterval(state.timer);
    if (!state.running) return;
    const interval = Math.max(120, 60000 / state.rate);
    state.timer = setInterval(() => { step(false); }, interval);
  }

  function setApiStatus(msg, cls) {
    const el = $("apiStatus");
    el.textContent = msg;
    el.className = "api-status" + (cls ? " " + cls : "");
  }

  function init() {
    const grid = $("patternGrid");
    for (const [key, p] of Object.entries(E.PATTERNS)) {
      const btn = document.createElement("button");
      btn.className = "pattern-btn";
      btn.innerHTML = "⚡ " + p.label + "<small>" + p.blurb + "</small>";
      btn.addEventListener("click", async () => {
        const user = E.pick(state.rng, state.users);
        $("patternBlurb").textContent = p.label + " fired at " + user.id + " (" + user.home.city + "). " + p.blurb;
        const burst = key === "velocity_burst" ? 9 : key === "card_testing" ? 7 : 3;
        let last = null;
        for (let i = 0; i < burst; i++) {
          const pattern = key === "card_testing" && i === burst - 1 ? "amount_anomaly" : key;
          last = await step(false, pattern, user);
        }
        if (last) select(last.id);
      });
      grid.appendChild(btn);
    }

    $("btnPause").addEventListener("click", () => {
      state.running = !state.running;
      $("btnPause").textContent = state.running ? "⏸ Pause" : "▶ Resume";
      $("liveDot").classList.toggle("paused", !state.running);
      schedule();
    });
    $("btnReset").addEventListener("click", () => reset(state.seed));
    $("rate").addEventListener("input", (e) => {
      state.rate = Number(e.target.value);
      $("rateVal").textContent = state.rate + "/min";
      schedule(); renderStats();
    });
    $("fraudMix").addEventListener("input", (e) => {
      state.fraudMix = Number(e.target.value) / 100;
      $("fraudMixVal").textContent = e.target.value + "%";
    });
    $("amountScale").addEventListener("input", (e) => {
      state.amountScale = Number(e.target.value);
      $("amountScaleVal").textContent = state.amountScale.toFixed(1) + "×";
    });
    $("seed").addEventListener("input", (e) => { $("seedVal").textContent = e.target.value; });
    $("seed").addEventListener("change", (e) => reset(Number(e.target.value)));
    $("threshold").addEventListener("input", (e) => {
      state.threshold = Number(e.target.value);
      $("thresholdVal").textContent = state.threshold.toFixed(2);
      refreshFeedFlags(); renderAll();
      if (state.selectedId) select(state.selectedId);
    });
    $("btnConnect").addEventListener("click", async () => {
      const base = $("apiBase").value.trim().replace(/\/$/, "");
      if (!base) { setApiStatus("Enter an API base URL first.", "err"); return; }
      setApiStatus("Probing " + base + "/api/v1/health/ …");
      try {
        const res = await fetch(base + "/api/v1/health/");
        if (!res.ok) throw new Error("HTTP " + res.status);
        state.apiBase = base; state.apiFailures = 0;
        $("statEngine").textContent = "Live API";
        $("statEngineSub").textContent = base.replace(/^https?:\/\//, "");
        setApiStatus("Connected — new transactions are scored by the real backend.", "ok");
        ticker("🔌 Connected to live SafePay API at <b>" + base + "</b>");
      } catch (err) {
        setApiStatus("Could not reach that API (" + err.message + "). Local engine remains active. " +
          "Check the URL and that the API's CORS_ORIGINS includes this origin.", "err");
      }
    });

    window.addEventListener("resize", renderAll);
    reset(42);
    // Show the most interesting warm-up transaction in the inspector.
    const interesting = [...state.records].sort((a, b) => b.probability - a.probability)[0];
    // Rebuild feed from the tail of warm-up so the stream isn't empty.
    state.records.slice(-30).forEach(prependFeed);
    if (interesting) select(interesting.id);
    renderAll();
    schedule();
    setInterval(drawMap, 900); // pulse animation even between transactions
  }

  document.addEventListener("DOMContentLoaded", init);
})();
