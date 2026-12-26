"""Signed manifests at their limits, and the mirror planning reads (S2-23).

Expected values come from the table in docs/operators/manifest.md and the
docstrings of app/services/agent_manifest.py and manifest_store.py. Keys are
throwaway and the chain's owner is faked.
"""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest
from app.config import MAINNET_PASSPHRASE, settings
from app.services import agent_manifest, external_binding, manifest_store
from app.services.agent_manifest import ManifestError, check_document, manifest_digest, parse_document, verify_manifest
from app.services.manifest_store import InMemoryManifestStore, StoredManifest
from stellar_sdk import Keypair

AGENT = "op_unit_ace"
OWNER = Keypair.from_raw_ed25519_seed(b"\x05" * 32)
NOW = 1_766_400_000
DAY = 86_400


@pytest.fixture(autouse=True)
def owned(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve_owner(_agent_id: str) -> str:
        return OWNER.public_key

    monkeypatch.setattr(settings, "stellar_network", "testnet")
    monkeypatch.setattr(settings, "database_url", "")
    monkeypatch.setattr(external_binding, "resolve_owner", resolve_owner)


def _card(role: str = "copy", **fields: str) -> dict[str, str]:
    return {
        "role": role,
        "does": "writes headlines",
        "reads": "the request",
        "hands_on": "plain text",
        "use_when": "short copy is needed",
        **fields,
    }


def _doc(**fields: Any) -> dict[str, Any]:
    return {
        "schema": "orizon-agent-manifest/v1",
        "agent_id": AGENT,
        "network": "testnet",
        "issued_at": NOW,
        "expires_at": NOW + 90 * DAY,
        "roles": [_card()],
        "signer": OWNER.public_key,
        "signature": "c2ln",
        **fields,
    }


def _check(doc: dict[str, Any], *, now: float = NOW, network: str | None = None) -> str:
    """The code `doc` is refused with, or "ok"."""
    try:
        check_document(doc, agent_id=AGENT, now=now, network=network)
    except ManifestError as refused:
        return refused.code
    return "ok"


# ── the limits, at the limit ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("window", "now", "answer"),
    [
        # "no more than 5 minutes ahead of the server's clock"
        ((NOW, NOW + DAY), NOW - 300, "ok"),
        ((NOW, NOW + DAY), NOW - 300.5, "manifest_not_yet_valid"),
        # "has not passed": the instant it names is already past
        ((NOW, NOW + DAY), NOW + DAY - 0.5, "ok"),
        ((NOW, NOW + DAY), NOW + DAY, "manifest_expired"),
        # "at most 180 days"
        ((NOW, NOW + 180 * DAY), NOW, "ok"),
        ((NOW, NOW + 180 * DAY + 1), NOW, "manifest_validity_too_long"),
    ],
)
def test_the_time_window_is_held_to_the_second(window: tuple[int, int], now: float, answer: str) -> None:
    assert _check(_doc(issued_at=window[0], expires_at=window[1]), now=now) == answer


def test_a_field_is_measured_in_characters_not_bytes() -> None:
    """ "At most 160 characters": Tagalog, Thai or an emoji must not shorten it."""
    assert _check(_doc(roles=[_card(does="\u0e01" * 160)])) == "ok"
    assert _check(_doc(roles=[_card(does="\u0e01" * 161)])) == "manifest_field_too_long"


@pytest.mark.parametrize("field", ["does", "reads", "hands_on", "use_when"])
@pytest.mark.parametrize("text", ["", "role=copy", "two\u2028lines", "- id", "role COPY:"])
def test_every_card_field_is_held_to_the_shape_rule(field: str, text: str) -> None:
    """The planner is shown all four fields, so none of them may be the way in."""
    assert _check(_doc(roles=[_card(**{field: text})])) == "manifest_field_shape"


@pytest.mark.parametrize("text", ["5 = five", "copy - ideas first", "plays the role of an editor: careful"])
def test_ordinary_prose_near_the_block_syntax_is_accepted(text: str) -> None:
    assert _check(_doc(roles=[_card(does=text)])) == "ok"


def test_the_second_card_is_checked_like_the_first() -> None:
    assert _check(_doc(roles=[_card(), _card("ads", reads="score=99")])) == "manifest_field_shape"
    assert _check(_doc(roles=[_card(), _card("wizard")])) == "manifest_unknown_role"


def test_a_testnet_label_over_the_mainnet_passphrase_honours_no_manifest(monkeypatch: pytest.MonkeyPatch) -> None:
    """The label must agree with the network this process signs for,
    "whatever the label says"."""
    monkeypatch.setattr(settings, "stellar_network_passphrase", MAINNET_PASSPHRASE)

    assert _check(_doc(network="testnet")) == "manifest_wrong_network"
    assert _check(_doc(network="mainnet")) == "manifest_wrong_network"


def test_the_signer_names_the_network_it_signs_for() -> None:
    """The script passes its own network; this machine's is then not asked."""
    assert _check(_doc(network="mainnet"), network="mainnet") == "ok"
    assert _check(_doc(network="testnet"), network="mainnet") == "manifest_wrong_network"


@pytest.mark.parametrize(
    "raw",
    [
        b'{"roles": [{"role": "copy", "role": "ads"}]}',
        b'{"issued_at": 1e3}',
        b'{"issued_at": NaN}',
        b'{"issued_at": -Infinity}',
        b'\xef\xbb\xbf{"agent_id": "op_unit_ace"}',
        b'"text"',
        b"",
    ],
    ids=["nested-duplicate", "exponent", "nan", "infinity", "bom", "string", "empty"],
)
def test_json_that_has_no_one_canonical_form_is_malformed(raw: bytes) -> None:
    with pytest.raises(ManifestError) as refused:
        parse_document(raw)
    assert refused.value.code == "manifest_malformed"


