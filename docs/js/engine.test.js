/* Node tests for the demo engine: `node docs/js/engine.test.js`
 * Verifies the JS scorer mirrors backend RuleBasedScorer arithmetic and
 * that the simulator + metrics behave. Exits non-zero on failure.
 */
"use strict";
const assert = require("assert");
const E = require("./engine.js");

let passed = 0;
function check(name, fn) {
  fn();
  passed++;
  console.log("PASS", name);
}

// Exact mirror: hand-computed from fraud_detector.py weights.
// amount_log=8 -> .22*1=0.22; is_night=1 -> .14; txn24=10 -> .16;
// ratio=5 -> .20; location=1 -> .12; merchant=1 -> .10;
// device -> -.06; ip -> -.04; base .05. Total = .89.
check("rule scorer arithmetic matches backend weights", () => {
  const { probability, contributions } = E.scoreFeatures({
    amount_log: 8, is_night: 1, transactions_24h: 10, amount_ratio_7d_avg: 5,
    location_change: 1, unusual_merchant: 1, has_device_id: 1, has_ip_address: 1,
  });
  assert.ok(Math.abs(probability - 0.89) < 1e-9, "got " + probability);
  const sum = E.BASE_SCORE + contributions.reduce((s, c) => s + c.contribution, 0);
  assert.ok(Math.abs(sum - probability) < 1e-9, "waterfall must sum to score");
});

check("scorer clamps and caps signal at 1.5x normalizer", () => {
  const hi = E.scoreFeatures({ amount_log: 100, transactions_24h: 1000, amount_ratio_7d_avg: 1000 });
  assert.ok(hi.probability <= 0.999);
  const capped = E.scoreFeatures({ amount_log: 12 }); // 12/8=1.5 cap
  assert.ok(Math.abs(capped.probability - (0.05 + 0.22 * 1.5)) < 1e-9);
});

check("feature extraction mirrors backend semantics", () => {
  const now = new Date("2026-12-26T02:30:00Z"); // Saturday night UTC
  const history = [
    { amount: 50, merchant_category: "groceries", location_country: "US", timestamp: new Date(now - 3600e3) },
    { amount: 70, merchant_category: "coffee", location_country: "US", timestamp: new Date(now - 2 * 3600e3) },
  ];
  const f = E.extractFeatures(
    { amount: 600, merchant_category: "crypto", location_country: "RU", timestamp: now, device_id: null, ip_address: null },
    history);
  assert.strictEqual(f.is_night, 1);
  assert.strictEqual(f.is_weekend, 1);
  assert.strictEqual(f.transactions_24h, 2);
  assert.strictEqual(f.avg_amount_7d, 60);
  assert.ok(Math.abs(f.amount_ratio_7d_avg - 10) < 1e-6);
  assert.strictEqual(f.location_change, 1);
  assert.strictEqual(f.unusual_merchant, 1);
  assert.strictEqual(f.has_device_id, 0);
});

check("seeded simulator is reproducible and fraud scores higher", () => {
  function run(seed) {
    const rng = E.mulberry32(seed);
    const users = E.makeUsers(rng, 20);
    const now = new Date("2026-12-26T14:00:00Z");
    E.seedHistory(rng, users, now);
    const legit = [], fraud = [];
    for (let i = 0; i < 300; i++) {
      const u = E.pick(rng, users);
      const t = new Date(now.getTime() + i * 600e3);
      const lt = E.legitTxn(rng, u, t, 1);
      legit.push(E.scoreTransaction(lt, u.history, 0.5).fraud_probability);
      u.history.push({ amount: lt.amount, merchant_category: lt.merchant_category, location_country: lt.location_country, timestamp: lt.timestamp });
      const fu = E.pick(rng, users);
      const ft = E.fraudTxn(rng, fu, t, E.pick(rng, Object.keys(E.PATTERNS)), 1);
      fraud.push(E.scoreTransaction(ft, fu.history, 0.5).fraud_probability);
      fu.history.push({ amount: ft.amount, merchant_category: ft.merchant_category, location_country: ft.location_country, timestamp: ft.timestamp });
    }
    return { legit, fraud };
  }
  const a = run(42), b = run(42);
  assert.deepStrictEqual(a.legit.slice(0, 5), b.legit.slice(0, 5), "same seed, same stream");
  const mean = (xs) => xs.reduce((s, x) => s + x, 0) / xs.length;
  assert.ok(mean(a.fraud) > mean(a.legit) + 0.15,
    "fraud mean " + mean(a.fraud).toFixed(3) + " vs legit " + mean(a.legit).toFixed(3));
  const records = [
    ...a.legit.map((p) => ({ probability: p, label: 0 })),
    ...a.fraud.map((p) => ({ probability: p, label: 1 })),
  ];
  const m = E.metricsAt(records, 0.5);
  assert.ok(m.recall > 0.3 && m.precision > 0.5, JSON.stringify(m));
  console.log("     legit mean", mean(a.legit).toFixed(3), "fraud mean", mean(a.fraud).toFixed(3),
              "P/R@0.5", m.precision.toFixed(3), m.recall.toFixed(3));
});

check("metricsAt confusion math", () => {
  const m = E.metricsAt([
    { probability: 0.9, label: 1 }, { probability: 0.8, label: 0 },
    { probability: 0.2, label: 1 }, { probability: 0.1, label: 0 },
  ], 0.5);
  assert.deepStrictEqual([m.tp, m.fp, m.fn, m.tn], [1, 1, 1, 1]);
  assert.strictEqual(m.precision, 0.5);
  assert.strictEqual(m.recall, 0.5);
});

console.log("\n" + passed + " engine tests passed");
