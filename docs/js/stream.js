/* SafePay stream monitor — a JS port of the backend streaming path
 * (backend/app/streaming/velocity.py + processor.py) so the demo's
 * "Stream monitor" view runs the *same* velocity-feature logic as the
 * Python stream processor: identical windows (half-open, event-time),
 * identical feature definitions, identical risk-score weights.
 *
 * The stream itself is simulated in your browser (seeded, reproducible).
 * The scoring is not simulated: it is the production rules layer's logic,
 * verified against the Python implementation by stream.test.js and the
 * backend test-suite parity test. The hosted API's ML model is XGBoost;
 * this page never claims otherwise.
 */
(function (global) {
  "use strict";

  var WINDOWS = { "1m": 60, "10m": 600, "1h": 3600, "24h": 86400 };
  var MAX_WINDOW = 86400;

  function mulberry32(seed) {
    let a = seed >>> 0;
    return function () {
      a |= 0; a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  // ---- Velocity tracker: mirrors app/streaming/velocity.py ----
  function VelocityTracker() {
    this.cards = new Map(); // cardId -> [{ts, event}] sorted by ts
  }

  VelocityTracker.prototype._window = function (buf, now, span) {
    return buf.filter(function (e) { return e.ts > now - span && e.ts <= now; });
  };

  VelocityTracker.prototype.observe = function (event) {
    let buf = this.cards.get(event.card_id);
    if (!buf) { buf = []; this.cards.set(event.card_id, buf); }
    const entry = { ts: event.timestamp, event: event };
    let i = buf.length;
    while (i > 0 && buf[i - 1].ts > event.timestamp) i--;
    buf.splice(i, 0, entry);
    const newest = buf[buf.length - 1].ts;
    while (buf.length && buf[0].ts < newest - MAX_WINDOW) buf.shift();
    return this._features(buf, event);
  };

  VelocityTracker.prototype.cardCount = function () { return this.cards.size; };

  VelocityTracker.prototype._features = function (buf, event) {
    const now = event.timestamp;
    const f = {};
    for (const name of Object.keys(WINDOWS)) {
      const win = this._window(buf, now, WINDOWS[name]);
      f["txn_count_" + name] = win.length;
      f["amount_sum_" + name] = Math.round(win.reduce((s, e) => s + e.event.amount, 0) * 100) / 100;
    }
    const day = this._window(buf, now, WINDOWS["24h"]);
    f.amount_max_24h = day.reduce((m, e) => Math.max(m, e.event.amount), 0);
    const uniq = (key) => new Set(day.map((e) => e.event[key]).filter(Boolean)).size;
    f.unique_devices_24h = uniq("device_id");
    f.unique_ips_24h = uniq("ip_address");
    f.unique_merchants_24h = new Set(day.map((e) => e.event.merchant_id)).size;
    f.unique_countries_24h = uniq("location_country");
    f.device_changed = false; f.ip_changed = false; f.country_changed = false;
    f.is_new_device = false; f.is_new_ip = false;
    f.has_device = !!event.device_id;
    f.has_ip = !!event.ip_address;
    f.seconds_since_last_txn = -1;
    const pos = buf.map((e) => e.event).indexOf(event);
    if (pos > 0) {
      const prev = buf[pos - 1].event;
      f.seconds_since_last_txn = now - prev.timestamp;
      f.device_changed = !!(event.device_id && prev.device_id && event.device_id !== prev.device_id);
      f.ip_changed = !!(event.ip_address && prev.ip_address && event.ip_address !== prev.ip_address);
      f.country_changed = event.location_country !== prev.location_country;
      // "New" is judged against events earlier in event time inside the
      // day window only — a late-arriving event must not be compared
      // against its own future (mirrors the Python fix).
      const prior = buf.slice(0, pos).filter((e) => e.ts > now - WINDOWS["24h"]);
      f.is_new_device = !!(event.device_id && prior.every((e) => e.event.device_id !== event.device_id));
      f.is_new_ip = !!(event.ip_address && prior.every((e) => e.event.ip_address !== event.ip_address));
    }
    if (day.length) {
      const mean = day.reduce((s, e) => s + e.event.amount, 0) / day.length;
      f.amount_ratio_to_mean_24h = mean > 0 ? Math.round((event.amount / mean) * 10000) / 10000 : 1;
    } else {
      f.amount_ratio_to_mean_24h = 1;
    }
    return f;
  };

  // ---- Risk score: identical weights to velocity_risk_score in Python ----
  function velocityRiskScore(f) {
    const contributions = {};
    const add = (name, value) => { if (value) contributions[name] = Math.round(value * 10000) / 10000; };
    add("burst_1m", 0.09 * Math.max(0, f.txn_count_1m - 3));
    add("burst_10m", 0.05 * Math.max(0, f.txn_count_10m - 8));
    add("burst_1h", 0.02 * Math.max(0, f.txn_count_1h - 20));
    if (f.amount_sum_1h >= 5000) add("spend_1h", 0.25);
    else if (f.amount_sum_1h >= 2000) add("spend_1h", 0.12);
    if (f.amount_ratio_to_mean_24h >= 5) add("amount_spike", 0.18);
    else if (f.amount_ratio_to_mean_24h >= 3) add("amount_spike", 0.08);
    if (f.device_changed) add("device_changed", 0.15);
    if (f.ip_changed) add("ip_changed", 0.10);
    if (f.country_changed) add("country_changed", 0.15);
    if (f.is_new_device) add("new_device", 0.08);
    if (f.unique_countries_24h >= 3) add("country_hopping", 0.15);
    if (f.unique_devices_24h >= 4) add("device_hopping", 0.12);
    // Protective signals (negative contributions), mirroring Python.
    if (f.has_device && !f.is_new_device && !f.device_changed &&
        f.unique_devices_24h === 1 && f.txn_count_24h >= 4) add("known_device", -0.06);
    if (f.txn_count_24h >= 5 && f.amount_ratio_to_mean_24h >= 0.5 &&
        f.amount_ratio_to_mean_24h <= 2.0) add("typical_amount", -0.05);
    if (f.txn_count_24h >= 4 && f.unique_countries_24h === 1 &&
        !f.country_changed && !f.ip_changed) add("steady_context", -0.04);
    const raw = Math.max(0, Object.values(contributions).reduce((s, v) => s + v, 0));
    return { score: Math.round((raw / (1 + raw)) * 10000) / 10000, contributions: contributions };
  }

  // ---- Score explanation: mirrors app/streaming/explain.py ----
  // Score-space shares of each signed raw contribution; the shares sum
  // back to the score, so the "why flagged" panel is a decomposition,
  // not a story.
  var SIGNAL_INFO = {
    burst_1m: ["velocity", "Burst in the last minute"],
    burst_10m: ["velocity", "Burst in the last 10 minutes"],
    burst_1h: ["velocity", "Elevated hourly volume"],
    spend_1h: ["amount", "Hourly spend"],
    amount_spike: ["amount", "Amount far above the card's norm"],
    device_changed: ["device", "Device changed"],
    new_device: ["device", "First-seen device"],
    device_hopping: ["device", "Many devices in 24 h"],
    ip_changed: ["context", "IP address changed"],
    country_changed: ["context", "Country changed"],
    country_hopping: ["context", "Many countries in 24 h"],
    known_device: ["device", "Established device"],
    typical_amount: ["amount", "Typical amount for this card"],
    steady_context: ["context", "Steady country and network"],
  };

  function explainScore(features, contributions) {
    const rawTotal = Math.max(0, Object.values(contributions).reduce((s, v) => s + v, 0));
    const unrounded = rawTotal > 0 ? rawTotal / (1 + rawTotal) : 0;
    const signals = Object.keys(contributions).map(function (name) {
      const raw = contributions[name];
      const info = SIGNAL_INFO[name] || ["other", name];
      return {
        name: name, category: info[0], label: info[1],
        direction: raw > 0 ? "increases_risk" : "reduces_risk",
        raw_contribution: raw,
        score_contribution: rawTotal > 0 ? unrounded * (raw / rawTotal) : 0,
      };
    });
    signals.sort((a, b) => Math.abs(b.score_contribution) - Math.abs(a.score_contribution));
    return {
      score: Math.round(unrounded * 10000) / 10000,
      raw_score: rawTotal,
      signals: signals,
    };
  }

  // ---- Simulated stream (seeded; virtual event-time clock) ----
  var CARDS = [
    { card_id: "card-ava", user: "Ava", device_id: "ava-iphone", ip_address: "73.14.2.9", country: "US", city: "New York", typical: 42 },
    { card_id: "card-liam", user: "Liam", device_id: "liam-pixel", ip_address: "98.6.44.1", country: "US", city: "Chicago", typical: 65 },
    { card_id: "card-sofia", user: "Sofia", device_id: "sofia-iphone", ip_address: "24.90.7.31", country: "US", city: "Austin", typical: 28 },
    { card_id: "card-noah", user: "Noah", device_id: "noah-galaxy", ip_address: "67.11.90.4", country: "US", city: "Seattle", typical: 84 },
    { card_id: "card-mia", user: "Mia", device_id: "mia-iphone", ip_address: "45.52.18.77", country: "US", city: "Denver", typical: 51 },
    { card_id: "card-ethan", user: "Ethan", device_id: "ethan-pixel", ip_address: "108.3.61.2", country: "US", city: "Boston", typical: 37 },
  ];
  var MERCHANTS = [
    ["m-grocery", "grocery"], ["m-coffee", "coffee"], ["m-fuel", "fuel"],
    ["m-pharmacy", "pharmacy"], ["m-books", "books"], ["m-electronics", "electronics"],
  ];

  function StreamSimulator(seed) {
    this.rng = mulberry32(seed || 20261227);
    this.now = 1700000000; // fixed virtual epoch: the demo is reproducible
    this.seq = 0;
  }

  StreamSimulator.prototype._event = function (card, amount, overrides) {
    const m = MERCHANTS[Math.floor(this.rng() * MERCHANTS.length)];
    const ev = {
      event_id: "evt-" + (++this.seq),
      card_id: card.card_id, user_id: card.user,
      amount: Math.round(amount * 100) / 100,
      merchant_id: m[0], merchant_category: m[1],
      timestamp: this.now,
      location_country: card.country, location_city: card.city,
      ip_address: card.ip_address, device_id: card.device_id,
    };
    return Object.assign(ev, overrides || {});
  };

  StreamSimulator.prototype.nextNormal = function () {
    this.now += 20 + Math.floor(this.rng() * 160); // 20-180s between events
    const card = CARDS[Math.floor(this.rng() * CARDS.length)];
    const amount = Math.max(3, card.typical * (0.4 + this.rng() * 1.3));
    return this._event(card, amount);
  };

  StreamSimulator.prototype.cardTestingBurst = function () {
    const card = CARDS[Math.floor(this.rng() * CARDS.length)];
    const events = [];
    for (let i = 0; i < 25; i++) {
      this.now += 2;
      events.push(this._event(card, 1.0));
    }
    return events;
  };

  StreamSimulator.prototype.accountTakeover = function () {
    // The full ATO shape: a $1 test charge from a new device/country,
    // then a rapid drain hopping devices and countries. Each hop adds
    // context-change signals until the score crosses the alert line --
    // a single foreign transaction alone stays below it, by design.
    const card = CARDS[Math.floor(this.rng() * CARDS.length)];
    const hops = [
      { device_id: "unknown-pc", ip_address: "185.220.9.4", location_country: "RU", location_city: "Unknown" },
      { device_id: "unknown-pc", ip_address: "185.220.9.4", location_country: "RU", location_city: "Unknown" },
      { device_id: "unknown-laptop", ip_address: "91.108.4.7", location_country: "FR", location_city: "Unknown" },
      { device_id: "unknown-phone", ip_address: "203.0.113.8", location_country: "RU", location_city: "Unknown" },
    ];
    const amounts = [1, 2400, 3100, 4800];
    const events = [];
    for (let i = 0; i < hops.length; i++) {
      this.now += 15;
      events.push(this._event(card, amounts[i], hops[i]));
    }
    return events;
  };

  // ---- Transaction graph + ring detection: mirrors app/streaming/graph.py ----
  // Nodes are accounts; edges are account-to-account transfers only
  // (transaction_type "transfer"/"p2p", merchant_id = destination
  // account). A ring is a strongly connected component of >= 3 accounts
  // cycling >= $1,000 across >= 3 transfers in the window. Legitimate
  // payment flow is acyclic, so an acyclic graph reports no rings.
  var RING_MIN_MEMBERS = 3, RING_MIN_TOTAL_VALUE = 1000, RING_MIN_TXNS = 3;

  function TransactionGraph() {
    this.out = new Map(); // source -> Map(dest -> [edges])
    this.edges = [];
  }

  TransactionGraph.prototype.addEdge = function (source, destination, amount, timestamp) {
    if (!this.out.has(source)) this.out.set(source, new Map());
    const dests = this.out.get(source);
    if (!dests.has(destination)) dests.set(destination, []);
    const edge = { source: source, destination: destination, amount: amount, timestamp: timestamp };
    dests.get(destination).push(edge);
    this.edges.push(edge);
  };

  TransactionGraph.prototype.addEvent = function (event) {
    if (event.transaction_type !== "transfer" && event.transaction_type !== "p2p") return false;
    this.addEdge(event.user_id, event.merchant_id, event.amount, event.timestamp);
    return true;
  };

  TransactionGraph.prototype.successors = function (node) {
    const dests = this.out.get(node);
    return dests ? Array.from(dests.keys()) : [];
  };

  TransactionGraph.prototype.components = function () {
    // Tarjan SCC (recursive; demo graphs are tens of nodes).
    const index = new Map(), low = new Map(), onStack = new Set();
    const stack = [], result = [];
    let counter = 0;
    const nodes = new Set();
    this.edges.forEach((e) => { nodes.add(e.source); nodes.add(e.destination); });
    const visit = (v) => {
      index.set(v, counter); low.set(v, counter); counter++;
      stack.push(v); onStack.add(v);
      for (const w of this.successors(v)) {
        if (!index.has(w)) { visit(w); low.set(v, Math.min(low.get(v), low.get(w))); }
        else if (onStack.has(w)) low.set(v, Math.min(low.get(v), index.get(w)));
      }
      if (low.get(v) === index.get(v)) {
        const comp = new Set();
        let w;
        do { w = stack.pop(); onStack.delete(w); comp.add(w); } while (w !== v);
        result.push(comp);
      }
    };
    nodes.forEach((n) => { if (!index.has(n)) visit(n); });
    return result;
  };

  TransactionGraph.prototype.cyclesIn = function (members, limit) {
    const found = new Map();
    const canonical = (path) => {
      const core = path.slice(0, -1);
      const pivot = core.indexOf(core.slice().sort()[0]);
      return core.slice(pivot).concat(core.slice(0, pivot)).join(">");
    };
    const dfs = (start, node, path, visited) => {
      if (found.size >= limit) return;
      for (const nxt of this.successors(node)) {
        if (!members.has(nxt)) continue;
        if (nxt === start && path.length >= 2) {
          const cycle = path.concat([start]);
          found.set(canonical(cycle), cycle);
        } else if (!visited.has(nxt) && path.length < 12) {
          visited.add(nxt); dfs(start, nxt, path.concat([nxt]), visited); visited.delete(nxt);
        }
      }
    };
    for (const start of Array.from(members).sort()) {
      if (found.size >= limit) break;
      if (this.successors(start).includes(start)) found.set(start, [start, start]);
      dfs(start, start, [start], new Set([start]));
    }
    return Array.from(found.values()).slice(0, limit);
  };

  function detectRings(graph, opts) {
    const o = Object.assign({ minMembers: RING_MIN_MEMBERS, minTotalValue: RING_MIN_TOTAL_VALUE, minTxns: RING_MIN_TXNS }, opts || {});
    const reports = [];
    for (const comp of graph.components()) {
      const only = Array.from(comp)[0];
      const selfLoop = comp.size === 1 && graph.successors(only).includes(only);
      if (comp.size < 2 && !selfLoop) continue;
      if (comp.size < o.minMembers && !selfLoop) continue;
      const internal = graph.edges.filter((e) => comp.has(e.source) && comp.has(e.destination));
      const total = internal.reduce((s, e) => s + e.amount, 0);
      if (internal.length < o.minTxns || total < o.minTotalValue) continue;
      const stamps = internal.map((e) => e.timestamp);
      reports.push({
        members: Array.from(comp).sort(),
        cycles: graph.cyclesIn(comp, 10),
        total_value: Math.round(total * 100) / 100,
        txn_count: internal.length,
        first_seen: Math.min.apply(null, stamps),
        last_seen: Math.max.apply(null, stamps),
      });
    }
    reports.sort((a, b) => b.total_value - a.total_value);
    return reports;
  }

  StreamSimulator.prototype.muleRing = function () {
    // A money-mule ring: four accounts passing funds in a closed cycle,
    // each hop skimming a little off the top. Individually the amounts
    // are unremarkable; the *shape* -- a directed cycle in the transfer
    // graph -- is the tell. Emitted as transfer events whose
    // merchant_id is the destination account.
    const ring = [
      { card_id: "card-mule-1", user: "mule-1", device_id: "mule-phone-1", ip_address: "172.16.4.11", country: "US", city: "Miami", typical: 0 },
      { card_id: "card-mule-2", user: "mule-2", device_id: "mule-phone-2", ip_address: "172.16.4.12", country: "US", city: "Tampa", typical: 0 },
      { card_id: "card-mule-3", user: "mule-3", device_id: "mule-phone-3", ip_address: "172.16.4.13", country: "US", city: "Orlando", typical: 0 },
      { card_id: "card-mule-4", user: "mule-4", device_id: "mule-phone-4", ip_address: "172.16.4.14", country: "US", city: "Atlanta", typical: 0 },
    ];
    const events = [];
    let amount = 2400;
    for (let round = 0; round < 2; round++) {
      for (let i = 0; i < ring.length; i++) {
        const src = ring[i], dst = ring[(i + 1) % ring.length];
        this.now += 45;
        amount = Math.round(amount * 0.96); // each hop keeps a cut
        events.push(this._event(src, amount, {
          merchant_id: dst.user, merchant_category: "transfer",
          transaction_type: "transfer",
        }));
      }
    }
    return events;
  };

  // ---- Monitor: tracker + scorer + stats, mirrors StreamProcessor ----
  function StreamMonitor(threshold) {
    this.tracker = new VelocityTracker();
    this.graph = new TransactionGraph();
    this.threshold = threshold || 0.5;
    this.processed = 0;
    this.alerts = 0;
    this.decisions = [];
  }

  StreamMonitor.prototype.rings = function () {
    return detectRings(this.graph);
  };

  StreamMonitor.prototype.process = function (event) {
    this.graph.addEvent(event);
    const features = this.tracker.observe(event);
    const result = velocityRiskScore(features);
    const decision = {
      event: event, features: features,
      probability: result.score,
      contributions: result.contributions,
      is_alert: result.score >= this.threshold,
    };
    this.processed += 1;
    if (decision.is_alert) this.alerts += 1;
    this.decisions.push(decision);
    if (this.decisions.length > 300) this.decisions.shift();
    return decision;
  };

  StreamMonitor.prototype.recentAlerts = function (limit) {
    return this.decisions.filter((d) => d.is_alert).slice(-(limit || 6));
  };

  const api = {
    VelocityTracker: VelocityTracker,
    velocityRiskScore: velocityRiskScore,
    explainScore: explainScore,
    TransactionGraph: TransactionGraph,
    detectRings: detectRings,
    StreamSimulator: StreamSimulator,
    StreamMonitor: StreamMonitor,
    CARDS: CARDS,
  };
  global.SafePayStream = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;

  // ---- Browser wiring (skipped under Node) ----
  if (typeof document === "undefined") return;

  document.addEventListener("DOMContentLoaded", function () {
    const view = document.getElementById("view-stream");
    if (!view) return;
    const sim = new StreamSimulator(20261227);
    const monitor = new StreamMonitor(0.5);
    let timer = null;

    const $ = (id) => document.getElementById(id);
    const money = (n) => "$" + n.toFixed(2);
    const clock = (ts) => new Date(ts * 1000).toISOString().substr(11, 8) + " UTC";

    function signals(f) {
      const out = [];
      if (f.txn_count_1m >= 5) out.push(f.txn_count_1m + " txns / 1m");
      if (f.amount_sum_1h >= 2000) out.push(money(f.amount_sum_1h) + " / 1h");
      if (f.device_changed) out.push("device changed");
      if (f.ip_changed) out.push("IP changed");
      if (f.country_changed) out.push("country changed");
      if (f.is_new_device) out.push("new device");
      return out.length ? out.join(" · ") : "—";
    }

    function render() {
      $("streamTotal").textContent = monitor.processed;
      $("streamAlerts").textContent = monitor.alerts;
      $("streamCards").textContent = monitor.tracker.cardCount();
      $("streamAlertRate").textContent =
        monitor.processed ? Math.round((monitor.alerts / monitor.processed) * 1000) / 10 + "% of stream" : "0% of stream";
      const body = $("streamTable").querySelector("tbody");
      body.innerHTML = "";
      monitor.decisions.slice(-12).reverse().forEach(function (d) {
        const tr = document.createElement("tr");
        tr.innerHTML =
          "<td class='mono'>" + clock(d.event.timestamp) + "</td>" +
          "<td>" + d.event.user_id + "</td>" +
          "<td>" + d.event.merchant_category + "</td>" +
          "<td class='num'>" + money(d.event.amount) + "</td>" +
          "<td class='num'>" + d.features.txn_count_1m + " / " + d.features.txn_count_1h + "</td>" +
          "<td>" + signals(d.features) + "</td>" +
          "<td class='num'>" + d.probability.toFixed(2) + "</td>" +
          "<td><span class='pill " + (d.is_alert ? "pill-flagged" : "pill-approved") + "'>" +
          (d.is_alert ? "Alert" : "OK") + "</span></td>";
        body.appendChild(tr);
      });
      const list = $("streamAlertList");
      list.innerHTML = "";
      const alerts = monitor.recentAlerts(6).reverse();
      if (!alerts.length) {
        list.innerHTML = "<p class='card-note'>No alerts yet. Inject a pattern to see the velocity rules fire.</p>";
      }
      alerts.forEach(function (d) {
        const item = document.createElement("div");
        item.className = "stream-alert-item";
        // "Why was this flagged": the explanation engine's top signed
        // score contributions — they sum back to the score shown.
        const ex = explainScore(d.features, d.contributions);
        const why = ex.signals.slice(0, 3).map(function (s) {
          return s.label + " " + (s.score_contribution >= 0 ? "+" : "-") +
            Math.abs(s.score_contribution).toFixed(2);
        }).join(" · ") || "score";
        item.innerHTML = "<strong>" + d.event.user_id + "</strong> — " + money(d.event.amount) +
          " at " + clock(d.event.timestamp) + " · score " + d.probability.toFixed(2) +
          "<div class='card-note'>Why flagged: " + why + "</div>";
        list.appendChild(item);
      });
      const ringList = $("ringList");
      ringList.innerHTML = "";
      const rings = monitor.rings();
      if (!rings.length) {
        ringList.innerHTML = "<p class='card-note'>No rings in the transfer graph. Inject a mule ring to see cycle detection fire.</p>";
      }
      rings.forEach(function (r) {
        const item = document.createElement("div");
        item.className = "stream-alert-item";
        const cycle = r.cycles.length ? r.cycles[0].join(" → ") : r.members.join(", ");
        item.innerHTML = "<strong>Ring detected</strong> — " + r.members.length + " accounts · " +
          r.txn_count + " transfers · " + money(r.total_value) + " cycled" +
          "<div class='card-note'>Cycle: " + cycle + "</div>" +
          "<div class='card-note'>Members: " + r.members.join(", ") + "</div>";
        ringList.appendChild(item);
      });
    }

    function tick() {
      monitor.process(sim.nextNormal());
      render();
    }

    function setRunning(running) {
      if (running && !timer) {
        timer = setInterval(tick, 800);
        $("btnStreamToggle").textContent = "Pause stream";
      } else if (!running && timer) {
        clearInterval(timer); timer = null;
        $("btnStreamToggle").textContent = "Resume stream";
      }
    }

    $("btnStreamToggle").addEventListener("click", () => setRunning(!timer));
    $("btnStreamBurst").addEventListener("click", function () {
      sim.cardTestingBurst().forEach((e) => monitor.process(e));
      render();
    });
    $("btnStreamTakeover").addEventListener("click", function () {
      sim.accountTakeover().forEach((e) => monitor.process(e));
      render();
    });
    $("btnStreamRing").addEventListener("click", function () {
      sim.muleRing().forEach((e) => monitor.process(e));
      render();
    });
    $("btnStreamReset").addEventListener("click", function () {
      location.reload();
    });

    for (let i = 0; i < 6; i++) tick(); // warm the table before first paint
    setRunning(true);
  });
})(typeof window !== "undefined" ? window : globalThis);
