"""The device's own provenance backend: records signed on the device, the time-stamp, the local log, and the files a Python app
and a .NET app on one device share. TypeScript: `@fadenstack/provenance` `local.test.ts` (a port of .NET's
`LocalProvenanceTests`), plus the cases of .NET's `LocalProvenanceTests` that pin the shared key and record formats, which
TypeScript has no counterpart for.

Counts that differ from TypeScript's, for speed: "thousands of keys" makes 1,000 keys (TypeScript 2,000) and 150 time-stamped
records (TypeScript 600). The 1,200-mutation fuzz keeps its 1,200, with TypeScript's generator (mulberry32) and seed.

A clock that ticks starts at the real time (TypeScript's starts on a fixed day), so the test authority's certificates, which are
valid from 30 days before the test, cover it however late the suite runs.

Not portable (a browser has them, or a device has none of them):

- "the key is a non-extractable CryptoKey in the principal's database, read back as the same key" (IndexedDB, WebCrypto
  non-extractable keys): replaced by "the key is kept only encrypted and read back as the same key", which is .NET's;
- "each principal has a key of its own" (a key per principal): one key per OS user here, as in .NET;
- "without IndexedDB the key lives in memory and nothing is written": replaced by "without a protector that encrypts ...";
- "without IndexedDB the kept records live in memory", "without IndexedDB it is kept in memory, with the same cap": there is no
  in-memory fallback here, the folder is the store;
- "the records go with the database when the principal's data is deleted", "a database from before the records store keeps its
  key and its log", "a database deleted under it (deleteMyData) is opened again on the next write", "is kept per principal, and
  survives a new backend on the same database" (IndexedDB databases, versions and per-principal databases): the nearest here is
  "a records folder deleted under it is made again on the next write";
- "rotates by entries: the newest stay, the oldest go" (the log rotates by size here, as in .NET): replaced by .NET's "placements
  go to a local log that rotates";
- "canonical JSON ... nothing undefined" (Python has no `undefined`): the rest of that case is ported.

Not yet ported: none.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import httpx2
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding
from cryptography.x509.oid import NameOID

from fadenstack.agents import (
    AgentDefinition,
    AgentResult,
    AgentTool,
    AppDescription,
    ChatSession,
    FadenstackAgent,
    MachinePolicy,
    MemorySessionStore,
    TimestampingPolicy,
    ToolCallContext,
    ToolOutput,
    define_tool,
)
from fadenstack.agents.answer_copy import AnswerCopy, MarkedCopy
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.stages import StageOrder
from fadenstack.client import (
    EditKind,
    JsonSchema,
    LayerOutcome,
    LengthClass,
    MarkLayer,
    PlacementReport,
    RecordRequest,
    ToolClass,
    ToolMode,
)
from fadenstack.client.auth.tokens import StaticTokenProvider
from fadenstack.client.chat.types import ChatMessage, ChatOptions, ChatStreamer, ChatUpdate
from fadenstack.client.endpoints.endpoint import EndpointDialect, ModelEndpoint
from fadenstack.client.logging import LogEvent, LogLevel
from fadenstack.client.provenance.contract import SystemInfo
from fadenstack.provenance import Placement, PlaceRequest, device_store, provenance_module, provenance_of
from fadenstack.provenance.backend import MemoryBackend
from fadenstack.provenance.der import DerError, DerReader, Tag, minimal, unsigned_integer
from fadenstack.provenance.device_signer import DeviceSigner, canonical_json, from_base64, from_base64_url, to_base64_url
from fadenstack.provenance.local_backend import (
    AUTHORITY_TIME,
    DEFAULT_TIMESTAMP_AUTHORITY,
    DEVICE_CLOCK_TIME,
    KEY_STORE_RETRY,
    KeptRecord,
    LocalProvenanceBackend,
    LocalProvenanceContext,
    LocalProvenanceOptions,
)
from fadenstack.provenance.rfc3161 import Rfc3161
from fadenstack.provenance.timestamp_roots import DIGICERT_TIMESTAMP_ROOTS, DIGICERT_TRUSTED_ROOT_G4_SHA256
from fadenstack.provenance.x509 import is_signed_by, parse_certificate
from fadenstack.secrets import SecretProtectionError
from fadenstack.testing import OpenAiFake

from .helpers import LONG, Editor
from .tsa_authority import AnswerOptions, TestAuthority, TsaFake


def _request(**changes: object) -> RecordRequest:
    return RecordRequest(
        content_sha256="a" * 64, media_type="text/plain", edit_kind=EditKind.GENERATED, model="qwen3:14b"
    ).model_copy(update=changes)


@pytest.fixture(scope="module")
def authority() -> TestAuthority:
    return TestAuthority.create()


def _options(folder: Path, **changes: object) -> LocalProvenanceOptions:
    """Options with a signer of its own, on a folder of its own."""
    return replace(LocalProvenanceOptions(folder=str(folder), signer=DeviceSigner.ephemeral()), **changes)


def _backend(folder: Path, **changes: object) -> LocalProvenanceBackend:
    return LocalProvenanceBackend(_options(folder, **changes))


def _with_tsa(
    folder: Path, authority: TestAuthority, context: LocalProvenanceContext | None = None, **changes: object
) -> tuple[LocalProvenanceBackend, TsaFake]:
    """A backend that trusts the test authority, and the transport that plays it."""
    tsa = TsaFake(authority)
    settings: dict[str, object] = {
        "timestamp_authority": "https://tsa.example.test/",
        "timestamp_roots": [authority.root],
        "transport": tsa,
        **changes,
    }
    return LocalProvenanceBackend(_options(folder, **settings), context), tsa


def _ticking() -> Callable[[], datetime]:
    """A clock that moves a minute each time it is asked."""
    at = datetime.now(UTC)

    def tick() -> datetime:
        nonlocal at
        at += timedelta(minutes=1)
        return at

    return tick


def _hash_of(signed_signature: str) -> bytes:
    return hashlib.sha256(DeviceSigner.signature_bytes(signed_signature)).digest()


# ---- signing ----


def test_a_record_verifies_with_its_own_public_key_in_the_engines_format() -> None:
    signer = DeviceSigner.ephemeral()
    jws = signer.sign({"id": "r-1", "content_hash": "ab", "b": 1, "a": "Gr\u00fc\u00dfe"})

    parts = jws.split(".")
    assert len(parts) == 3
    header = json.loads(from_base64_url(parts[0]))
    assert header["alg"] == "ES256"
    assert header["typ"] == DeviceSigner.TYP
    assert re.fullmatch(r"device:[0-9a-f]{16}", header["kid"])
    # The payload is canonical: keys sorted, no spaces, characters as they are.
    assert from_base64_url(parts[1]).decode("utf-8") == '{"a":"Gr\u00fc\u00dfe","b":1,"content_hash":"ab","id":"r-1"}'
    assert len(from_base64_url(parts[2])) == 64  # ES256: r || s
    certificate = x509.load_der_x509_certificate(from_base64(header["x5c"][0]))
    assert certificate.subject.rfc4514_string() == "CN=Fadenstack device signer"
    public = certificate.public_key()
    assert isinstance(public, ec.EllipticCurvePublicKey)
    assert public.curve.name == "secp256r1"
    # self-signed, and the DER is one a strict parser takes
    public.verify(certificate.signature, certificate.tbs_certificate_bytes, ec.ECDSA(hashes.SHA256()))
    verified = DeviceSigner.verify(jws)
    assert verified is not None
    assert verified["id"] == "r-1"
    assert from_base64_url(parts[0]).decode("utf-8") == (
        f'{{"alg":"ES256","kid":"{header["kid"]}","typ":"faden-provenance+jws","x5c":["{header["x5c"][0]}"]}}'
    )
    assert signer.key_id == header["kid"]
    assert signer.certificate == from_base64(header["x5c"][0])


def test_canonical_json_is_the_engines_sorted_by_key_no_spaces_characters_kept() -> None:
    assert (
        canonical_json({"z": [1, {"y": None, "x": "\u00e9\n"}], "\u00e4": True})
        == '{"z":[1,{"x":"\u00e9\\n","y":null}],"\u00e4":true}'
    )
    # JavaScript's number text, and the code unit order of keys (a letter above U+FFFF sorts before U+FF5E, as .NET sorts)
    assert canonical_json([1.0, 2.5, -0.0, 1e21, float("nan"), 10**3]) == "[1,2.5,0,1e+21,null,1000]"
    assert canonical_json({"\uff5e": 1, "\U0001f600": 2}) == '{"\U0001f600":2,"\uff5e":1}'
    assert canonical_json('\u0001"\\\u007f') == '"\\u0001\\"\\\\\u007f"'
    with pytest.raises(TypeError):
        canonical_json({1: 2})
    with pytest.raises(TypeError):
        canonical_json(object())


async def test_thousands_of_keys_and_records_never_fail_on_a_leading_zero(authority: TestAuthority, tmp_path: Path) -> None:
    """An ECDSA r or s, like a nonce, starts with a zero byte about once in 256: the certificate and the time-stamp request must
    encode it all the same (a redundant leading zero is no valid DER integer)."""
    for i in range(1000):
        signer = DeviceSigner.ephemeral()
        certificate = x509.load_der_x509_certificate(
            signer.certificate
        )  # a strict parser: a redundant leading zero would not load
        public = certificate.public_key()
        assert isinstance(public, ec.EllipticCurvePublicKey)
        public.verify(certificate.signature, certificate.tbs_certificate_bytes, ec.ECDSA(hashes.SHA256()))
        assert DeviceSigner.verify(signer.sign({"i": i})) is not None
    local, tsa = _with_tsa(tmp_path, authority)
    for _ in range(150):
        assert (await local.sign_record(_request())).timestamp is not None
    for sent in tsa.requests:
        req = DerReader(sent.body).open(Tag.SEQUENCE)
        req.next()
        req.next()
        nonce = req.expect(Tag.INTEGER).content
        assert nonce[0] >= 0x40  # never a zero byte in front


def test_der_integers_are_minimal_a_leading_zero_is_refused_a_high_bit_gets_its_sign_byte() -> None:
    with pytest.raises(DerError, match="redundant"):
        unsigned_integer(bytes([0, 5]))
    assert minimal(bytes([0, 0, 5])) == bytes([5])
    assert minimal(bytes([0, 0])) == bytes([0])
    assert unsigned_integer(minimal(bytes([0, 0x80, 1]))) == bytes([0x02, 0x03, 0x00, 0x80, 0x01])
    assert unsigned_integer(minimal(bytes([0, 0, 0x7F]))) == bytes([0x02, 0x01, 0x7F])


@pytest.mark.parametrize("part", [0, 1, 2])
def test_a_flipped_byte_in_part_fails(part: int) -> None:
    signer = DeviceSigner.ephemeral()
    parts = signer.sign({"id": "r-1"}).split(".")
    data = bytearray(from_base64_url(parts[part]))
    data[len(data) // 2] ^= 0x01
    parts[part] = to_base64_url(bytes(data))

    assert DeviceSigner.verify(".".join(parts)) is None


def test_another_keys_signature_does_not_verify_under_this_certificate() -> None:
    one = DeviceSigner.ephemeral()
    other = DeviceSigner.ephemeral()
    mine = one.sign({"id": "r-1"}).split(".")
    theirs = other.sign({"id": "r-1"}).split(".")

    assert DeviceSigner.verify(f"{mine[0]}.{mine[1]}.{theirs[2]}") is None
    assert one.key_id != other.key_id


@pytest.mark.parametrize("text", ["", "a.b", "a.b.c", "....", "e30.e30.e30"])
def test_garbage_is_no_signature(text: str) -> None:
    assert DeviceSigner.verify(text) is None


# ---- the key file (.NET's, shared) ----


class XorProtector:
    """What the OS key store is, here: a reversible scramble that says it encrypts."""

    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)

    def unprotect(self, data: bytes) -> bytes:
        return self.protect(data)


class PlainProtector:
    encrypts = False

    def protect(self, data: bytes) -> bytes:
        return data

    def unprotect(self, data: bytes) -> bytes:
        return data


class KeyStoreError(Exception):
    """An exception of the key store's own kind, as the Keychain or the Secret Service raise when the person says no."""


