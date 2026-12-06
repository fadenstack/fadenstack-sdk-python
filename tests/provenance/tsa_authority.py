"""A real time-stamp authority for the tests, made with the `cryptography` package and the SDK's own DER writer (TypeScript:
`packages/provenance/test/tsaAuthority.ts`; .NET: `TestAuthority` in `LocalProvenanceTests`): a root CA (ECDSA P-256,
self-signed), an intermediate CA (ECDSA P-384), and a TSA certificate (RSA 2048, PKCS#1 v1.5, the time-stamping purpose) it signs
the token with. `answer` reads a `TimeStampReq` and returns a `TimeStampResp` holding a CMS `SignedData` over a `TSTInfo`, with
signed attributes, the certificates and an IssuerAndSerialNumber. The options break one thing at a time.

`TsaFake` is the authority behind an `httpx2` transport: it records what it was asked, can be taken offline, and can hold an
answer back. No request ever leaves the machine.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final, Literal, TypeAlias

import httpx2
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from fadenstack.provenance.der import (
    DerReader,
    Tag,
    bit_string,
    boolean,
    concat,
    explicit0,
    generalized_time,
    integer_bytes,
    minimal,
    nul,
    object_identifier,
    octet_string,
    sequence,
    set_,
    small_integer,
    tlv,
    unsigned_integer,
    utc_time,
    utf8_string,
)

__all__ = ["AnswerOptions", "ChainKind", "SentRequest", "TestAuthority", "TsaFake"]

_SHA256: Final = "2.16.840.1.101.3.4.2.1"
_SIGNED_DATA: Final = "1.2.840.113549.1.7.2"
_TST_INFO: Final = "1.2.840.113549.1.9.16.1.4"
_CONTENT_TYPE: Final = "1.2.840.113549.1.9.3"
_MESSAGE_DIGEST: Final = "1.2.840.113549.1.9.4"
_SHA256_WITH_RSA: Final = "1.2.840.113549.1.1.11"
_ECDSA_WITH_SHA256: Final = "1.2.840.10045.4.3.2"
_ECDSA_WITH_SHA384: Final = "1.2.840.10045.4.3.3"
_COMMON_NAME: Final = "2.5.4.3"
_BASIC_CONSTRAINTS: Final = "2.5.29.19"
_EXTENDED_KEY_USAGE: Final = "2.5.29.37"
_SUBJECT_KEY_IDENTIFIER: Final = "2.5.29.14"
_TIME_STAMPING: Final = "1.3.6.1.5.5.7.3.8"

ChainKind: TypeAlias = Literal["root", "intermediate", "intermediateNotCa", "untrusted", "noEku", "expired"]
"""Which certificate chain the token carries."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerOptions:
    """What to break in an answer, one thing at a time."""

    tamper: bool = False
    """Flips a byte in the signature."""
    wrong_hash: bool = False
    """Answers over another hash than the one asked for."""
    wrong_nonce: bool = False
    """Answers with another nonce than the one sent."""
    status: int = 0
    """The `PKIStatus`; 2 and above is a refusal, with no token."""
    chain: ChainKind = "root"
    """The certificate the TSA signs with (default `root`: issued by the trusted root)."""
    subject_key_identifier: bool = False
    """The signer is named by its subject key identifier instead of issuer and serial number."""
    wrong_content_type: bool = False
    """The CMS's signed attributes name another content type than the TSTInfo."""
    wrong_message_digest: bool = False
    """The CMS's message digest is not the digest of the TSTInfo."""
    no_signed_attributes: bool = False
    """The token is not signed over its attributes: no signed attributes at all."""


@dataclass(frozen=True, slots=True)
class _Signer:
    key: ec.EllipticCurvePrivateKey
    kind: Literal["p256", "p384"]


def _name(cn: str) -> bytes:
    return sequence(set_(sequence(object_identifier(_COMMON_NAME), utf8_string(cn))))


def _signature_algorithm(kind: Literal["p256", "p384", "rsa"]) -> bytes:
    if kind == "rsa":
        return sequence(object_identifier(_SHA256_WITH_RSA), nul())
    return sequence(object_identifier(_ECDSA_WITH_SHA256 if kind == "p256" else _ECDSA_WITH_SHA384))


def _to_der_signature(der: bytes, size: int) -> bytes:
    r, s = decode_dss_signature(der)
    return sequence(unsigned_integer(minimal(r.to_bytes(size, "big"))), unsigned_integer(minimal(s.to_bytes(size, "big"))))


