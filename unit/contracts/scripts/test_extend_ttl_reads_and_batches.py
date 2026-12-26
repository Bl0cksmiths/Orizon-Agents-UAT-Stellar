"""extend_ttl.py: paging, batching, thresholds and failure paths the product suite leaves out."""

from __future__ import annotations

import base64
import io
import json
import struct
import subprocess
import sys
import urllib.error
from types import SimpleNamespace

import pytest

SEQ, CLOSE = 1_000_000, 1_700_000_000
WASM = b"\xaa" * 32


def cid(ttl, seed: int) -> str:
    return ttl.strkey(2 << 3, bytes([seed]) * 32)


def sym(ttl, text: str) -> str:
    body = text.encode()
    return base64.b64encode(
        struct.pack(">iI", ttl.SCV_SYMBOL, len(body)) + body + b"\0" * (-len(body) % 4)
    ).decode()


def instance(ttl, contract: str, wasm: bytes | None) -> str:
    raw = struct.pack(">iii", ttl.LEDGER_ENTRY_CONTRACT_DATA, 0, ttl.SC_ADDRESS_CONTRACT)
    raw += ttl.contract_id_bytes(contract)
    raw += struct.pack(
        ">iiii", ttl.SCV_LEDGER_KEY_CONTRACT_INSTANCE, 1, ttl.SCV_CONTRACT_INSTANCE, 0 if wasm else 1
    )
    return base64.b64encode(raw + (wasm or b"")).decode()


def options(**changes) -> SimpleNamespace:
    base = {"source": "keeper", "rpc_url": "http://rpc", "renew_below_days": 150.0, "extend_to": 3_000_000}
    return SimpleNamespace(**(base | {"restore_archived": False} | changes))


def data(ttl, contract: str, i: int, live: int | None):
    return ttl.Entry("escrow", contract, "data", f"L{i}", key_xdr=f"K{i}", live_until=live)


# ── which entries need a transaction ──────────────────────────────────


def test_only_entries_strictly_under_the_threshold_are_extended(ttl):
    """"an entry is only extended while it has less than --renew-below-days left"."""
    c, limit = cid(ttl, 1), 10 * ttl.DAY_IN_LEDGERS
    left = {0: limit, 1: limit - 1, 2: 0, 3: -1}
    entries = [data(ttl, c, i, SEQ + n) for i, n in left.items()] + [data(ttl, c, 4, None)]
    restore, extend = ttl.commands(entries, SEQ, options(renew_below_days=10), ttl.NETWORKS["testnet"])

    assert restore == []
    (cmd,) = extend
    # Exactly at the threshold: left alone. Expiring this very ledger: still live.
    # Already archived or not found: an extend would fail, so neither is sent.
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "--key-xdr"] == ["K1", "K2"]


def test_more_than_a_batch_of_keys_is_split_and_none_is_lost(ttl):
    """A transaction carries at most BATCH keys, and never two contracts' keys."""
    a, b = cid(ttl, 1), cid(ttl, 2)
    entries = [data(ttl, a, i, SEQ) for i in range(2 * ttl.BATCH + 1)] + [data(ttl, b, 999, SEQ)]
    _, extend = ttl.commands(entries, SEQ, options(), ttl.NETWORKS["testnet"])

    sent = [(c[c.index("--id") + 1], [c[i + 1] for i, x in enumerate(c) if x == "--key-xdr"]) for c in extend]
    assert [(contract, len(keys)) for contract, keys in sent] == [(a, ttl.BATCH), (a, ttl.BATCH), (a, 1), (b, 1)]
    assert [k for _, keys in sent for k in keys] == [e.key_xdr for e in entries]