class LockableStore:
    """A key store that can be locked. .NET: `Encrypting` in `LocalProvenanceTests.cs`."""

    encrypts = True

    def __init__(self) -> None:
        self.locked = False
        """Encrypts, but decrypts nothing."""
        self.locked_entirely = False
        """Does neither, and says so with an exception of its own kind."""
        self.asked = 0
        """How often it was used: the real ones may ask the person each time."""

    def protect(self, data: bytes) -> bytes:
        self.asked += 1
        if self.locked_entirely:
            raise KeyStoreError
        return data[::-1]

    def unprotect(self, data: bytes) -> bytes:
        self.asked += 1
        if self.locked_entirely:
            raise KeyStoreError
        if self.locked:
            raise SecretProtectionError("locked")
        return data[::-1]


class MineOnlyProtector:
    """Decrypts what it encrypted, and nothing else: DPAPI with another user's file."""

    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return b"mine:" + data[::-1]

    def unprotect(self, data: bytes) -> bytes:
        if not data.startswith(b"mine:"):
            raise SecretProtectionError("not this user's")
        return data[len(b"mine:") :][::-1]


def test_the_key_is_kept_only_encrypted_and_read_back_as_the_same_key(tmp_path: Path) -> None:
    file = tmp_path / "keys" / "signing.key"
    protector = XorProtector()

    first = DeviceSigner.for_installation(file, protector)
    key_id = first.key_id
    assert first.persisted
    again = DeviceSigner.for_installation(file, protector)

    assert again.key_id == key_id
    stored = file.read_bytes()
    kept = json.loads(protector.unprotect(stored))  # what the OS key store decrypts
    d = from_base64(kept["d"])
    assert len(d) == 32
    assert d not in stored  # the private key is never in the file as it is
    assert kept["d"].encode("ascii") not in stored
    assert kept["d"] not in repr(first)
    assert DeviceSigner.verify(again.sign({"id": "x"})) is not None
    assert DeviceSigner.verify(first.sign({"id": "y"})) is not None


def test_the_key_file_holds_what_dotnet_writes_before_protection(tmp_path: Path) -> None:
    protector = XorProtector()
    escaped = False
    for number in range(60):
        file = tmp_path / f"{number}.key"
        signer = DeviceSigner.for_installation(file, protector)
        text = protector.unprotect(file.read_bytes()).decode("utf-8")
        parsed = json.loads(text)
        assert list(parsed) == ["crv", "d", "x", "y", "certificate"]  # in .NET's order
        assert parsed["crv"] == "P-256"
        assert " " not in text
        assert "+" not in text  # .NET's default encoder writes it as \u002B
        escaped = escaped or "\\u002B" in text
        assert from_base64(parsed["certificate"]) == signer.certificate
        x = from_base64(parsed["x"])
        y = from_base64(parsed["y"])
        assert len(x) == len(y) == 32  # the raw big-endian coordinates, as ECParameters gives them
        assert signer.key_id == "device:" + hashlib.sha256(b"\x04" + x + y).hexdigest()[:16]
    assert escaped


def test_a_key_file_as_dotnet_writes_it_is_loaded_and_signs_with_the_same_key_id(tmp_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Fadenstack device signer")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=3650))
        .sign(key, hashes.SHA256())
    )
    numbers = key.private_numbers()
    public = numbers.public_numbers

    def b64(value: bytes) -> str:
        return base64.b64encode(value).decode("ascii")

    fields = (
        b64(numbers.private_value.to_bytes(32, "big")),
        b64(public.x.to_bytes(32, "big")),
        b64(public.y.to_bytes(32, "big")),
        b64(certificate.public_bytes(serialization.Encoding.DER)),
    )
    d, x, y, certificate_text = fields
    blob = f'{{"crv":"P-256","d":"{d}","x":"{x}","y":"{y}","certificate":"{certificate_text}"}}'.replace("+", "\\u002B")
    file = tmp_path / "signing.key"
    protector = XorProtector()
    file.write_bytes(protector.protect(blob.encode("utf-8")))

    signer = DeviceSigner.for_installation(file, protector)

    assert signer.persisted
    point = b"\x04" + public.x.to_bytes(32, "big") + public.y.to_bytes(32, "big")
    assert signer.key_id == "device:" + hashlib.sha256(point).hexdigest()[:16]
    assert file.read_bytes() == protector.protect(blob.encode("utf-8"))  # read, not replaced
    jws = signer.sign({"id": "from-dotnet"})
    assert DeviceSigner.verify(jws) == {"id": "from-dotnet"}
    # the signature is the key's own, whatever the certificate says: it checks with the public half
    parts = jws.split(".")
    der = x509.load_der_x509_certificate(from_base64(json.loads(from_base64_url(parts[0]))["x5c"][0]))
    assert der.public_key() == key.public_key()


def test_without_a_protector_that_encrypts_the_key_lives_in_memory_and_nothing_is_written(tmp_path: Path) -> None:
    file = tmp_path / "keys" / "signing.key"

    signer = DeviceSigner.for_installation(file, PlainProtector())

    assert not signer.persisted
    assert not file.exists()
    assert not file.parent.exists()
    assert DeviceSigner.verify(signer.sign({"id": "x"})) is not None