def _spki(key: ec.EllipticCurvePrivateKey | rsa.RSAPrivateKey) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _certificate(
    *,
    serial: int,
    subject: str,
    issuer: str,
    spki: bytes,
    sign_with: _Signer,
    not_before: datetime,
    not_after: datetime,
    ca: bool,
    time_stamping: bool,
    key_id: bytes | None = None,
) -> bytes:
    extensions: list[bytes] = []
    if ca:
        extensions.append(sequence(object_identifier(_BASIC_CONSTRAINTS), boolean(True), octet_string(sequence(boolean(True)))))
    if time_stamping:
        extensions.append(
            sequence(
                object_identifier(_EXTENDED_KEY_USAGE),
                boolean(True),
                octet_string(sequence(object_identifier(_TIME_STAMPING))),
            )
        )
    if key_id is not None:
        extensions.append(sequence(object_identifier(_SUBJECT_KEY_IDENTIFIER), octet_string(octet_string(key_id))))
    to_be_signed = sequence(
        explicit0(small_integer(2)),
        unsigned_integer(minimal(bytes([serial]))),
        _signature_algorithm(sign_with.kind),
        _name(issuer),
        sequence(utc_time(not_before), generalized_time(not_after)),
        _name(subject),
        spki,
        tlv(Tag.CONTEXT3, sequence(*extensions)),
    )
    digest = hashes.SHA256() if sign_with.kind == "p256" else hashes.SHA384()
    size = 32 if sign_with.kind == "p256" else 48
    signature = _to_der_signature(sign_with.key.sign(to_be_signed, ec.ECDSA(digest)), size)
    return sequence(to_be_signed, _signature_algorithm(sign_with.kind), bit_string(signature))


@dataclass(frozen=True, slots=True)
class _TsaSet:
    signer: bytes
    others: tuple[bytes, ...]


