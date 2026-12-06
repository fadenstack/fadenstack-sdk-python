"""The X.509 bits a time-stamp token's check needs (OWASP ASVS 5.0 V11 cryptography): a certificate read apart, and a signature
checked with a certificate's key. The check reads certificates itself, as the TypeScript SDK does (a browser has no certificate
store and no chain builder); .NET uses `X509Chain` for this. Everything here raises a `DerError` (or the `cryptography`
package's own error) on what it cannot read, and the caller turns that into "does not count". TypeScript: `@fadenstack/provenance`
`x509.ts`.

PARITY: TypeScript checks a signature with WebCrypto and takes it as its first argument; here the `cryptography` package does,
so `verify_signature` and `is_signed_by` take no such argument, and are plain functions (nothing is awaited).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Final, Literal, TypeAlias

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from fadenstack.provenance.der import (
    DerError,
    DerNode,
    DerReader,
    Tag,
    equal_bytes,
    integer_bytes,
    name_bytes,
    oid_text,
    read_time,
)

__all__ = [
    "OID",
    "Certificate",
    "HashName",
    "has_extended_key_usage",
    "hash_of_digest",
    "is_ca",
    "is_signed_by",
    "parse_certificate",
    "same_certificate",
    "subject_key_identifier",
    "valid_at",
    "verify_signature",
]


class OID:
    """The object identifiers the check reads."""

    RSA_ENCRYPTION: Final = "1.2.840.113549.1.1.1"
    SHA256_WITH_RSA: Final = "1.2.840.113549.1.1.11"
    SHA384_WITH_RSA: Final = "1.2.840.113549.1.1.12"
    SHA512_WITH_RSA: Final = "1.2.840.113549.1.1.13"
    EC_PUBLIC_KEY: Final = "1.2.840.10045.2.1"
    ECDSA_WITH_SHA256: Final = "1.2.840.10045.4.3.2"
    ECDSA_WITH_SHA384: Final = "1.2.840.10045.4.3.3"
    ECDSA_WITH_SHA512: Final = "1.2.840.10045.4.3.4"
    PRIME256V1: Final = "1.2.840.10045.3.1.7"
    SECP384R1: Final = "1.3.132.0.34"
    SECP521R1: Final = "1.3.132.0.35"
    SHA256: Final = "2.16.840.1.101.3.4.2.1"
    SHA384: Final = "2.16.840.1.101.3.4.2.2"
    SHA512: Final = "2.16.840.1.101.3.4.2.3"
    SUBJECT_KEY_IDENTIFIER: Final = "2.5.29.14"
    BASIC_CONSTRAINTS: Final = "2.5.29.19"
    EXTENDED_KEY_USAGE: Final = "2.5.29.37"
    TIME_STAMPING: Final = "1.3.6.1.5.5.7.3.8"


HashName: TypeAlias = Literal["SHA-256", "SHA-384", "SHA-512"]

_HASHES: Final[Mapping[str, type[hashes.HashAlgorithm]]] = MappingProxyType(
    {"SHA-256": hashes.SHA256, "SHA-384": hashes.SHA384, "SHA-512": hashes.SHA512}
)


def hash_of_digest(oid: str) -> HashName | None:
    """The hash a digest algorithm identifier names (SHA-256, SHA-384 or SHA-512); None for any other."""
    if oid == OID.SHA256:
        return "SHA-256"
    if oid == OID.SHA384:
        return "SHA-384"
    if oid == OID.SHA512:
        return "SHA-512"
    return None


@dataclass(frozen=True, slots=True)
class Certificate:
    """A certificate read apart. The byte fields are slices of the DER it was read from."""

    raw: bytes
    """The whole certificate."""
    tbs: bytes
    """The `tbsCertificate`, whole (what the issuer signed)."""
    issuer: bytes
    """The issuer Name, whole (tag, length, content)."""
    subject: bytes
    """The subject Name, whole."""
    serial: bytes
    """The serial number's content bytes, as encoded."""
    spki: bytes
    """The `SubjectPublicKeyInfo`, whole."""
    not_before: datetime
    not_after: datetime
    extensions: Mapping[str, bytes]
    """The extensions by object identifier: the extension's value (the OCTET STRING's content)."""
    signature_algorithm: str
    """The outer `signatureAlgorithm`'s object identifier."""
    signature: bytes
    """The signature (the BIT STRING's bytes)."""


