"""deploy_escrow_v3.sh: CLI failures, role clashes, redeploys and window limits.

The product suite covers the happy deploys and the refused inputs. These cover
what an operator meets when a step of a real deploy goes wrong.
"""

from __future__ import annotations

import hashlib
import json

import pytest

WASM = b"\0asm unit"
SHA = hashlib.sha256(WASM).hexdigest()
NEW_ID = "C" + "B" * 55
OLD_ID = "C" + "D" * 55


@pytest.fixture
def book(contracts):
    """The committed testnet book as it was before escrow v3."""
    real = json.loads((contracts / "addresses.json").read_text())
    return {k: v for k, v in real.items() if "_v3_" not in k and not k.startswith("usdc_")}


@pytest.fixture
def real(contracts):
    return json.loads((contracts / "addresses.json").read_text())


@pytest.fixture
def scenario(real):
    roles = {role: real[f"payment_escrow_v3_{role}"] for role in ("admin", "settler", "arbiter")}
    views = {role: {"out": f'"{address}"'} for role, address in roles.items()}
    views |= {"version": {"out": "3"}, "window_secs": {"out": "86400"}, "token": {"out": f'"{real["asset_sac"]}"'}}
    return {
        "keys": {
            "admin": roles["admin"],
            "orizon-testnet-settler": roles["settler"],
            "orizon-arbiter": roles["arbiter"],
        },
        "sac": {"native": real["asset_sac"], real["usdc_asset"]: real["usdc_sac"]},
        "wasm": WASM.hex(),
        "code_on_chain": False,
        "sends": True,
        "views": {NEW_ID: views, real["usdc_sac"]: {"name": {"out": f'"{real["usdc_asset"]}"'}}},
        "upload_tx": "1" * 64,
        "deploy_tx": "2" * 64,
        "deploy_id": NEW_ID,
    }


@pytest.fixture
def box(tmp_path, make_box, book, scenario):
    return make_box(tmp_path, "deploy_escrow_v3.sh", book, scenario)


def deploy(box, asset="xlm", **env):
    return box.run(ASSET=asset, EXPECTED_SHA256=SHA, **env)


def verbs(box) -> list[str]:
    return [" ".join(argv[:2]) for argv in box.sent()]


def test_a_failed_upload_shows_the_cli_error_and_never_deploys(box, book):
    box.fail("contract upload", "error: TxInsufficientBalance")
    result = deploy(box)
    assert result.returncode == 1
    assert "TxInsufficientBalance" in result.stderr
    assert "upload failed" in result.stderr
    assert verbs(box) == []
    assert box.book() == book


def test_a_failed_deploy_shows_the_cli_error_and_records_nothing(box, book):
    box.fail("contract deploy", "error: transaction submission timeout")
    result = deploy(box)
    assert result.returncode == 1
    assert "transaction submission timeout" in result.stderr
    assert "deploy failed" in result.stderr
    assert verbs(box) == ["contract upload"]
    assert box.book() == book


def test_an_instance_that_cannot_be_read_back_is_named_but_not_recorded(box, book):
    """It exists on chain by then, so the operator needs its id."""
    del box.scenario["views"][NEW_ID]["settler"]
    result = deploy(box)
    assert result.returncode == 1
    assert "settler() did not simulate" in result.stderr
    assert f"instance {NEW_ID} is not recorded" in result.stderr
    assert box.book() == book


def test_code_on_chain_that_is_not_the_expected_wasm_is_uploaded_again(box):
    """Only a fetched wasm with the expected hash lets the upload be skipped."""
    box.scenario |= {"code_on_chain": True, "deployed_wasm": b"other".hex()}
    result = deploy(box, PREFLIGHT="yes")
    assert result.returncode == 0, result.stderr
    assert "simulating the upload" in result.stdout
    assert box.sent() == []


def test_an_unlogged_transaction_hash_points_to_the_account(box, book):
    box.scenario |= {"upload_tx": "", "deploy_tx": "short"}
    result = deploy(box)
    assert result.returncode == 0, result.stderr
    assert result.stdout.count(f"not in the CLI log, see https://stellar.expert/explorer/testnet/account/{book['admin']}") == 2


def test_redeploy_replaces_only_the_named_instance(tmp_path, make_box, book, scenario, real):
    before = book | {
        "payment_escrow_v3_settler": real["payment_escrow_v3_settler"],
        "payment_escrow_v3_arbiter": real["payment_escrow_v3_arbiter"],
        "payment_escrow_v3_admin": real["payment_escrow_v3_admin"],
        "payment_escrow_v3_window_secs": "86400",
        "payment_escrow_v3_wasm_sha256": SHA,
        "payment_escrow_v3_xlm": OLD_ID,
        "payment_escrow_v3_usdc": "C" + "E" * 55,
    }
    box = make_box(tmp_path, "deploy_escrow_v3.sh", before, scenario)
    result = deploy(box, REDEPLOY="yes")
    assert result.returncode == 0, result.stderr
    assert box.book() == before | {"payment_escrow_v3_xlm": NEW_ID}
    assert list(box.book()) == list(before)


@pytest.mark.parametrize(
    ("identity", "book_key", "same_as", "message"),
    [
        ("orizon-testnet-settler", "payment_escrow_v2_settler", "arbiter", "the arbiter must not be the settler"),
        ("admin", "admin", "arbiter", "the arbiter must not be the admin"),
        ("orizon-testnet-settler", "payment_escrow_v2_settler", "admin", "the settler must not be the admin"),
    ],
)
def test_one_key_never_holds_two_roles_even_if_the_book_says_so(
    tmp_path, make_box, book, scenario, real, identity, book_key, same_as, message
):
    shared = real[f"payment_escrow_v3_{same_as}"]
    scenario["keys"][identity] = shared
    box = make_box(tmp_path, "deploy_escrow_v3.sh", book | {book_key: shared}, scenario)
    result = deploy(box)
    assert result.returncode == 1
    assert message in result.stderr
    assert box.sent() == []


@pytest.mark.parametrize("window", ["1", "2592000"])
def test_the_shortest_and_longest_windows_reach_the_constructor(box, window):
    result = deploy(box, PREFLIGHT="yes", WINDOW_SECS=window)
    assert result.returncode == 0, result.stderr
    (built,) = [c["argv"] for c in box.calls() if c["argv"][:2] == ["contract", "deploy"]]
    assert built[-2:] == ["--window_secs", window]


@pytest.mark.parametrize("window", ["086400", "-1", "9" * 30])
def test_a_window_the_contract_would_misread_or_refuse_is_stopped(box, window):
    result = deploy(box, WINDOW_SECS=window)
    assert result.returncode == 1
    assert "WINDOW_SECS must be 1 to 2592000" in result.stderr
    assert box.sent() == []


def test_a_usdc_contract_that_does_not_answer_stops_the_deploy(box, real):
    """What a testnet reset looks like: the derived id is right, nothing is there."""
    del box.scenario["views"][real["usdc_sac"]]
    result = deploy(box, "usdc")
    assert result.returncode == 1
    assert "did not answer name()" in result.stderr
    assert box.sent() == []
