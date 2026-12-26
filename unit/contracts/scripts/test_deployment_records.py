"""The committed address books and deployed hashes, checked from first principles.

CI only checks that an address looks like a strkey. These tests check the
checksums, derive the asset contracts' ids from the assets, and hold the escrow
v3 rows to the rules the deploy script states.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import struct

import pytest

PASSPHRASES = {
    "testnet": "Test SDF Network ; September 2015",
    "mainnet": "Public Global Stellar Network ; September 2015",
}
BOOKS = {"testnet": "addresses.json", "mainnet": "addresses.mainnet.json"}
V3_WASM = "orizon_payment_escrow_v3.wasm"


def crc16(data: bytes) -> int:
    crc = 0
    for bit in (byte >> n & 1 for byte in data for n in range(7, -1, -1)):
        crc = (crc << 1 ^ 0x1021 * (crc >> 15 ^ bit)) & 0xFFFF
    return crc


def decode(address: str) -> tuple[int, bytes]:
    raw = base64.b32decode(address)
    assert crc16(raw[:-2]) == struct.unpack("<H", raw[-2:])[0], f"bad checksum: {address}"
    return raw[0], raw[1:-2]


def asset_contract_id(asset_xdr: bytes, network: str) -> bytes:
    """sha256 of HashIDPreimage(ENVELOPE_TYPE_CONTRACT_ID, network, from asset)."""
    network_id = hashlib.sha256(PASSPHRASES[network].encode()).digest()
    return hashlib.sha256(struct.pack(">i", 8) + network_id + struct.pack(">i", 1) + asset_xdr).digest()


@pytest.fixture(params=BOOKS)
def network(request):
    return request.param


@pytest.fixture
def book(contracts, network):
    return json.loads((contracts / BOOKS[network]).read_text())


@pytest.fixture
def testnet(contracts):
    return json.loads((contracts / BOOKS["testnet"]).read_text())


def test_every_address_has_a_valid_checksum(book):
    found = [v for v in book.values() if re.fullmatch(r"[CG][A-Z2-7]{55}", v)]
    assert len(found) >= 6
    for address in found:
        version, body = decode(address)
        assert (version, len(body)) == (2 << 3 if address[0] == "C" else 6 << 3, 32)


def test_the_native_asset_contract_is_the_networks_own(book, network):
    assert decode(book["asset_sac"])[1] == asset_contract_id(struct.pack(">i", 0), network)


def test_the_usdc_contract_is_derived_from_the_recorded_asset(testnet):
    code, issuer = testnet["usdc_asset"].split(":")
    asset = struct.pack(">i4si", 1, code.encode(), 0) + decode(issuer)[1]
    assert decode(testnet["usdc_sac"])[1] == asset_contract_id(asset, "testnet")


def test_escrow_v3_keeps_its_three_roles_on_separate_keys(testnet):
    roles = [testnet[f"payment_escrow_v3_{role}"] for role in ("admin", "settler", "arbiter")]
    assert len(set(roles)) == 3
    assert roles[0] == testnet["admin"]
    assert roles[1] == testnet["payment_escrow_v2_settler"]


def test_no_two_deployments_share_a_contract_id(book):
    ids = [v for v in book.values() if re.fullmatch(r"C[A-Z2-7]{55}", v)]
    assert len(ids) == len(set(ids))


def test_the_hash_file_names_the_instances_the_book_records(contracts, testnet):
    text = (contracts / "deployed-wasm-hashes.txt").read_text()
    assert set(re.findall(r"\bC[A-Z2-7]{55}\b", text)) == {
        testnet[k] for k in ("payment_escrow_v2", "payment_escrow_v3_xlm", "payment_escrow_v3_usdc")
    }


# ── check_wasm_hash_records.py ────────────────────────────────────────


@pytest.fixture
def check(records, tmp_path, monkeypatch, capsys):
    def run(book: dict, hashes: str) -> tuple[int, str]:
        (tmp_path / "addresses.json").write_text(json.dumps(book))
        (tmp_path / "deployed-wasm-hashes.txt").write_text(hashes)
        monkeypatch.chdir(tmp_path)
        code = records.main([])  # as CI calls it: no arguments, from the repo root
        return code, capsys.readouterr().err

    return run


@pytest.mark.parametrize(
    "line",
    [
        f"{'a' * 64} {V3_WASM}",  # one space
        f"{'A' * 64}  {V3_WASM}",
        f"{'a' * 63}  {V3_WASM}",
        f"{'a' * 64}  {V3_WASM} extra",
        f"  {'a' * 64}  {V3_WASM}",
    ],
)
def test_a_line_in_any_other_shape_does_not_count_as_a_record(check, line):
    code, err = check({"payment_escrow_v3_wasm_sha256": "a" * 64}, line + "\n")
    assert code == 1
    assert "line 1 is not" in err
    assert f"has no {V3_WASM} line" in err


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_two_hashes_for_one_wasm_fail_whichever_comes_last(check, order):
    hashes = "".join(f"{c * 64}  {V3_WASM}\n" for c in order)
    code, err = check({"payment_escrow_v3_wasm_sha256": "a" * 64}, hashes)
    assert code == 1
    assert "listed twice" in err


def test_a_null_hash_in_the_book_is_not_a_missing_one(check):
    code, err = check({"payment_escrow_v3_wasm_sha256": None}, "# nothing recorded\n\n")
    assert code == 1
    assert "not a lowercase sha256" in err
