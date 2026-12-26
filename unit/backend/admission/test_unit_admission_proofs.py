"""The owner's proof that starts a probe: one agent, one purpose, its own budget."""

from __future__ import annotations

import base64

import pytest
from stellar_sdk import Keypair

from app.services import external_binding as eb

OWNER = Keypair.random()


def _sign(message: str) -> str:
    return base64.b64encode(OWNER.sign(message.encode())).decode()


@pytest.fixture(autouse=True)
def empty_table():
    eb._challenges.clear()
    yield
    eb._challenges.clear()


def test_a_probe_proof_is_for_one_agent():
    nonce, _ = eb.issue_admission_challenge("agt_a")
    eb._challenges[("agt_b", eb.ADMISSION_SUBJECT)] = eb._challenges[("agt_a", eb.ADMISSION_SUBJECT)]
    signature = _sign(eb.admission_message("agt_a", nonce))

    assert not eb.verify_admission_challenge("agt_b", OWNER.public_key, signature)
    assert eb.verify_admission_challenge("agt_a", OWNER.public_key, signature)


def test_a_probe_proof_can_neither_bind_nor_unbind_even_with_the_same_nonce():
    url = "https://agent.example/run"
    nonce, expires = eb.issue_admission_challenge("agt_a")
    eb._challenges[("agt_a", url)] = (nonce, expires)
    eb._challenges[("agt_a", eb.UNBIND_SUBJECT)] = (nonce, expires)
    signature = _sign(eb.admission_message("agt_a", nonce))

    assert not eb.verify_challenge("agt_a", url, OWNER.public_key, signature)
    assert not eb.verify_unbind_challenge("agt_a", OWNER.public_key, signature)


def test_an_expired_probe_challenge_is_refused(monkeypatch):
    nonce, expires = eb.issue_admission_challenge("agt_a")
    monkeypatch.setattr(eb.time, "time", lambda: expires + 1)

    assert not eb.verify_admission_challenge("agt_a", OWNER.public_key, _sign(eb.admission_message("agt_a", nonce)))


def test_a_full_admission_budget_refuses_only_admission_and_evicts_nobody():
    budget = eb.CHALLENGE_BUDGETS["admission"]
    for n in range(budget):
        eb.issue_admission_challenge(f"agt_{n}")
    held = dict(eb._challenges)

    with pytest.raises(eb.ChallengeBudgetExhausted):
        eb.issue_admission_challenge("agt_one_more")

    assert dict(eb._challenges) == held
    eb.issue_challenge("agt_a", "https://agent.example/run")
    eb.issue_unbind_challenge("agt_a")


def test_a_full_bind_budget_leaves_admission_open():
    for n in range(eb.CHALLENGE_BUDGETS["bind"]):
        eb.issue_challenge(f"agt_{n}", "https://agent.example/run")

    eb.issue_admission_challenge("agt_a")