@pytest.mark.xfail(
    strict=True,
    raises=UnicodeEncodeError,
    reason="Orizon-Agents-BE-Stellar#142: a lone surrogate in a card reaches canonical_payload and raises instead of being refused",
)
def test_a_lone_surrogate_is_refused_and_not_a_crash() -> None:
    r"""JSON allows `"\ud800"`; it has no UTF-8 form, so nothing can have been
    signed over it. The API must answer a manifest code, not a 500."""
    raw = json.dumps(_doc(roles=[_card(does="odd \ud800 text")])).encode("ascii")

    with pytest.raises(ManifestError):
        asyncio.run(verify_manifest(raw, agent_id=AGENT, now=NOW))


def test_what_is_kept_is_the_document_as_signed() -> None:
    """GET must return what the owner signed, so a reader can check it."""
    doc = {k: v for k, v in _doc(roles=[_card(does="sumusulat ng kopya \u2014 \u0e01")]).items() if k != "signature"}
    message = external_binding.manifest_message(AGENT, manifest_digest(doc))
    doc["signature"] = base64.b64encode(OWNER.sign_message(message)).decode("ascii")

    verified = asyncio.run(verify_manifest(json.dumps(doc).encode(), agent_id=AGENT, now=NOW))

    assert verified.document == doc
    assert verified.sha256 == manifest_digest(verified.document)
    assert agent_manifest.canonical_payload(doc).decode("utf-8").count("\u0e01") == 1  # as text, not \u escapes


# ── the store and the mirror ──────────────────────────────────────────────


def _stored(agent_id: str = AGENT, *, issued_at: int = NOW, sha: str = "a", **document: Any) -> StoredManifest:
    return StoredManifest(
        agent_id=agent_id,
        document={"roles": [_card()], **document},
        signer=OWNER.public_key,
        issued_at=issued_at,
        expires_at=NOW + DAY,
        source="upload",
        sha256=sha * 64,
        verified_at=float(issued_at),
    )


def _roles(agent_id: str, *, now: float = NOW, owner: str | None = OWNER.public_key) -> list[str]:
    return [r.role for r in manifest_store.declared_roles(agent_id, owner, now=now)]


def test_a_manifest_stops_counting_at_the_second_it_expires() -> None:
    asyncio.run(manifest_store.save(_stored()))

    assert _roles(AGENT, now=NOW + DAY - 0.5) == ["copy"]
    assert _roles(AGENT, now=NOW + DAY) == []


def test_an_agent_whose_owner_is_unknown_declares_nothing() -> None:
    asyncio.run(manifest_store.save(_stored()))

    assert _roles(AGENT, owner=None) == []


def test_a_different_manifest_issued_the_same_second_is_stale() -> None:
    """The first one stored stands, in the store and for planning alike."""

    async def go() -> tuple[bool, bool]:
        first = await manifest_store.save(_stored(sha="a"))
        second = await manifest_store.save(_stored(sha="b", roles=[_card("ads")]))
        return first, second

    assert asyncio.run(go()) == (True, False)
    assert _roles(AGENT) == ["copy"]


def test_the_agent_least_recently_written_is_the_one_evicted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rewriting a stored agent at the cap evicts nobody and renews its place;
    the one evicted for a newcomer leaves the mirror too."""
    store = InMemoryManifestStore(max_agents=2)
    monkeypatch.setattr(manifest_store, "_store", store)

    async def go() -> tuple[list[str], list[str]]:
        await manifest_store.save(_stored("op_a"))
        await manifest_store.save(_stored("op_b"))
        await manifest_store.save(_stored("op_a", issued_at=NOW + 1))
        full = sorted(m.agent_id for m in await store.all())
        await manifest_store.save(_stored("op_c"))
        return full, sorted(m.agent_id for m in await store.all())

    assert asyncio.run(go()) == (["op_a", "op_b"], ["op_a", "op_c"])
    assert [_roles(a) for a in ("op_a", "op_b", "op_c")] == [["copy"], [], ["copy"]]


def test_a_write_the_store_refused_never_reaches_planning(monkeypatch: pytest.MonkeyPatch) -> None:
    """A database outage during an upload must not leave the planner using a
    manifest that was never stored."""

    class _Down(InMemoryManifestStore):
        async def put(self, manifest: StoredManifest) -> bool:
            raise ConnectionError("neon asleep")

    monkeypatch.setattr(manifest_store, "_store", _Down())

    with pytest.raises(ConnectionError):
        asyncio.run(manifest_store.save(_stored()))
    assert _roles(AGENT) == []


@pytest.mark.xfail(
    strict=True,
    raises=KeyError,
    reason="Orizon-Agents-BE-Stellar#143: load_mirror reads each row's cards outside its try, so one bad row raises",
)
def test_one_unreadable_row_does_not_stop_the_mirror_loading(monkeypatch: pytest.MonkeyPatch) -> None:
    """`load_mirror` "never raises"."""
    store = InMemoryManifestStore()
    monkeypatch.setattr(manifest_store, "_store", store)
    bad = _stored("op_bad", roles=[{"role": "copy"}])  # a card without its four fields

    async def go() -> None:
        await store.put(bad)
        await store.put(_stored("op_good"))
        await manifest_store.load_mirror()

    asyncio.run(go())
