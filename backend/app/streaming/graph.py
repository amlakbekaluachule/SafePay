"""Transaction-graph ring detection: money-mule rings as graph cycles.

The per-card and per-device velocity layers reason about *rates*. A
money-mule ring is not a rate pattern, it is a *shape*: funds enter an
account, hop through a chain of intermediaries, and return to (or pool
at) the originator, minus a cut at each hop. No single account in the
ring looks remarkable -- each receives and forwards plausible amounts --
but the directed graph of account-to-account transfers contains a
cycle, and legitimate retail payment flows are (very nearly) acyclic:
money flows from buyers to merchants and stops there.

This module builds that graph from transfer events and reports rings:

- **Nodes** are accounts (``user_id`` of the sender).
- **Edges** are account-to-account transfers. Only events whose
  ``transaction_type`` is ``transfer`` or ``p2p`` produce an edge, with
  ``merchant_id`` carrying the destination account id -- a card purchase
  is not an account-to-account transfer and never enters this graph.
- A **ring** is a strongly connected component (Tarjan SCC) of at least
  ``min_members`` accounts whose transfers inside a trailing window
  clear the size/velocity thresholds (total value and transaction
  count). Every SCC of size >= 2 contains a directed cycle by
  construction; a single account with a self-transfer is also a cycle
  of length 1 and is reported when it clears the same thresholds.
- The report lists the member accounts, representative simple cycle
  paths, the total value moved inside the component, and the window
  velocity (value per hour), so an analyst sees the whole shape, not
  just a score.

Detection is exact graph analysis over the window, not a heuristic
score: an acyclic transfer graph yields no rings, and the test-suite
plants rings of known shape and asserts they are recovered whole.
"""
from __future__ import annotations

import threading
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from app.streaming.events import TransactionEvent

#: Event types that represent account-to-account value transfer. For
#: these, ``merchant_id`` is interpreted as the destination account.
TRANSFER_TYPES = ("transfer", "p2p")

#: Defaults tuned so ordinary P2P behaviour (splitting a dinner bill
#: back and forth between two people) never qualifies: a ring needs at
#: least three accounts cycling at least $1,000 in the window.
DEFAULT_MIN_MEMBERS = 3
DEFAULT_MIN_TOTAL_VALUE = 1_000.0
DEFAULT_MIN_TXNS = 3
DEFAULT_WINDOW_SECONDS = 86_400  # 24h, matching the velocity horizon

#: Cap on enumerated simple cycles per component: the report shows
#: representative paths, and a dense SCC's cycle count grows factorially.
MAX_CYCLES_PER_RING = 10
MAX_CYCLE_LENGTH = 12


@dataclass(frozen=True)
class TransferEdge:
    """One directed account-to-account transfer."""

    source: str
    destination: str
    amount: float
    timestamp: float
    event_id: str = ""

    def to_dict(self) -> Dict[str, object]:
        return {
            "source": self.source,
            "destination": self.destination,
            "amount": self.amount,
            "timestamp": self.timestamp,
            "event_id": self.event_id,
        }


def edge_from_event(event: TransactionEvent) -> Optional[TransferEdge]:
    """Map a stream event to a graph edge, or None if it is not a transfer.

    Purchases (the common case) return None: money flowing to a merchant
    is not an account-to-account hop and would only add acyclic noise.
    """
    if event.transaction_type not in TRANSFER_TYPES:
        return None
    return TransferEdge(
        source=event.user_id,
        destination=event.merchant_id,
        amount=event.amount,
        timestamp=event.timestamp,
        event_id=event.event_id,
    )


