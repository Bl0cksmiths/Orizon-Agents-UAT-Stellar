"""Channel accounts under cancellation, failure and refusal (S2-22, app/stellar/channels.py).

The rules come from the module's own text: a channel is leased from the build
until its poll ends, a transaction that landed OR failed consumed its sequence
number, a refusal that is not about sequence or occupancy is never retried, and
single mode never quarantines. Nothing here builds a real pool from secrets in
the environment or reaches a network.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from app.config import settings
from app.stellar import channels
from app.stellar import client as sc
from stellar_sdk import Keypair, StrKey
from stellar_sdk import xdr as stellar_xdr
from stellar_sdk.exceptions import AccountNotFoundException
from stellar_sdk.soroban_rpc import SendTransactionStatus

Code = stellar_xdr.TransactionResultCode
CONTRACT = StrKey.encode_contract(b"\x07" * 32)


def _keypair(n: int) -> Keypair:
    return Keypair.from_raw_ed25519_seed(bytes([n]) * 32)


def _pool(size: int) -> channels.ChannelPool:
    return channels.ChannelPool([channels.Channel(_keypair(20 + n)) for n in range(size)], fee_bump=True)


def _soon(seconds: float = 5.0) -> float:
    return time.monotonic() + seconds


async def _until(condition: Any) -> None:
    """Let other tasks run until `condition()` holds; the wait_for around each test bounds it."""
    while not condition():
        await asyncio.sleep(0.001)


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, timeout=10))


# ── leases ────────────────────────────────────────────────────────────────


def test_a_waiter_that_gives_up_does_not_take_the_channel_with_it() -> None:
    """Two callers wait for one channel; the first is cancelled. The channel
    must go to the second, and the pool must forget the one that left."""
    pool = _pool(1)
    served: list[str] = []

    async def wants(name: str) -> None:
        async with pool.lease(_soon()):
            served.append(name)

    async def go() -> None:
        async with pool.lease(_soon()):
            leaver = asyncio.create_task(wants("leaver"))
            await _until(lambda: len(pool._waiters) == 1)
            stayer = asyncio.create_task(wants("stayer"))
            await _until(lambda: len(pool._waiters) == 2)
            leaver.cancel()
            await asyncio.gather(leaver, return_exceptions=True)
            assert len(pool._waiters) == 1
        await stayer

    _run(go())

    assert served == ["stayer"]
    assert pool.channels[0].state == "free"
    assert pool._waiters == set()


def test_an_error_inside_a_lease_still_gives_the_channel_back() -> None:
    pool = _pool(1)

    async def go() -> None:
        with pytest.raises(RuntimeError, match="a bug in the caller"):
            async with pool.lease(_soon()):
                raise RuntimeError("a bug in the caller")
        async with pool.lease(_soon(0.0)) as again:
            assert again is pool.channels[0]

    _run(go())


def test_a_channel_disabled_while_leased_is_not_freed_by_the_lease_ending(monkeypatch: pytest.MonkeyPatch) -> None:
    """The boot check runs beside the first submits. An account it finds
    missing stays out "until the next boot", even when it was on lease then."""
    pool = _pool(2)
    missing = pool.channels[0]
    monkeypatch.setattr(channels, "get_pool", lambda: pool)

    def load(public_key: str) -> None:
        if public_key == missing.public_key:
            raise AccountNotFoundException(public_key)

    monkeypatch.setattr(channels, "_load_account", load)

    async def go() -> list[channels.Channel]:
        async with pool.lease(_soon()) as leased:
            assert leased is missing
            await channels.verify_on_ledger()
        after = []
        for _ in range(3):
            async with pool.lease(_soon()) as ch:
                after.append(ch)
        return after

    after = _run(go())

    assert missing.state == "disabled"
    assert after == [pool.channels[1]] * 3


@pytest.mark.parametrize("failed", [False, True], ids=["sent", "raised"])
def test_single_mode_frees_its_slot_once_an_abandoned_send_returns(failed: bool) -> None:
    """Single mode "never quarantines": the slot is held only while the
    cancelled caller's thread still runs, then the next submit goes at once."""
    pool = channels.ChannelPool([channels.Channel(None)], fee_bump=False)
    slot = pool.channels[0]

    async def go() -> None:
        send: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        async with pool.lease(_soon()):
            pool.hold_until_done(slot, send)

        async def next_submit() -> None:
            async with pool.lease(_soon()):
                pass

        waiting = asyncio.create_task(next_submit())
        await _until(lambda: len(pool._waiters) == 1)
        assert not waiting.done()  # the abandoned send may still be sending
        if failed:
            send.set_exception(ConnectionError("send lost"))
        else:
            send.set_result("hash")
        await waiting

    _run(go())

    assert slot.state == "free"


