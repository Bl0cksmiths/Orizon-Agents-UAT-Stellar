"""The refund reconcile sweep at its edges (app/services/refund_reconcile.py).

The rule under all of these: money is recorded or a claim released only on
evidence, and everything else is left for a human. The dispute store is a
small fake, so each test states exactly what the record says; the chain
answers with envelopes built here and never signed or sent.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from typing import Any

import pytest
from app.services import refund_reconcile, refund_svc
from app.services.dispute_store import DisputeRecord, RefundClaim
from app.services.refund_reconcile import HISTORY_MARGIN_SECONDS, MIN_CLAIM_AGE_SECONDS, reconcile_claim
from app.stellar import client as sc
from stellar_sdk import Account, Keypair, Network, StrKey, TransactionBuilder, scval

SETTLER = Keypair.from_raw_ed25519_seed(b"\x01" * 32).public_key
PAYER = Keypair.from_raw_ed25519_seed(b"\x02" * 32).public_key
SAC = StrKey.encode_contract(b"\x09" * 32)
CLAIMED_AT = 1_700_000_000.0


def _refund(stroops: int) -> tuple[str, str]:
    """(hash, envelope XDR) of a refund of `stroops` from the settler to the payer."""
    tx = (
        TransactionBuilder(Account(SETTLER, 1), Network.TESTNET_NETWORK_PASSPHRASE, base_fee=100)
        .append_invoke_contract_function_op(
            contract_id=SAC,
            function_name="transfer",
            parameters=[scval.to_address(SETTLER), scval.to_address(PAYER), scval.to_int128(stroops)],
        )
        .set_timeout(30)
        .build()
    )
    return tx.hash_hex(), tx.to_xdr()


def _dispute(dispute_id: str = "dsp_unit", **fields: Any) -> DisputeRecord:
    base = DisputeRecord(
        id=dispute_id,
        job_id_hex="ab" * 16,
        task_id="task_unit",
        step_index=0,
        agent_id="agt_unit",
        payer=PAYER,
        reason="empty",
        status="crediting",
        charged_usdc=1.5,
        creditable_usdc=1.5,
        opened_at=CLAIMED_AT - 60,
        refund_tx="tx_unit",
        updated_at=CLAIMED_AT + 10,
        inflight_usdc=0.05,
    )
    return dataclasses.replace(base, **fields)


def _answer(tx_hash: str, status: str, *, envelope: str | None = None, oldest: int | None = None) -> Any:
    """The chain's word on `tx_hash`, from a ledger long past any validity window."""
    return sc.LedgerTransaction(
        tx_hash=tx_hash,
        status=status,
        latest_ledger=5_000_000,
        latest_ledger_close_time=int(CLAIMED_AT) + 86_400,
        oldest_ledger=4_000_000,
        oldest_ledger_close_time=int(CLAIMED_AT) - 86_400 if oldest is None else oldest,
        ledger=None,
        envelope_xdr=envelope,
    )


class _Store:
    """The record as the sweep sees it. Every write is kept, in order."""

    def __init__(self, *disputes: DisputeRecord) -> None:
        self.disputes = {d.id: d for d in disputes}
        self.claims = tuple(RefundClaim(d.id, CLAIMED_AT) for d in disputes)
        self.writes: list[tuple[str, str]] = []
        # Set, a write finds this record in the dispute's place, and is refused.
        self.moved_to: DisputeRecord | None = None

    async def get_dispute(self, dispute_id: str) -> DisputeRecord | None:
        return self.disputes.get(dispute_id)

    async def list_refund_claims(self) -> tuple[RefundClaim, ...]:
        return self.claims

    async def append_status(self, dispute_id: str, status: str, **fields: Any) -> DisputeRecord | None:
        if self.moved_to is not None:
            self.disputes[dispute_id] = self.moved_to
            return None
        assert (fields["expected_status"], fields["expected_refund_tx"]) == ("crediting", fields["refund_tx"])
        self.writes.append((dispute_id, status))
        written = dataclasses.replace(
            self.disputes[dispute_id], status=status, credited_usdc=fields["credited_usdc"]
        )
        self.disputes[dispute_id] = written
        return written

    async def release_refund_claim(self, dispute_id: str, *, expected_refund_tx: str) -> DisputeRecord | None:
        assert expected_refund_tx == self.disputes[dispute_id].refund_tx
        self.writes.append((dispute_id, "released"))
        return dataclasses.replace(self.disputes[dispute_id], status="upheld", refund_tx=None)


