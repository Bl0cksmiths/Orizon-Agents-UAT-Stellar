"""Probes that are interrupted, overtaken or lost, and mirror loads that race a write (ADR 0018)."""

from __future__ import annotations

import asyncio

import pytest

from app.services import admission
from app.services.store_errors import StoreUnavailable


def test_an_unbind_during_a_probe_wins_over_its_pass(agent):
    agent.meanwhile(agent.unbind)
    record, state = asyncio.run(agent.probe())

    assert state == "registered"
    assert record.checks["meta"]["state_applied"] is False
    assert asyncio.run(agent.row()).last_probe_ok is True  # still evidence (D-8)


def test_only_an_already_admitted_agent_is_routable_while_it_is_probed(agent):
    seen: list[bool] = []

    async def look():
        seen.append(admission.routable_state(agent.id))

    async def scenario():
        agent.meanwhile(look)
        await agent.probe()
        agent.meanwhile(look)
        await agent.probe()

    asyncio.run(scenario())

    assert seen == [False, True]


def test_a_caller_that_hangs_up_does_not_cancel_the_probe(agent):
    async def scenario():
        answering, release = asyncio.Event(), asyncio.Event()

        async def hold():
            answering.set()
            await release.wait()

        agent.meanwhile(hold)
        caller = asyncio.create_task(agent.probe())
        await answering.wait()
        running = admission._in_flight[agent.id]
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        release.set()
        await running

    asyncio.run(scenario())

    row = asyncio.run(agent.row())
    assert (row.state, row.last_probe_ok) == ("canary", True)


def test_a_probe_whose_record_is_lost_leaves_the_agent_unroutable_and_probeable(agent, monkeypatch):
    store = admission.get_admission_store()

    async def down(*_args, **_kwargs):
        raise StoreUnavailable(admission.STORE_NAME, ConnectionRefusedError())

    with monkeypatch.context() as outage:
        outage.setattr(store, "record_probe", down)
        with pytest.raises(StoreUnavailable):
            asyncio.run(agent.probe())

    assert admission.routable_state(agent.id) is False
    # Once the row's `probing` is stale the agent can be probed again.
    later = admission.time.time() + admission.STALE_PROBING_SECONDS + 1
    monkeypatch.setattr(admission.time, "time", lambda: later)
    assert asyncio.run(agent.probe())[1] == "canary"


def _died_mid_reprobe(agent, *, demoted_ago: float, probing_ago: float) -> None:
    """A demoted agent whose re-probe's process died, leaving the row in `probing`."""

    async def seed():
        store, now = admission.get_admission_store(), admission.time.time()
        assert await store.transition(agent.id, "bound", "probing", now=now - demoted_ago)
        assert await store.transition(agent.id, "probing", "demoted", now=now - demoted_ago)
        assert await store.transition(agent.id, "demoted", "probing", now=now - probing_ago)

    asyncio.run(seed())


def test_a_probe_that_died_does_not_shorten_the_wait_after_a_demotion(agent):
    _died_mid_reprobe(agent, demoted_ago=3_600, probing_ago=600)

    with pytest.raises(admission.DemotedRecently) as refused:
        asyncio.run(agent.probe())

    assert refused.value.retry_after == pytest.approx(86_400 - 3_600, abs=5)
    record, state = asyncio.run(agent.probe("operator"))
    assert state == "canary"
    assert record.checks["meta"]["override"] == "operator_override"


def test_a_row_another_process_is_probing_names_the_time_left(agent):
    _died_mid_reprobe(agent, demoted_ago=100_000, probing_ago=100)

    with pytest.raises(admission.ProbeCooldown) as refused:
        asyncio.run(agent.probe())

    assert refused.value.retry_after == pytest.approx(admission.STALE_PROBING_SECONDS - 100, abs=2)


def test_a_hook_that_lands_during_the_mirror_load_is_newer_than_the_load(agent, monkeypatch):
    """`load_mirror`: an entry written while its read was in flight is kept."""
    store = admission.get_admission_store()
    read = store.mirror_rows

    async def slow_read():
        rows = await read()
        assert [row.state for row in rows] == ["registered"]
        await agent.bind(agent.url)
        return rows

    async def scenario():
        await agent.unbind()
        admission._mirror.clear()
        monkeypatch.setattr(store, "mirror_rows", slow_read)
        return await admission.load_mirror()

    assert asyncio.run(scenario()) is True
    assert admission.state_of(agent.id) == "bound"


def test_an_agent_unbound_while_the_gate_was_off_loads_as_registered(agent):
    from app.services.binding_store import get_binding_store

    async def scenario():
        await agent.probe()
        await get_binding_store().delete(agent.id, agent.owner)
        admission._mirror.clear()
        await admission.load_mirror()

    asyncio.run(scenario())

    assert admission.state_of(agent.id) == "registered"
    assert asyncio.run(agent.row()).state == "registered"


def test_an_agent_whose_binding_cannot_be_read_at_load_is_held(agent, monkeypatch):
    class Down:
        async def get(self, _agent_id):
            raise StoreUnavailable("binding", ConnectionRefusedError())

    async def scenario():
        await agent.probe()
        admission._mirror.clear()
        monkeypatch.setattr(admission, "get_binding_store", Down)
        return await admission.load_mirror()

    assert asyncio.run(scenario()) is True
    assert admission.routable_state(agent.id) is False
    # Held in memory only: the row keeps the admission it may still deserve.
    assert asyncio.run(agent.row()).state == "canary"