class TestAuthority:
    """The authority: its roots, and a TSA that signs tokens. Make one with `create()` (key generation takes a moment)."""

    __test__ = False

    def __init__(
        self, root: bytes, other_root: bytes, tsa_key: rsa.RSAPrivateKey, tsa: dict[str, _TsaSet], key_id: bytes
    ) -> None:
        self.root = root
        """The trusted root's certificate, DER: the `timestamp_roots` of a backend that trusts this authority."""
        self.other_root = other_root
        """The root nobody trusts."""
        self._tsa_key = tsa_key
        self._tsa = tsa
        self._key_id = key_id
        self._serial = 1000

    @classmethod
    def create(cls) -> TestAuthority:
        now = datetime.now(UTC)
        day = timedelta(days=1)
        before = now - 30 * day
        after = now + 365 * day
        root_key = ec.generate_private_key(ec.SECP256R1())
        other_key = ec.generate_private_key(ec.SECP256R1())
        intermediate_key = ec.generate_private_key(ec.SECP384R1())
        bad_intermediate_key = ec.generate_private_key(ec.SECP384R1())
        by_root = _Signer(root_key, "p256")
        root = _certificate(
            serial=1,
            subject="Test Root",
            issuer="Test Root",
            spki=_spki(root_key),
            sign_with=by_root,
            not_before=before,
            not_after=after,
            ca=True,
            time_stamping=False,
        )
        other_root = _certificate(
            serial=2,
            subject="Other Root",
            issuer="Other Root",
            spki=_spki(other_key),
            sign_with=_Signer(other_key, "p256"),
            not_before=before,
            not_after=after,
            ca=True,
            time_stamping=False,
        )
        intermediate = _certificate(
            serial=3,
            subject="Test Intermediate",
            issuer="Test Root",
            spki=_spki(intermediate_key),
            sign_with=by_root,
            not_before=before,
            not_after=after,
            ca=True,
            time_stamping=False,
        )
        bad_intermediate = _certificate(
            serial=4,
            subject="Test Not A CA",
            issuer="Test Root",
            spki=_spki(bad_intermediate_key),
            sign_with=by_root,
            not_before=before,
            not_after=after,
            ca=False,
            time_stamping=False,
        )

        # The TSA's RSA key, one for every variant of its certificate.
        tsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        spki = _spki(tsa_key)
        key_id = hashlib.sha1(spki, usedforsecurity=False).digest()

        def tsa(
            serial: int,
            issuer: str,
            sign_with: _Signer,
            *,
            time_stamping: bool = True,
            not_before: datetime = before,
            not_after: datetime = after,
        ) -> bytes:
            return _certificate(
                serial=serial,
                subject="Test TSA",
                issuer=issuer,
                spki=spki,
                sign_with=sign_with,
                not_before=not_before,
                not_after=not_after,
                ca=False,
                time_stamping=time_stamping,
                key_id=key_id,
            )

        return cls(
            root,
            other_root,
            tsa_key,
            {
                "root": _TsaSet(tsa(10, "Test Root", by_root), ()),
                "intermediate": _TsaSet(tsa(11, "Test Intermediate", _Signer(intermediate_key, "p384")), (intermediate,)),
                "intermediateNotCa": _TsaSet(
                    tsa(12, "Test Not A CA", _Signer(bad_intermediate_key, "p384")), (bad_intermediate,)
                ),
                "untrusted": _TsaSet(tsa(13, "Other Root", _Signer(other_key, "p256")), (other_root,)),
                "noEku": _TsaSet(tsa(14, "Test Root", by_root, time_stamping=False), ()),
                "expired": _TsaSet(tsa(15, "Test Root", by_root, not_before=now - 60 * day, not_after=now - day), ()),
            },
            key_id,
        )

    def answer(self, request_bytes: bytes, options: AnswerOptions | None = None) -> bytes:
        """The answer to a `TimeStampReq`."""
        options = AnswerOptions() if options is None else options
        request = DerReader(request_bytes).open(Tag.SEQUENCE)
        request.expect(Tag.INTEGER)  # version
        imprint = request.open(Tag.SEQUENCE)
        imprint.expect(Tag.SEQUENCE)
        digest = imprint.expect(Tag.OCTET_STRING).content
        nonce = integer_bytes(request.expect(Tag.INTEGER))
        status = options.status
        if status >= 2:
            return sequence(sequence(small_integer(status)))

        answered_hash = bytes(b ^ 0xFF for b in digest) if options.wrong_hash else digest
        answered_nonce = minimal(nonce[:-1] + bytes([nonce[-1] ^ 0x01])) if options.wrong_nonce else nonce
        serial = self._serial
        self._serial += 1
        info = sequence(
            small_integer(1),
            object_identifier("1.2.3.4"),
            sequence(sequence(object_identifier(_SHA256)), octet_string(answered_hash)),
            unsigned_integer(minimal(bytes([(serial >> 8) & 0x7F, serial & 0xFF]))),
            generalized_time(datetime.now(UTC)),
            unsigned_integer(answered_nonce),
        )
        chain = self._tsa[options.chain]

        info_digest = hashlib.sha256(info).digest()
        attributes = concat(
            sequence(
                object_identifier(_CONTENT_TYPE),
                set_(object_identifier("1.2.840.113549.1.7.1" if options.wrong_content_type else _TST_INFO)),
            ),
            sequence(
                object_identifier(_MESSAGE_DIGEST),
                set_(octet_string(bytes(b ^ 0x01 for b in info_digest) if options.wrong_message_digest else info_digest)),
            ),
        )
        signature = bytearray(self._tsa_key.sign(tlv(Tag.SET, attributes), padding.PKCS1v15(), hashes.SHA256()))
        if options.tamper:
            signature[len(signature) // 2] ^= 0x01

        signer = DerReader(chain.signer).open(Tag.SEQUENCE).open(Tag.SEQUENCE)
        signer.expect(Tag.CONTEXT0)  # version
        serial_node = signer.expect(Tag.INTEGER)
        signer.next()
        issuer = signer.next()
        sid = (
            tlv(Tag.CONTEXT0_PRIMITIVE, self._key_id) if options.subject_key_identifier else sequence(issuer.raw, serial_node.raw)
        )
        signer_info = sequence(
            small_integer(3 if options.subject_key_identifier else 1),
            sid,
            sequence(object_identifier(_SHA256), nul()),
            *([] if options.no_signed_attributes else [tlv(Tag.CONTEXT0, attributes)]),
            sequence(object_identifier(_SHA256_WITH_RSA), nul()),
            octet_string(bytes(signature)),
        )
        signed_data = sequence(
            small_integer(3),
            set_(sequence(object_identifier(_SHA256))),
            sequence(object_identifier(_TST_INFO), explicit0(octet_string(info))),
            tlv(Tag.CONTEXT0, concat(chain.signer, *chain.others)),
            set_(signer_info),
        )
        return sequence(sequence(small_integer(status)), sequence(object_identifier(_SIGNED_DATA), explicit0(signed_data)))


@dataclass(frozen=True, slots=True)
class SentRequest:
    """What the authority was asked."""

    content_type: str | None
    body: bytes
    hash: bytes
    url: str


@dataclass(slots=True)
class TsaFake(httpx2.AsyncBaseTransport):
    """A transport around the authority: records what it was asked, and can be taken offline."""

    authority: TestAuthority
    requests: list[SentRequest] = field(default_factory=list[SentRequest])
    down: bool = False
    options: AnswerOptions = field(default_factory=AnswerOptions)
    gate: asyncio.Event | None = None
    """When set, an answer waits for this event first (to hold a round open)."""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if self.down:
            raise httpx2.ConnectError("fetch failed", request=request)
        body = await request.aread()
        req = DerReader(body).open(Tag.SEQUENCE)
        req.expect(Tag.INTEGER)
        imprint = req.open(Tag.SEQUENCE)
        imprint.expect(Tag.SEQUENCE)
        digest = imprint.expect(Tag.OCTET_STRING).content
        self.requests.append(SentRequest(request.headers.get("content-type"), body, digest, str(request.url)))
        if self.gate is not None:
            await self.gate.wait()
        return httpx2.Response(200, content=self.authority.answer(body, self.options))
