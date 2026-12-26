"""The two public selection reads and the record writer behind them (S2-24, ADR 0019)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException, Response

from app.routers import selection as routes
from app.schemas import Agent, PlanStep, StepSelection
from app.services import selection, selection_store
from app.services.selection_store import Appearance, InMemorySelectionStore, SelectionRow
from app.services.store_errors import StoreUnavailable
from app.state import state

PLAN = "pln_0000000a"
AGENT = "ext_a"
OWNER = "G" + "E" * 55
NOW = 1_797_500_000.0


def _candidate(agent_id: str, *, chosen: bool) -> dict[str, Any]:
    record = selection.Candidate(
        agent_id=agent_id,
        role="copy",
        owner=OWNER,
        admission="admitted",
        score_bps=7_000 if chosen else 6_000,
        lower_bound_bps=6_000,
        smoothed_bps=7_000,
        metrics=selection.metrics_record(None, selection.prior_components(), verdict="fresh"),
        eligible=True,
    ).to_record()
    return {**record, "shortlisted": True, "chosen": chosen, "executor": "external"}


def _row(plan_id: str = PLAN, *, step: int = 0) -> SelectionRow:
    return SelectionRow(
        plan_id=plan_id,
        step_index=step,
        plan_steps=step + 1,
        role="copy",
        chosen="ext_b",
        reason="the higher score",
        exploration=False,
        path="planner",
        excluded_more=2,
        candidates=[_candidate("ext_b", chosen=True), _candidate(AGENT, chosen=False)],
        at=NOW,
    )


class _Store(InMemorySelectionStore):
    def __init__(self) -> None:
        super().__init__(clock=lambda: NOW)
        self.reads: list[str] = []

    async def plan_rows(self, plan_id: str) -> list[SelectionRow]:
        self.reads.append(plan_id)
        return await super().plan_rows(plan_id)

    async def appearances(self, agent_id: str, *, since: float) -> list[Appearance]:
        self.reads.append(agent_id)
        return await super().appearances(agent_id, since=since)


class Clock:
    """The router's own clock; the event loop keeps the real one."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return NOW


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(routes, "time", fake)
    return fake


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, clock: Clock) -> _Store:
    fake = _Store()
    asyncio.run(fake.record([_row()]))
    monkeypatch.setattr(selection_store, "_store", fake)
    listed = Agent(id=AGENT, name="Copy Ace", skills=[], price=0.01, rep=0, status="online", runs=0)
    monkeypatch.setitem(state.agents, AGENT, listed)
    routes.clear_caches()
    yield fake
    routes.clear_caches()


def _plan(plan_id: str = PLAN) -> routes.PlanSelection:
    return asyncio.run(routes.plan_selection(Response(), plan_id))


def _agent() -> routes.AgentSelectionSummary:
    return asyncio.run(routes.agent_selection(Response(), AGENT, 30))


# ── the caches ─────────────────────────────────────────────────────────────


@pytest.mark.xfail(
    strict=True, reason="Orizon-Agents-BE-Stellar#146: every cached plan read renews its 60 s, so a polled answer never expires"
)
def test_a_plan_answer_expires_a_minute_after_it_was_read(store: _Store, clock: Clock) -> None:
    _plan()
    clock.now += 40
    _plan()
    clock.now += 40

    _plan()

    assert store.reads == [PLAN, PLAN]


def test_an_agents_counts_expire_a_minute_after_they_were_read(store: _Store, clock: Clock) -> None:
    assert _agent().not_chosen == 1
    asyncio.run(store.record([_row("pln_0000000b")]))
    clock.now += 40
    assert _agent().not_chosen == 1
    clock.now += 21

    assert _agent().not_chosen == 2
    assert store.reads == [AGENT, AGENT]


def test_the_plan_cache_is_bounded(store: _Store, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "CACHE_MAX", 2)
    plans = [PLAN, "pln_0000000b", "pln_0000000c"]
    asyncio.run(store.record([_row(p) for p in plans[1:]]))

    for plan_id in plans:
        _plan(plan_id)

    assert list(routes._plan_cache) == plans[1:]


# ── the stored record on the wire ──────────────────────────────────────────


def test_a_stored_record_names_agents_from_the_registry_and_never_their_owner(store: _Store) -> None:
    """An agent the registry has since lost is named by its id."""
    answer = _plan()

    (step,) = answer.steps
    assert (step.agent_id, step.selection.excluded_more) == ("ext_b", 2)
    assert [(c.agent_id, c.agent_name) for c in step.selection.candidates] == [("ext_b", "ext_b"), (AGENT, "Copy Ace")]
    assert OWNER not in answer.model_dump_json()


def test_a_plan_in_memory_with_no_records_is_looked_up_in_the_table(
    store: _Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plan stored before selection was recorded has steps without one; that is not an empty answer."""
    bare = SimpleNamespace(plan=SimpleNamespace(steps=[SimpleNamespace(agent_id=AGENT, selection=None)]))
    monkeypatch.setitem(state.plans, "pln_0000000f", bare)

    with pytest.raises(HTTPException) as refused:
        _plan("pln_0000000f")

    assert (refused.value.status_code, store.reads) == (404, ["pln_0000000f"])


# ── the writer ─────────────────────────────────────────────────────────────


def _step() -> PlanStep:
    record = StepSelection(role="copy", reason="r", path="planner", exploration=False, candidates=[], excluded_more=0)
    return PlanStep(agent_id=AGENT, rationale="write", price_stroops=1, est_eta_seconds=1.0, selection=record)


def test_a_plan_queued_during_a_failing_write_goes_out_after_the_rows_it_failed_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batches: list[list[str]] = []

    class Failing(InMemorySelectionStore):
        async def record(self, rows: Sequence[SelectionRow]) -> None:
            batches.append([r.plan_id for r in rows])
            if len(batches) == 1:
                selection_store.record_soon("pln_2", [_step()], {}, at=NOW)  # served while this write hangs
                raise StoreUnavailable(selection_store.STORE_NAME, OSError("refused"))

    monkeypatch.setattr(selection_store, "_store", Failing())

    async def body() -> int:
        selection_store.record_soon("pln_1", [_step()], {}, at=NOW)
        await selection_store.flush()
        waiting = selection_store.pending_count()
        selection_store.record_soon("pln_3", [_step()], {}, at=NOW)
        await selection_store.flush()
        return waiting

    assert asyncio.run(body()) == 2
    assert batches == [["pln_1"], ["pln_1", "pln_2", "pln_3"]]
    assert selection_store.pending_count() == 0
