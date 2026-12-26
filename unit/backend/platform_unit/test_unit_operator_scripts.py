"""The operator scripts of the platform work, at the edges a person hits.

scripts/sign_agent_manifest.py, scripts/check_channel_accounts.py and
scripts/check_contract_drift.py, driven through `main` where possible. HTTP
goes through mock transports, keys are throwaway, files are temporary.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.config import Settings, settings
from app.services import agent_manifest
from scripts import check_channel_accounts, check_contract_drift, sign_agent_manifest
from stellar_sdk import Keypair

OWNER = Keypair.from_raw_ed25519_seed(b"\x06" * 32)
NOW = 1_766_400_000.0


# ── signing a manifest ────────────────────────────────────────────────────


def _sign(
    tmp_path: Path, *extra: str, does: str = "writes headlines", roles: int = 1, answer: httpx.Response | None = None
) -> tuple[int, str, Path]:
    """Run the script on a card; `answer` is what the API says to an upload."""
    text = {"does": does, "reads": does, "hands_on": does, "use_when": does}
    names = ("copy", "ads", "translate")[:roles]
    card = tmp_path / "card.json"
    card.write_text(
        json.dumps({"agent_id": "op_unit_ace", "roles": [{"role": r, **text} for r in names]}), encoding="utf-8"
    )
    target, out = tmp_path / "manifest.json", io.StringIO()
    code = sign_agent_manifest.main(
        ["--secret-env", "OWNER_SECRET", "--in", str(card), "--out", str(target), *extra],
        environ={"OWNER_SECRET": OWNER.secret},
        transport=httpx.MockTransport(lambda _request: answer or httpx.Response(500)),
        clock=lambda: NOW,
        stream=out,
    )
    return code, out.getvalue(), target


def test_the_longest_window_the_script_offers_is_one_the_api_takes(tmp_path: Path) -> None:
    code, _, target = _sign(tmp_path, "--days", "180")

    assert code == sign_agent_manifest.EXIT_OK
    doc = json.loads(target.read_bytes())
    assert doc["expires_at"] - doc["issued_at"] == agent_manifest.MAX_VALIDITY_SECONDS


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(502, text="<html>Bad gateway</html>"),
        httpx.Response(403, json=["not", "the", "envelope"]),
        httpx.Response(307, headers={"location": "https://elsewhere.example/"}),
    ],
    ids=["html-502", "odd-json", "redirect"],
)
def test_an_upload_answered_by_something_else_is_a_failed_upload(tmp_path: Path, answer: httpx.Response) -> None:
    """A proxy's own page or a redirect is not the API storing anything."""
    code, printed, target = _sign(tmp_path, "--upload", answer=answer)

    assert code == sign_agent_manifest.EXIT_UPLOAD_FAILED
    assert f"HTTP {answer.status_code} -" in printed
    assert target.exists()


@pytest.mark.xfail(
    strict=True,
    raises=json.JSONDecodeError,
    reason="Orizon-Agents-BE-Stellar#144: a 200 that is not the API's JSON crashes the signing script instead of exiting 3",
)
def test_a_200_page_that_is_not_the_api_is_a_failed_upload(tmp_path: Path) -> None:
    """ "3 signed, but the upload failed": uploads go through the website,
    which can answer 200 with a page of its own."""
    code, _, _ = _sign(tmp_path, "--upload", answer=httpx.Response(200, text="<!doctype html><title>Orizon</title>"))

    assert code == sign_agent_manifest.EXIT_UPLOAD_FAILED


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Orizon-Agents-BE-Stellar#145: the signing script never applies the API's 8 KiB limit, so it signs what the API refuses",
)
def test_a_manifest_over_the_api_size_limit_is_refused_before_signing(tmp_path: Path) -> None:
    """Three full cards of four-byte characters keep every per-field rule and
    still pass 8 KiB. "A card the API would refuse" is exit 2."""
    code, _, target = _sign(tmp_path, does="\U0001f600" * agent_manifest.MAX_FIELD_CHARS, roles=3)

    if target.exists():
        assert target.stat().st_size <= agent_manifest.MAX_MANIFEST_BYTES
    assert code == sign_agent_manifest.EXIT_REFUSED


@pytest.mark.xfail(
    strict=True,
    raises=UnicodeEncodeError,
    reason="Orizon-Agents-BE-Stellar#142: a lone surrogate in a card crashes the signing script instead of being refused",
)
def test_a_card_with_a_lone_surrogate_is_refused_by_the_script(tmp_path: Path) -> None:
    assert _sign(tmp_path, does="odd \ud800 text")[0] == sign_agent_manifest.EXIT_REFUSED


# ── checking the channel accounts ─────────────────────────────────────────

CHANNEL = Keypair.from_raw_ed25519_seed(b"\x15" * 32)
OTHER = Keypair.from_raw_ed25519_seed(b"\x16" * 32)
REGISTER = {
    CHANNEL.public_key: "channel account 1",
    OTHER.public_key: "channel account 2",
}


def _account(public_key: str, *balances: dict[str, str]) -> dict[str, Any]:
    return {
        "sequence": "1",
        "signers": [{"key": public_key, "weight": 1}],
        "balances": list(balances),
    }


def _native(amount: str) -> dict[str, str]:
    return {"asset_type": "native", "balance": amount}