def test_restored_entries_are_extended_too_and_healthy_ones_are_not(ttl):
    c = cid(ttl, 1)
    healthy = SEQ + 170 * ttl.DAY_IN_LEDGERS
    entries = [
        ttl.Entry("escrow", c, "instance", "I", live_until=SEQ - 1),
        ttl.Entry("escrow", c, "wasm", "W", wasm_hash="ab" * 32, live_until=SEQ - 1),
        data(ttl, c, 1, healthy),
    ]
    restore, extend = ttl.commands(entries, SEQ, options(restore_archived=True), ttl.NETWORKS["mainnet"])

    assert [cmd[:5] for cmd in restore] == [
        ["stellar", "contract", "restore", "--id", c],
        ["stellar", "contract", "restore", "--wasm-hash", "ab" * 32],
    ]
    assert [cmd[2] for cmd in extend] == ["extend", "extend"]
    assert all("K1" not in cmd for cmd in restore + extend)
    assert all(cmd[-1] == ttl.MAINNET_NETWORK_ID for cmd in restore + extend)


# ── a run against a chain that answers ────────────────────────────────


@pytest.fixture
def chain(ttl, monkeypatch, tmp_path):
    """One contract whose instance and wasm run low; extends take effect."""
    contract = cid(ttl, 1)
    live = {
        ttl.data_ledger_key(contract, ttl.INSTANCE_KEY_XDR): SEQ + 5,
        ttl.code_ledger_key(WASM): SEQ + 5,
    }
    xdr = instance(ttl, contract, WASM)
    chain = SimpleNamespace(live=live, sent=[], exit_code=0, contract=contract)

    class Rpc:
        def __init__(self, url):
            pass

        def latest(self):
            return SEQ, CLOSE

        def entries(self, keys):
            return {k: {"xdr": xdr, "liveUntilLedgerSeq": live[k]} for k in keys if k in live}

    def run(cmd, **kwargs):
        chain.sent.append(cmd)
        if chain.exit_code:
            return subprocess.CompletedProcess(cmd, chain.exit_code, "", "tx failed: insufficient balance\n")
        key = ttl.code_ledger_key(bytes.fromhex(cmd[cmd.index("--wasm-hash") + 1])) if "--wasm-hash" in cmd else (
            ttl.data_ledger_key(contract, ttl.INSTANCE_KEY_XDR)
        )
        live[key] = SEQ + int(cmd[cmd.index("--ledgers-to-extend") + 1])
        return subprocess.CompletedProcess(cmd, 0, "ok", "")

    book = tmp_path / "book.json"
    book.write_text(json.dumps({"network": "testnet", "escrow": contract}))
    monkeypatch.setattr(ttl, "Rpc", Rpc)
    monkeypatch.setattr(ttl.subprocess, "run", run)

    def main(*argv):
        monkeypatch.setattr(sys, "argv", ["extend_ttl.py", "--book", str(book), "--no-discover", *argv])
        ttl.main()

    chain.main = main
    return chain


def test_a_second_apply_straight_after_the_first_sends_nothing(chain, capsys):
    """The documented re-run guarantee, with the script's own defaults."""
    chain.main("--apply", "--source", "keeper")
    assert len(chain.sent) == 2
    chain.main("--apply", "--source", "keeper")
    assert len(chain.sent) == 2
    assert "0 extend tx, 0 restore tx" in capsys.readouterr().out


def test_a_failed_transaction_stops_the_run(chain, capsys):
    chain.exit_code = 1
    with pytest.raises(SystemExit, match=r"command failed \(1\)"):
        chain.main("--apply", "--source", "keeper")
    out = capsys.readouterr()
    assert len(chain.sent) == 1
    assert "insufficient balance" in out.err
    assert "live-until after" not in out.out


def test_quiet_prints_only_what_needs_action(chain, ttl, capsys):
    chain.live[ttl.code_ledger_key(WASM)] = SEQ + 170 * ttl.DAY_IN_LEDGERS
    chain.main("--quiet")
    report = capsys.readouterr().out.split("Dry run.")[0]
    assert "instance" in report
    assert "wasm" not in report
    assert "2 entries; 1 extend tx" in report


# ── contract ids ──────────────────────────────────────────────────────