def test_a_key_file_this_user_cannot_read_is_replaced(tmp_path: Path) -> None:
    file = tmp_path / "keys" / "signing.key"
    file.parent.mkdir(parents=True)
    file.write_bytes(bytes([1, 2, 3]))  # another user's copy: the key store works, but not for this file
    protector = MineOnlyProtector()

    signer = DeviceSigner.for_installation(file, protector)

    assert signer.persisted
    assert file.read_bytes() != bytes([1, 2, 3])
    assert DeviceSigner.for_installation(file, protector).key_id == signer.key_id


def test_a_key_store_that_is_locked_for_a_moment_does_not_cost_the_signing_key(tmp_path: Path) -> None:
    file = tmp_path / "keys" / "provenance-signing.key"
    protector = LockableStore()
    kept = DeviceSigner.for_installation(file, protector)
    before = file.read_bytes()

    protector.locked = True
    meanwhile = DeviceSigner.for_installation(file, protector)
    assert not meanwhile.persisted
    assert meanwhile.key_id != kept.key_id
    assert file.read_bytes() == before  # the kept key is not written over
    assert DeviceSigner.verify(meanwhile.sign({"id": "x"})) == {"id": "x"}

    protector.locked = False
    again = DeviceSigner.for_installation(file, protector)
    assert again.persisted
    assert again.key_id == kept.key_id
    file.write_text("damaged")  # unreadable while the key store works: a new key takes its place
    renewed = DeviceSigner.for_installation(file, protector)
    assert renewed.persisted
    assert DeviceSigner.for_installation(file, protector).key_id == renewed.key_id


@pytest.mark.parametrize("has_key", [True, False])
def test_a_key_store_that_refuses_entirely_signs_in_memory_and_writes_nothing(tmp_path: Path, has_key: bool) -> None:
    file = tmp_path / "keys" / "provenance-signing.key"
    protector = LockableStore()
    kept = DeviceSigner.for_installation(file, protector) if has_key else None
    before = file.read_bytes() if has_key else None

    protector.locked_entirely = True
    meanwhile = DeviceSigner.for_installation(file, protector)

    assert not meanwhile.persisted
    assert kept is None or meanwhile.key_id != kept.key_id
    assert (file.read_bytes() if has_key else None) == before
    assert file.exists() == has_key
    assert DeviceSigner.verify(meanwhile.sign({"id": "x"})) == {"id": "x"}


def _file_bytes(file: Path) -> bytes | None:
    """The file's bytes; None without one."""
    return file.read_bytes() if file.is_file() else None


@pytest.mark.parametrize(("entirely", "has_key"), [(False, True), (True, True), (True, False)])
async def test_a_key_in_memory_signs_only_while_the_key_store_is_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entirely: bool, has_key: bool
) -> None:
    # The key store was locked when the first record was signed: the kept key signs again soon after it opens, without a
    # restart. .NET: `A_key_in_memory_signs_only_while_the_key_store_is_locked`.
    now = datetime(2026, 1, 1, tzinfo=UTC)
    store = LockableStore()
    monkeypatch.setattr("fadenstack.provenance.local_backend.default_protector", lambda: store)
    backend = _backend(tmp_path, signer=None, now=lambda: now)
    file = Path(device_store.default_key_file())
    kept = DeviceSigner.for_installation(file, store) if has_key else None
    stored = _file_bytes(file)
    assert (stored is not None) == has_key
    store.locked, store.locked_entirely = True, entirely
    meanwhile = await backend.signer()
    assert not meanwhile.persisted
    asked = store.asked

    now += KEY_STORE_RETRY
    assert await backend.signer() is meanwhile  # still locked: the same key in memory, not one per try
    assert store.asked > asked
    asked = store.asked
    store.locked, store.locked_entirely = False, False
    assert await backend.signer() is meanwhile
    assert store.asked == asked  # not asked again at once: a key store may ask the person each time
    assert _file_bytes(file) == stored  # the kept key is not written over, and none is written while locked
    now += KEY_STORE_RETRY

    signer = await backend.signer()
    assert signer.persisted
    assert signer.key_id != meanwhile.key_id
    assert signer.key_id == (kept.key_id if kept is not None else signer.key_id)
    assert await backend.signer() is signer
    assert DeviceSigner.verify(meanwhile.sign({"id": "x"})) == {"id": "x"}  # one signing with it then is not cut off


@pytest.mark.parametrize(
    "stored",
    [
        b"not json",
        b"[]",
        b'{"crv":"P-384","d":"AA==","x":"AA==","y":"AA==","certificate":"AA=="}',
        b'{"crv":"P-256"}',
        b'{"crv":"P-256","d":1,"x":"AA==","y":"AA==","certificate":"AA=="}',
        b'{"crv":"P-256","d":"!!","x":"AA==","y":"AA==","certificate":"AA=="}',
        b'{"crv":"P-256","d":"AA==","x":"AA==","y":"AA==","certificate":"AA=="}',
        b"\xff\xfe",
    ],
)
def test_a_stored_key_that_is_no_usable_p256_signing_key_is_replaced(tmp_path: Path, stored: bytes) -> None:
    file = tmp_path / "signing.key"
    protector = XorProtector()
    old = DeviceSigner.for_installation(file, protector)
    file.write_bytes(protector.protect(stored))

    fresh = DeviceSigner.for_installation(file, protector)

    assert fresh.persisted
    assert fresh.key_id != old.key_id
    assert DeviceSigner.for_installation(file, protector).key_id == fresh.key_id
    # Records signed before keep their own public key, so they still verify.
    assert DeviceSigner.verify(old.sign({"id": "before"})) == {"id": "before"}


# ---- the record ----


async def test_the_record_is_the_servers_format_signed_by_the_device(tmp_path: Path) -> None:
    local = _backend(tmp_path, timestamping=False)

    signed = await local.sign_record(_request())

    r = signed.record
    assert re.match(r"[0-9a-f]{8}-[0-9a-f]{4}-", r.id)
    assert r.contract == "provenance/v1"
    assert r.digital_source_type == "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"
    assert r.edit_kind == "generated"
    assert r.provider == "standalone"
    assert r.content_hash == "a" * 64
    assert r.hash_key_version == 0
    assert r.model is not None
    assert r.model.id == "qwen3:14b"
    assert r.system.name == "Fadenstack SDK"
    assert signed.timestamp is None  # the device's clock
    payload = DeviceSigner.verify(signed.signature)
    assert payload is not None
    assert payload == r.model_dump(mode="json", exclude_none=True)
    assert payload["hash_key_version"] == 0
    assert LocalProvenanceBackend.PLAIN_HASH_KEY_VERSION == 0


async def test_a_rewritten_text_is_the_composite_source_type(tmp_path: Path) -> None:
    signed = await _backend(tmp_path).sign_record(_request(edit_kind=EditKind.REWRITTEN))
    assert (
        signed.record.digital_source_type == "http://cv.iptc.org/newscodes/digitalsourcetype/compositeWithTrainedAlgorithmicMedia"
    )


async def test_online_with_an_authority_named_the_signature_gets_a_timestamp_and_only_its_hash_leaves(
    authority: TestAuthority, tmp_path: Path
) -> None:
    local, tsa = _with_tsa(tmp_path, authority)

    signed = await local.sign_record(_request())

    assert signed.timestamp is not None
    assert len(tsa.requests) == 1
    sent = tsa.requests[0]
    assert sent.content_type == "application/timestamp-query"
    assert sent.url == "https://tsa.example.test/"
    assert sent.hash == _hash_of(signed.signature)
    assert len(sent.hash) == 32
    assert signed.record.content_hash.encode("utf-8") not in sent.body  # no record field, just the hash


async def test_with_the_authority_set_to_none_nothing_is_sent_at_all(authority: TestAuthority, tmp_path: Path) -> None:
    local, tsa = _with_tsa(tmp_path, authority, timestamp_authority=None)
    signed = await local.sign_record(_request())
    assert signed.timestamp is None
    assert len(tsa.requests) == 0
    kept = await local.kept_records()  # kept, and nothing waits
    assert [(k.time_source, k.queued) for k in kept] == [(DEVICE_CLOCK_TIME, False)]


async def test_with_no_authority_named_the_default_is_digicerts(authority: TestAuthority, tmp_path: Path) -> None:
    assert DEFAULT_TIMESTAMP_AUTHORITY == "http://timestamp.digicert.com"
    tsa = TsaFake(authority)
    local = _backend(tmp_path, transport=tsa)
    await local.sign_record(_request())
    assert [r.url for r in tsa.requests] == ["http://timestamp.digicert.com"]