@pytest.fixture
def arm(monkeypatch: pytest.MonkeyPatch) -> Any:
    """`arm(store, answers)`: the store and the chain the sweep reads."""

    def armed(store: _Store, answers: dict[str, Any]) -> _Store:
        monkeypatch.setattr(refund_reconcile, "get_dispute_store", lambda: store)
        monkeypatch.setattr(sc, "get_transaction", lambda tx_hash: answers[tx_hash])
        monkeypatch.setattr(sc, "network_passphrase", lambda: Network.TESTNET_NETWORK_PASSPHRASE)
        return store

    return armed


@pytest.fixture
def can_pay(monkeypatch: pytest.MonkeyPatch) -> None:
    """A deployment configured for refunds, for tests of a whole pass."""
    monkeypatch.setattr(refund_svc, "config_gap", lambda: None)
    monkeypatch.setattr(sc, "signer_public_key", lambda: SETTLER)
    monkeypatch.setattr(sc, "contract_ids", lambda: sc.ContractIds("", "", "", "", SAC))
    monkeypatch.setattr(refund_reconcile, "_last", None)


def _decide(claim_id: str = "dsp_unit", *, age: float = 3_600.0) -> refund_reconcile.Decision:
    claim = RefundClaim(claim_id, CLAIMED_AT)
    return asyncio.run(reconcile_claim(claim, now=CLAIMED_AT + age, settler=SETTLER, asset_sac=SAC))


# ── when NOT_FOUND is evidence ────────────────────────────────────────────


@pytest.mark.parametrize(
    ("before_claim", "action"),
    [(HISTORY_MARGIN_SECONDS, "expired_released"), (HISTORY_MARGIN_SECONDS - 1, "history_gap")],
)
def test_the_rpc_history_must_start_a_full_margin_before_the_claim(arm: Any, before_claim: int, action: str) -> None:
    """ "At least this long before the claim was taken": one second less and
    NOT_FOUND may mean "forgotten", so the claim is not released."""
    store = arm(
        _Store(_dispute()), {"tx_unit": _answer("tx_unit", "NOT_FOUND", oldest=int(CLAIMED_AT) - before_claim)}
    )

    assert _decide().action == action
    assert store.writes == ([("dsp_unit", "released")] if action == "expired_released" else [])


def test_a_record_that_does_not_date_the_submission_is_never_released(arm: Any) -> None:
    store = arm(_Store(_dispute(updated_at=None)), {"tx_unit": _answer("tx_unit", "NOT_FOUND")})

    assert _decide().action == "no_expiry_bound"
    assert store.writes == []


def test_a_claim_is_looked_at_from_the_second_it_is_old_enough(arm: Any) -> None:
    arm(_Store(_dispute()), {"tx_unit": _answer("tx_unit", "NOT_FOUND")})

    assert _decide(age=MIN_CLAIM_AGE_SECONDS - 0.5).action == "young"
    assert _decide(age=MIN_CLAIM_AGE_SECONDS).action == "expired_released"


def test_a_claim_over_a_dispute_that_cannot_be_read_is_left_for_a_human(arm: Any) -> None:
    store = arm(_Store(), {})

    assert _decide("dsp_gone").action == "missing"
    assert store.writes == []


# ── what a SUCCESS records ────────────────────────────────────────────────


def test_a_record_with_no_amount_is_credited_with_what_the_chain_moved(arm: Any) -> None:
    """Rows from before the sweep carry no in-flight amount. The credit is
    read "off the transaction, never off an estimate" (1.5 here)."""
    tx_hash, envelope = _refund(1_234_567)
    store = arm(
        _Store(_dispute(refund_tx=tx_hash, inflight_usdc=None)),
        {tx_hash: _answer(tx_hash, "SUCCESS", envelope=envelope)},
    )

    assert _decide().action == "credited"
    assert store.disputes["dsp_unit"].credited_usdc == pytest.approx(0.1234567, abs=1e-12)


