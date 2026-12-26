"""smoke_escrow_v3.sh: its printed line is evidence, so it must survive a bad day.

README: "Each submit prints one JSON line with the transaction hash, its
Stellar Expert link and its ledger; DRY_RUN=yes simulates instead".
"""

from __future__ import annotations

import json
import time

import pytest

ESCROW = "C" + "E" * 55
AUTH_ID, HOLD_ID, TX = "a" * 64, "b" * 64, "c" * 64


@pytest.fixture
def real(contracts):
    return json.loads((contracts / "addresses.json").read_text())


def signed(value) -> dict:
    return {"out": json.dumps(value), "err": f"ℹ️ Signing transaction: {TX}"}


def hold(state=0, release_after=1_000, refunded="0") -> dict:
    return {
        "out": json.dumps(
            {"owner": "OWNER", "amount": "8000000", "release_after": release_after, "state": state, "refunded": refunded}
        )
    }


@pytest.fixture
def box(tmp_path, make_box, real):
    settler, owner, payer, sink = (
        real["payment_escrow_v3_settler"],
        real["admin"],
        real["payment_escrow_v3_arbiter"],
        real["usdc_asset"].split(":")[1],
    )
    book = {
        "network": "testnet",
        "agent_registry": real["agent_registry"],
        "payment_escrow_v3_usdc": ESCROW,
        "payment_escrow_v3_settler": settler,
    }
    views = {
        "token": {"out": f'"{real["usdc_sac"]}"'},
        "settler": {"out": f'"{settler}"'},
        "auth_id_of": {"out": f'"{AUTH_ID}"'},
        "authorization": {"out": '{"max_amount": "10000000", "settled": false, "revoked": false}'},
        "hold": hold(),
        "receipt": {"out": json.dumps({"hold_id": HOLD_ID})},
        "settle": {"out": json.dumps([HOLD_ID])},
    }
    scenario = {
        "keys": {
            "orizon-v3-agent-owner": owner,
            "orizon-usdc-payer": payer,
            "orizon-testnet-settler": settler,
            "orizon-load-sink": sink,
        },
        "sends": True,
        "views": {
            ESCROW: views,
            real["usdc_sac"]: {"balance": {"out": '"10000000"'}},
            real["agent_registry"]: {"owner_of": {"out": f'"{owner}"'}},
        },
        "invokes": {
            ESCROW: {"authorize": signed(AUTH_ID), "settle": signed([HOLD_ID]), "release": signed("8000000")}
        },
        "horizon": {f"/transactions/{TX}": {"ledger": 77, "created_at": "2026-12-24T00:00:00Z"}},
    }
    return make_box(tmp_path, "smoke_escrow_v3.sh", book, scenario)


def line(result) -> dict:
    (only,) = result.stdout.splitlines()
    return json.loads(only)


def test_a_dry_run_settle_sends_nothing_and_claims_no_release_date(box):
    box.scenario["sends"] = False
    result = box.run("settle", "usdc", AUTH_ID, DRY_RUN="yes")
    assert result.returncode == 0, result.stderr
    out = line(result)
    assert (out["dry_run"], out["hold_id"], out["returned"]) == (True, HOLD_ID, "2000000")
    # The hold was never written, so nothing about it can be read back.
    assert not {"tx_hash", "release_after", "release_after_utc"} & set(out)
    assert box.sent() == []


def test_a_transaction_horizon_never_shows_is_still_reported(box):
    box.scenario["horizon"] = {}
    result = box.run("release", "usdc", HOLD_ID)
    assert result.returncode == 0, result.stderr
    out = line(result)
    assert (out["tx_hash"], out["ledger"], out["created_at"]) == (TX, None, "unknown")
    assert sum(c["tool"] == "curl" for c in box.calls()) == 10


def test_a_refused_send_shows_the_error_and_prints_no_evidence(box):
    box.scenario["invokes"][ESCROW]["release"] = {"err": "HostError: Error(Contract, #13)", "code": 1}
    result = box.run("release", "usdc", HOLD_ID)
    assert result.returncode == 1
    assert "Error(Contract, #13)" in result.stderr
    assert "release failed (if it was submitted, see https://stellar.expert/" in result.stderr
    assert result.stdout == ""


def test_a_hold_is_releasable_in_the_second_its_window_closes(box):
    """The contract releases at `now >= release_after`; so must the script."""
    box.scenario["views"][ESCROW]["hold"] = hold(release_after=int(time.time()))
    result = box.run("release", "usdc", HOLD_ID)
    assert result.returncode == 0, result.stderr


def test_authorize_accepts_the_exact_balance_and_expires_in_an_hour(box):
    before = int(time.time())
    first = line(box.run("authorize", "usdc"))
    second = line(box.run("authorize", "usdc"))
    assert before + 3600 <= first["expires_at"] <= time.time() + 3600
    # The id is derived from the nonce: a repeated one would be AlreadyExists.
    assert first["client_nonce"] != second["client_nonce"]


@pytest.mark.parametrize(("state", "name"), [(1, "Disputed"), (2, "Released"), (3, "Resolved")])
def test_show_names_each_later_hold_state(box, state, name):
    box.scenario["views"][ESCROW]["hold"] = hold(state=state)
    result = box.run("show", "usdc", HOLD_ID)
    assert result.returncode == 0, result.stderr
    assert line(result)["state"] == name


@pytest.mark.xfail(strict=True, reason="a failed read after a sent settle loses its transaction hash")
def test_a_settle_whose_hold_cannot_be_read_back_still_prints_its_transaction(box):
    """The settle is on chain and can never be sent again, so its hash must not be lost."""
    del box.scenario["views"][ESCROW]["hold"]
    result = box.run("settle", "usdc", AUTH_ID)
    assert len(box.sent()) == 1
    assert TX in result.stdout + result.stderr


@pytest.mark.xfail(strict=True, reason="an unexpected return from a sent authorize loses its transaction hash")
def test_an_authorize_with_an_unexpected_return_still_prints_its_transaction(box):
    """The money is in custody by then; the script's own rule is to print the line whatever came back."""
    box.scenario["invokes"][ESCROW]["authorize"] = signed("f" * 64)
    result = box.run("authorize", "usdc")
    assert len(box.sent()) == 1
    assert TX in result.stdout + result.stderr
