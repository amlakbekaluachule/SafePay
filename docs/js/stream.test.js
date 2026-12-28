/* Tests for the JS port of the backend streaming path (js/stream.js).
 * Run: node js/stream.test.js
 * The parity expectations (window counts, score weights) are the same
 * numbers the Python suite asserts in backend/tests/test_velocity.py.
 */
const assert = require("assert");
const S = require("./stream.js");

let passed = 0;
function check(name, fn) {
  try {
    fn();
    passed++;
    console.log("ok - " + name);
  } catch (err) {
    console.error("FAIL - " + name + ": " + err.message);
    process.exitCode = 1;
  }
}

const BASE = 1700000000;
function ev(card, amount, t, extra) {
  return Object.assign({
    card_id: card, user_id: "u", amount: amount, merchant_id: "m-1",
    merchant_category: "retail", timestamp: BASE + t,
    location_country: "US", device_id: "phone", ip_address: "1.1.1.1",
  }, extra || {});
}

check("first event has unit counts", () => {
  const tr = new S.VelocityTracker();
  const f = tr.observe(ev("c1", 50, 0));
  assert.strictEqual(f.txn_count_1m, 1);
  assert.strictEqual(f.txn_count_24h, 1);
  assert.strictEqual(f.amount_sum_24h, 50);
  assert.strictEqual(f.seconds_since_last_txn, -1);
});

check("burst counts across windows with half-open boundary", () => {
  const tr = new S.VelocityTracker();
  let f;
  for (let i = 0; i < 12; i++) f = tr.observe(ev("c1", 10, i * 4));
  assert.strictEqual(f.txn_count_1m, 12);
  f = tr.observe(ev("c1", 10, 3600));
  assert.strictEqual(f.txn_count_1m, 1);
  assert.strictEqual(f.txn_count_1h, 12); // burst still in trailing hour, t=0 aged out
  assert.strictEqual(f.txn_count_24h, 13);
});

check("device and country change signals", () => {
  const tr = new S.VelocityTracker();
  tr.observe(ev("c1", 10, 0));
  const f = tr.observe(ev("c1", 10, 60, { device_id: "laptop", ip_address: "2.2.2.2", location_country: "GB" }));
  assert.strictEqual(f.device_changed, true);
  assert.strictEqual(f.ip_changed, true);
  assert.strictEqual(f.country_changed, true);
  assert.strictEqual(f.is_new_device, true);
  assert.strictEqual(f.unique_devices_24h, 2);
});

check("card-testing burst scores above alert threshold", () => {
  const mon = new S.StreamMonitor(0.5);
  let last;
  const simEvents = [];
  for (let i = 0; i < 25; i++) simEvents.push(ev("c9", 1, i * 2));
  simEvents.forEach((e) => { last = mon.process(e); });
  assert.ok(last.is_alert, "burst must alert, got " + last.probability);
  assert.ok(last.contributions.burst_1m > 0);
  assert.strictEqual(mon.processed, 25);
  assert.ok(mon.alerts > 0);
});

check("quiet card scores zero", () => {
  const tr = new S.VelocityTracker();
  const f = tr.observe(ev("c1", 42, 0));
  const r = S.velocityRiskScore(f);
  assert.strictEqual(r.score, 0);
  assert.deepStrictEqual(r.contributions, {});
});

check("protective signals reward established normal behaviour", () => {
  const tr = new S.VelocityTracker();
  let r;
  for (let i = 0; i < 8; i++) {
    const f = tr.observe(ev("c1", 50, i * 600));
    r = S.velocityRiskScore(f);
  }
  assert.strictEqual(r.contributions.known_device, -0.06);
  assert.strictEqual(r.contributions.typical_amount, -0.05);
  assert.strictEqual(r.contributions.steady_context, -0.04);
  assert.strictEqual(r.score, 0);
});

check("explanation shares sum back to the score", () => {
  const tr = new S.VelocityTracker();
  let last;
  for (let i = 0; i < 25; i++) last = tr.observe(ev("c9", 1, i * 2, { device_id: undefined, ip_address: undefined }));
  const r = S.velocityRiskScore(last);
  const ex = S.explainScore(last, r.contributions);
  const total = ex.signals.reduce((s, x) => s + x.score_contribution, 0);
  assert.ok(Math.abs(total - ex.score) < 5e-5 + 1e-9, "shares must sum to the score");
  assert.strictEqual(ex.signals[0].name, "burst_1m");
  assert.ok(ex.signals[0].score_contribution > 0);
});

check("simulator is deterministic for a fixed seed", () => {
  const a = new S.StreamSimulator(123);
  const b = new S.StreamSimulator(123);
  for (let i = 0; i < 10; i++) {
    const ea = a.nextNormal(), eb = b.nextNormal();
    assert.strictEqual(ea.amount, eb.amount);
    assert.strictEqual(ea.card_id, eb.card_id);
    assert.strictEqual(ea.timestamp, eb.timestamp);
  }
});

check("simulator burst and takeover shapes", () => {
  const sim = new S.StreamSimulator(5);
  const burst = sim.cardTestingBurst();
  assert.strictEqual(burst.length, 25);
  assert.ok(burst.every((e) => e.amount === 1));
  assert.strictEqual(burst[24].timestamp - burst[0].timestamp, 48);
  const sim2 = new S.StreamSimulator(5);
  sim2.nextNormal(); // establish a home-context event for some card
  const takeover = sim2.accountTakeover();
  assert.strictEqual(takeover.length, 4);
  assert.strictEqual(takeover[0].device_id, "unknown-pc");
  assert.strictEqual(takeover[0].amount, 1); // test charge first
});

check("takeover events alert through the monitor", () => {
  const sim = new S.StreamSimulator(5);
  const mon = new S.StreamMonitor(0.5);
  // Give every card a home-context event first.
  S.CARDS.forEach((c, i) => {
    mon.process({
      card_id: c.card_id, user_id: c.user, amount: 40, merchant_id: "m-1",
      merchant_category: "grocery", timestamp: BASE + i * 60,
      location_country: c.country, device_id: c.device_id, ip_address: c.ip_address,
    });
  });
  sim.now = BASE + 3600;
  const decisions = sim.accountTakeover().map((e) => mon.process(e));
  assert.ok(decisions.some((d) => d.is_alert), "takeover pattern must alert");
  const last = decisions[decisions.length - 1];
  assert.ok(last.contributions.device_changed > 0);
  assert.ok(last.contributions.country_changed > 0);
});

console.log(passed + " checks passed");