@pytest.mark.parametrize("damage", ["typo", "account", "short"])
def test_a_damaged_contract_id_is_refused_not_looked_up(ttl, damage):
    good = cid(ttl, 7)
    bad = {
        "typo": good[:20] + ("A" if good[20] != "A" else "B") + good[21:],
        "account": ttl.strkey(6 << 3, bytes([7]) * 32),
        "short": good[:-8],
    }[damage]
    assert ttl.contract_id_bytes(good) == bytes([7]) * 32
    with pytest.raises(ValueError):
        ttl.data_ledger_key(bad, ttl.INSTANCE_KEY_XDR)


def test_an_entry_that_is_not_an_instance_yields_no_wasm_hash(ttl):
    raw = bytearray(base64.b64decode(instance(ttl, cid(ttl, 1), WASM)))
    raw[47] = 15  # the key is a symbol, not the instance key
    with pytest.raises(ValueError, match="not a contract instance"):
        ttl.wasm_hash_of(base64.b64encode(bytes(raw)).decode())


# ── the stellar.expert index ──────────────────────────────────────────


def test_discovery_follows_every_page_and_keeps_persistent_keys(ttl, monkeypatch):
    contract = cid(ttl, 1)
    instance_key = base64.b64encode(ttl.INSTANCE_KEY_XDR).decode()
    first = [{"key": sym(ttl, f"k{i}"), "durability": "persistent"} for i in range(198)]
    first += [
        {"key": instance_key, "durability": "persistent"},
        {"key": sym(ttl, "temp"), "durability": "temporary"},
    ]
    pages = [
        {"_embedded": {"records": first}, "_links": {"next": {"href": "/explorer/public/next?cursor=2"}}},
        {"_embedded": {"records": [{"key": sym(ttl, "last"), "durability": "persistent"}, {"key": "x"}]}},
    ]
    asked = []
    monkeypatch.setattr(ttl, "http_json", lambda url: (asked.append(url), pages[len(asked) - 1])[1])

    keys = ttl.discover_keys("public", contract)

    assert keys == [sym(ttl, f"k{i}") for i in range(198)] + [sym(ttl, "last")]
    assert contract in asked[0] and "/public/" in asked[0]
    assert asked[1:] == ["https://api.stellar.expert/explorer/public/next?cursor=2"]


# ── RPC ───────────────────────────────────────────────────────────────


def test_ledger_entries_are_asked_for_200_at_a_time(ttl, monkeypatch):
    asked = []

    def reply(url, body):
        keys = body["params"]["keys"]
        asked.append(len(keys))
        # RPC sends null, not [], when it knows none of the keys.
        return {"result": {"entries": [{"key": k} for k in keys] if len(asked) != 2 else None}}

    monkeypatch.setattr(ttl, "http_json", reply)
    found = ttl.Rpc("http://rpc").entries([f"k{i}" for i in range(401)])
    assert asked == [200, 200, 1]
    assert set(found) == {f"k{i}" for i in [*range(200), 400]}


def test_an_rpc_error_stops_the_run(ttl, monkeypatch):
    monkeypatch.setattr(ttl, "http_json", lambda url, body: {"error": {"code": -32602, "message": "bad key"}})
    with pytest.raises(SystemExit, match="RPC getLedgerEntries.*bad key"):
        ttl.Rpc("http://rpc").entries(["k"])


@pytest.mark.parametrize(("failures", "recovers"), [(4, True), (5, False)])
def test_a_flaky_endpoint_is_tried_five_times(ttl, monkeypatch, failures, recovers):
    calls, waits = [], []

    def urlopen(request, timeout):
        calls.append(request.full_url)
        if len(calls) <= failures:
            raise urllib.error.URLError("reset")
        return io.BytesIO(b'{"ok": 1}')

    monkeypatch.setattr(ttl.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ttl.time, "sleep", waits.append)
    if recovers:
        assert ttl.http_json("http://rpc") == {"ok": 1}
    else:
        with pytest.raises(SystemExit, match="http://rpc.*reset"):
            ttl.http_json("http://rpc")
    assert len(calls) == 5
    assert waits == sorted(waits) and len(waits) == 4
