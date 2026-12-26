"""Database outages: how one is told from a bug, and what is written meanwhile.

app/services/store_errors.py, the write spacing of snapshot_store.py, and
activity.py's promise that a refused request never wakes the database. No
database is dialled: the failures are raised by hand.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from app.config import settings
from app.main import app
from app.services import activity, snapshot_store, store_errors
from app.services.snapshot_store import InMemorySnapshotStore
from app.services.store_errors import StoreUnavailable, outage_boundary, store_boundary, store_health, with_store_outage
from fastapi.testclient import TestClient


class _Clock:
    def __init__(self, now: float = 5_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def health(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    fresh: dict[str, Any] = {}
    monkeypatch.setattr(store_errors, "_health", fresh)
    return fresh


def _call(store: str, error: BaseException | None = None) -> None:
    """One call through `store`'s boundary that fails with `error`, or succeeds."""

    async def go() -> None:
        async with store_boundary(store):
            if error is not None:
                raise error

    asyncio.run(go())


def _fail(store: str = "unit", error: BaseException | None = None) -> None:
    with pytest.raises(StoreUnavailable):
        _call(store, error or ConnectionRefusedError("refused"))


# ── what an outage is, and how long it is remembered ──────────────────────


def test_an_outage_keeps_the_time_and_cause_it_began_with(monkeypatch: pytest.MonkeyPatch) -> None:
    """`since` is "when the current outage began" and `cause` "the failure that
    began it": later failures move neither, a second outage starts anew."""
    clock = _Clock()
    monkeypatch.setattr(store_errors.time, "time", clock)

    _fail(error=ConnectionRefusedError("refused"))
    clock.now += 60
    _fail(error=TimeoutError())
    during = store_health("unit")
    _call("unit")
    between = store_health("unit")
    clock.now += 60
    _fail(error=TimeoutError())
    again = store_health("unit")

    assert (during.available, during.since, during.cause) == (False, 5_000.0, "ConnectionRefusedError")
    assert (between.available, between.since, between.cause) == (True, None, None)
    assert (again.available, again.since, again.cause) == (False, 5_120.0, "TimeoutError")


def test_a_second_outage_is_logged_again(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=store_errors.__name__):
        _fail()
        _fail()
        _call("unit")
        _fail()

    assert len([r for r in caplog.records if r.name == store_errors.__name__]) == 2


def test_a_bug_says_nothing_about_the_database_either_way() -> None:
    """ "Any other exception says nothing either way": it neither opens an
    outage nor closes one."""
    with pytest.raises(ValueError):
        _call("unit", ValueError("a bug"))
    assert store_health("unit").available is None

    _fail()
    with pytest.raises(ValueError):
        _call("unit", ValueError("a bug"))
    assert store_health("unit").available is False


def test_a_cancelled_call_is_not_an_outage() -> None:
    """A client that hangs up cancels the read; the store must not be reported down for it."""
    with pytest.raises(asyncio.CancelledError):
        _call("unit", asyncio.CancelledError())
    assert store_health("unit").available is None


def test_each_store_has_its_own_health() -> None:
    _fail("dispute record")
    _call("agent manifest")

    assert store_health("dispute record").available is False
    assert store_health("agent manifest").available is True


def test_without_the_driver_only_the_transport_can_be_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    """asyncpg is optional: with it never imported, telling an outage from a
    bug must still work and must not import it."""
    monkeypatch.delitem(sys.modules, "asyncpg", raising=False)

    assert store_errors.is_connection_failure(ConnectionResetError())
    assert not store_errors.is_connection_failure(RuntimeError("connection is closed"))
    assert "asyncpg" not in sys.modules


def test_a_guarded_method_keeps_its_answer_and_its_cause() -> None:
    refused = ConnectionRefusedError("10.0.0.1:5432 refused")

    class _Store:
        fail = False

        @outage_boundary("unit")
        async def read(self, key: str, *, twice: bool = False) -> str:
            if self.fail:
                raise refused
            return key * (2 if twice else 1)

    store = _Store()
    assert asyncio.run(store.read("ab", twice=True)) == "abab"

    store.fail = True
    with pytest.raises(StoreUnavailable) as caught:
        asyncio.run(store.read("ab"))
    assert caught.value.cause is refused
    assert caught.value.__cause__ is refused
    assert "10.0.0.1" not in str(caught.value)  # the class only, never the driver's text


def test_documenting_the_503_leaves_the_shared_table_alone() -> None:
    """Routes share one responses table, so adding an outage for one of them
    must not write into it: a second use would name the store twice."""
    shared = {503: {"description": "`own_code` — full."}, 404: {"description": "none"}}

    first = with_store_outage(shared, "dispute record")
    second = with_store_outage(shared, "dispute record")

    assert shared == {503: {"description": "`own_code` — full."}, 404: {"description": "none"}}
    assert first == second
    assert first[503]["description"].count("store_unavailable") == 1
    assert first[503]["description"].startswith("`own_code`")


