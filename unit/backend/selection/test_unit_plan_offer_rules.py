"""What a plan says of agents held out, and what the clamp and prompt hold to (S2-23, S2-24)."""

from __future__ import annotations

from types import MappingProxyType

import pytest

from app.agents.orchestrator import PlannedStep, planner_user
from app.config import settings
from app.schemas import Agent
from app.seed import seed_registry
from app.services import plan_notices, selection
from app.services.orchestrator_svc import _clamp, _held_notice, _Shortlist
from app.services.reputation_svc import RepInfo
from app.state import state

FLOOR = 5_500


@pytest.fixture(autouse=True)
def floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "reputation_floor_bps", FLOOR)


def _agent(agent_id: str = "ext_a") -> Agent:
    return Agent(
        id=agent_id, name=f"name of {agent_id}", skills=["copy"], price=0.01, rep=5.0, status="online", runs=0
    )


def _rep(lower: int) -> RepInfo:
    return RepInfo(
        agent_id="ext_a",
        smoothed_bps=7_000,
        lower_bound_bps=lower,
        avg_bps=7_000,
        count=3,
        weight=1,
        disputed=0,
        dispute_rate_bps=0,
        source="onchain",
    )


def _gate(exclusion: str, *, admission: str = "admitted") -> selection.Candidate:
    return selection.Candidate(
        agent_id="ext_a",
        role="copy",
        owner="o",
        admission=admission,
        score_bps=None,
        lower_bound_bps=None,
        smoothed_bps=None,
        metrics=selection.metrics_record(None, selection.prior_components(), verdict="unavailable"),
        eligible=False,
        exclusion=exclusion,  # type: ignore[arg-type]
    )


# ── the notices ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("admission_state", ["registered", "bound", "probing", "demoted"])
def test_a_not_admitted_notice_names_the_state_and_no_number(admission_state: str) -> None:
    notice = plan_notices.not_admitted_exclusion(_agent(), admission_state)

    assert (notice.kind, notice.reason_code) == ("excluded", "not_admitted")
    assert f"admission state is {admission_state}" in notice.reason
    assert (notice.lower_bound_bps, notice.floor_bps) == (None, FLOOR)


def test_an_unread_admission_state_is_a_failed_read_not_a_state() -> None:
    reason = plan_notices.not_admitted_exclusion(_agent(), "unknown").reason

    assert "could not be read" in reason
    assert "unknown" not in reason


def test_not_admitted_notices_are_cut_after_sorting_by_id() -> None:
    cap = plan_notices.UNBOUND_REPORT_CAP
    ids = [f"ext_{i:02d}" for i in range(cap + 3)]

    notices = plan_notices.not_admitted_exclusions([(_agent(i), "bound") for i in reversed(ids)])

    assert [n.agent_id for n in notices] == ids[:cap]


def test_a_failed_reputation_read_never_shows_the_priors_numbers() -> None:
    """The prior clears the floor, so its numbers beside this notice would claim a pass that decided nothing."""
    cached = plan_notices.reputation_unavailable_exclusion(_agent(), last_reading_below_floor=True)
    missing = plan_notices.reputation_unavailable_exclusion(_agent(), last_reading_below_floor=False)

    for notice in (cached, missing):
        assert (notice.kind, notice.reason_code, notice.lower_bound_bps) == ("excluded", "reputation_unavailable", None)
    assert "below the routing floor" in cached.reason
    assert "no recent reading" in missing.reason


@pytest.mark.parametrize(
    ("exclusion", "admission_state", "lower", "code"),
    [
        ("evidence_unavailable", "admitted", FLOOR, "reputation_unavailable"),
        ("below_floor", "admitted", FLOOR, "reputation_unavailable"),
        ("not_admitted", "probing", FLOOR, "not_admitted"),
        ("demoted", "demoted", FLOOR, "not_admitted"),
        # Under the floor on the numbers in hand: the floor's own verdict, whatever else stopped it.
        ("demoted", "demoted", FLOOR - 1, "below_floor"),
        # Routing arithmetic, not a verdict on the agent: nothing is said.
        ("unpriced", "admitted", FLOOR, None),
        ("canary_cap", "canary", FLOOR, None),
    ],
)
def test_the_buyer_is_told_of_verdicts_only(exclusion: str, admission_state: str, lower: int, code: str | None) -> None:
    notice = _held_notice(_agent(), _gate(exclusion, admission=admission_state), _rep(lower))

    assert (notice.reason_code if notice else None) == code


# ── the clamp ──────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("pre_pipeline_routing")
def test_a_canary_agent_listed_in_two_roles_still_has_one_allowance(monkeypatch: pytest.MonkeyPatch) -> None:
    """CANARY_STEPS_PER_PLAN is per agent and plan; a second role does not buy a second step."""
    agents = dict(state.agents)
    state.agents.clear()
    seed_registry()
    monkeypatch.setattr(settings, "canary_steps_per_plan", 1)
    by_role = {"copy": frozenset({"agt_01h8"}), "translate": frozenset({"agt_01h8"})}
    offered = _Shortlist(
        "",
        [],
        frozenset({"agt_01h8"}),
        canary=frozenset({"agt_01h8"}),
        offered_by_role=MappingProxyType(by_role),
    )
    steps = [
        PlannedStep(
            role=role, agent_id="agt_01h8", rationale=f"{role} it", reason="fits", est_eta_seconds=1.0, tier="low"
        )
        for role in ("copy", "translate")
    ]
    try:
        clamped = _clamp(steps, offered, {})
    finally:
        state.agents.clear()
        state.agents.update(agents)

    assert [k.role for k in clamped.kept] == ["copy"]


# ── the planner's user turn ────────────────────────────────────────────────


def test_operator_cards_come_before_the_request_and_the_trusted_ask_stays_last() -> None:
    turn = planner_user("a tagline for my bakery", tier="low", operator_cards="CARDS-BLOCK")

    assert turn.index("CARDS-BLOCK") < turn.index("a tagline for my bakery")
    assert turn.rstrip().endswith("The request's overall complexity is low. Return the plan.")


def test_with_no_operator_cards_the_turn_is_the_request_and_the_ask() -> None:
    with_cards = planner_user("a tagline", tier="low", operator_cards="CARDS-BLOCK")

    assert with_cards == "CARDS-BLOCK\n\n" + planner_user("a tagline", tier="low")