def parse_certificate(der: bytes) -> Certificate:
    certificate = DerReader(der).open(Tag.SEQUENCE)
    tbs_node = certificate.expect(Tag.SEQUENCE)
    algorithm = DerReader(certificate.expect(Tag.SEQUENCE).content)
    signature = _bit_string_bytes(certificate.expect(Tag.BIT_STRING))
    tbs = DerReader(tbs_node.content)
    if tbs.peek_tag() == Tag.CONTEXT0:
        tbs.next()  # version
    serial = tbs.expect(Tag.INTEGER).content
    tbs.expect(Tag.SEQUENCE)  # signature
    issuer = name_bytes(tbs.next())
    validity = tbs.open(Tag.SEQUENCE)
    not_before = read_time(validity.next())
    not_after = read_time(validity.next())
    subject = name_bytes(tbs.next())
    spki = tbs.expect(Tag.SEQUENCE).raw
    extensions: dict[str, bytes] = {}
    while tbs.has_data:
        node = tbs.next()
        if node.tag != Tag.CONTEXT3:
            continue  # issuerUniqueID, subjectUniqueID
        entries = DerReader(node.content).open(Tag.SEQUENCE)
        while entries.has_data:
            extension = entries.open(Tag.SEQUENCE)
            oid = oid_text(extension.expect(Tag.OBJECT_IDENTIFIER))
            if extension.peek_tag() == Tag.BOOLEAN:
                extension.next()  # critical
            extensions[oid] = extension.expect(Tag.OCTET_STRING).content
    return Certificate(
        raw=der,
        tbs=tbs_node.raw,
        issuer=issuer,
        subject=subject,
        serial=serial,
        spki=spki,
        not_before=not_before,
        not_after=not_after,
        extensions=MappingProxyType(extensions),
        signature_algorithm=oid_text(algorithm.expect(Tag.OBJECT_IDENTIFIER)),
        signature=signature,
    )


def _bit_string_bytes(node: DerNode) -> bytes:
    if len(node.content) == 0 or node.content[0] != 0:
        raise DerError("A signature has no unused bits.")
    return node.content[1:]


def is_ca(certificate: Certificate) -> bool:
    """Whether the certificate says `cA` in its basic constraints (RFC 5280 section 4.2.1.9); without the extension, it is not a
    CA."""
    value = certificate.extensions.get(OID.BASIC_CONSTRAINTS)
    if not value:
        return False
    constraints = DerReader(value).open(Tag.SEQUENCE)
    return constraints.has_data and constraints.peek_tag() == Tag.BOOLEAN and constraints.next().content[:1] != b"\x00"


def has_extended_key_usage(certificate: Certificate, purpose: str) -> bool:
    """Whether the certificate's extended key usage names `purpose` (an object identifier)."""
    value = certificate.extensions.get(OID.EXTENDED_KEY_USAGE)
    if not value:
        return False
    usages = DerReader(value).open(Tag.SEQUENCE)
    while usages.has_data:
        if oid_text(usages.expect(Tag.OBJECT_IDENTIFIER)) == purpose:
            return True
    return False


def subject_key_identifier(certificate: Certificate) -> bytes | None:
    """The subject key identifier extension's key id, or None."""
    value = certificate.extensions.get(OID.SUBJECT_KEY_IDENTIFIER)
    return DerReader(value).expect(Tag.OCTET_STRING).content if value else None


def valid_at(certificate: Certificate, at: datetime) -> bool:
    """Whether the certificate is valid at `at` (`not_before` and `not_after` included)."""
    return certificate.not_before <= at <= certificate.not_after


