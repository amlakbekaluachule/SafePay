"""Tests for transaction-graph ring detection (app/streaming/graph.py).

The honesty contract: a planted ring of known shape must be recovered
whole (members, a cycle path, the exact total value), and an acyclic
control graph -- the shape of legitimate payment flow -- must yield no
rings at all.
"""
import pytest
from fastapi.testclient import TestClient

from app.api.stream import reset_ring_detector
from app.main import app
from app.streaming.events import TransactionEvent
from app.streaming.graph import (
    RingDetector,
    TransactionGraph,
    TransferEdge,
    detect_rings,
    edge_from_event,
)

BASE = 1_700_000_000.0


def transfer(source, dest, amount, t, eid=None):
    return TransactionEvent(
        card_id=f"card-{source}",
        user_id=source,
        amount=amount,
        merchant_id=dest,
        merchant_category="transfer",
        timestamp=BASE + t,
        transaction_type="transfer",
        event_id=eid or f"{source}->{dest}@{t}",
    )


def plant_ring(detector, members=("a", "b", "c", "d"), amount=600.0, rounds=2):
    """Cycle funds members[0]->...->members[-1]->members[0], `rounds` times."""
    reports = []
    t = 0.0
    for _ in range(rounds):
        for i, src in enumerate(members):
            dst = members[(i + 1) % len(members)]
            t += 60.0
            reports = detector.observe(transfer(src, dst, amount, t))
    return reports


# -- edge extraction ---------------------------------------------------------

def test_purchase_is_not_a_graph_edge():
    purchase = TransactionEvent(
        card_id="c1", user_id="u1", amount=25.0, merchant_id="m-1",
        merchant_category="retail", timestamp=BASE, transaction_type="purchase",
    )
    assert edge_from_event(purchase) is None


def test_transfer_maps_sender_to_destination_account():
    edge = edge_from_event(transfer("alice", "bob", 100.0, 0))
    assert edge == TransferEdge(
        source="alice", destination="bob", amount=100.0,
        timestamp=BASE, event_id="alice->bob@0",
    )


# -- detection ---------------------------------------------------------------

def test_planted_ring_is_detected_whole():
    detector = RingDetector()
    reports = plant_ring(detector)  # 4 members, $600/hop, 2 rounds
    assert len(reports) == 1
    ring = reports[0]
    assert ring.members == ["a", "b", "c", "d"]
    assert ring.txn_count == 8
    assert ring.total_value == 8 * 600.0
    # A cycle path exists that visits every member and closes the loop.
    assert any(
        len(cycle) == 5 and cycle[0] == cycle[-1] and set(cycle[:-1]) == set(ring.members)
        for cycle in ring.cycles
    )


def test_acyclic_control_graph_yields_no_rings():
    detector = RingDetector()
    # A fan-out/fan-in DAG: money flows one way and never returns.
    edges = [
        ("hub", "a", 900.0), ("hub", "b", 800.0), ("a", "shop", 700.0),
        ("b", "shop", 650.0), ("c", "shop", 500.0), ("shop", "bank", 400.0),
    ]
    reports = []
    for i, (s, d, amt) in enumerate(edges):
        reports = detector.observe(transfer(s, d, amt, i * 60.0))
    assert reports == []
    assert detector.rings() == []


def test_two_account_ping_pong_is_below_min_members():
    # Two people splitting bills back and forth cycle value, but a ring
    # needs >= 3 accounts by default: not flagged.
    detector = RingDetector()
    reports = []
    for i in range(6):
        src, dst = ("a", "b") if i % 2 == 0 else ("b", "a")
        reports = detector.observe(transfer(src, dst, 500.0, i * 60.0))
    assert reports == []


def test_ring_below_value_threshold_is_not_reported():
    detector = RingDetector(min_total_value=10_000.0)
    reports = plant_ring(detector, amount=100.0)  # 8 hops x $100 = $800
    assert reports == []


