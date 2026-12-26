"""A probe records the agent's failure whatever bytes the agent sends.

`run_probe`: "An agent's own failure never raises: it is a recorded probe with
`ok` false." ADR 0018: only a lost stellar.toml proof demotes at once; any
other failure demotes on the third in a row.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.agents.workers import external_http as eh
from app.services import admission, stellar_toml


def _escapes(error: type[Exception]) -> pytest.MarkDecorator:
    return pytest.mark.xfail(
        strict=True, raises=error, reason=f"Orizon-Agents-BE-Stellar#140: an unreadable reply escapes as {error.__name__}"
    )


# Past CPython's 4,300-digit limit, `int()` raises a plain ValueError.
HUGE_INT = b'{"summary": "ok", "n": ' + b"9" * 5_000 + b"}"
NOT_JSON = [
    pytest.param(b'{"summary": "ok"', id="cut off"),
    pytest.param(b"\xff\xfe\x00", id="not text"),
    pytest.param(b"[" * 200_000, id="nested too deep"),
    pytest.param(
        HUGE_INT,
        id="an integer too long to read",
        marks=_escapes(ValueError),
    ),
]


@pytest.mark.parametrize("body", NOT_JSON)
def test_a_reply_that_cannot_be_read_is_a_recorded_failure(agent, body):
    agent.post = lambda _r: httpx.Response(200, content=body)

    record, state = asyncio.run(agent.probe())

    assert (record.ok, state) == (False, "bound")
    assert record.checks["envelope"]["rule"] == "not_json"
    assert asyncio.run(agent.row()).last_probe_ok is False


@pytest.mark.parametrize("body", NOT_JSON)
def test_a_paid_reply_that_cannot_be_read_is_an_invalid_response(body):
    """`invalid_response` is what counts toward a demotion; an unclassified error does not."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=body)))
    worker = eh.ExternalHttpWorker("agt_unit1", "external.unit", "https://agent.example/run", client=client)

    with pytest.raises(eh.ExternalDispatchError) as refused:
        asyncio.run(worker.run("build", "because"))

    assert (refused.value.rule, refused.value.inner_rule) == ("invalid_response", "not_json")


@pytest.mark.parametrize("echo", [123, "", ["x"], {"id": "x"}, True])
def test_an_echo_that_is_not_our_dispatch_id_fails_the_envelope(agent, echo):
    agent.post = lambda _r: httpx.Response(200, json={"summary": "ok", "dispatch_id": echo})

    record, _state = asyncio.run(agent.probe())

    assert record.checks["envelope"]["rule"] == "dispatch_id_mismatch"
    assert record.ok is False


@pytest.mark.xfail(
    strict=True, reason="Orizon-Agents-BE-Stellar#141: a probe cut off before its toml check demotes as stellar_toml_lost"
)
def test_a_probe_cut_off_by_the_total_deadline_is_one_strike_not_a_lost_toml(agent, monkeypatch):
    async def slow(_url, _owner):
        await asyncio.sleep(30)

    async def scenario():
        await agent.probe()
        monkeypatch.setattr(admission, "PROBE_TOTAL_SECONDS", 1.0)
        monkeypatch.setattr(admission.stellar_toml, "verify_owner_listed", slow)
        return await agent.probe("reprobe")

    record, state = asyncio.run(scenario())

    assert record.checks["meta"]["rule"] == "probe_deadline"
    assert record.checks["signed_probe"]["ok"] is True  # what it learned before the cut is kept
    assert state == "canary"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"ACCOUNTS = [", id="cut off"),
        pytest.param(b"A = " + b"9" * 5_000, id="an integer too long to read", marks=_escapes(ValueError)),
        pytest.param(b"A = " + b"[" * 50_000, id="nested too deep", marks=_escapes(RecursionError)),
    ],
)
def test_a_stellar_toml_that_cannot_be_read_is_toml_invalid(monkeypatch, body):
    """`verify_owner_listed` never raises for a domain's failure."""

    async def _resolve(_host):
        return ("93.184.216.34",)

    monkeypatch.setattr(eh, "resolve_checked_addresses", _resolve)
    monkeypatch.setattr(
        stellar_toml, "_inner_transport", lambda: httpx.MockTransport(lambda _r: httpx.Response(200, content=body))
    )

    checked = asyncio.run(stellar_toml.verify_owner_listed("https://agent.example/run", "GOWNER"))

    assert checked == {"ok": False, "rule": "toml_invalid"}
