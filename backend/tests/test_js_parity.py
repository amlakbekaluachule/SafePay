"""Cross-language parity: the demo's JS streaming port vs the Python original.

The GitHub Pages demo runs a JS port of the streaming velocity logic.
This test drives the real ``docs/js/stream.js`` under Node (when Node is
available) over a fixed event stream and asserts its features and scores
match the Python implementation's, so the demo cannot silently drift
from the backend it claims to mirror.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.streaming.events import TransactionEvent
from app.streaming.processor import StreamProcessor

REPO_ROOT = Path(__file__).resolve().parents[2]
STREAM_JS = REPO_ROOT / "docs" / "js" / "stream.js"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not STREAM_JS.exists(),
    reason="node or docs/js/stream.js not available",
)

BASE = 1_700_000_000.0


def build_stream():
    events = []
    # Quiet history for card-1.
    for i in range(4):
        events.append(TransactionEvent(
            card_id="card-1", user_id="u1", amount=30.0, merchant_id="m-1",
            merchant_category="grocery", timestamp=BASE + i * 600.0,
            device_id="phone", ip_address="1.1.1.1", location_country="US"))
    # Card-testing burst for card-9.
    for i in range(25):
        events.append(TransactionEvent(
            card_id="card-9", user_id="u9", amount=1.0, merchant_id="m-2",
            merchant_category="retail", timestamp=BASE + 5000.0 + i * 2.0))
    # Takeover hops for card-1.
    hops = [
        ("unknown-pc", "185.220.9.4", "RU", 1.0),
        ("unknown-pc", "185.220.9.4", "RU", 2400.0),
        ("unknown-laptop", "91.108.4.7", "FR", 3100.0),
        ("unknown-phone", "203.0.113.8", "RU", 4800.0),
    ]
    for j, (device, ip, country, amount) in enumerate(hops):
        events.append(TransactionEvent(
            card_id="card-1", user_id="u1", amount=amount, merchant_id="m-3",
            merchant_category="electronics", timestamp=BASE + 9000.0 + j * 15.0,
            device_id=device, ip_address=ip, location_country=country))
    return events


NODE_SCRIPT = """
const S = require(process.argv[1]);
const events = JSON.parse(process.argv[2]);
const mon = new S.StreamMonitor(0.5);
const out = events.map((e) => {
  const d = mon.process(e);
  return { probability: d.probability, is_alert: d.is_alert,
           txn_count_1m: d.features.txn_count_1m,
           txn_count_1h: d.features.txn_count_1h,
           amount_sum_1h: d.features.amount_sum_1h };
});
console.log(JSON.stringify(out));
"""


def test_js_stream_matches_python():
    events = build_stream()
    payload = json.dumps([e.to_dict() for e in events])
    result = subprocess.run(
        ["node", "-e", NODE_SCRIPT, str(STREAM_JS), payload],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    js_decisions = json.loads(result.stdout)

    proc = StreamProcessor()
    py_decisions = proc.process_many(events)

    assert len(js_decisions) == len(py_decisions)
    for js, py in zip(js_decisions, py_decisions):
        assert js["probability"] == pytest.approx(py.probability, abs=1e-3)
        assert js["is_alert"] == py.is_alert
        assert js["txn_count_1m"] == py.features["txn_count_1m"]
        assert js["txn_count_1h"] == py.features["txn_count_1h"]
        assert js["amount_sum_1h"] == pytest.approx(py.features["amount_sum_1h"], abs=0.01)
