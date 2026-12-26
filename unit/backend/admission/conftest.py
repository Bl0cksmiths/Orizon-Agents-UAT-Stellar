"""A bound fake agent behind the real address pin, with the admission gate on."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace

import httpx
import pytest
from stellar_sdk import Keypair

AGENT = "agt_unit1"
URL = "https://agent.example/run"


@pytest.fixture
def agent(hermetic_settings, monkeypatch):
    """`agent.post` answers a dispatch; `agent.toml` is the stellar.toml verdict; `agent.probe()` runs the gate."""
    from app.agents.workers import external_http as eh
    from app.services import admission
    from app.services.binding_store import close_binding_store, get_binding_store

    owner = Keypair.random().public_key
    monkeypatch.setattr(hermetic_settings, "admission_enabled", True)
    monkeypatch.setattr(hermetic_settings, "orizon_dispatch_signing_key", Keypair.random().secret)
    monkeypatch.setattr(admission, "PROBE_COOLDOWN_SECONDS", 0.0)

    async def _resolve(_host: str) -> tuple[str, ...]:
        return ("93.184.216.34",)

    monkeypatch.setattr(eh, "resolve_checked_addresses", _resolve)

    async def _owner(_agent_id: str) -> str:
        return owner

    monkeypatch.setattr(admission.external_binding, "resolve_owner", _owner)

    fake = SimpleNamespace(
        id=AGENT,
        url=URL,
        owner=owner,
        toml={"ok": True, "rule": None},
        post=lambda _r: httpx.Response(200, json={"summary": "ok"}),
    )

    async def _toml(_url: str, _owner_id: str) -> dict:
        return dict(fake.toml)

    monkeypatch.setattr(admission.stellar_toml, "verify_owner_listed", _toml)

    async def _answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200)
        answer = fake.post(request)
        return answer if isinstance(answer, httpx.Response) else await answer

    def _pinned() -> httpx.AsyncBaseTransport:
        return eh._PinnedAddressTransport(httpx.MockTransport(_answer))

    async def _probe(trigger: str = "owner"):
        transport = admission.PushProbeTransport(client=httpx.AsyncClient(transport=_pinned()), warmup=_pinned())
        return await admission.run_probe(AGENT, trigger=trigger, transport=transport)

    async def _bind(url: str) -> None:
        """What the bind route does once the owner's signature has verified."""
        await get_binding_store().put(AGENT, url, owner)
        await admission.on_bound(AGENT, url)

    async def _unbind() -> None:
        await get_binding_store().delete(AGENT, owner)
        await admission.on_unbound(AGENT)

    async def _row():
        return await admission.get_admission_store().get(AGENT)

    def _meanwhile(action: Callable) -> None:
        """Run `action` once, while the endpoint is answering its first dispatch."""
        done: list[bool] = []

        async def post(_request: httpx.Request) -> httpx.Response:
            if not done:
                done.append(True)
                await action()
            return httpx.Response(200, json={"summary": "ok"})

        fake.post = post

    fake.probe, fake.bind, fake.unbind, fake.row, fake.meanwhile = _probe, _bind, _unbind, _row, _meanwhile
    asyncio.run(close_binding_store())
    # Loaded before anything is bound, as at boot, so no load runs mid-test.
    asyncio.run(admission.load_mirror())
    asyncio.run(_bind(URL))
    yield fake
    asyncio.run(close_binding_store())