@pytest.mark.parametrize(
    ("how", "options"),
    [
        ("tampered", AnswerOptions(tamper=True)),
        ("from a root nobody trusts", AnswerOptions(chain="untrusted")),
        ("from a certificate without the time-stamping purpose", AnswerOptions(chain="noEku")),
        ("from an expired certificate", AnswerOptions(chain="expired")),
        ("through an intermediate that is no CA", AnswerOptions(chain="intermediateNotCa")),
        ("over the wrong hash", AnswerOptions(wrong_hash=True)),
        ("with the wrong nonce", AnswerOptions(wrong_nonce=True)),
        ("refused", AnswerOptions(status=2)),
        ("with a content type that is no TSTInfo", AnswerOptions(wrong_content_type=True)),
        ("with a message digest that is not the TSTInfo's", AnswerOptions(wrong_message_digest=True)),
        ("without signed attributes", AnswerOptions(no_signed_attributes=True)),
    ],
)
async def test_a_token_counts_only_when_it_checks_out_leaves_the_record_without_a_token_and_queued(
    authority: TestAuthority, tmp_path: Path, how: str, options: AnswerOptions
) -> None:
    local, tsa = _with_tsa(tmp_path, authority)
    tsa.options = options

    signed = await local.sign_record(_request())

    assert signed.timestamp is None, how
    assert len(tsa.requests) == 1
    assert [(k.time_source, k.queued) for k in await local.kept_records()] == [(DEVICE_CLOCK_TIME, True)]


@pytest.mark.parametrize(
    "options",
    [
        AnswerOptions(),
        AnswerOptions(subject_key_identifier=True),
        AnswerOptions(chain="intermediate"),
    ],
    ids=["issuer and serial number", "subject key identifier", "an intermediate CA between"],
)
async def test_a_good_token_counts_signer_named_by(authority: TestAuthority, tmp_path: Path, options: AnswerOptions) -> None:
    local, tsa = _with_tsa(tmp_path, authority)
    tsa.options = options
    assert (await local.sign_record(_request())).timestamp is not None


async def test_a_good_token_is_kept_next_to_its_record(authority: TestAuthority, tmp_path: Path) -> None:
    local, _ = _with_tsa(tmp_path, authority)

    signed = await local.sign_record(_request())

    kept = await local.kept_records()
    assert len(kept) == 1
    assert (kept[0].time_source, kept[0].queued) == (AUTHORITY_TIME, False)
    assert kept[0].signed.timestamp == signed.timestamp
    assert kept[0].signed.record.id == signed.record.id
    assert kept[0].stamped_later_at is None
    assert (tmp_path / "records" / f"{signed.record.id}.json").is_file()


class _Waits(httpx2.AsyncBaseTransport):
    """An authority that does not answer in time."""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(30)
        return httpx2.Response(200)


async def test_a_slow_authority_costs_the_record_its_token_not_the_record(tmp_path: Path) -> None:
    local = _backend(
        tmp_path,
        timestamp_authority="https://tsa.example.test/",
        timestamp_timeout=timedelta(milliseconds=20),
        transport=_Waits(),
    )
    signed = await local.sign_record(_request())
    assert signed.timestamp is None
    assert DeviceSigner.verify(signed.signature) is not None


def _junk(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, content=bytes([1, 2, 3]))


