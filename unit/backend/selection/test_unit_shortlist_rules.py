"""Selection's gates, shortlist and verdict cache, held to ADR 0018's rules in combination (S2-13)."""

from __future__ import annotations

import random
from collections import Counter
from datetime import UTC, date, datetime

import pytest

from app.config import settings
from app.schemas import Agent
from app.services import selection
from app.services.admission import AdmissionRecord
from app.services.reputation_svc import RepInfo

NOW = datetime(2027, 1, 8, 12, tzinfo=UTC).timestamp()
DAY = date(2027, 1, 8)
HOUR = 3_600.0
OUTSIDE = "ext_a"


def _agent(agent_id: str = OUTSIDE, *, price: float = 0.01) -> Agent:
    return Agent(
        id=agent_id,
        name=agent_id,
        skills=["copy"],
        price=price,
        rep=0.0,
        status="online",
        runs=0,
        owner="G" + "B" * 55,
        source="onchain",
    )


def _rep(agent_id: str = OUTSIDE, *, lower: int = 6_400, degraded: bool = False) -> RepInfo:
    return RepInfo(
        agent_id=agent_id,
        smoothed_bps=7_400,
        lower_bound_bps=lower,
        avg_bps=0,
        count=0,
        weight=0,
        disputed=0,
        dispute_rate_bps=0,
        source="prior" if degraded else "onchain",
        degraded=degraded,
    )


# ── the gates ──────────────────────────────────────────────────────────────

# Each case fails its own gate AND gates that come after it, so a reordering
# changes the reason an operator is given.
GATES = [
    ("routing_off", dict(mode="off", price=-1.0, state="demoted", dead=True, degraded=True)),
    ("unpriced", dict(price=-1.0, state="demoted", dead=True, degraded=True)),
    ("demoted", dict(state="demoted", dead=True, degraded=True)),
    ("not_admitted", dict(state="probing", dead=True, degraded=True)),
    ("canary_cap", dict(state="canary", spent=True, dead=True, degraded=True)),
    ("unreachable", dict(dead=True, degraded=True)),
    ("evidence_unavailable", dict(degraded=True)),
    ("below_floor", dict(lower=1_000)),
]


@pytest.mark.parametrize(("expected", "faults"), GATES, ids=[g[0] for g in GATES])
def test_the_first_gate_that_holds_is_the_reason(
    monkeypatch: pytest.MonkeyPatch, expected: str, faults: dict
) -> None:
    monkeypatch.setattr(settings, "routing_mode", faults.get("mode", "admitted"))
    monkeypatch.setattr(settings, "admission_enabled", True)
    row = AdmissionRecord(
        agent_id=OUTSIDE,
        state=faults.get("state", "admitted"),
        since=NOW - HOUR,
        canary_steps_today=settings.canary_steps_per_day if faults.get("spent") else 0,
        canary_day=DAY,
    )
    inputs = selection.SelectionInputs(
        admission={OUTSIDE: row}, unreachable=frozenset({OUTSIDE}) if faults.get("dead") else frozenset()
    )
    rep = _rep(lower=faults.get("lower", 6_400), degraded=faults.get("degraded", False))

    by_role = selection.score_all(
        [_agent(price=faults.get("price", 0.01))], {OUTSIDE: rep}, inputs, now=NOW, day=DAY
    )

    (candidate,) = by_role["copy"]
    assert (candidate.exclusion, candidate.eligible) == (expected, False)


# ── the shortlist, over many random pools ──────────────────────────────────


def _pool(rng: random.Random) -> list[selection.Candidate]:
    """Up to 30 candidates, with score ties, few owners, some canaries and some a gate stopped."""
    metrics = selection.metrics_record(None, selection.prior_components(), verdict="fresh")
    pool = []
    for i in range(rng.randint(0, 30)):
        gated = rng.random() < 0.2
        pool.append(
            selection.Candidate(
                agent_id=f"ext_{i:02d}",
                role="copy",
                owner=rng.choice("ABCDEF"),
                admission=rng.choice(["canary", "admitted"]),
                score_bps=rng.choice([5_000, 6_000, 7_000]),
                lower_bound_bps=6_000,
                smoothed_bps=rng.choice([7_000, 7_500]),
                metrics=metrics,
                eligible=not gated,
                exclusion="below_floor" if gated else None,
            )
        )
    return pool


