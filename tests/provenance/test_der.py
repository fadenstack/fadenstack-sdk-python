"""The DER reader and writer and the X.509 reader that the time-stamp check rests on: what they refuse, and the limits they keep.
TypeScript: `@fadenstack/provenance` has no test file of its own for `der.ts` and `x509.ts` (`local.test.ts` exercises them
through the time-stamp checks); these cases pin the refusals the TypeScript code makes.

Not yet ported: none.
Not portable: none.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from fadenstack.provenance.der import (
    DerError,
    DerNode,
    DerReader,
    Tag,
    generalized_time,
    integer_bytes,
    integer_number,
    object_identifier,
    oid_text,
    read_time,
    sequence,
    small_integer,
    tlv,
    utc_time,
)
from fadenstack.provenance.x509 import has_extended_key_usage, is_ca, parse_certificate, subject_key_identifier, valid_at

from .tsa_authority import AnswerOptions, TestAuthority


def test_a_value_reads_back_with_its_tag_content_and_whole_encoding() -> None:
    encoded = tlv(Tag.OCTET_STRING, b"abc") + tlv(Tag.INTEGER, b"\x05")
    reader = DerReader(encoded)

    first = reader.next()

    assert (first.tag, first.content, first.raw) == (Tag.OCTET_STRING, b"abc", encoded[:5])
    assert reader.peek_tag() == Tag.INTEGER
    assert reader.expect(Tag.INTEGER).content == b"\x05"
    assert not reader.has_data
    with pytest.raises(DerError):
        reader.peek_tag()


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x30",
        bytes([0x30, 0x80, 0x00, 0x00]),  # an indefinite length (BER)
        bytes([0x30, 0x85, 1, 0, 0, 0, 0]),  # more than four length bytes
        bytes([0x30, 0x82, 0x01]),  # the length bytes are cut short
        bytes([0x30, 0x05, 1, 2]),  # the content is cut short
        bytes([0x1F, 0x01, 0x00]),  # a high tag number
    ],
)
def test_what_is_not_der_is_refused(data: bytes) -> None:
    with pytest.raises(DerError):
        DerReader(data).next()


def test_a_long_form_length_reads() -> None:
    content = bytes(300)
    node = DerReader(tlv(Tag.OCTET_STRING, content)).next()
    assert node.content == content


def test_the_wrong_tag_is_refused() -> None:
    with pytest.raises(DerError, match="Expected tag 48, found 2"):
        DerReader(small_integer(1)).expect(Tag.SEQUENCE)


@pytest.mark.parametrize("oid", ["2.16.840.1.101.3.4.2.1", "1.2.840.113549.1.1.11", "2.5.4.3", "1.3.6.1.5.5.7.3.8", "2.999.3"])
def test_an_object_identifier_reads_back(oid: str) -> None:
    assert oid_text(DerReader(object_identifier(oid)).next()) == oid


@pytest.mark.parametrize("oid", ["", "1", "1.x", "1.-2", "a.b"])
def test_what_is_no_object_identifier_is_refused_by_the_writer(oid: str) -> None:
    with pytest.raises(DerError):
        object_identifier(oid)


def test_integers_read_unsigned_and_minimal() -> None:
    assert integer_bytes(DerNode(Tag.INTEGER, bytes([0, 0x80]), b"")) == bytes([0x80])
    assert integer_number(DerReader(small_integer(300)).next()) == 300
    with pytest.raises(DerError, match="Negative"):
        integer_bytes(DerNode(Tag.INTEGER, bytes([0x80]), b""))
    with pytest.raises(DerError, match="too large"):
        integer_number(DerReader(tlv(Tag.INTEGER, bytes([0x00, 0x80, 0, 0, 0]))).next())
    with pytest.raises(DerError):
        integer_bytes(DerNode(Tag.INTEGER, b"", b""))


def test_times_read_back_in_both_forms() -> None:
    moment = datetime(2031, 7, 9, 13, 5, 59, tzinfo=UTC)
    assert read_time(DerReader(utc_time(moment)).next()) == moment
    assert read_time(DerReader(generalized_time(moment)).next()) == moment
    # UTCTime's two-digit year: 50 to 99 is 19xx, 00 to 49 is 20xx
    assert read_time(DerReader(tlv(Tag.UTC_TIME, b"500101000000Z")).next()) == datetime(1950, 1, 1, tzinfo=UTC)
    assert read_time(DerReader(tlv(Tag.UTC_TIME, b"491231235959Z")).next()) == datetime(2049, 12, 31, 23, 59, 59, tzinfo=UTC)


def test_times_follow_javascripts_lenient_date_where_the_form_is_right() -> None:
    # 31 February is 3 March, and a second of 60 is the next minute, as `Date.UTC` has them
    assert read_time(DerReader(tlv(Tag.GENERALIZED_TIME, b"20270231000000Z")).next()) == datetime(2027, 3, 3, tzinfo=UTC)
    assert read_time(DerReader(tlv(Tag.GENERALIZED_TIME, b"20261231235960Z")).next()) == datetime(2027, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("tag", "text"),
    [
        (Tag.UTC_TIME, b"26120100000Z"),  # too short
        (Tag.UTC_TIME, b"261201000000"),  # no Z
        (Tag.UTC_TIME, b"261201000000+0100"),  # an offset
        (Tag.UTC_TIME, b"261301000000Z"),  # month 13
        (Tag.UTC_TIME, b"261200000000Z"),  # day 0
        (Tag.UTC_TIME, b"261201240000Z"),  # hour 24
        (Tag.UTC_TIME, b"26120100600Z0"),
        (Tag.GENERALIZED_TIME, b"20261201000000.5Z"),  # a fraction
        (Tag.GENERALIZED_TIME, b"2026120100000Z"),
        (
            Tag.GENERALIZED_TIME,
            (chr(0x662) + chr(0x660) + chr(0x662) + chr(0x666) + "1201000000Z").encode(),
        ),
        (Tag.UTC_TIME, b"261201000000Z\n"),
        (Tag.INTEGER, b"261201000000Z"),  # not a time at all
    ],
)
def test_a_time_in_another_form_is_refused(tag: int, text: bytes) -> None:
    with pytest.raises(DerError, match="Not a time"):
        read_time(DerNode(tag, text, b""))


@pytest.fixture(scope="module")
def authority() -> TestAuthority:
    return TestAuthority.create()


def test_a_certificate_reads_apart(authority: TestAuthority) -> None:
    root = parse_certificate(authority.root)

    assert root.raw == authority.root
    assert root.issuer == root.subject  # self-signed
    assert is_ca(root)
    assert not has_extended_key_usage(root, "1.3.6.1.5.5.7.3.8")
    assert subject_key_identifier(root) is None
    assert root.signature_algorithm == "1.2.840.10045.4.3.2"
    assert valid_at(root, datetime.now(UTC))
    assert not valid_at(root, datetime(2000, 1, 1, tzinfo=UTC))
    assert root.not_before < root.not_after


def test_a_certificate_that_is_not_one_is_refused(authority: TestAuthority) -> None:
    for data in (b"", bytes([1, 2, 3]), sequence(small_integer(1)), authority.root[:-5], authority.root[:40]):
        with pytest.raises(DerError):
            parse_certificate(data)


def test_the_time_stamping_purpose_and_the_key_id_are_read_from_the_answers_certificate(authority: TestAuthority) -> None:
    answer = authority.answer(_request(), AnswerOptions(chain="intermediate"))
    certificates = _certificates_of(answer)

    assert len(certificates) == 2  # the TSA's own, and the intermediate
    tsa, intermediate = (parse_certificate(c) for c in certificates)
    assert has_extended_key_usage(tsa, "1.3.6.1.5.5.7.3.8")
    assert not is_ca(tsa)
    assert is_ca(intermediate)
    assert subject_key_identifier(tsa) is not None
    assert len(subject_key_identifier(tsa) or b"") == 20


def _request() -> bytes:
    from fadenstack.provenance.rfc3161 import Rfc3161  # noqa: PLC0415

    return Rfc3161.request(bytes(32), bytes([0x41, 1, 2, 3, 4, 5, 6, 7]))


def _certificates_of(answer: bytes) -> list[bytes]:
    signed_data = DerReader(answer).open(Tag.SEQUENCE)
    signed_data.next()  # the status
    content_info = signed_data.open(Tag.SEQUENCE)
    content_info.next()
    body = content_info.open(Tag.CONTEXT0).open(Tag.SEQUENCE)
    body.next()
    body.next()
    body.next()
    certificate_set = body.open(Tag.CONTEXT0)
    out: list[bytes] = []
    while certificate_set.has_data:
        out.append(certificate_set.next().raw)
    return out