def _error(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(500, content=b"no")


def _redirect(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(302, headers={"location": "https://elsewhere.example.test/"})


@pytest.mark.parametrize("handler", [_junk, _error, _redirect], ids=["junk", "error status", "redirect"])
async def test_an_authority_that_answers_with_an_error_status_or_with_junk_gives_no_token(
    tmp_path: Path, handler: Callable[[httpx2.Request], httpx2.Response]
) -> None:
    local = _backend(tmp_path, timestamp_authority="https://tsa.example.test/", transport=httpx2.MockTransport(handler))
    assert (await local.sign_record(_request())).timestamp is None


async def test_timestamping_switched_off_sends_nothing(authority: TestAuthority, tmp_path: Path) -> None:
    local, tsa = _with_tsa(tmp_path, authority, timestamping=False)
    await local.sign_record(_request())
    assert len(tsa.requests) == 0
    assert [k.queued for k in await local.kept_records()] == [False]


async def test_the_policy_is_the_local_default(tmp_path: Path) -> None:
    policy = await _backend(tmp_path).policy()
    assert policy.on_missing == "record"
    assert policy.short_text_tokens == 200
    assert sorted(policy.exempt_edit_kinds or ()) == ["corrected", "extracted", "formatted", "translated"]


# ---- the RFC 3161 messages ----

_HASH = bytes([7]) * 32
_NONCE = bytes([0x41, 1, 2, 3, 4, 5, 6, 7])


def test_a_request_is_version_1_the_sha256_imprint_the_nonce_and_certreq() -> None:
    req = DerReader(Rfc3161.request(_HASH, _NONCE)).open(Tag.SEQUENCE)
    assert req.expect(Tag.INTEGER).content == bytes([1])
    imprint = req.open(Tag.SEQUENCE)
    assert imprint.open(Tag.SEQUENCE).expect(Tag.OBJECT_IDENTIFIER).content == bytes([0x60, 0x86, 0x48, 1, 0x65, 3, 4, 2, 1])
    assert imprint.expect(Tag.OCTET_STRING).content == _HASH
    assert req.expect(Tag.INTEGER).content == _NONCE
    assert req.expect(Tag.BOOLEAN).content == bytes([0xFF])
    assert not req.has_data


def _answer(authority: TestAuthority, options: AnswerOptions | None = None) -> bytes:
    return authority.answer(Rfc3161.request(_HASH, _NONCE), options)


async def test_grants_only_a_signed_token_over_our_hash_with_our_nonce_from_a_chain_to_a_root_we_trust(
    authority: TestAuthority,
) -> None:
    roots = [authority.root]
    assert await Rfc3161.grants(_answer(authority), _HASH, _NONCE, roots)
    assert await Rfc3161.grants(_answer(authority, AnswerOptions(status=1)), _HASH, _NONCE, roots)  # granted with modifications
    assert not await Rfc3161.grants(_answer(authority, AnswerOptions(wrong_nonce=True)), _HASH, _NONCE, roots)
    assert not await Rfc3161.grants(_answer(authority, AnswerOptions(wrong_hash=True)), _HASH, _NONCE, roots)
    assert not await Rfc3161.grants(_answer(authority, AnswerOptions(status=2)), _HASH, _NONCE, roots)  # rejection
    assert not await Rfc3161.grants(_answer(authority), bytes([8]) * 32, _NONCE, roots)
    assert not await Rfc3161.grants(bytes([0x30, 0x80, 0, 0]), _HASH, _NONCE, roots)  # indefinite length: not read
    assert not await Rfc3161.grants(b"", _HASH, _NONCE, roots)


async def test_the_roots_decide_none_another_root_or_the_right_one(authority: TestAuthority) -> None:
    assert not await Rfc3161.grants(_answer(authority), _HASH, _NONCE, [])
    assert not await Rfc3161.grants(_answer(authority), _HASH, _NONCE, [authority.other_root])
    assert await Rfc3161.grants(_answer(authority), _HASH, _NONCE, [bytes([1, 2, 3]), authority.root])  # a bad root is left out
    assert await Rfc3161.grants(_answer(authority, AnswerOptions(chain="untrusted")), _HASH, _NONCE, [authority.other_root])


async def test_every_certificate_on_the_path_must_be_valid_at_the_time_asked_about(authority: TestAuthority) -> None:
    good = _answer(authority)
    now = datetime.now(UTC)
    assert not await Rfc3161.grants(good, _HASH, _NONCE, [authority.root], now + timedelta(days=2 * 365))
    assert not await Rfc3161.grants(good, _HASH, _NONCE, [authority.root], now - timedelta(days=365))


async def test_a_timestamp_requests_own_answer_from_nobody_is_never_a_token(authority: TestAuthority) -> None:
    assert not await Rfc3161.grants(Rfc3161.request(_HASH, _NONCE), _HASH, _NONCE, [authority.root])


# ---- the authority's answer is input from outside ----


def _mulberry32(seed: int) -> Callable[[], float]:
    """TypeScript's generator for this test, so a failing mutation repeats."""
    mask = 0xFFFFFFFF
    a = seed & mask

    def next_value() -> float:
        nonlocal a
        a = (a + 0x6D2B79F5) & mask
        t = ((a ^ (a >> 15)) * (1 | a)) & mask
        t = (((t + (((t ^ (t >> 7)) * (61 | t)) & mask)) & mask) ^ t) & mask
        return ((t ^ (t >> 14)) & mask) / 4294967296

    return next_value


async def test_1200_random_mutations_of_a_good_answer_each_give_true_or_false_and_never_throw(authority: TestAuthority) -> None:
    good = authority.answer(Rfc3161.request(_HASH, _NONCE), AnswerOptions(chain="intermediate"))
    assert await Rfc3161.grants(good, _HASH, _NONCE, [authority.root])
    next_value = _mulberry32(20261114)

    def pick(n: int) -> int:
        return int(next_value() * n)

    verified = 0
    for i in range(1200):
        data = bytearray(good)
        kind = i % 4
        if kind == 0:  # flip
            data[pick(len(data))] ^= 1 + pick(255)
        elif kind == 1:  # truncate
            data = data[: pick(len(data))]
        elif kind == 2:  # insert
            at = pick(len(data))
            data[at:at] = bytes([pick(256)])
        else:  # change a length byte: the byte after a tag, set to a short, a long, an indefinite or an oversized form
            at = pick(len(data) - 1) + 1
            data[at] = [0x00, 0x7F, 0x80, 0x81, 0x82, 0x84, 0x85, 0xFF][pick(8)]

        result = await Rfc3161.grants(bytes(data), _HASH, _NONCE, [authority.root])  # a raise fails the test here
        assert isinstance(result, bool)
        if result:
            verified += 1

    assert verified < 30  # only bytes nothing signed or checked (a version, a parameter) can change and still verify


# ---- the DigiCert roots ----


def test_the_embedded_root_is_digicert_trusted_root_g4_and_its_bytes_hash_to_the_fingerprint_named_in_the_source() -> None:
    assert len(DIGICERT_TIMESTAMP_ROOTS) == 1
    der = DIGICERT_TIMESTAMP_ROOTS[0]
    assert hashlib.sha256(der).hexdigest() == DIGICERT_TRUSTED_ROOT_G4_SHA256
    assert DIGICERT_TRUSTED_ROOT_G4_SHA256 == "552f7bdcf1a7af9e6ce672017f4f12abf77240c78e761ac203d1d9d20ac89988"
    certificate = x509.load_der_x509_certificate(der)
    assert "CN=DigiCert Trusted Root G4" in certificate.subject.rfc4514_string()
    assert hashlib.sha1(der, usedforsecurity=False).hexdigest().upper() == "DDFB16CD4931C973A2037D3FC83A4D7D775D05E4"
    public = certificate.public_key()
    hash_algorithm = certificate.signature_hash_algorithm
    assert hash_algorithm is not None
    public.verify(certificate.signature, certificate.tbs_certificate_bytes, padding.PKCS1v15(), hash_algorithm)  # type: ignore[call-arg]  # pyright: ignore[reportCallIssue, reportArgumentType, reportUnknownMemberType]  # self-signed
    ours = parse_certificate(der)
    assert is_signed_by(ours, ours)  # the same check through the SDK's own reader (RSA PKCS#1 v1.5 with SHA-384)


# ---- the local backup ----


async def test_offline_the_record_has_the_labelled_clock_and_waits_after_a_restart_the_queue_is_stamped(
    authority: TestAuthority, tmp_path: Path
) -> None:
    tsa = TsaFake(authority)
    signer = DeviceSigner.ephemeral()

    def start() -> LocalProvenanceBackend:
        return LocalProvenanceBackend(
            LocalProvenanceOptions(
                folder=str(tmp_path),
                signer=signer,
                timestamp_authority="https://tsa.example.test/",
                timestamp_roots=[authority.root],
                transport=tsa,
                now=_ticking(),
            )
        )

    tsa.down = True
    first = start()
    signed = await first.sign_record(_request())
    assert signed.timestamp is None
    assert [(k.time_source, k.queued) for k in await first.kept_records()] == [(DEVICE_CLOCK_TIME, True)]

    # A restart: a new backend on the same folder. The authority answers again.
    tsa.down = False
    second = start()
    assert [k.queued for k in await second.kept_records()] == [True]
    assert await second.flush_timestamp_queue() == 1

    (kept,) = await second.kept_records()
    assert not kept.queued
    assert kept.signed.timestamp is not None
    assert kept.time_source == DEVICE_CLOCK_TIME  # the record's own created_at is still the device's clock
    assert kept.stamped_later_at is not None
    assert kept.stamped_later_at > kept.created_at()
    assert await second.flush_timestamp_queue() == 0  # nothing left


async def test_signing_a_record_once_the_authority_answers_again_also_stamps_what_waited_oldest_first(
    authority: TestAuthority, tmp_path: Path
) -> None:
    local, tsa = _with_tsa(tmp_path, authority, now=_ticking())
    tsa.down = True
    one = await local.sign_record(_request())
    two = await local.sign_record(_request())
    tsa.down = False
    tsa.requests.clear()

    three = await local.sign_record(_request())

    assert three.timestamp is not None
    kept = await local.kept_records()
    assert [k.signed.record.id for k in kept] == [one.record.id, two.record.id, three.record.id]
    assert [k.queued for k in kept] == [False, False, False]
    assert [k.time_source for k in kept] == [DEVICE_CLOCK_TIME, DEVICE_CLOCK_TIME, AUTHORITY_TIME]
    assert sum(k.stamped_later_at is not None for k in kept) == 2
    # Its own token first, then the waiting ones, the oldest first.
    assert [r.hash.hex() for r in tsa.requests] == [_hash_of(s.signature).hex() for s in (three, one, two)]


async def test_stamps_at_most_queue_batch_records_in_a_round_and_stops_at_the_first_failure(
    authority: TestAuthority, tmp_path: Path
) -> None:
    local, tsa = _with_tsa(tmp_path, authority, queue_batch=2, now=_ticking())
    tsa.down = True
    for _ in range(5):
        await local.sign_record(_request())
    tsa.down = False

    assert await local.flush_timestamp_queue() == 2
    assert sum(k.queued for k in await local.kept_records()) == 3

    tsa.options = AnswerOptions(tamper=True)  # the authority answers, but with no token that counts
    assert await local.flush_timestamp_queue() == 0
    assert sum(k.queued for k in await local.kept_records()) == 3


async def test_a_second_flush_while_one_runs_returns_0_at_once(authority: TestAuthority, tmp_path: Path) -> None:
    local, tsa = _with_tsa(tmp_path, authority, now=_ticking())
    tsa.down = True
    await local.sign_record(_request())
    await local.sign_record(_request())
    tsa.down = False
    tsa.gate = asyncio.Event()

    first = asyncio.create_task(local.flush_timestamp_queue())
    await asyncio.sleep(0.05)  # the first round is waiting on the authority
    assert await local.flush_timestamp_queue() == 0
    tsa.gate.set()

    assert await first == 2


async def test_with_no_authority_a_flush_does_nothing(authority: TestAuthority, tmp_path: Path) -> None:
    local, _ = _with_tsa(tmp_path, authority, timestamp_authority=None)
    assert await local.flush_timestamp_queue() == 0


async def test_a_records_folder_deleted_under_it_is_made_again_on_the_next_write(
    authority: TestAuthority, tmp_path: Path
) -> None:
    local, _ = _with_tsa(tmp_path / "prov", authority)
    await local.sign_record(_request())
    (tmp_path / "prov" / "records").rename(tmp_path / "gone")
    assert await local.kept_records() == []

    await local.sign_record(_request())

    assert len(await local.kept_records()) == 1


# ---- the machine policy decides the authority ----


@dataclass(frozen=True, slots=True)
class _Context:
    policy: TimestampingPolicy
    name: str = "x"
    version: str = "1"

    def system(self) -> SystemInfo:
        return SystemInfo(name=self.name, version=self.version)

    def timestamping(self) -> TimestampingPolicy:
        return self.policy


def _make(
    folder: Path, authority: TestAuthority, policy: TimestampingPolicy, **options: object
) -> tuple[LocalProvenanceBackend, TsaFake]:
    return _with_tsa(folder, authority, _Context(policy), **options)


async def test_an_own_server_gets_the_hash_and_digicert_does_not(authority: TestAuthority, tmp_path: Path) -> None:
    own = MachinePolicy.from_json('{"timestamping":"https://tsa.example.internal/rfc3161"}').timestamping
    local, tsa = _make(tmp_path, authority, own)

    assert (await local.sign_record(_request())).timestamp is not None

    assert [r.url for r in tsa.requests] == ["https://tsa.example.internal/rfc3161"]


async def test_off_sends_nothing_and_queues_nothing(authority: TestAuthority, tmp_path: Path) -> None:
    local, tsa = _make(tmp_path, authority, TimestampingPolicy.OFF, timestamp_authority="https://tsa.example.test/")

    signed = await local.sign_record(_request())

    assert signed.timestamp is None
    assert len(tsa.requests) == 0
    assert [(k.time_source, k.queued) for k in await local.kept_records()] == [(DEVICE_CLOCK_TIME, False)]
    assert await local.flush_timestamp_queue() == 0


async def test_on_takes_the_apps_authority_and_the_apps_own_switch_still_turns_it_off(
    authority: TestAuthority, tmp_path: Path
) -> None:
    on, on_tsa = _make(tmp_path / "a", authority, TimestampingPolicy.ON, timestamp_authority="https://tsa.example.test/")
    await on.sign_record(_request())
    assert [r.url for r in on_tsa.requests] == ["https://tsa.example.test/"]

    off, off_tsa = _make(tmp_path / "b", authority, TimestampingPolicy.ON, timestamping=False)
    await off.sign_record(_request())
    assert len(off_tsa.requests) == 0

    own_policy = MachinePolicy.from_json('{"timestamping":"https://tsa.example.internal/"}').timestamping
    own, own_tsa = _make(tmp_path / "c", authority, own_policy, timestamping=False)
    await own.sign_record(_request())
    assert len(own_tsa.requests) == 0


async def test_with_no_policy_at_all_the_default_is_digicerts_address(authority: TestAuthority, tmp_path: Path) -> None:
    tsa = TsaFake(authority)
    local = _backend(tmp_path, transport=tsa)
    await local.sign_record(_request())
    assert [r.url for r in tsa.requests] == [DEFAULT_TIMESTAMP_AUTHORITY]


async def test_the_record_names_the_app_the_agent_runs_in_as_its_system(tmp_path: Path) -> None:
    local = LocalProvenanceBackend(
        LocalProvenanceOptions(folder=str(tmp_path), signer=DeviceSigner.ephemeral(), timestamping=False),
        _Context(TimestampingPolicy.ON, "Word add-in", "0.3.0"),
    )
    signed = await local.sign_record(_request())
    assert (signed.record.system.name, signed.record.system.version) == ("Word add-in", "0.3.0")


async def test_the_machines_timestamp_switch_when_it_says_no_sends_nothing(authority: TestAuthority, tmp_path: Path) -> None:
    local, tsa = _make(tmp_path, authority, TimestampingPolicy.OFF, timestamp_authority="https://tsa.example.test/")
    signed = await local.sign_record(_request())
    assert signed.timestamp is None
    assert len(tsa.requests) == 0
    assert DeviceSigner.verify(signed.signature) is not None  # still signed


# ---- the log ----


def _report(record_id: str | None) -> PlacementReport:
    return PlacementReport(
        record_id=record_id,
        tool="fill_field",
        sink_kind="html.editor",
        media_type="text/html",
        edit_kind=EditKind.GENERATED,
        length_class=LengthClass.LONG,
        layers=[],
    )


def _top_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.is_file())


def _text(path: Path) -> str:
    return path.read_text("utf-8")


async def test_placements_go_to_a_local_log_that_rotates(tmp_path: Path) -> None:
    local = _backend(tmp_path, timestamping=False, max_log_bytes=400, keep_logs=2)

    for i in range(12):
        await local.report_placement(_report(f"rec-{i:02}"))

    files = _top_files(tmp_path)
    assert [p.name for p in files] == ["placements.jsonl", "placements.jsonl.1", "placements.jsonl.2"]
    assert all(p.stat().st_size <= 400 for p in files)
    assert "rec-11" in _text(tmp_path / "placements.jsonl")
    lines = [line for p in files for line in _text(p).splitlines()]
    assert not any("rec-00" in line for line in lines)
    assert [r.record_id for r in await local.placements()] == [f"rec-{i:02}" for i in range(12 - len(lines), 12)]


async def test_the_log_without_a_limit_keeps_every_report_oldest_first(tmp_path: Path) -> None:
    local = _backend(tmp_path)
    for i in range(5):
        await local.report_placement(_report(f"rec-{i}"))
    again = _backend(tmp_path)  # a new backend on the same folder
    assert [r.record_id for r in await again.placements()] == [f"rec-{i}" for i in range(5)]


# ---- the files .NET and this SDK share ----

_DOTNET_ID = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
_DOTNET_RECORD = (
    '{"signed":{"record":{"contract":"provenance/v1","id":"' + _DOTNET_ID + '",'
    '"digital_source_type":"http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia",'
    '"edit_kind":"generated","system":{"name":"Word add-in","version":"0.3.0"},"provider":"standalone",'
    '"created_at":"2026-12-05T10:11:12.1+00:00","media_type":"text/plain","content_hash":"' + "a" * 64 + '",'
    '"hash_key_version":0,"text_hash":"' + "b" * 64 + '","model":{"id":"qwen3:14b"},"receipt_id":"receipt-1"},'
    '"signature":"SIGNATURE","timestamp":"VElNRVNUQU1Q"},'
    '"time_source":"authority","queued":false,"stamped_later_at":"2026-12-05T10:15:00.4567890+00:00"}'
)


async def test_a_kept_record_file_shaped_exactly_as_dotnet_writes_it_is_read(tmp_path: Path) -> None:
    records = tmp_path / "records"
    records.mkdir()
    (records / f"{_DOTNET_ID}.json").write_text(_DOTNET_RECORD.replace("SIGNATURE", "a.b.c"), encoding="utf-8")

    (kept,) = await _backend(tmp_path).kept_records()

    record = kept.signed.record
    assert record.id == _DOTNET_ID
    assert record.edit_kind == "generated"
    assert (record.system.name, record.system.version) == ("Word add-in", "0.3.0")
    assert record.provider == "standalone"
    assert record.created_at == "2026-12-05T10:11:12.1+00:00"  # as it was written
    assert record.created_at.endswith("+00:00")
    assert record.content_hash == "a" * 64
    assert record.hash_key_version == 0
    assert record.text_hash == "b" * 64
    assert record.model is not None
    assert record.model.id == "qwen3:14b"
    assert record.receipt_id == "receipt-1"
    assert kept.signed.signature == "a.b.c"
    assert kept.signed.timestamp == "VElNRVNUQU1Q"
    assert (kept.time_source, kept.queued) == (AUTHORITY_TIME, False)
    assert kept.stamped_later_at == datetime(2026, 12, 5, 10, 15, 0, 456789, tzinfo=UTC)
    assert kept.created_at() == datetime(2026, 12, 5, 10, 11, 12, 100000, tzinfo=UTC)


async def test_a_waiting_record_dotnet_wrote_is_stamped_here_and_stays_in_dotnets_shape(
    authority: TestAuthority, tmp_path: Path
) -> None:
    signer = DeviceSigner.ephemeral()
    jws = signer.sign({"id": _DOTNET_ID})
    waiting = json.loads(_DOTNET_RECORD.replace("SIGNATURE", jws))
    del waiting["signed"]["timestamp"]
    del waiting["stamped_later_at"]
    waiting["queued"] = True
    waiting["time_source"] = "device-clock"
    records = tmp_path / "records"
    records.mkdir()
    (records / f"{_DOTNET_ID}.json").write_text(json.dumps(waiting), encoding="utf-8")
    local, _ = _with_tsa(tmp_path, authority, signer=signer)

    assert await local.flush_timestamp_queue() == 1

    (kept,) = await local.kept_records()
    assert (kept.time_source, kept.queued) == (DEVICE_CLOCK_TIME, False)
    assert kept.signed.timestamp is not None
    assert kept.stamped_later_at is not None
    written = json.loads((records / f"{_DOTNET_ID}.json").read_text("utf-8"))
    assert list(written) == ["signed", "time_source", "queued", "stamped_later_at"]
    assert list(written["signed"]) == ["record", "signature", "timestamp"]


async def test_a_record_written_here_has_dotnets_shape(tmp_path: Path) -> None:
    local = _backend(tmp_path, timestamping=False)

    signed = await local.sign_record(_request(text_sha256="b" * 64, receipt_id="receipt-1"))

    file = tmp_path / "records" / f"{signed.record.id}.json"
    assert file.name == str(uuid.UUID(signed.record.id)) + ".json"  # the GUID in its D form, lower case
    raw = file.read_text("utf-8")
    assert not raw.startswith("\ufeff")  # UTF-8 without a byte order mark
    written = json.loads(raw)
    assert list(written) == ["signed", "time_source", "queued"]  # snake case, nothing null written
    assert written["time_source"] == DEVICE_CLOCK_TIME
    assert written["queued"] is True or written["queued"] is False
    assert list(written["signed"]) == ["record", "signature"]
    assert list(written["signed"]["record"]) == [
        "contract",
        "id",
        "digital_source_type",
        "edit_kind",
        "system",
        "provider",
        "created_at",
        "media_type",
        "content_hash",
        "hash_key_version",
        "text_hash",
        "model",
        "receipt_id",
    ]
    record = written["signed"]["record"]
    assert record["contract"] == "provenance/v1"
    assert record["edit_kind"] == "generated"
    assert record["system"] == {"name": "Fadenstack SDK", "version": record["system"]["version"]}
    assert record["model"] == {"id": "qwen3:14b"}
    assert record["hash_key_version"] == 0
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", record["created_at"])
    assert KeptRecord.from_json(written).signed == signed
    # What is signed is exactly what the file says (the record without its nulls), as the .NET device signs it.
    assert DeviceSigner.verify(written["signed"]["signature"]) == record


async def test_a_record_without_text_hash_model_or_receipt_leaves_them_out(tmp_path: Path) -> None:
    local = _backend(tmp_path, timestamping=False)

    signed = await local.sign_record(_request(model=None))

    record = json.loads((tmp_path / "records" / f"{signed.record.id}.json").read_text("utf-8"))["signed"]["record"]
    assert "text_hash" not in record
    assert "model" not in record
    assert "receipt_id" not in record


async def test_a_damaged_record_file_costs_only_that_file(tmp_path: Path) -> None:
    local = _backend(tmp_path, timestamping=False)
    signed = await local.sign_record(_request())
    records = tmp_path / "records"
    (records / f"{uuid.uuid4()}.json").write_text("{not json", encoding="utf-8")
    (records / f"{uuid.uuid4()}.json").write_text(
        '{"signed":{"record":{"id":' + json.dumps(str(uuid.uuid4())) + "}}}", encoding="utf-8"
    )
    (records / f"{uuid.uuid4()}.json").write_bytes(b"\xff\xfe")

    assert [k.signed.record.id for k in await local.kept_records()] == [signed.record.id]


@dataclass(slots=True)
class _Captured:
    events: list[LogEvent] = field(default_factory=list[LogEvent])

    def log(self, event: LogEvent) -> None:
        self.events.append(event)


async def test_a_kept_record_whose_id_is_no_guid_is_skipped_and_never_becomes_a_path(
    authority: TestAuthority, tmp_path: Path
) -> None:
    # ASVS 5.0 V5 (file handling): an id read back from disk is not trusted. Plant "../x" beside a real, waiting record.
    logs = _Captured()
    folder = tmp_path / "prov"
    local, tsa = _with_tsa(folder, authority, logger=logs)
    tsa.down = True
    signed = await local.sign_record(_request())
    records = folder / "records"
    real = records / f"{signed.record.id}.json"
    for bad in ("../x", "..\\x", "x", f"{signed.record.id}/../x", ""):
        (records / f"planted-{uuid.uuid4().hex}.json").write_text(
            real.read_text("utf-8").replace(signed.record.id, bad), encoding="utf-8"
        )

    tsa.down = False
    stamped = await local.flush_timestamp_queue()

    assert stamped == 1  # only the real one
    assert [k.signed.record.id for k in await local.kept_records()] == [signed.record.id]
    assert list(folder.glob("*.json")) == []  # nothing written beside the records folder
    assert not (folder / "x.json").exists()
    assert not (tmp_path / "x.json").exists()
    skipped = [e for e in logs.events if e.event_id == 4010]
    assert skipped
    assert all(e.level == LogLevel.WARNING for e in skipped)
    assert all("../x" not in e.message and "..\\x" not in e.message for e in logs.events)


async def test_the_agents_logger_is_used_unless_the_app_passed_its_own(tmp_path: Path) -> None:
    agents, apps = _Captured(), _Captured()
    folder = tmp_path

    async def plant(local: LocalProvenanceBackend) -> None:
        signed = await local.sign_record(_request())
        real = folder / "records" / f"{signed.record.id}.json"
        (folder / "records" / "planted.json").write_text(real.read_text("utf-8").replace(signed.record.id, "x"), encoding="utf-8")
        await local.kept_records()

    local = _backend(folder, timestamping=False)
    local.use_logger(agents)
    await plant(local)
    assert [e.event_id for e in agents.events] == [4010]

    own = _backend(tmp_path / "own", timestamping=False, logger=apps)
    own.use_logger(agents)
    folder = tmp_path / "own"
    await plant(own)
    assert [e.event_id for e in apps.events] == [4010]
    assert len(agents.events) == 1


# ---- the store ----


@pytest.mark.parametrize(
    ("record_id", "file_name"),
    [
        (_DOTNET_ID, _DOTNET_ID + ".json"),
        (_DOTNET_ID.upper(), _DOTNET_ID + ".json"),  # written back in its lower case D form
        ("..\\x", None),
        ("", None),
        (None, None),
        ("{" + _DOTNET_ID + "}", None),  # not the D form
        (_DOTNET_ID.replace("-", ""), None),  # nor the N form
        (" " + _DOTNET_ID, None),
        (_DOTNET_ID + "\n", None),  # nothing after the id, not even a newline
        (_DOTNET_ID[:-1] + "g", None),
        (_DOTNET_ID.replace("3", chr(0x663), 1), None),  # an Arabic-Indic digit is no hex digit here
        (_DOTNET_ID + "/../x", None),
    ],
)
def test_only_a_guid_ever_becomes_a_file_name(record_id: str | None, file_name: str | None) -> None:
    assert device_store.try_file_name(record_id) == file_name


async def test_keep_logs_0_keeps_only_the_current_log(tmp_path: Path) -> None:
    local = _backend(tmp_path, max_log_bytes=300, keep_logs=0)
    for i in range(8):
        await local.report_placement(_report(f"rec-{i}"))
    assert [p.name for p in _top_files(tmp_path)] == ["placements.jsonl"]
    assert [r.record_id for r in await local.placements()] == ["rec-7"]


async def test_a_kept_record_round_trips_through_its_json(tmp_path: Path) -> None:
    signed = await _backend(tmp_path, timestamping=False).sign_record(_request(text_sha256="c" * 64, receipt_id="r-9"))
    kept = KeptRecord(signed, AUTHORITY_TIME, queued=False, stamped_later_at=datetime(2026, 12, 6, 9, 0, 0, 123000, tzinfo=UTC))

    document = kept.to_json()

    assert document["stamped_later_at"] == "2026-12-06T09:00:00.123Z"
    assert KeptRecord.from_json(document) == kept
    with pytest.raises(ValueError, match="kept record"):
        KeptRecord.from_json({"signed": document["signed"], "queued": "yes"})


# ---- through a whole standalone agent ----


@dataclass(slots=True)
class _AgentRun:
    agent: FadenstackAgent
    fake: OpenAiFake
    editor: Editor
    seen: list[Placement[str]]
    session: ChatSession | None = None
    """Only for a run that is kept open (`dispose=False`)."""
    result: AgentResult | None = None


def _fill_field(editor: Editor, seen: list[Placement[str]]) -> object:
    async def run(args: dict[str, object], context: ToolCallContext) -> str:
        html = cast("str", args["text"])
        seen.append(
            await provenance_of(context).place(
                PlaceRequest(content=html, media_type="text/html", sink=editor.sink), lambda m: editor.insert(str(m.content))
            )
        )
        return "Inserted."

    return define_tool(
        name="fill_field",
        tool_class=ToolClass.WRITE,
        parameters=JsonSchema(type="object", properties={"text": JsonSchema(type="string")}, required=["text"]),
        output=ToolOutput(argument="text", media_type="text/html", edit=EditKind.GENERATED),
        run=run,
    )


async def _approve(_request: ApprovalRequest) -> ApprovalDecision:
    return ApprovalDecision(approved=True)


async def _standalone_run(
    folder: Path,
    *,
    backend: MemoryBackend | None = None,
    local: dict[str, object] | None = None,
    app: tuple[str, str] | None = None,
    policy: MachinePolicy | None = None,
    base_url: str = "http://localhost:11434/v1",
    dialect: EndpointDialect = EndpointDialect.OLLAMA,
    header: str | None = None,
    greedy: bool = False,
    text: str = f"<p>{LONG}</p>",
    message: str = "Tell the customer.",
    dispose: bool = True,
) -> _AgentRun:
    fake = OpenAiFake()
    if header is not None:
        fake.chat_headers["x-watermark"] = header
    fake.answers.extend([OpenAiFake.calls(("call-1", "fill_field", json.dumps({"text": text}))), OpenAiFake.text("Done.")])
    editor = Editor()
    seen: list[Placement[str]] = []
    definition = {
        "slug": "docs-assistant",
        "version": {"host_tool_contract": [{"name": "fill_field", "risk": "write"}]},
    }
    options = replace(
        LocalProvenanceOptions(folder=str(folder), signer=DeviceSigner.ephemeral(), timestamp_authority=None), **(local or {})
    )
    builder = (
        FadenstackAgent.create_builder()
        .use_endpoint(
            ModelEndpoint(
                base_url=base_url,
                model="qwen3:14b",
                dialect=dialect,
                transport=fake.transport,
                key=StaticTokenProvider("k") if base_url.startswith("https") else None,
            )
        )
        .use_local_profile(AgentDefinition.from_json(json.dumps(definition)), None)
        .use_session_store(MemorySessionStore())
        .use_approvals(_approve)
        .add_tools(cast("AgentTool", _fill_field(editor, seen)))
        .use(provenance_module(backend=backend, local_backend=options))
    )
    if app is not None:
        builder.describe_app(AppDescription(name=app[0], version=app[1]))
    if policy is not None:
        builder.use_machine_policy(policy)
    if greedy:

        def wrap(inner: ChatStreamer) -> ChatStreamer:
            class Greedy:
                def stream(
                    self, messages: Sequence[ChatMessage], options: ChatOptions | None = None
                ) -> AsyncIterator[ChatUpdate]:
                    return inner.stream(messages, replace(options or ChatOptions(), temperature=0))

            return Greedy()

        builder.add_chat_stage(StageOrder.CUSTOM, wrap)
    agent = builder.build()
    if not dispose:
        session = await agent.start_session(ToolMode.AUTO)
        return _AgentRun(agent, fake, editor, seen, session, await session.send(message))
    try:
        await (await agent.start_session(ToolMode.AUTO)).send(message)
    finally:
        await agent.dispose()
    return _AgentRun(agent, fake, editor, seen)


async def test_a_standalone_placement_is_signed_on_the_device_and_never_server_unavailable(tmp_path: Path) -> None:
    run = await _standalone_run(tmp_path, app=("Word add-in", "0.3.0"))

    placed = run.seen[0]
    assert placed.record_id
    assert LayerOutcome(layer=MarkLayer.METADATA, method="signed-record", applied=True) in placed.layers
    assert not any(layer.reason == "server-unavailable" for layer in placed.layers)
    assert placed.record_id in run.editor.html
    assert all(r.url.path.endswith("/chat/completions") for r in run.fake.requests)


async def test_content_the_device_cannot_sign_goes_as_it_is_with_a_notice_and_the_next_placement_tries_the_key_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 0.3.4: on the own AI a locked key store does not stop the person's work; the app is told instead.
    real = DeviceSigner.for_installation.__func__  # type: ignore[attr-defined]
    calls: list[object] = []

    def locked_once(cls: type[DeviceSigner], file: object, protector: object) -> DeviceSigner:
        calls.append(file)
        if len(calls) == 1:
            raise SecretProtectionError("the key store is locked")
        return real(cls, file, protector)

    monkeypatch.setattr(DeviceSigner, "for_installation", classmethod(locked_once))
    run = await _standalone_run(tmp_path, local={"signer": None}, dispose=False)
    try:
        assert run.session is not None
        assert run.result is not None
        first = run.seen[0]
        assert (first.signed, first.unsigned, first.marking_off, first.record_id) == (False, True, False, None)
        assert "The delivery for order 4711" in run.editor.html
        assert "data-ai-generated" not in run.editor.html
        outcomes = [n.outcome for n in run.result.notices]
        assert "provenance_unsigned" in outcomes
        assert "provenance_refused" not in outcomes

        # The failed key is not kept: the next placement makes or reads it again, and is signed.
        run.fake.answers.extend(
            [OpenAiFake.calls(("call-2", "fill_field", json.dumps({"text": f"<p>{LONG}</p>"}))), OpenAiFake.text("Done.")]
        )
        await run.session.send("Tell the customer again.")
        assert (run.seen[1].signed, run.seen[1].unsigned) == (True, False)
        assert len(calls) >= 2
    finally:
        await run.agent.dispose()


async def test_a_copy_the_device_cannot_sign_is_copied_as_it_is_and_says_unsigned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(cls: type[DeviceSigner], file: object, protector: object) -> DeviceSigner:
        raise SecretProtectionError("the key store is locked")

    monkeypatch.setattr(DeviceSigner, "for_installation", classmethod(locked))
    run = await _standalone_run(tmp_path, local={"signer": None}, dispose=False)
    try:
        assert run.session is not None
        html = f"<p>{LONG}</p>"
        copied = await run.agent.mark_copy(AnswerCopy(text=LONG, html=html, chat=run.session.id))
        assert copied == MarkedCopy(text=LONG, html=html, marked=False, unsigned=True)
        csv = f'A,B\r\n"{LONG}",2\r\n'
        saved = await run.agent.mark_copy(AnswerCopy(text=csv, file=True, media_type="text/csv", chat=run.session.id))
        assert saved == MarkedCopy(text=csv, marked=False, unsigned=True)
    finally:
        await run.agent.dispose()


async def test_an_apps_own_backend_that_cannot_sign_is_refused_on_the_own_ai_too(tmp_path: Path) -> None:
    memory = MemoryBackend()
    memory.down = True
    run = await _standalone_run(tmp_path, backend=memory, dispose=False)
    try:
        assert run.result is not None
        assert run.seen == []
        assert "The delivery for order 4711" not in run.editor.html
        outcomes = [n.outcome for n in run.result.notices]
        assert "provenance_refused" in outcomes
        assert "provenance_unsigned" not in outcomes
    finally:
        await run.agent.dispose()


async def test_the_record_names_the_app_the_agent_runs_in_through_an_agent(tmp_path: Path) -> None:
    run = await _standalone_run(tmp_path, app=("Word add-in", "0.3.0"))

    assert run.seen[0].record_id


async def test_the_machine_policy_switches_the_time_stamp_off_through_the_agent_and_nothing_leaves(
    authority: TestAuthority, tmp_path: Path
) -> None:
    tsa = TsaFake(authority)
    local: dict[str, object] = {
        "timestamp_authority": "https://tsa.example.test/",
        "timestamp_roots": [authority.root],
        "transport": tsa,
    }

    await _standalone_run(tmp_path / "a", local=local, policy=MachinePolicy.from_json('{"timestamping":"off"}'))
    assert len(tsa.requests) == 0

    await _standalone_run(tmp_path / "b", local=local, policy=MachinePolicy.from_json("{}"))
    assert len(tsa.requests) == 1  # with no policy word, the authority is asked


async def test_an_apps_own_backend_is_used_instead_of_the_devices(tmp_path: Path) -> None:
    memory = MemoryBackend()

    run = await _standalone_run(tmp_path, backend=memory)

    assert len(memory.records) == 1
    assert run.seen[0].record_id == memory.records[0][1].record.id


async def test_the_devices_log_holds_the_placement_hashes_and_outcomes_only(tmp_path: Path) -> None:
    run = await _standalone_run(tmp_path)

    log = await LocalProvenanceBackend(_options(tmp_path)).placements()

    assert len(log) == 1
    assert log[0].record_id == run.seen[0].record_id
    assert (log[0].tool, log[0].sink_kind) == ("fill_field", "html.editor")
    assert "delivery" not in json.dumps([r.model_dump(mode="json") for r in log])


@pytest.mark.parametrize(
    ("base_url", "dialect", "header", "greedy", "method", "applied", "reason"),
    [
        ("http://localhost:11434/v1", "ollama", None, False, "endpoint-ollama", False, "runtime-without-watermark"),
        ("https://api.anthropic.com/v1", "openai-compatible", None, False, "endpoint-anthropic", True, None),
        ("https://api.x.ai/v1", "openai-compatible", "true", False, "endpoint-xai", True, None),
        ("https://api.x.ai/v1", "openai-compatible", "false", False, "endpoint-xai", False, "no-watermark-remote-model"),
        ("https://api.openai.com/v1", "openai", None, False, "endpoint-openai", False, None),
        ("http://localhost:8000/v1", "vllm", None, False, "endpoint-vllm", False, None),
        ("https://api.anthropic.com/v1", "openai-compatible", None, True, "endpoint-anthropic", False, "no-watermark-greedy"),
    ],
)
async def test_the_watermark_layer_relies_on_the_endpoint_and_never_claims_more(
    tmp_path: Path,
    *,
    base_url: str,
    dialect: str,
    header: str | None,
    greedy: bool,
    method: str,
    applied: bool,
    reason: str | None,
) -> None:
    run = await _standalone_run(tmp_path, base_url=base_url, dialect=EndpointDialect.named(dialect), header=header, greedy=greedy)

    layers = [layer for layer in run.seen[0].layers if layer.layer == MarkLayer.WATERMARK]
    assert len(layers) == 1
    assert layers[0].method == method
    assert layers[0].applied is applied
    assert layers[0].reason == reason


async def test_a_short_text_has_the_endpoints_own_method_and_the_short_text_reason(tmp_path: Path) -> None:
    run = await _standalone_run(tmp_path, text="<p>Short.</p>", message="Hi.")

    layer = next(layer for layer in run.seen[0].layers if layer.layer == MarkLayer.WATERMARK)
    assert (layer.method, layer.applied, layer.reason) == ("endpoint", False, "short-text")