# ── what a transaction's outcome does to its channel ──────────────────────


class _Sent:
    def __init__(self, status: SendTransactionStatus, xdr: str | None = None) -> None:
        self.status, self.hash, self.error_result_xdr = status, "outer", xdr


class _Rpc:
    """Just enough of the RPC for `send_on_channel`; the envelope is a stub."""

    def __init__(self, answer: _Sent) -> None:
        self.answer = answer
        self.sends = 0
        self.loads = 0

    def load_account(self, _public_key: str) -> Any:
        self.loads += 1
        return type("Acct", (), {"sequence": 100})()

    def send_transaction(self, _envelope: Any) -> _Sent:
        self.sends += 1
        return self.answer


class _Envelope:
    def hash_hex(self) -> str:
        return "outer"


@pytest.fixture
def submit(monkeypatch: pytest.MonkeyPatch) -> Any:
    """`submit(answer)` arms the RPC and a one-channel pool: returns (rpc, pool)."""
    monkeypatch.setattr(settings, "stellar_signing_key", _keypair(1).secret)
    sc._signer_keypair.cache_clear()

    def arm(answer: _Sent) -> tuple[_Rpc, channels.ChannelPool]:
        rpc, pool = _Rpc(answer), _pool(1)
        monkeypatch.setattr(sc, "_server", lambda *, submit=False: rpc)
        monkeypatch.setattr(sc, "_prepare_or_contract_error", lambda _server, tx: tx)
        monkeypatch.setattr(channels, "_fee_bumped", lambda *_a: _Envelope())
        monkeypatch.setattr(channels, "get_pool", lambda: pool)
        return rpc, pool

    yield arm
    sc._signer_keypair.cache_clear()


def test_a_transaction_that_failed_on_the_ledger_consumed_its_sequence(
    submit: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILED is a final answer: the number is used up ("landed or failed")
    and nothing can still land, so the channel is free at once, no re-read."""
    rpc, pool = submit(_Sent(SendTransactionStatus.PENDING))

    async def failed(tx_hash: str, _finalize: Any) -> dict[str, Any]:
        return {"hash": tx_hash, "status": "FAILED"}

    monkeypatch.setattr(sc, "_poll_final", failed)

    async def go() -> list[str]:
        return [(await channels.invoke(CONTRACT, "f", []))["status"] for _ in range(2)]

    assert _run(go()) == ["FAILED", "FAILED"]
    ch = pool.channels[0]
    assert ch.state == "free"
    assert ch.next_seq == 103  # ledger 100: 101 and 102 were used
    assert rpc.loads == 1


def _inner_failed(code: Code) -> str:
    pair = stellar_xdr.InnerTransactionResultPair(
        transaction_hash=stellar_xdr.Hash(b"\x00" * 32),
        result=stellar_xdr.InnerTransactionResult(
            fee_charged=stellar_xdr.Int64(100),
            result=stellar_xdr.InnerTransactionResultResult(code=code),
            ext=stellar_xdr.InnerTransactionResultExt(0),
        ),
    )
    return stellar_xdr.TransactionResult(
        fee_charged=stellar_xdr.Int64(200),
        result=stellar_xdr.TransactionResultResult(code=Code.txFEE_BUMP_INNER_FAILED, inner_result_pair=pair),
        ext=stellar_xdr.TransactionResultExt(0),
    ).to_xdr()


@pytest.mark.parametrize("code", [Code.txTOO_LATE, Code.txBAD_AUTH, Code.txINSUFFICIENT_BALANCE])
def test_an_inner_failure_of_another_kind_is_final(submit: Any, code: Code) -> None:
    """Only bad-sequence and occupied answers earn another attempt. Any other
    inner code is refused once, and the channel is usable again at once."""
    rpc, pool = submit(_Sent(SendTransactionStatus.ERROR, _inner_failed(code)))

    async def go() -> None:
        with pytest.raises(sc.NotSubmittedError):
            await channels.invoke(CONTRACT, "f", [])

    _run(go())

    assert rpc.sends == 1
    assert pool.switches == 0
    assert (pool.channels[0].state, pool.channels[0].resyncs) == ("free", 0)


def test_try_again_later_is_occupied_whatever_result_comes_with_it() -> None:
    """The status alone decides: it "carries no result", so one that does
    must not turn a busy network into a sequence resync."""
    status = SendTransactionStatus.TRY_AGAIN_LATER

    assert channels._refusal(status, None) == "occupied"
    assert channels._refusal(status, _inner_failed(Code.txBAD_SEQ)) == "occupied"