@pytest.mark.parametrize("seed", range(40))
def test_a_shortlist_keeps_its_rules_whatever_the_pool(seed: int) -> None:
    rng = random.Random(seed)
    pool = _pool(rng)
    n, slots, share = 6, 2, 0.34  # 0.34 of six places: two an owner

    def run(candidates: list[selection.Candidate]) -> selection.RoleShortlist:
        return selection.shortlist(
            "copy", candidates, n=n, exploration_slots=slots, owner_share_cap=share, day=DAY
        )

    result = run(pool)
    measured = [c for c in result.shortlisted if not c.exploration]
    trials = [c for c in result.shortlisted if c.exploration]
    everyone = [*result.shortlisted, *result.excluded]

    # Nobody is lost, invented or listed twice.
    assert sorted(c.agent_id for c in everyone) == sorted(c.agent_id for c in pool)
    # The result depends on the set, never on its order.
    assert run(rng.sample(pool, len(pool))) == result

    # Every candidate that passed the gates has one rank, best first.
    passed = sorted((c for c in pool if c.eligible), key=lambda c: (-c.score_bps, -c.smoothed_bps, c.agent_id))
    assert {c.agent_id: c.rank for c in everyone if c.rank is not None} == {
        c.agent_id: i for i, c in enumerate(passed, 1)
    }
    assert [c.rank for c in measured] == sorted(c.rank for c in measured)

    # The places, and one owner's share of them, trials included.
    assert len(measured) <= n and len(trials) <= slots
    assert max(Counter(c.owner for c in result.shortlisted).values(), default=0) <= 2
    assert all(c.admission == "canary" for c in trials)

    for c in result.excluded:
        if c.exclusion == "owner_cap":
            # Its owner already held its share, with better agents.
            assert sum(m.owner == c.owner and m.rank < c.rank for m in measured) == 2
            assert not c.eligible
        elif c.exclusion == "not_shortlisted":
            assert len(measured) == n and c.eligible
        else:
            assert (c.exclusion, c.rank) == ("below_floor", None)


# ── the verdict cache ──────────────────────────────────────────────────────


def _judge(rep: RepInfo, *, at: float) -> selection.Candidate:
    return selection.score_all([_agent(rep.agent_id)], {rep.agent_id: rep}, now=at, day=DAY)["copy"][0]


@pytest.fixture
def routing_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "routing_mode", "admitted")


def test_serving_a_cached_verdict_does_not_extend_its_day(routing_on: None) -> None:
    """24 h runs from the real read: an outage longer than that ends with no evidence, however often it was asked."""
    _judge(_rep(), at=NOW)
    assert _judge(_rep(degraded=True), at=NOW + 20 * HOUR).metrics.verdict == "cached"

    late = _judge(_rep(degraded=True), at=NOW + 25 * HOUR)

    assert (late.exclusion, late.score_bps) == ("evidence_unavailable", None)


def test_a_new_read_replaces_the_cached_verdict_and_starts_a_new_day(routing_on: None) -> None:
    _judge(_rep(lower=6_400), at=NOW)
    _judge(_rep(lower=5_900), at=NOW + 20 * HOUR)

    later = _judge(_rep(degraded=True), at=NOW + 40 * HOUR)

    assert (later.metrics.verdict, later.lower_bound_bps) == ("cached", 5_900)


def test_the_bound_evicts_the_verdict_read_longest_ago(routing_on: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(selection, "VERDICT_CACHE_MAX", 2)
    for i, agent_id in enumerate(["ext_a", "ext_b", "ext_a", "ext_c"]):
        _judge(_rep(agent_id), at=NOW + i)

    kept = {a for a in ("ext_a", "ext_b", "ext_c") if selection.cached_verdict(a, now=NOW + 10) is not None}

    assert kept == {"ext_a", "ext_c"}
