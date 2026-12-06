"""The two RFC 3161 messages a device needs: a time-stamp request over a SHA-256 hash, and the check of the authority's answer.
The answer is input from outside: a token counts only when its signature, the authority's certificate and the nonce all check
out, and nothing in it ever raises past this class. The check reads the `SignedData` with the DER reader, as the TypeScript SDK
does (a browser has no CMS or chain code); .NET: `Rfc3161` (`SignedCms`, `X509Chain`). TypeScript: `@fadenstack/provenance`
`rfc3161.ts`.

PARITY: TypeScript's `grants` takes a `webCrypto` argument between the roots and the time; here the `cryptography` package and
`hashlib` do that work, so `grants` takes none.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Final

from fadenstack.provenance.der import (
    DerNode,
    DerReader,
    Tag,
    boolean,
    equal_bytes,
    integer_bytes,
    integer_number,
    minimal,
    name_bytes,
    nul,
    object_identifier,
    octet_string,
    oid_text,
    sequence,
    small_integer,
    unsigned_integer,
)
from fadenstack.provenance.x509 import (
    OID,
    Certificate,
    has_extended_key_usage,
    hash_of_digest,
    is_ca,
    is_signed_by,
    parse_certificate,
    same_certificate,
    subject_key_identifier,
    valid_at,
    verify_signature,
)

__all__ = ["Rfc3161"]

_SHA256: Final = "2.16.840.1.101.3.4.2.1"
_SIGNED_DATA: Final = "1.2.840.113549.1.7.2"
_TST_INFO: Final = "1.2.840.113549.1.9.16.1.4"
_CONTENT_TYPE: Final = "1.2.840.113549.1.9.3"
_MESSAGE_DIGEST: Final = "1.2.840.113549.1.9.4"
_MAX_CHAIN: Final = 6
"""The most certificates on a path from the signer to a trust anchor."""
_MAX_CERTIFICATES: Final = 16
"""The most certificates an answer may carry; more is no answer (DigiCert's has four). The chain walk looks at each
certificate once, so this bounds its work to a few dozen signature checks."""

_DIGESTS: Final = {"SHA-256": hashlib.sha256, "SHA-384": hashlib.sha384, "SHA-512": hashlib.sha512}


class Rfc3161:
    """The two RFC 3161 messages a device needs (see the module docstring)."""

    @staticmethod
    def request(sha256: bytes, nonce: bytes) -> bytes:
        """A `TimeStampReq`: version 1, the hash, the nonce, and the authority's certificate asked for."""
        return sequence(
            small_integer(1),
            sequence(sequence(object_identifier(_SHA256), nul()), octet_string(sha256)),
            unsigned_integer(minimal(nonce)),
            boolean(True),  # certReq
        )

    @staticmethod
    async def grants(response: bytes, sha256: bytes, nonce: bytes, roots: Sequence[bytes], now: datetime | None = None) -> bool:
        """Whether `response` (a `TimeStampResp`) grants a token that counts (OWASP ASVS 5.0 V11): its CMS `SignedData` has one
        signer, whose certificate carries the time-stamping purpose, whose signature over the signed attributes checks, and
        whose chain ends at one of `roots` (DER certificates: the trust anchors, since the SDK asks no store of its own); and
        its signed `TSTInfo` covers `sha256` with `nonce`. Revocation is not checked: the device may be offline. Anything
        else, a malformed answer too, is false."""
        at = datetime.now(UTC) if now is None else now
        try:
            resp = DerReader(response).open(Tag.SEQUENCE)
            status = integer_number(resp.open(Tag.SEQUENCE).expect(Tag.INTEGER))
            if status not in (0, 1):
                return False  # granted, or granted with modifications; anything else is a refusal
            if not resp.has_data:
                return False
            content_info = resp.open(Tag.SEQUENCE)
            if oid_text(content_info.expect(Tag.OBJECT_IDENTIFIER)) != _SIGNED_DATA:
                return False
            signed_data = content_info.open(Tag.CONTEXT0).open(Tag.SEQUENCE)
            signed_data.expect(Tag.INTEGER)  # version
            signed_data.expect(Tag.SET)  # digestAlgorithms
            encapsulated = signed_data.open(Tag.SEQUENCE)
            if oid_text(encapsulated.expect(Tag.OBJECT_IDENTIFIER)) != _TST_INFO:
                return False
            tst_info = encapsulated.open(Tag.CONTEXT0).expect(Tag.OCTET_STRING).content
            certificates: list[Certificate] = []
            if signed_data.peek_tag() == Tag.CONTEXT0:
                certificate_set = signed_data.open(Tag.CONTEXT0)
                while certificate_set.has_data:
                    node = certificate_set.next()
                    if node.tag != Tag.SEQUENCE:
                        continue  # another certificate choice
                    try:
                        certificates.append(parse_certificate(node.raw))
                    except Exception:  # noqa: S112 -- one certificate that does not read is one that is not there
                        continue
            if len(certificates) > _MAX_CERTIFICATES:
                return False
            if signed_data.peek_tag() == Tag.CONTEXT1:
                signed_data.next()  # crls
            signer_infos = signed_data.open(Tag.SET)
            signer_info = signer_infos.open(Tag.SEQUENCE)
            if signer_infos.has_data or signed_data.has_data:
                return False  # exactly one signer
            if not _signed_by_signer(signer_info, tst_info, certificates, roots, at):
                return False
            return _covers(tst_info, sha256, nonce)
        except Exception:
            return False


def _signed_by_signer(
    signer_info: DerReader, tst_info: bytes, certificates: Sequence[Certificate], roots: Sequence[bytes], now: datetime
) -> bool:
    """The CMS part (RFC 5652 section 5.3, RFC 3161 section 2.4.2): the signed attributes, the signer's certificate, its
    signature and its chain."""
    signer_info.expect(Tag.INTEGER)  # version
    sid = signer_info.next()
    hash_name = hash_of_digest(oid_text(DerReader(signer_info.expect(Tag.SEQUENCE).content).expect(Tag.OBJECT_IDENTIFIER)))
    if not hash_name:
        return False  # SHA-256, SHA-384 or SHA-512 only
    if signer_info.peek_tag() != Tag.CONTEXT0:
        return False  # the signed attributes are required here
    attributes = signer_info.expect(Tag.CONTEXT0)
    signature_algorithm = oid_text(DerReader(signer_info.expect(Tag.SEQUENCE).content).expect(Tag.OBJECT_IDENTIFIER))
    signature = signer_info.expect(Tag.OCTET_STRING).content

    # One contentType (the TSTInfo) and one messageDigest (the digest of the TSTInfo's octets) among the signed attributes.
    content_types: list[str] = []
    digests: list[bytes] = []
    attribute_list = DerReader(attributes.content)
    while attribute_list.has_data:
        attribute = attribute_list.open(Tag.SEQUENCE)
        kind = oid_text(attribute.expect(Tag.OBJECT_IDENTIFIER))
        values = attribute.open(Tag.SET)
        if kind not in (_CONTENT_TYPE, _MESSAGE_DIGEST):
            continue
        value = values.next()
        if values.has_data:
            return False  # one value each
        if kind == _CONTENT_TYPE:
            content_types.append(oid_text(value))
        else:
            digests.append(value.content if value.tag == Tag.OCTET_STRING else b"")
    if len(content_types) != 1 or content_types[0] != _TST_INFO or len(digests) != 1:
        return False
    if not equal_bytes(digests[0], _DIGESTS[hash_name](tst_info).digest()):
        return False

    signer = _certificate_of(sid, certificates)
    if signer is None or not has_extended_key_usage(signer, OID.TIME_STAMPING):
        return False

    # The signature is over the attributes as a SET (RFC 5652 section 5.4): their [0] tag becomes the SET tag.
    data = bytes([Tag.SET]) + attributes.raw[1:]
    if not verify_signature(signer.spki, signature_algorithm, hash_name, data, signature):
        return False

    return _chains(signer, certificates, _anchors(roots), now)


def _anchors(roots: Sequence[bytes]) -> list[Certificate]:
    """The trust anchors that read; one that does not is left out, so it cannot take the others down with it."""
    out: list[Certificate] = []
    for root in roots:
        try:
            out.append(parse_certificate(root))
        except Exception:  # noqa: S112 -- not a certificate: not an anchor
            continue
    return out


def _certificate_of(sid: DerNode, certificates: Sequence[Certificate]) -> Certificate | None:
    """The certificate a `sid` names: by issuer Name and serial number, or by subject key identifier."""
    if sid.tag == Tag.SEQUENCE:
        reader = DerReader(sid.content)
        issuer = name_bytes(reader.next())
        serial = reader.expect(Tag.INTEGER).content
        return next((c for c in certificates if equal_bytes(c.issuer, issuer) and equal_bytes(c.serial, serial)), None)
    if sid.tag == Tag.CONTEXT0_PRIMITIVE:
        for certificate in certificates:
            key_id = subject_key_identifier(certificate)
            if key_id is not None and equal_bytes(key_id, sid.content):
                return certificate
        return None
    return None


def _chains(signer: Certificate, certificates: Sequence[Certificate], roots: Sequence[Certificate], now: datetime) -> bool:
    """From the signer's certificate up through `certificates` to a trust anchor in `roots` (the issuer's own certificate, or
    the certificate itself): at each step the issuer Name is the next certificate's subject and its signature checks with that
    certificate's key; every certificate that issues below the anchor is a CA; every certificate on the path, the anchor too, is
    valid at `now`. At most six certificates, and none twice. No revocation check."""

    # PARITY: TypeScript's `chains` follows every path of issuers one by one, so an answer with many certificates that all
    # issue each other makes it run for as long as there are paths (exponential in the number of certificates). Here the
    # paths are followed level by level and a certificate is looked at once, at the first level it is reached: a chain of at
    # most six certificates exists exactly when one of at most six distinct ones does, so every valid chain is found.
    level = [signer]
    seen = [signer]
    depth = 1  # the certificates on the path so far, `current` included
    while level:
        following: list[Certificate] = []
        for current in level:
            if not valid_at(current, now):
                continue
            for root in roots:
                if same_certificate(current, root):
                    return True
                if valid_at(root, now) and is_signed_by(current, root):
                    return True
            if depth >= _MAX_CHAIN:
                continue
            for issuer in certificates:
                if (
                    any(same_certificate(c, issuer) for c in seen)
                    or not is_ca(issuer)
                    or not equal_bytes(current.issuer, issuer.subject)
                ):
                    continue
                if is_signed_by(current, issuer):
                    seen.append(issuer)
                    following.append(issuer)
        level = following
        depth += 1
    return False


def _covers(tst_info: bytes, sha256: bytes, nonce: bytes) -> bool:
    """Whether a signed `TSTInfo` covers the hash with the nonce."""
    info = DerReader(tst_info).open(Tag.SEQUENCE)
    info.expect(Tag.INTEGER)  # version
    info.expect(Tag.OBJECT_IDENTIFIER)  # policy
    imprint = info.open(Tag.SEQUENCE)
    if oid_text(imprint.open(Tag.SEQUENCE).expect(Tag.OBJECT_IDENTIFIER)) != _SHA256:
        return False
    if not equal_bytes(imprint.expect(Tag.OCTET_STRING).content, sha256):
        return False
    info.expect(Tag.INTEGER)  # serialNumber
    info.expect(Tag.GENERALIZED_TIME)  # genTime
    while info.has_data:
        if info.peek_tag() == Tag.INTEGER:
            return equal_bytes(integer_bytes(info.next()), minimal(nonce))
        info.next()  # accuracy, ordering
    return False  # we sent a nonce: an answer without it is not ours