def test_ring_below_txn_threshold_is_not_reported():
    detector = RingDetector(min_txns=10)
    reports = plant_ring(detector, rounds=1)  # only 4 transfers
    assert reports == []


def test_self_transfer_loop_is_a_ring_of_one():
    detector = RingDetector()
    reports = []
    for i in range(3):
        reports = detector.observe(transfer("solo", "solo", 500.0, i * 60.0))
    assert len(reports) == 1
    assert reports[0].members == ["solo"]
    assert reports[0].cycles == [["solo", "solo"]]


def test_scc_shared_node_reports_both_rings():
    graph = TransactionGraph()
    # Two triangles sharing account "c": one SCC? No -- c connects both
    # triangles into a single SCC only if value can flow back. Here the
    # triangles are independent cycles sharing a node, which makes one
    # SCC of 5; the report must still show both simple cycles.
    hops = [
        ("a", "b"), ("b", "c"), ("c", "a"),
        ("c", "d"), ("d", "e"), ("e", "c"),
    ]
    for i, (s, d) in enumerate(hops):
        graph.add_edge(TransferEdge(s, d, 400.0, BASE + i * 60.0, f"e{i}"))
    reports = detect_rings(graph)
    assert len(reports) == 1
    assert reports[0].members == ["a", "b", "c", "d", "e"]
    cycle_sets = {frozenset(c[:-1]) for c in reports[0].cycles}
    assert frozenset({"a", "b", "c"}) in cycle_sets
    assert frozenset({"c", "d", "e"}) in cycle_sets


def test_ring_ages_out_of_the_window():
    detector = RingDetector(window_seconds=3600)
    reports = plant_ring(detector)
    assert len(reports) == 1
    # A transfer two hours later evicts the ring from the window.
    detector.observe(transfer("x", "y", 10.0, 3 * 3600.0))
    assert detector.rings() == []


def test_redelivered_event_is_not_double_counted():
    detector = RingDetector()
    event = transfer("a", "b", 700.0, 0, eid="dup-1")
    detector.observe(event)
    detector.observe(event)
    assert detector.edge_count() == 1


def test_ring_report_value_per_hour_uses_one_hour_floor():
    detector = RingDetector()
    reports = plant_ring(detector, rounds=1)  # all inside 4 minutes
    ring = reports[0]
    assert ring.value_per_hour == ring.total_value  # span floored at 1h


# -- API -----------------------------------------------------------------------

@pytest.fixture()
def client():
    reset_ring_detector()
    with TestClient(app) as c:
        yield c
    reset_ring_detector()


def _payload(source, dest, amount, t):
    return {
        "card_id": f"card-{source}", "user_id": source, "amount": amount,
        "merchant_id": dest, "merchant_category": "transfer",
        "timestamp": BASE + t, "transaction_type": "transfer",
    }


def test_graph_api_detects_posted_ring(client):
    members = ["n1", "n2", "n3"]
    batch = []
    t = 0.0
    for _ in range(2):
        for i, src in enumerate(members):
            t += 60.0
            batch.append(_payload(src, members[(i + 1) % 3], 800.0, t))
    r = client.post("/api/v1/stream/graph/events", json=batch)
    assert r.status_code == 200
    body = r.json()
    assert body["edges"] == 6
    assert len(body["rings"]) == 1
    assert body["rings"][0]["members"] == members
    assert body["rings"][0]["total_value"] == 6 * 800.0

    r = client.get("/api/v1/stream/graph/rings")
    assert len(r.json()["rings"]) == 1
    r = client.post("/api/v1/stream/graph/reset")
    assert r.json() == {"edges": 0, "rings": []}


def test_graph_api_ignores_purchases(client):
    batch = [
        {**_payload("u1", "m-1", 50.0, 0), "transaction_type": "purchase",
         "merchant_category": "retail"}
    ]
    r = client.post("/api/v1/stream/graph/events", json=batch)
    assert r.status_code == 200
    assert r.json() == {"edges": 0, "rings": []}