class TransactionGraph:
    """Directed multigraph of transfers: adjacency with edge lists."""

    def __init__(self) -> None:
        self._out: Dict[str, Dict[str, List[TransferEdge]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self._nodes: Set[str] = set()
        self._edges: List[TransferEdge] = []

    def add_edge(self, edge: TransferEdge) -> None:
        self._out[edge.source][edge.destination].append(edge)
        self._nodes.add(edge.source)
        self._nodes.add(edge.destination)
        self._edges.append(edge)

    def add_event(self, event: TransactionEvent) -> bool:
        """Add an event's edge if it is a transfer; returns whether it did."""
        edge = edge_from_event(event)
        if edge is None:
            return False
        self.add_edge(edge)
        return True

    @property
    def nodes(self) -> Set[str]:
        return set(self._nodes)

    @property
    def edges(self) -> List[TransferEdge]:
        return list(self._edges)

    def successors(self, node: str) -> Set[str]:
        return set(self._out.get(node, {}).keys())

    def edges_between(self, source: str, destination: str) -> List[TransferEdge]:
        return list(self._out.get(source, {}).get(destination, []))

    def strongly_connected_components(self) -> List[Set[str]]:
        """Tarjan's algorithm (iterative, so deep graphs cannot blow the
        Python recursion limit)."""
        index_counter = [0]
        stack: List[str] = []
        on_stack: Set[str] = set()
        indices: Dict[str, int] = {}
        lowlink: Dict[str, int] = {}
        components: List[Set[str]] = []

        for root in sorted(self._nodes):
            if root in indices:
                continue
            work: List[Tuple[str, int]] = [(root, 0)]
            while work:
                node, child_i = work[-1]
                if child_i == 0:
                    indices[node] = index_counter[0]
                    lowlink[node] = index_counter[0]
                    index_counter[0] += 1
                    stack.append(node)
                    on_stack.add(node)
                recurse = False
                succs = sorted(self.successors(node))
                for i in range(child_i, len(succs)):
                    succ = succs[i]
                    if succ not in indices:
                        work[-1] = (node, i + 1)
                        work.append((succ, 0))
                        recurse = True
                        break
                    elif succ in on_stack:
                        lowlink[node] = min(lowlink[node], indices[succ])
                if recurse:
                    continue
                if lowlink[node] == indices[node]:
                    component: Set[str] = set()
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        component.add(member)
                        if member == node:
                            break
                    components.append(component)
                work.pop()
                if work:
                    parent = work[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[node])
        return components

    def simple_cycles(
        self, members: Set[str], limit: int = MAX_CYCLES_PER_RING
    ) -> List[List[str]]:
        """Representative simple cycles inside ``members``.

        Each cycle is returned as a path ``[a, b, ..., a]``. Cycles are
        canonicalised (rotated to start at their smallest member) and
        deduplicated; enumeration is depth-bounded and count-capped, so
        a dense component cannot explode the report.
        """
        found: Dict[Tuple[str, ...], List[str]] = {}

        def canonical(path: List[str]) -> Tuple[str, ...]:
            core = path[:-1]  # drop the repeated closing node
            pivot = core.index(min(core))
            return tuple(core[pivot:] + core[:pivot])

        def dfs(start: str, node: str, path: List[str], visited: Set[str]) -> None:
            if len(found) >= limit:
                return
            for nxt in sorted(self.successors(node) & members):
                if nxt == start and len(path) >= 2:
                    cycle = path + [start]
                    found.setdefault(canonical(cycle), cycle)
                elif nxt not in visited and len(path) < MAX_CYCLE_LENGTH:
                    visited.add(nxt)
                    dfs(start, nxt, path + [nxt], visited)
                    visited.discard(nxt)

        for start in sorted(members):
            if len(found) >= limit:
                break
            if start in self.successors(start):  # self-transfer: cycle of 1
                found.setdefault((start,), [start, start])
            dfs(start, start, [start], {start})
        return [found[key] for key in sorted(found)][:limit]


@dataclass
class RingReport:
    """One detected ring: members, cycle paths, value and velocity."""

    members: List[str]
    cycles: List[List[str]]
    total_value: float
    txn_count: int
    first_seen: float
    last_seen: float

    @property
    def span_seconds(self) -> float:
        return max(self.last_seen - self.first_seen, 0.0)

    @property
    def value_per_hour(self) -> float:
        # A one-hour floor keeps a burst inside a single minute from
        # reporting an absurd annualised-style rate; the number is a
        # triage aid, not a forecast.
        hours = max(self.span_seconds / 3600.0, 1.0)
        return self.total_value / hours

    def to_dict(self) -> Dict[str, object]:
        return {
            "members": self.members,
            "cycles": self.cycles,
            "total_value": round(self.total_value, 2),
            "txn_count": self.txn_count,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "span_seconds": self.span_seconds,
            "value_per_hour": round(self.value_per_hour, 2),
        }


def detect_rings(
    graph: TransactionGraph,
    min_members: int = DEFAULT_MIN_MEMBERS,
    min_total_value: float = DEFAULT_MIN_TOTAL_VALUE,
    min_txns: int = DEFAULT_MIN_TXNS,
) -> List[RingReport]:
    """Find rings in ``graph`` clearing the size/velocity thresholds.

    A component qualifies when it is cyclic (SCC of size >= 2, or a
    self-loop), has at least ``min_members`` accounts (a self-loop ring
    is the one exception: it is a single account by construction), and
    the transfers *inside* the component total at least
    ``min_total_value`` across at least ``min_txns`` transfers.
    """
    reports: List[RingReport] = []
    for component in graph.strongly_connected_components():
        is_self_loop = (
            len(component) == 1
            and next(iter(component)) in graph.successors(next(iter(component)))
        )
        if len(component) < 2 and not is_self_loop:
            continue
        if len(component) < min_members and not is_self_loop:
            continue
        internal = [
            e
            for e in graph.edges
            if e.source in component and e.destination in component
        ]
        total_value = sum(e.amount for e in internal)
        if len(internal) < min_txns or total_value < min_total_value:
            continue
        timestamps = [e.timestamp for e in internal]
        reports.append(
            RingReport(
                members=sorted(component),
                cycles=graph.simple_cycles(component),
                total_value=round(total_value, 2),
                txn_count=len(internal),
                first_seen=min(timestamps),
                last_seen=max(timestamps),
            )
        )
    reports.sort(key=lambda r: r.total_value, reverse=True)
    return reports


class RingDetector:
    """Windowed, incremental ring detection over a transfer stream.

    Mirrors the velocity trackers' conventions: event-time semantics,
    idempotent on ``event_id`` (at-least-once transports redeliver), a
    trailing window relative to the newest event seen, thread-safe.
    """

    def __init__(
        self,
        window_seconds: int = DEFAULT_WINDOW_SECONDS,
        min_members: int = DEFAULT_MIN_MEMBERS,
        min_total_value: float = DEFAULT_MIN_TOTAL_VALUE,
        min_txns: int = DEFAULT_MIN_TXNS,
    ) -> None:
        self.window_seconds = window_seconds
        self.min_members = min_members
        self.min_total_value = min_total_value
        self.min_txns = min_txns
        self._edges: List[TransferEdge] = []
        self._event_ids: Set[str] = set()
        self._lock = threading.RLock()

    def reset(self) -> None:
        with self._lock:
            self._edges.clear()
            self._event_ids.clear()

    def edge_count(self) -> int:
        with self._lock:
            return len(self._edges)

    def observe(self, event: TransactionEvent) -> List[RingReport]:
        """Record ``event`` (if a transfer) and return the current rings."""
        edge = edge_from_event(event)
        if edge is None:
            return self.rings()
        with self._lock:
            if edge.event_id not in self._event_ids:
                self._event_ids.add(edge.event_id)
                self._edges.append(edge)
                newest = max(e.timestamp for e in self._edges)
                cutoff = newest - self.window_seconds
                kept = [e for e in self._edges if e.timestamp >= cutoff]
                if len(kept) != len(self._edges):
                    self._event_ids = {e.event_id for e in kept}
                    self._edges = kept
            return self.rings()

    def rings(self) -> List[RingReport]:
        """Rings over the transfers currently inside the window."""
        with self._lock:
            graph = TransactionGraph()
            for edge in self._edges:
                graph.add_edge(edge)
            return detect_rings(
                graph,
                min_members=self.min_members,
                min_total_value=self.min_total_value,
                min_txns=self.min_txns,
            )