def same_certificate(a: Certificate, b: Certificate) -> bool:
    return equal_bytes(a.raw, b.raw)


_ECDSA_HASH: Final[Mapping[str, HashName]] = MappingProxyType(
    {OID.ECDSA_WITH_SHA256: "SHA-256", OID.ECDSA_WITH_SHA384: "SHA-384", OID.ECDSA_WITH_SHA512: "SHA-512"}
)
_RSA_HASH: Final[Mapping[str, HashName]] = MappingProxyType(
    {OID.SHA256_WITH_RSA: "SHA-256", OID.SHA384_WITH_RSA: "SHA-384", OID.SHA512_WITH_RSA: "SHA-512"}
)
_CURVES: Final[Mapping[str, tuple[type[ec.EllipticCurve], int]]] = MappingProxyType(
    {OID.PRIME256V1: (ec.SECP256R1, 32), OID.SECP384R1: (ec.SECP384R1, 48), OID.SECP521R1: (ec.SECP521R1, 66)}
)


def verify_signature(spki: bytes, signature_algorithm: str, digest_hash: HashName | None, data: bytes, signature: bytes) -> bool:
    """Whether `signature` is `signature_algorithm`'s signature over `data` by the key in `spki`. RSA PKCS#1 v1.5
    (`rsaEncryption` with `digest_hash`, or sha256, sha384 or sha512 with RSA) and ECDSA (with SHA-256, 384 or 512) on P-256,
    P-384 or P-521; any other algorithm, RSA-PSS too, is false. An ECDSA signature is a DER `SEQUENCE { r, s }`. A signature that
    does not match is false; a key or signature that cannot be read raises."""
    info = DerReader(spki).open(Tag.SEQUENCE)
    key_algorithm = DerReader(info.expect(Tag.SEQUENCE).content)
    key_type = oid_text(key_algorithm.expect(Tag.OBJECT_IDENTIFIER))
    if key_type == OID.RSA_ENCRYPTION:
        rsa_hash = digest_hash if signature_algorithm == OID.RSA_ENCRYPTION else _RSA_HASH.get(signature_algorithm)
        if not rsa_hash:
            return False
        rsa_key = serialization.load_der_public_key(spki)
        if not isinstance(rsa_key, rsa.RSAPublicKey):
            raise DerError("Not an RSA key.")
        try:
            rsa_key.verify(signature, data, padding.PKCS1v15(), _HASHES[rsa_hash]())
        except InvalidSignature:
            return False
        return True
    if key_type == OID.EC_PUBLIC_KEY:
        ec_hash = _ECDSA_HASH.get(signature_algorithm)
        curve = _CURVES.get(oid_text(key_algorithm.expect(Tag.OBJECT_IDENTIFIER))) if key_algorithm.has_data else None
        if not ec_hash or not curve:
            return False
        pair = DerReader(signature).open(Tag.SEQUENCE)
        r = integer_bytes(pair.expect(Tag.INTEGER))
        s = integer_bytes(pair.expect(Tag.INTEGER))
        if pair.has_data or len(r) > curve[1] or len(s) > curve[1]:
            return False
        ec_key = serialization.load_der_public_key(spki)
        if not isinstance(ec_key, ec.EllipticCurvePublicKey) or not isinstance(ec_key.curve, curve[0]):
            raise DerError("Not a key on the curve the certificate names.")
        try:
            ec_key.verify(
                encode_dss_signature(int.from_bytes(r, "big"), int.from_bytes(s, "big")), data, ec.ECDSA(_HASHES[ec_hash]())
            )
        except InvalidSignature:
            return False
        return True
    return False


def is_signed_by(certificate: Certificate, issuer: Certificate) -> bool:
    """Whether `certificate` was signed by `issuer`: its issuer Name is the issuer's subject, and the signature checks with the
    issuer's key."""
    if not equal_bytes(certificate.issuer, issuer.subject):
        return False
    return verify_signature(issuer.spki, certificate.signature_algorithm, None, certificate.tbs, certificate.signature)
