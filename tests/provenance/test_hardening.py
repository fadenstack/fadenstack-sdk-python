"""Hardening checks: linear time on untrusted text, and the other fixes that came out of review."""

from __future__ import annotations

import json
import random
import re
import stat
import sys
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import NameOID

from fadenstack.client import EditKind, ProvenancePolicy, RecordRequest
from fadenstack.provenance import ProvenanceReader, device_store, read_office_custom_xml_part
from fadenstack.provenance.content import JS_SPACE, decode_entities
from fadenstack.provenance.der import DerError, DerReader, oid_text
from fadenstack.provenance.device_signer import DeviceSigner, canonical_json, from_base64_url, to_base64_url
from fadenstack.provenance.local_backend import DEVICE_CLOCK_TIME, LocalProvenanceBackend, LocalProvenanceOptions
from fadenstack.provenance.markers.html_attribute import _start_tags  # pyright: ignore[reportPrivateUsage]
from fadenstack.provenance.markers.unicode_text import invisible_mark, invisible_record_ids
from fadenstack.provenance.policy import resolved_policy, tighten_policy
from fadenstack.provenance.reader_text import reader_text
from fadenstack.provenance.rfc3161 import _chains  # pyright: ignore[reportPrivateUsage]
from fadenstack.provenance.x509 import Certificate, parse_certificate

_ONE_MEGABYTE = 1_000_000
_BOUND = 10.0
"""Seconds. The linear paths take well under one; a quadratic one takes minutes."""

_S = f"[{JS_SPACE}]"
_NOT_S = f"[^{JS_SPACE}"
_TYPESCRIPT_START_TAG = re.compile(
    rf"<[a-zA-Z]{_NOT_S}/>]*((?:{_S}+{_NOT_S}=/>]+(?:{_S}*={_S}*(?:\"[^\"]*\"|'[^']*'|{_NOT_S}\"'=<>`]+))?)*){_S}*/?>"
)
"""TypeScript's start tag regex, kept here as the reference the linear scan must agree with."""


def _seconds(call: object) -> float:
    started = time.perf_counter()
    assert callable(call)
    call()
    return time.perf_counter() - started


@pytest.mark.timing
def test_invisible_marks_are_read_in_linear_time() -> None:
    text = "\ufeff" * _ONE_MEGABYTE
    assert _seconds(lambda: invisible_record_ids(text)) < _BOUND
    marked = ("\ufeff\ufe00" * 50_000) + invisible_mark("0d8f2c1e-3b4a-4c5d-8e6f-7a8b9c0d1e2f")
    assert _seconds(lambda: invisible_record_ids(marked)) < _BOUND
    assert invisible_record_ids(marked) == ["0d8f2c1e-3b4a-4c5d-8e6f-7a8b9c0d1e2f"]


