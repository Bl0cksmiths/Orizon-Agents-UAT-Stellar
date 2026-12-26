"""The metrics store's numbers and its outcome writer, at their edges (S2-12, ADR 0018 D5 and D6)."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Sequence

import pytest

from app.services import agent_metrics
from app.services.agent_metrics import AgentMetrics, DispatchOutcome, InMemoryMetricsStore
from app.services.chain_ingest import ChainEventRow
from app.services.store_errors import StoreUnavailable

AGENT = "ext_a"
NOW = 1_797_500_000.0
DAY = 86_400.0


def _outcome(
    at: float = NOW, *, agent: str = AGENT, failure: str | None = None, latency_ms: int = 1_000, step: int = 0
) -> DispatchOutcome:
    return DispatchOutcome(
        agent_id=agent,
        task_id="tsk_u",
        plan_id="pln_u",
        step_index=step,
        at=at,
        outcome="delivered" if failure is None else "failed",
        failure_class=failure,
        latency_ms=latency_ms,
        deadline_ms=100_000,
        executor="external",
    )


# ── the derived numbers ────────────────────────────────────────────────────


@pytest.mark.parametrize(("deliveries", "p90"), [(1, 1), (2, 2), (9, 9), (10, 9), (11, 10), (20, 18), (21, 19)])
def test_p90_is_the_smallest_latency_with_nine_in_ten_at_or_below_it(deliveries: int, p90: int) -> None:
    """`percentile_disc(0.9)`: always a measured latency, and a failure's never counts."""
    latencies = list(range(1, deliveries + 1))
    random.Random(deliveries).shuffle(latencies)

    async def body() -> AgentMetrics:
        store = InMemoryMetricsStore(clock=lambda: NOW)
        await store.record_outcomes([_outcome(latency_ms=ms) for ms in latencies])
        await store.record_outcomes([_outcome(failure="step_timeout", latency_ms=99_999)] * 5)
        return await store.derive(AGENT, since=NOW - DAY, owner=None, now=NOW)

    assert asyncio.run(body()).p90_ms == p90


def test_the_window_includes_its_first_instant() -> None:
    since = NOW - agent_metrics.WINDOW_SECONDS

    async def body() -> AgentMetrics:
        store = InMemoryMetricsStore(clock=lambda: NOW)
        await store.record_outcomes([_outcome(since), _outcome(since - 0.001)])
        return await store.derive(AGENT, since=since, owner=None, now=NOW)

    assert asyncio.run(body()).dispatches == 1


def test_an_outcome_is_pruned_only_once_it_is_past_ninety_days() -> None:
    clock = [NOW]
    edge = NOW + DAY - 90 * DAY

    async def body() -> list[float]:
        store = InMemoryMetricsStore(clock=lambda: clock[0])
        await store.record_outcomes([_outcome(edge - 0.001), _outcome(edge)])
        clock[0] = NOW + DAY  # the next write prunes
        await store.record_outcomes([])
        return [o.at for o in store.outcomes]

    assert asyncio.run(body()) == [edge]


def _chain(kind: str, event_id: str, topic: tuple[str, ...], data: list, at: float, agent: str | None):
    return ChainEventRow(
        contract=kind,
        kind=kind,  # type: ignore[arg-type]
        event_id=event_id,
        ledger=1,
        tx_hash="0" * 64,
        topic=topic,
        data=data,
        at=at,
        agent_id=agent,
    )


def test_a_job_settled_in_the_same_ledger_as_an_upheld_dispute_is_not_after_it() -> None:
    """Promotion needs clean jobs AFTER the dispute; one closing at the same second is not."""

    async def body() -> agent_metrics.SettledSince:
        store = InMemoryMetricsStore()
        rows = [_chain("escrow_v2", "e0", ("authd", "label"), ["auth", "G_BUYER", 10], NOW - DAY, None)]
        for i, at in enumerate([NOW - 1, NOW, NOW + 1]):
            rows.append(
                _chain("escrow_v2", f"e{i + 1}", ("charged", AGENT), [f"r{i}", "auth", 5, f"job{i}"], at, AGENT)
            )
        await store.append_events(rows, contract="escrow_v2", last_ledger=1, paging_token="t")
        rated = _chain("ledger_v2", "l1", ("rated", AGENT), [0, 5, "job9", "dispute"], NOW, AGENT)
        await store.append_events([rated], contract="ledger_v2", last_ledger=1, paging_token="t")
        return await store.settled_since(AGENT, since=NOW - DAY, excluded_payers=frozenset({"G_OWNER"}))

    assert asyncio.run(body()) == agent_metrics.SettledSince(jobs=1, last_upheld_at=NOW)


