"""The chain ingester's cursor arithmetic, and what a pass keeps when part of it fails (S2-12, ADR 0018)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from stellar_sdk import scval

from app.config import settings
from app.services import chain_ingest
from app.services.agent_metrics import InMemoryMetricsStore
from app.services.chain_ingest import ChainIngester, classify, token_ledger
from app.stellar import client as sc

ESCROW = "ESCROW_ID"
LEDGER = "LEDGER_ID"
OLDEST = 1_000_000
SCAN = 10_000  # ledgers one getEvents call covers, as on testnet
END = 0xFFFFFFFF


class Node:
    """A node that scans SCAN ledgers a call and answers with an end-of-range cursor."""

    def __init__(self, latest: int) -> None:
        self.latest = latest
        self.events: dict[str, list[int]] = {ESCROW: [], LEDGER: []}
        self.calls: list[str] = []
        self.down: set[str] = set()
        self.fail_on_call: int | None = None

    def health(self) -> Any:
        return SimpleNamespace(oldest_ledger=OLDEST, latest_ledger=self.latest, ledger_retention_window=120_960)

    def page(self, *, start_ledger: int | None, filters: list[Any], cursor: str | None, limit: int) -> Any:
        (contract,) = filters[0].contract_ids
        self.calls.append(contract)
        if contract in self.down or len(self.calls) == self.fail_on_call:
            raise ConnectionError("dropped")
        first = start_ledger if cursor is None else (int(cursor.split("-")[0]) >> 32) + 1
        assert first is not None
        last = max(first - 1, min(first + SCAN - 1, self.latest))
        return SimpleNamespace(
            events=[_event(contract, n) for n in self.events[contract] if first <= n <= last],
            cursor=f"{(last << 32) | END}-{END}",
            latest_ledger=self.latest,
        )


def _event(contract: str, ledger: int) -> Any:
    return SimpleNamespace(
        contract_id=contract,
        id=f"{ledger << 32}-1",
        ledger=ledger,
        transaction_hash="ab" * 32,
        ledger_close_at=datetime(2026, 12, 18, tzinfo=UTC),
        topic=[scval.to_symbol("settled").to_xdr(), scval.to_symbol("job").to_xdr()],
        value=scval.to_vec([scval.to_uint32(1)]).to_xdr(),
    )


@pytest.fixture
def node(monkeypatch: pytest.MonkeyPatch) -> Node:
    fake = Node(latest=OLDEST + 40_000)
    monkeypatch.setattr(sc, "get_health", fake.health)
    monkeypatch.setattr(sc, "get_events_page", fake.page)
    monkeypatch.setattr(settings, "stellar_payment_escrow", ESCROW)
    monkeypatch.setattr(settings, "stellar_reputation_ledger", "")
    for name in ("escrow_v3_contract", "escrow_v3_usdc_contract", "reputation_ledger_v3"):
        monkeypatch.setattr(settings, name, "")
    return fake


class Switches:
    """The ingester's clock and idle reading, set by the test."""

    def __init__(self) -> None:
        self.now = 1_000.0
        self.idle = False

    def ingester(self, store: InMemoryMetricsStore) -> ChainIngester:
        return ChainIngester(store, clock=lambda: self.now, idle=lambda: self.idle)


def _tick(ingester: ChainIngester) -> None:
    asyncio.run(ingester.tick())


@pytest.mark.parametrize(
    ("ledger", "position"),
    [
        (1_059, "stale"),  # inside the 60-ledger margin: it would race into a refusal
        (1_060, "in_range"),
        (9_000, "in_range"),
        (9_001, "ahead"),
        (9_720, "ahead"),  # up to 720 past the tip is a lagging node
        (9_721, "regressed"),
    ],
)
def test_a_cursors_position_at_each_boundary(ledger: int, position: str) -> None:
    assert classify(ledger, oldest=1_000, latest=9_000) == position


@pytest.mark.parametrize(
    ("token", "ledger"),
    [
        (f"{(5 << 32) | END}-{END}", 5),
        (f"{6 << 32:019d}-0000000001", 6),
        ("", None),
        ("not-a-toid", None),
    ],
)
def test_a_tokens_ledger_is_its_top_half(token: str, ledger: int | None) -> None:
    assert token_ledger(token) == ledger


def test_a_pass_cut_short_keeps_the_pages_it_read(node: Node) -> None:
    """A connection dropped on the third page neither loses the first two nor skips past the third."""
    start = OLDEST + chain_ingest.RETENTION_SAFETY_LEDGERS
    node.events[ESCROW] = [start + 5, start + 2 * SCAN + 5]
    node.fail_on_call = 3
    store = InMemoryMetricsStore()
    ingester = Switches().ingester(store)

    _tick(ingester)

    assert [e.ledger for e in store.events.values()] == [start + 5]
    assert store.cursors[ESCROW].last_ledger == start + 2 * SCAN - 1

    _tick(ingester)

    assert [e.ledger for e in store.events.values()] == node.events[ESCROW]
    assert store.cursors[ESCROW].last_ledger == node.latest


def test_a_contract_that_cannot_be_read_does_not_stop_the_next(
    node: Node, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "stellar_reputation_ledger", LEDGER)
    node.events[LEDGER] = [node.latest]
    node.down = {ESCROW}
    store = InMemoryMetricsStore()

    _tick(Switches().ingester(store))

    assert ESCROW not in store.cursors
    assert store.cursors[LEDGER].last_ledger == node.latest
    assert [e.kind for e in store.events.values()] == ["ledger_v2"]


def test_the_hourly_write_takes_every_contracts_held_rows(node: Node, monkeypatch: pytest.MonkeyPatch) -> None:
    """The database is woken once: rows held for minutes go with the ones held for an hour."""
    monkeypatch.setattr(settings, "stellar_reputation_ledger", LEDGER)
    store = InMemoryMetricsStore()
    switches = Switches()
    ingester = switches.ingester(store)
    _tick(ingester)
    switches.idle = True

    node.latest += 10
    node.events[ESCROW].append(node.latest)
    _tick(ingester)
    switches.now += chain_ingest.IDLE_FLUSH_SECONDS - 60
    node.latest += 10
    node.events[LEDGER].append(node.latest)
    _tick(ingester)
    assert (len(store.events), ingester.status().buffered) == (0, 2)

    switches.now += 60
    _tick(ingester)

    assert (len(store.events), ingester.status().buffered) == (2, 0)


@pytest.mark.xfail(
    strict=True, reason="Orizon-Agents-BE-Stellar#147: a pass the full buffer refuses still sets lag_ledgers as if it was taken"
)
def test_a_cursor_that_waits_shows_its_lag(node: Node, monkeypatch: pytest.MonkeyPatch) -> None:
    """/readiness shows the read-through ledger and the lag; a cursor held back must not read as caught up."""
    switches = Switches()
    ingester = switches.ingester(InMemoryMetricsStore())
    _tick(ingester)
    read_through = node.latest
    monkeypatch.setattr(chain_ingest, "BUFFER_MAX_ROWS", 1)
    switches.idle = True
    node.latest += 500
    node.events[ESCROW] = [read_through + 1, read_through + 2]

    _tick(ingester)

    (contract,) = ingester.status().contracts
    assert (contract.last_ledger, contract.lag_ledgers) == (read_through, 500)