@pytest.mark.timing
@pytest.mark.parametrize("piece", ["<a ", "<a", "<a b='", '<a b="', "<a b=c ", "<a b = ", "<a b=c/", "<a  "])
def test_start_tags_are_read_in_linear_time(piece: str) -> None:
    html = piece * (_ONE_MEGABYTE // len(piece))
    assert _seconds(lambda: list(_start_tags(html))) < _BOUND


@pytest.mark.timing
@pytest.mark.parametrize("piece", ["[", "[a](", "[a][", "![", "[[]", "(", "\\["])
def test_markdown_is_read_in_linear_time(piece: str) -> None:
    text = piece * (_ONE_MEGABYTE // len(piece))
    assert _seconds(lambda: reader_text(text, "text/markdown")) < _BOUND


def test_start_tag_scan_finds_what_the_typescript_regex_finds() -> None:
    pieces = [
        "<a",
        "<b",
        " ",
        "  ",
        "\t",
        "x",
        "y=",
        "=",
        "'",
        '"',
        "'v'",
        '"v"',
        "/",
        ">",
        "<",
        "`",
        "id=",
        "data-id=v",
        "\ufeff",
        "\u00a0",
    ]
    generator = random.Random(20261206)  # noqa: S311 -- a fixed seed, not a secret
    for _ in range(4000):
        html = "".join(generator.choice(pieces) for _ in range(generator.randint(1, 14)))
        expected = [match.group(1) or "" for match in _TYPESCRIPT_START_TAG.finditer(html)]
        assert list(_start_tags(html)) == expected, html


# -- exceptions that must not escape ----------------------------------------------------------------


@pytest.mark.parametrize("entity", ["&#" + "9" * 5000 + ";", "&#x" + "f" * 5000 + ";", "&#99999999;", "&#x110000;"])
def test_a_numeric_entity_longer_than_any_code_point_stays_as_written(entity: str) -> None:
    assert decode_entities(entity) == entity


def test_numeric_entities_with_leading_zeros_still_decode() -> None:
    assert decode_entities("&#00000000065;&#x0000041;&#0;") == "AA\x00"


@pytest.mark.parametrize("text", ["[" * 200_000, '{"record":' * 200_000])
def test_a_sidecar_nested_too_deep_names_nothing(text: str) -> None:
    assert ProvenanceReader().from_sidecar(text) == []


def test_a_record_or_a_log_line_nested_too_deep_costs_only_that_entry(tmp_path: Path) -> None:
    records = tmp_path / device_store.RECORDS_FOLDER_NAME
    records.mkdir()
    good: dict[str, object] = {"signed": {"record": {"id": "0d8f2c1e-3b4a-4c5d-8e6f-7a8b9c0d1e2f"}}}
    (records / "0d8f2c1e-3b4a-4c5d-8e6f-7a8b9c0d1e2f.json").write_text(json.dumps(good), encoding="utf-8")
    (records / "deep.json").write_text('{"id":' + "[" * 200_000, encoding="utf-8")
    assert device_store.read_records(tmp_path) == [good]
    (tmp_path / device_store.PLACEMENTS_FILE_NAME).write_text("[" * 200_000 + '\n{"ok":1}\n', encoding="utf-8")
    assert device_store.read_placements(tmp_path, 0) == [{"ok": 1}]


def test_an_object_identifier_with_an_over_long_arc_is_refused() -> None:
    content = b"\x2a" + b"\x81" * 40 + b"\x01"
    with pytest.raises(DerError):
        oid_text(DerReader(b"\x06" + bytes([len(content)]) + content).next())
    uuid_arc = b"\x69" + b"\xff" * 18 + b"\x7f"  # 2.25.<128-bit>: the longest arc a certificate holds
    assert oid_text(DerReader(b"\x06" + bytes([len(uuid_arc)]) + uuid_arc).next()).startswith("2.25.")


# -- the chain walk ----------------------------------------------------------------------------------


def _certificate(
    subject: str, issuer: str, key: ec.EllipticCurvePrivateKey, signing_key: ec.EllipticCurvePrivateKey, serial: int
) -> bytes:
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)]))
        .public_key(key.public_key())
        .serial_number(serial)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    )
    return builder.sign(signing_key, hashes.SHA256()).public_bytes(serialization.Encoding.DER)


def _cross_signed(count: int) -> tuple[Certificate, list[Certificate]]:
    """A signer and `count` different CA certificates of one name and key (cross-signed, as CAs reissue), each of which
    signs every other: the shape that makes a naive walk try every order of them."""
    ca_key = ec.generate_private_key(ec.SECP256R1())
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    cas = [parse_certificate(_certificate("Test CA", "Test CA", ca_key, ca_key, 100 + i)) for i in range(count)]
    return parse_certificate(_certificate("Test signer", "Test CA", leaf_key, ca_key, 1)), cas


@pytest.mark.timing
@pytest.mark.parametrize("count", [1, 2, 16])
def test_the_chain_walk_over_many_certificates_that_issue_each_other_ends_at_once(count: int) -> None:
    signer, cas = _cross_signed(count)
    started = time.perf_counter()
    assert _chains(signer, cas, [], datetime.now(UTC)) is False  # no anchor: no chain, and quickly
    assert time.perf_counter() - started < 1.0
    anchor = cas[-1]
    assert _chains(signer, cas, [anchor], datetime.now(UTC)) is True  # the anchor is one of them: a chain, as before


def test_the_chain_walk_finds_a_chain_through_an_intermediate() -> None:
    root_key = ec.generate_private_key(ec.SECP256R1())
    middle_key = ec.generate_private_key(ec.SECP256R1())
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    root = parse_certificate(_certificate("Root", "Root", root_key, root_key, 1))
    middle = parse_certificate(_certificate("Middle", "Root", middle_key, root_key, 2))
    leaf = parse_certificate(_certificate("Leaf", "Middle", leaf_key, middle_key, 3))
    decoys = [parse_certificate(_certificate("Middle", "Root", middle_key, root_key, 10 + i)) for i in range(10)]
    now = datetime.now(UTC)
    assert _chains(leaf, [middle, *decoys], [root], now) is True
    assert _chains(leaf, decoys, [root], now) is True  # a decoy of the same name and key is as good
    assert _chains(leaf, [], [root], now) is False


# -- the device signer and canonical JSON ------------------------------------------------------------


