/* SafePay demo engine — a faithful JS mirror of the backend's feature
 * engineering (backend/app/ml/feature_engineering.py) and deterministic
 * RuleBasedScorer (backend/app/ml/fraud_detector.py), so the static
 * GitHub Pages demo scores transactions exactly the way the API's
 * fallback scorer does. No build step; also loadable from Node for tests.
 */
(function (global) {
  "use strict";

  // ---- Seeded RNG (mulberry32) so demos/tests are reproducible ----
  function mulberry32(seed) {
    let a = seed >>> 0;
    return function () {
      a |= 0; a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function gaussian(rng) {
    // Box–Muller
    let u = 0, v = 0;
    while (u === 0) u = rng();
    while (v === 0) v = rng();
    return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
  }

  // ---- Feature engineering: mirrors FeatureEngineer.extract_features ----
  function extractFeatures(txn, history) {
    const ts = txn.timestamp instanceof Date ? txn.timestamp : new Date(txn.timestamp);
    const hour = ts.getUTCHours();
    const day = (ts.getUTCDay() + 6) % 7; // Python weekday(): Mon=0
    const f = {
      amount: Number(txn.amount) || 0,
      amount_log: Math.log1p(Number(txn.amount) || 0),
      hour,
      day_of_week: day,
      is_weekend: day >= 5 ? 1 : 0,
      is_night: hour >= 22 || hour < 6 ? 1 : 0,
      transactions_24h: 0,
      transactions_7d: 0,
      avg_amount_7d: 0,
      amount_ratio_7d_avg: 1,
      location_change: 0,
      unusual_merchant: 0,
      avg_time_between_transactions: 24,
      has_device_id: txn.device_id ? 1 : 0,
      has_ip_address: txn.ip_address ? 1 : 0,
    };
    if (history && history.length) {
      const t = ts.getTime();
      const h24 = history.filter((h) => t - h.timestamp.getTime() <= 24 * 3600e3 && h.timestamp.getTime() <= t);
      const h7 = history.filter((h) => t - h.timestamp.getTime() <= 7 * 24 * 3600e3 && h.timestamp.getTime() <= t);
      f.transactions_24h = h24.length;
      f.transactions_7d = h7.length;
      f.avg_amount_7d = h7.length ? h7.reduce((s, h) => s + h.amount, 0) / h7.length : 0;
      f.amount_ratio_7d_avg = f.amount / (f.avg_amount_7d + 1e-6);
      const top = (rows, key, n) => {
        const counts = {};
        rows.forEach((r) => { counts[r[key]] = (counts[r[key]] || 0) + 1; });
        return Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, n).map((e) => e[0]);
      };
      f.location_change = top(h7, "location_country", 3).includes(txn.location_country) ? 0 : 1;
      f.unusual_merchant = top(h7, "merchant_category", 5).includes(txn.merchant_category) ? 0 : 1;
      if (h24.length > 1) {
        const sorted = [...h24].sort((a, b) => a.timestamp - b.timestamp);
        let gaps = 0;
        for (let i = 1; i < sorted.length; i++) gaps += (sorted[i].timestamp - sorted[i - 1].timestamp) / 3600e3;
        f.avg_time_between_transactions = gaps / (sorted.length - 1);
      }
    }
    return f;
  }

  // ---- Rule scorer: exact weights/normalizers from RuleBasedScorer ----
  const SIGNALS = {
    amount_log: [0.22, 8.0],
    is_night: [0.14, 1.0],
    transactions_24h: [0.16, 10.0],
    amount_ratio_7d_avg: [0.20, 5.0],
    location_change: [0.12, 1.0],
    unusual_merchant: [0.10, 1.0],
    has_device_id: [-0.06, 1.0],
    has_ip_address: [-0.04, 1.0],
  };
  const BASE_SCORE = 0.05;

  const SIGNAL_LABELS = {
    amount_log: "Large amount",
    is_night: "Night-time purchase",
    transactions_24h: "Velocity (24h count)",
    amount_ratio_7d_avg: "Amount vs 7-day average",
    location_change: "New country",
    unusual_merchant: "Unusual merchant category",
    has_device_id: "Known device",
    has_ip_address: "IP address present",
  };

  function scoreFeatures(features) {
    const contributions = [];
    let score = BASE_SCORE;
    for (const [name, [weight, normalizer]] of Object.entries(SIGNALS)) {
      const value = Number(features[name] || 0);
      const contribution = weight * Math.min(value / normalizer, 1.5);
      score += contribution;
      contributions.push({
        name, label: SIGNAL_LABELS[name], value, weight,
        contribution,
        direction: contribution > 0 ? "increases" : contribution < 0 ? "decreases" : "neutral",
      });
    }
    contributions.sort((a, b) => Math.abs(b.contribution) - Math.abs(a.contribution));
    const probability = Math.min(Math.max(score, 0.001), 0.999);
    return { probability, base: BASE_SCORE, contributions };
  }

  function scoreTransaction(txn, history, threshold) {
    const started = (typeof performance !== "undefined" ? performance.now() : Date.now());
    const features = extractFeatures(txn, history);
    const { probability, base, contributions } = scoreFeatures(features);
    const ended = (typeof performance !== "undefined" ? performance.now() : Date.now());
    return {
      fraud_probability: probability,
      is_fraud: probability >= (threshold == null ? 0.5 : threshold),
      threshold: threshold == null ? 0.5 : threshold,
      features, base, contributions,
      inference_time_ms: Math.max(ended - started, 0.01),
      model_source: "rule_based (JS mirror of backend fallback)",
    };
  }

  // ---- Synthetic population + transaction generator ----
  const COUNTRIES = [
    { code: "US", city: "New York", x: 0.24, y: 0.38 },
    { code: "US", city: "Austin", x: 0.20, y: 0.46 },
    { code: "CA", city: "Toronto", x: 0.26, y: 0.32 },
    { code: "GB", city: "London", x: 0.47, y: 0.30 },
    { code: "DE", city: "Berlin", x: 0.52, y: 0.31 },
    { code: "FR", city: "Paris", x: 0.48, y: 0.34 },
    { code: "IN", city: "Mumbai", x: 0.68, y: 0.48 },
    { code: "SG", city: "Singapore", x: 0.78, y: 0.62 },
    { code: "JP", city: "Tokyo", x: 0.86, y: 0.40 },
    { code: "AU", city: "Sydney", x: 0.88, y: 0.80 },
    { code: "BR", city: "São Paulo", x: 0.34, y: 0.74 },
    { code: "NG", city: "Lagos", x: 0.48, y: 0.58 },
    { code: "RU", city: "Moscow", x: 0.60, y: 0.26 },
    { code: "CN", city: "Shenzhen", x: 0.80, y: 0.46 },
  ];
  const CATEGORIES = ["groceries", "coffee", "transport", "electronics", "clothing",
    "restaurants", "pharmacy", "entertainment", "travel", "utilities",
    "gift_cards", "crypto", "jewelry", "luxury_goods"];
  const EVERYDAY = CATEGORIES.slice(0, 10);

  function makeUsers(rng, count) {
    const users = [];
    for (let i = 0; i < count; i++) {
      const home = COUNTRIES[Math.floor(rng() * 8)]; // mostly US/EU/APAC homes
      const cats = new Set();
      while (cats.size < 4) cats.add(EVERYDAY[Math.floor(rng() * EVERYDAY.length)]);
      users.push({
        id: "user_" + (1000 + i),
        card_id: "card_" + (5000 + i),
        home,
        typicalAmount: Math.exp(3.4 + gaussian(rng) * 0.55), // ~$30 median
        categories: [...cats],
        device_id: "device_" + (9000 + i),
        history: [],
      });
    }
    return users;
  }

  // Seed each user with a week of history so velocity/ratio features bite.
  function seedHistory(rng, users, now) {
    for (const u of users) {
      const n = 14 + Math.floor(rng() * 18);
      for (let i = 0; i < n; i++) {
        const ts = new Date(now.getTime() - rng() * 7 * 24 * 3600e3);
        u.history.push({
          amount: round2(u.typicalAmount * Math.exp(gaussian(rng) * 0.5)),
          merchant_category: pick(rng, u.categories),
          location_country: u.home.code,
          timestamp: ts,
        });
      }
      u.history.sort((a, b) => a.timestamp - b.timestamp);
    }
  }

  function pick(rng, arr) { return arr[Math.floor(rng() * arr.length)]; }
  function round2(x) { return Math.round(x * 100) / 100; }

  const PATTERNS = {
    velocity_burst: {
      label: "Velocity burst",
      blurb: "Stolen card hammered in rapid succession — 24h count explodes.",
    },
    impossible_travel: {
      label: "Impossible travel",
      blurb: "Same card on another continent, at night, no known device.",
    },
    amount_anomaly: {
      label: "Amount anomaly",
      blurb: "One purchase ~25× the user's 7-day average.",
    },
    merchant_mismatch: {
      label: "Merchant mismatch",
      blurb: "Gift cards / crypto / luxury — categories this user never touches.",
    },
    card_testing: {
      label: "Card testing",
      blurb: "Micro-charges to probe the card, then a large cash-out attempt.",
    },
  };

  function legitTxn(rng, user, now, amountScale) {
    const travel = rng() < 0.04;
    const place = travel ? pick(rng, COUNTRIES) : user.home;
    return {
      user_id: user.id, card_id: user.card_id,
      amount: round2(Math.max(1, user.typicalAmount * Math.exp(gaussian(rng) * 0.55) * amountScale)),
      currency: "USD",
      merchant_id: "merch_" + Math.floor(rng() * 400),
      merchant_category: pick(rng, user.categories),
      transaction_type: "purchase",
      location_country: place.code, location_city: place.city,
      device_id: rng() < 0.92 ? user.device_id : null,
      ip_address: rng() < 0.9 ? "203.0.113." + (1 + Math.floor(rng() * 250)) : null,
      timestamp: now, label: 0, pattern: null, place,
    };
  }

  function fraudTxn(rng, user, now, pattern, amountScale) {
    const base = legitTxn(rng, user, now, amountScale);
    base.label = 1; base.pattern = pattern;
    if (pattern === "velocity_burst") {
      base.amount = round2(user.typicalAmount * (2.5 + rng() * 3) * amountScale);
      base.merchant_category = pick(rng, ["electronics", "gift_cards", "luxury_goods"]);
      base.device_id = null;
    } else if (pattern === "impossible_travel") {
      const far = COUNTRIES.filter((c) => c.code !== user.home.code);
      base.place = pick(rng, far);
      base.location_country = base.place.code; base.location_city = base.place.city;
      const night = new Date(now); night.setUTCHours(2 + Math.floor(rng() * 3), Math.floor(rng() * 60), 0, 0);
      base.timestamp = night;
      base.amount = round2(user.typicalAmount * (4 + rng() * 5) * amountScale);
      base.device_id = null; base.ip_address = null;
    } else if (pattern === "amount_anomaly") {
      base.amount = round2(user.typicalAmount * (18 + rng() * 16) * amountScale);
      base.merchant_category = pick(rng, ["electronics", "jewelry", "luxury_goods"]);
    } else if (pattern === "merchant_mismatch") {
      base.merchant_category = pick(rng, ["gift_cards", "crypto", "jewelry"]);
      base.amount = round2(user.typicalAmount * (5 + rng() * 7) * amountScale);
      base.device_id = rng() < 0.5 ? null : base.device_id;
    } else if (pattern === "card_testing") {
      base.amount = round2(0.5 + rng() * 2);
      base.merchant_category = "gift_cards";
      base.device_id = null;
    }
    return base;
  }

  // Confusion-matrix metrics for labeled simulated data at a threshold.
  function metricsAt(records, threshold) {
    let tp = 0, fp = 0, tn = 0, fn = 0;
    for (const r of records) {
      const flagged = r.probability >= threshold;
      if (flagged && r.label === 1) tp++;
      else if (flagged) fp++;
      else if (r.label === 1) fn++;
      else tn++;
    }
    const precision = tp + fp ? tp / (tp + fp) : 1;
    const recall = tp + fn ? tp / (tp + fn) : 1;
    const f1 = precision + recall ? (2 * precision * recall) / (precision + recall) : 0;
    return { tp, fp, tn, fn, precision, recall, f1,
             flaggedRate: records.length ? (tp + fp) / records.length : 0 };
  }

  const api = { mulberry32, gaussian, extractFeatures, scoreFeatures, scoreTransaction,
    SIGNALS, SIGNAL_LABELS, BASE_SCORE, COUNTRIES, CATEGORIES, PATTERNS,
    makeUsers, seedHistory, legitTxn, fraudTxn, metricsAt, pick, round2 };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  global.SafePayEngine = api;
})(typeof window !== "undefined" ? window : globalThis);