def _failures(account: dict[str, Any] | None, *, status: int = 200, reserved: dict[str, str] | None = None) -> dict:
    """{check name: detail} for every check that failed on CHANNEL."""
    checks = check_channel_accounts.check_account(
        CHANNEL.public_key, account, register=REGISTER, reserved=reserved or {}, horizon_status=status
    )
    return {c.name: c.detail for c in checks if not c.ok}


def test_the_reserve_is_at_least_one_xlm() -> None:
    key = CHANNEL.public_key

    assert _failures(_account(key, _native("1.0000000"))) == {}
    assert list(_failures(_account(key, _native("0.9999999")))) == ["balance"]


def test_another_assets_balance_is_not_the_reserve() -> None:
    usdc = {"asset_type": "credit_alphanum4", "asset_code": "USDC", "balance": "500.0000000"}

    assert _failures(_account(CHANNEL.public_key, usdc)) == {"balance": "no native balance"}


def test_an_unhealthy_horizon_is_not_reported_as_a_missing_account() -> None:
    """The two need different fixes: create the account, or ask again."""
    assert _failures(None, status=404) == {"exists": "not on the ledger"}
    assert _failures(None, status=503) == {"exists": "Horizon answered 503"}


def test_a_channel_registered_as_the_arbiter_is_not_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "orizon_dispatch_signing_key", OTHER.secret)
    reserved = check_channel_accounts.reserved_keys({CHANNEL.public_key: "channel account, escrow Arbiter"})

    assert reserved[CHANNEL.public_key] == "the arbiter"
    assert reserved[OTHER.public_key] == "the ORIZON_DISPATCH_SIGNING_KEY account"
    assert "separate" in _failures(_account(CHANNEL.public_key, _native("5")), reserved=reserved)


def _check(monkeypatch: pytest.MonkeyPatch, handler: Any, *pubs: str) -> int:
    monkeypatch.setattr(check_channel_accounts, "load_register", lambda: dict(REGISTER))
    argv = [part for pub in pubs for part in ("--pub", pub)]
    return check_channel_accounts.main(argv, client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_one_unreachable_account_fails_the_run_and_the_rest_are_still_checked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def horizon(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(CHANNEL.public_key):
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json=_account(OTHER.public_key, _native("5")))

    assert _check(monkeypatch, horizon, CHANNEL.public_key, OTHER.public_key) == 1

    printed = capsys.readouterr().out
    assert "Horizon unreachable (ConnectError)" in printed
    assert "[PASS] balance: 5 XLM" in printed
    assert "VERDICT: FAIL" in printed


# ── contract drift ────────────────────────────────────────────────────────

TESTNET = {name: f"C{n}TEST" for n, name in enumerate(check_contract_drift.CONTRACTS_BY_NETWORK["testnet"])}
MAINNET = {name: f"C{n}MAIN" for n, name in enumerate(check_contract_drift.CONTRACTS_BY_NETWORK["mainnet"])}


def test_every_env_name_the_check_compares_is_one_the_app_reads() -> None:
    """The check guards the app's own settings. A setting renamed in one place
    only would leave it comparing a line nothing reads."""
    unread = {env for env in check_contract_drift.ENV_KEY.values() if env.lower() not in Settings.model_fields}

    assert unread == set()


def test_a_testnet_book_without_v2_does_not_fall_back_to_v1() -> None:
    """v1 is kept "as history": it must never stand in for the live escrow."""
    book = {"network": "testnet", **TESTNET}  # `payment_escrow` is v1, no `payment_escrow_v2`

    ids = check_contract_drift.parse_canonical(json.dumps(book), "addresses.json")["testnet"]

    assert "payment_escrow" not in ids
    assert ids["payment_escrow_v3_xlm"] == TESTNET["payment_escrow_v3_xlm"]


def test_the_two_v3_escrows_swapped_is_two_drifts() -> None:
    """Both ids exist and both are escrows, so nothing else would notice that
    XLM jobs settle on the USDC contract."""
    xlm, usdc = "payment_escrow_v3_xlm", "payment_escrow_v3_usdc"
    swapped = {**TESTNET, xlm: TESTNET[usdc], usdc: TESTNET[xlm]}

    report = check_contract_drift.compare(
        {
            "canonical": {"testnet": TESTNET, "mainnet": MAINNET},
            ".env.example": {"testnet": swapped, "mainnet": MAINNET},
        }
    )

    assert not report.ok
    assert [(d.network, d.contract) for d in report.drifts] == [("testnet", xlm), ("testnet", usdc)]


@pytest.mark.parametrize("drifted", [False, True], ids=["agree", "drift"])
def test_the_exit_code_says_agreement_or_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], drifted: bool
) -> None:
    """CI reads only the exit code: 0 agrees, 1 drift."""
    env = {**TESTNET, "usdc_sac": "CSTALE"} if drifted else TESTNET
    monkeypatch.setattr(check_contract_drift, "find_contracts_dir", lambda _candidates: tmp_path)
    monkeypatch.setattr(
        check_contract_drift,
        "load_sources",
        lambda _root, _contracts: {
            "canonical": {"testnet": TESTNET, "mainnet": MAINNET},
            ".env.example": {"testnet": env, "mainnet": MAINNET},
        },
    )

    assert check_contract_drift.main([str(tmp_path)]) == (1 if drifted else 0)
    printed = capsys.readouterr().out
    assert ("testnet usdc_sac: " in printed and "CSTALE" in printed) is drifted