def test_a_jws_whose_parts_start_with_a_byte_order_mark_still_verifies() -> None:
    signer = DeviceSigner.ephemeral()
    parts = signer.sign({"id": "r-1"}).split(".")
    bom = b"\xef\xbb\xbf"
    header = to_base64_url(bom + from_base64_url(parts[0]))
    payload = to_base64_url(bom + from_base64_url(parts[1]))
    signing_input = f"{header}.{payload}"
    der = signer._key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))  # pyright: ignore[reportPrivateUsage]
    r, s = decode_dss_signature(der)
    jws = f"{signing_input}.{to_base64_url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    assert DeviceSigner.verify(jws) == {"id": "r-1"}


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (1.2345678901234568e20, "123456789012345680000"),
        (123456789012345678.0, "123456789012345680"),
        (2.0**53, "9007199254740992"),
        (2.0**60, "1152921504606847000"),
        (1e20, "100000000000000000000"),
        (1e21, "1e+21"),
        (1.5e21, "1.5e+21"),
        (-1.5e25, "-1.5e+25"),
        (1e100, "1e+100"),
        (1.7976931348623157e308, "1.7976931348623157e+308"),
        (0.000001, "0.000001"),
        (0.000001234, "0.000001234"),
        (1e-7, "1e-7"),
        (1.5e-7, "1.5e-7"),
        (-2.5e-10, "-2.5e-10"),
        (5e-324, "5e-324"),
        (-0.0, "0"),
        (0.0, "0"),
        (0.1 + 0.2, "0.30000000000000004"),
        (100.0, "100"),
        (-123.456, "-123.456"),
        (0.5, "0.5"),
        (float("nan"), "null"),
        (float("inf"), "null"),
        (float("-inf"), "null"),
    ],
)
def test_canonical_json_writes_a_float_as_javascript_does(value: float, text: str) -> None:
    assert canonical_json(value) == text
    assert canonical_json({"n": value}) == '{"n":' + text + "}"


# -- smaller points ----------------------------------------------------------------------------------


def test_the_placement_log_is_created_owner_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[Path] = []

    def record(file: str | Path) -> None:
        made.append(Path(file))

    monkeypatch.setattr(device_store, "require_owner_only", record)
    lock = threading.Lock()
    device_store.append_placement(tmp_path, {"n": 1}, 1_000_000, 1, lock)
    device_store.append_placement(tmp_path, {"n": 2}, 1_000_000, 1, lock)
    assert made == [tmp_path / device_store.PLACEMENTS_FILE_NAME]  # once, when it was created, before anything was written
    assert device_store.read_placements(tmp_path, 1) == [{"n": 1}, {"n": 2}]
    if sys.platform != "win32":
        assert stat.S_IMODE((tmp_path / device_store.PLACEMENTS_FILE_NAME).stat().st_mode) == 0o600


def test_an_exempt_edit_kind_the_sdk_does_not_know_is_ignored() -> None:
    unknown = ProvenancePolicy.model_construct(exempt_edit_kinds=("translated", "invented"))  # pyright: ignore[reportArgumentType]
    assert resolved_policy(unknown).exempt_edit_kinds == (EditKind.TRANSLATED,)
    told: list[str] = []
    server = ProvenancePolicy(exempt_edit_kinds=(EditKind.TRANSLATED,))
    local = ProvenancePolicy.model_construct(exempt_edit_kinds=("translated", "invented"))  # pyright: ignore[reportArgumentType]
    tightened = tighten_policy(server, local, told.append)
    assert tightened.exempt_edit_kinds == (EditKind.TRANSLATED,)
    assert told == ["exempt_edit_kinds invented: the server's policy marks them."]


def test_an_office_record_attribute_is_not_found_inside_a_longer_name() -> None:
    wrong = "11111111-1111-4111-8111-111111111111"
    right = "0d8f2c1e-3b4a-4c5d-8e6f-7a8b9c0d1e2f"
    part = (
        f'<provenance xmlns="https://fadenstack.com/ns/provenance/1.0"><record data-id="{wrong}" id="{right}" '
        f'anchor="FADEN_AI_0123456789abcdef01234567">jws</record></provenance>'
    )
    assert [r.record_id for r in read_office_custom_xml_part(part)] == [right]


class _Endless(httpx2.AsyncByteStream):
    """An answer that never ends: 64 KiB at a time, counting what was read."""

    def __init__(self) -> None:
        self.chunks = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for _ in range(1000):
            self.chunks += 1
            yield b"\x00" * 65536


async def test_a_time_stamp_answer_beyond_one_mebibyte_is_a_bad_answer_read_no_further(tmp_path: Path) -> None:
    stream = _Endless()

    class Transport(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, stream=stream)

    options = replace(
        LocalProvenanceOptions(folder=str(tmp_path), signer=DeviceSigner.ephemeral()),
        timestamp_authority="https://tsa.example.test/",
        transport=Transport(),
    )
    local = LocalProvenanceBackend(options)
    await local.sign_record(_request())
    kept = await local.kept_records()
    assert [(k.time_source, k.queued) for k in kept] == [(DEVICE_CLOCK_TIME, True)]
    assert 16 <= stream.chunks <= 20  # 1 MiB is 16 chunks; the answer was not read to its end


def _request() -> RecordRequest:
    return RecordRequest(content_sha256="a" * 64, media_type="text/plain", edit_kind=EditKind.GENERATED, model="qwen3:14b")