@pytest.mark.xfail(
    strict=True,
    reason="Orizon-Agents-BE-Stellar#148: the in-memory store returns same-instant outcomes oldest first; Postgres, newest first",
)
def test_outcomes_ending_at_one_instant_read_newest_first() -> None:
    """Demotion judges the newest N counted outcomes; `ORDER BY at DESC, id DESC` settles a tie by insertion."""

    async def body() -> list[tuple[str, str | None]]:
        store = InMemoryMetricsStore(clock=lambda: NOW)
        await store.record_outcomes([_outcome(NOW), _outcome(NOW, failure="step_timeout")])
        return await store.recent_counted(AGENT, since=NOW - DAY, classes={"step_timeout"}, limit=1)

    assert asyncio.run(body()) == [("failed", "step_timeout")]


# ── the outcome writer ─────────────────────────────────────────────────────


class _Store(InMemoryMetricsStore):
    """Remembers each batch; fails the first `failures` of them, and every derivation for `broken`."""

    def __init__(self, *, failures: int = 0, broken: str = "") -> None:
        super().__init__(clock=lambda: NOW)
        self.batches: list[list[int | None]] = []
        self.failures = failures
        self.broken = broken

    async def record_outcomes(self, outcomes: Sequence[DispatchOutcome]) -> None:
        if self.failures:
            self.failures -= 1
            raise StoreUnavailable(agent_metrics.STORE_NAME, OSError("refused"))
        self.batches.append([o.step_index for o in outcomes])
        await super().record_outcomes(outcomes)

    async def derive(self, agent_id: str, *, since: float, owner: str | None, now: float) -> AgentMetrics:
        if agent_id == self.broken:
            raise StoreUnavailable(agent_metrics.STORE_NAME, OSError("refused"))
        return await super().derive(agent_id, since=since, owner=owner, now=now)


def _use(monkeypatch: pytest.MonkeyPatch, store: _Store) -> _Store:
    monkeypatch.setattr(agent_metrics, "_store", store)
    return store


def test_a_burst_is_written_in_order_in_bounded_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_metrics, "OUTCOME_BATCH_MAX", 3)
    store = _use(monkeypatch, _Store())

    async def body() -> None:
        for i in range(7):
            agent_metrics.record_dispatch(_outcome(step=i))
        await agent_metrics.drain_outcomes()

    asyncio.run(body())

    assert store.batches == [[0, 1, 2], [3, 4, 5], [6]]


def test_a_batch_that_was_not_stored_is_neither_announced_nor_derived(monkeypatch: pytest.MonkeyPatch) -> None:
    """A dropped batch is not evidence: the demotion hook runs only on what the store holds."""
    store = _use(monkeypatch, _Store(failures=1))
    announced: list[frozenset[str]] = []

    async def hook(ids: frozenset[str]) -> None:
        announced.append(ids)

    agent_metrics.on_recorded(hook)

    async def body() -> None:
        agent_metrics.record_dispatch(_outcome(agent="ext_lost"))
        await agent_metrics.drain_outcomes()
        agent_metrics.record_dispatch(_outcome(agent="ext_kept"))
        await agent_metrics.drain_outcomes()
        await agent_metrics.drain_refreshes()

    asyncio.run(body())

    assert announced == [frozenset({"ext_kept"})]
    assert set(store.metrics) == {"ext_kept"}


def test_one_agent_that_cannot_be_derived_does_not_hold_back_the_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _use(monkeypatch, _Store(broken="ext_a"))

    async def body() -> None:
        agent_metrics.request_refresh(["ext_a", "ext_b"])
        await agent_metrics.drain_refreshes()

    asyncio.run(body())

    assert set(store.metrics) == {"ext_b"}