@pytest.mark.parametrize("status", ["SUCCESS", "FAILED"])
def test_a_transfer_of_nothing_is_not_a_refund(arm: Any, status: str) -> None:
    tx_hash, envelope = _refund(0)
    store = arm(
        _Store(_dispute(refund_tx=tx_hash, inflight_usdc=None)),
        {tx_hash: _answer(tx_hash, status, envelope=envelope)},
    )

    assert _decide().action == "not_this_refund"
    assert store.writes == []


@pytest.mark.parametrize("envelope", [None, "", "not-xdr"])
def test_a_success_with_no_readable_envelope_credits_nothing(arm: Any, envelope: str | None) -> None:
    store = arm(_Store(_dispute()), {"tx_unit": _answer("tx_unit", "SUCCESS", envelope=envelope)})

    assert _decide().action == "not_this_refund"
    assert store.writes == []


def test_a_credit_the_record_no_longer_takes_is_raised_at_critical(
    arm: Any, can_pay: None, caplog: pytest.LogCaptureFixture
) -> None:
    """CRITICAL "when money may have landed on a record that no longer says
    so": the transfer landed while the dispute moved on to another one."""
    tx_hash, envelope = _refund(500_000)
    store = arm(_Store(_dispute(refund_tx=tx_hash)), {tx_hash: _answer(tx_hash, "SUCCESS", envelope=envelope)})
    store.moved_to = _dispute(refund_tx="tx_another")

    with caplog.at_level(logging.INFO, logger=refund_reconcile.__name__):
        report = asyncio.run(refund_reconcile.sweep_once())

    assert report.outcomes == {"lost_race": 1}
    assert store.writes == []
    [line] = [r for r in caplog.records if r.levelno == logging.CRITICAL]
    assert "dispute=dsp_unit" in line.getMessage()
    assert tx_hash in line.getMessage()


# ── a pass as a whole ─────────────────────────────────────────────────────


def test_one_claim_that_breaks_does_not_stop_the_ones_behind_it(
    arm: Any, can_pay: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tx_hash, envelope = _refund(500_000)
    store = arm(
        _Store(_dispute("dsp_bad"), _dispute("dsp_good", refund_tx=tx_hash)),
        {tx_hash: _answer(tx_hash, "SUCCESS", envelope=envelope)},
    )
    read = store.get_dispute

    async def breaks_once(dispute_id: str) -> DisputeRecord | None:
        if dispute_id == "dsp_bad":
            raise ValueError("a row that does not decode")
        return await read(dispute_id)

    monkeypatch.setattr(store, "get_dispute", breaks_once)

    report = asyncio.run(refund_reconcile.sweep_once())

    assert report.outcomes == {"credited": 1, "error": 1}
    assert store.writes == [("dsp_good", "credited")]


def test_a_pass_that_cannot_read_the_queue_says_so_without_the_drivers_text(
    arm: Any, can_pay: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`last_skipped` is on /readiness, which anyone can read."""
    store = arm(_Store(), {})

    async def down() -> tuple[RefundClaim, ...]:
        raise ConnectionError("ep-secret-host.example.invalid refused")

    monkeypatch.setattr(store, "list_refund_claims", down)

    report = asyncio.run(refund_reconcile.sweep_once())

    assert report.failed is True
    assert report.skipped == "ConnectionError"
    assert refund_reconcile.status()["last_skipped"] == "ConnectionError"


def test_starting_twice_runs_one_sweep_and_stopping_forgets_its_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    loops: list[int] = []

    async def loop() -> None:
        loops.append(1)
        await asyncio.sleep(3_600)

    monkeypatch.setattr(refund_reconcile, "_loop", loop)
    monkeypatch.setattr(refund_reconcile, "_task", None)
    monkeypatch.setattr(refund_reconcile, "_due", None)
    monkeypatch.setattr(refund_reconcile.settings, "refund_reconcile_enabled", True)
    monkeypatch.setattr(refund_reconcile.settings, "dispute_refunds_enabled", True)

    async def go() -> None:
        assert refund_reconcile.start() is True
        assert refund_reconcile.start() is True
        await asyncio.sleep(0)
        refund_reconcile.claim_taken(now=time.time())
        assert refund_reconcile._due is not None
        await refund_reconcile.stop()

    asyncio.run(go())

    assert loops == [1]
    assert refund_reconcile._due is None
    assert refund_reconcile.status()["running"] is False