# ── snapshot writes while the database comes and goes ─────────────────────


class _GatedStore(InMemorySnapshotStore):
    """Each write waits for the test, which says whether it lands."""

    def __init__(self) -> None:
        super().__init__()
        self.landed: list[bytes] = []
        self.gates: dict[bytes, asyncio.Future[None]] = {}

    async def save(self, name: str, scope: str, generated_at: float, body: bytes) -> None:
        gate = self.gates.get(body)
        if gate is not None:
            await gate
        self.landed.append(body)


def _snap(body: bytes) -> Any:
    """What `_offer` and `_save` read of a snapshot."""
    return SimpleNamespace(body=body, generated_at=1.0)


@pytest.fixture
def spaced(monkeypatch: pytest.MonkeyPatch) -> tuple[_GatedStore, _Clock]:
    store, clock = _GatedStore(), _Clock()
    monkeypatch.setattr(snapshot_store, "_store", store)
    monkeypatch.setattr(snapshot_store, "_clock", clock)
    monkeypatch.setattr(settings, "snapshot_persist_min_interval_seconds", 900.0)
    return store, clock


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def test_a_slow_write_failing_late_does_not_undo_a_newer_one(spaced: tuple[_GatedStore, _Clock]) -> None:
    """The first write hangs, a newer one lands, then the first fails. The row
    holds the newer content, so building that content again writes nothing."""
    store, clock = spaced

    async def go() -> None:
        ledger = snapshot_store._ledger("unit")
        store.gates[b"old"] = asyncio.get_running_loop().create_future()
        snapshot_store._offer(ledger, _snap(b"old"), "old")
        await _settle()
        clock.now += 900.0
        snapshot_store._offer(ledger, _snap(b"new"), "new")
        await _settle()
        store.gates[b"old"].set_exception(ConnectionError("neon asleep"))
        await _settle()
        clock.now += 900.0
        snapshot_store._offer(ledger, _snap(b"new"), "new")
        await _settle()

    asyncio.run(go())

    assert store.landed == [b"new"]


def test_content_whose_write_failed_is_still_written_by_shutdown(spaced: tuple[_GatedStore, _Clock]) -> None:
    """The database was away for the one write; the same content built again
    inside the spacing window is not "unchanged", because the row never got it."""
    store, clock = spaced

    async def go() -> None:
        ledger = snapshot_store._ledger("unit")
        store.gates[b"doc"] = asyncio.get_running_loop().create_future()
        snapshot_store._offer(ledger, _snap(b"doc"), "doc")
        store.gates[b"doc"].set_exception(ConnectionError("neon asleep"))
        await _settle()
        assert store.landed == []
        store.gates.clear()
        clock.now += 10.0
        snapshot_store._offer(ledger, _snap(b"doc"), "doc")
        await snapshot_store.close_snapshot_store()

    asyncio.run(go())

    assert store.landed == [b"doc"]


# ── a refused request is nobody using the API ─────────────────────────────


def test_a_request_the_origin_lock_refused_does_not_resume_the_schedules(monkeypatch: pytest.MonkeyPatch) -> None:
    """A scanner hitting the API host is answered 403 and must not keep a
    serverless Postgres awake: the middleware "sits innermost" for this."""
    clock = _Clock()
    monkeypatch.setattr(activity, "tracker", activity.ActivityTracker(clock))
    monkeypatch.setattr(settings, "frontend_proxy_token", "unit-frontend-token-0123456789abcdef")
    monkeypatch.setattr(settings, "origin_lock_mode", "enforce")
    client = TestClient(app)  # no lifespan
    clock.now += 900.0

    refused = client.get("/api/agents")

    assert refused.status_code == 403
    assert activity.tracker.seconds_since_last_request() == 900.0


def test_a_request_that_crashes_still_counts_as_use(monkeypatch: pytest.MonkeyPatch) -> None:
    """Noted "on arrival rather than completion"."""
    clock = _Clock()
    monkeypatch.setattr(activity, "tracker", activity.ActivityTracker(clock))
    clock.now += 900.0

    async def broken(_scope: Any, _receive: Any, _send: Any) -> None:
        raise RuntimeError("a bug in the route")

    with pytest.raises(RuntimeError):
        asyncio.run(
            activity.ActivityMiddleware(broken)({"type": "http", "method": "GET", "path": "/api/agents"}, None, None)
        )

    assert activity.tracker.seconds_since_last_request() == 0.0
