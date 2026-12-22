"""Signs provenance records on the device, in the provenance engine's own format so one verifier reads both: a compact JWS (RFC
7515, payload attached) over the record's canonical JSON (keys sorted, no spaces, UTF-8), ES256 with a P-256 key, the header
`{"alg":"ES256","typ":"faden-provenance+jws","kid":"device:...","x5c":[...]}`. The `x5c` holds a self-signed certificate of the
device's public key, so anyone can check the signature; the signer shows as unknown, since no trust list names it. TypeScript:
`@fadenstack/provenance` `deviceSigner.ts` (`DeviceSigner`, `canonicalJson`, `canonicalBytes`, `toBase64`, `fromBase64`,
`toBase64Url`, `fromBase64Url`). .NET: `Fadenstack.Provenance/DeviceSigner.cs`.

The key is one per installation and OS user, made on first use. Its private half is kept only encrypted by the OS key store
(`fadenstack.secrets`: DPAPI on Windows; the Keychain or the Secret Service with `use_os_key_store`), never in a file as such and
never in a log. Where nothing encrypts, the key lives only in memory for as long as the app runs. A Python app and a .NET app on
one device share the key: the file is `users/standalone/keys/provenance-signing.key` under the data root, and holds the JSON
`{"crv":"P-256","d":...,"x":...,"y":...,"certificate":...}` (standard base64) encrypted by the protector. OWASP ASVS 5.0 V11
(approved algorithms, keys in a key store), V14 (data at rest).

PARITY: TypeScript keeps the key in the browser's IndexedDB as a non-extractable WebCrypto key, one per principal
(`DeviceSignerStorage`, `forInstallation(storage)`); here, as in .NET, the key is a file protected by the OS key store, one per
OS user, so `for_installation` takes the file and the protector instead, and `DeviceSignerStorage` has no counterpart.
TypeScript's `forInstallation`, `ephemeral`, `sign` and `verify` are async because WebCrypto is; the `cryptography` package is
not, so they are plain functions here (as in .NET). TypeScript's `verify` takes a `webCrypto` argument: none here.

PARITY: `canonical_json` writes a control character below U+0020 as `\\u00xx` in lower case, as TypeScript's `JSON.stringify`
does; .NET writes it in upper case (`\\u00XX`) and also escapes U+007F. A signature covers the bytes that were signed, so the two
verify each other's records all the same. A float with no fraction is written as an integer (`1.0` is `1`), as JavaScript does;
a float that is not finite is `null`. None is `null` and is kept (TypeScript leaves out a property whose value is `undefined`,
which Python does not have).

PARITY: `verify` refuses a JWS with a character outside ASCII in its first two parts, where TypeScript would take each character's
low eight bits and .NET would replace it by `?`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import threading
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Final, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature

from fadenstack.provenance.der import (
    DerReader,
    Tag,
    bit_string,
    explicit0,
    generalized_time,
    minimal,
    object_identifier,
    sequence,
    set_,
    small_integer,
    unsigned_integer,
    utc_time,
    utf8_string,
)
from fadenstack.secrets import SecretProtector, read_shared, write_owner_only
from fadenstack.secrets.secret_protection import can_read, write_new_owner_only

__all__ = [
    "DeviceSigner",
    "canonical_bytes",
    "canonical_json",
    "from_base64",
    "from_base64_url",
    "to_base64",
    "to_base64_url",
]

_TYP: Final = "faden-provenance+jws"
_KID_PREFIX: Final = "device:"
_COORDINATE: Final = 32  # P-256
_ECDSA_WITH_SHA256: Final = "1.2.840.10045.4.3.2"
_CURVE: Final = ec.SECP256R1()
_INSTALLING: Final = threading.Lock()
"""Held while a key is read or made: two agents of a process that start together get the same key, not one each. Across
processes the file decides (`write_new_owner_only`)."""


class DeviceSigner:
    """Signs provenance records on the device (see the module docstring). The private key is never shown: not by `repr`, not by
    any member."""

    __slots__ = ("_certificate", "_key", "_key_id", "_persisted")

    TYP: Final = _TYP
    KID_PREFIX: Final = _KID_PREFIX
    """The `kid` of a device's signature starts so: a server's names its key version instead."""

    def __init__(self, key: ec.EllipticCurvePrivateKey, certificate: bytes, persisted: bool) -> None:
        self._key = key
        self._certificate = bytes(certificate)
        self._persisted = persisted
        self._key_id = _KID_PREFIX + _thumbprint(key.public_key())

    def __repr__(self) -> str:
        return f"DeviceSigner(key_id={self._key_id!r}, persisted={self._persisted!r})"

    @property
    def key_id(self) -> str:
        """`device:` and the first 16 hex digits of the SHA-256 of the public key."""
        return self._key_id

    @property
    def persisted(self) -> bool:
        """Whether the key is kept across runs (encrypted by the OS key store); False: in memory only."""
        return self._persisted

    @property
    def certificate(self) -> bytes:
        """The self-signed certificate of the public key, DER, as the JWS carries it."""
        return self._certificate

    @classmethod
    def for_installation(cls, file: str | os.PathLike[str], protector: SecretProtector) -> DeviceSigner:
        """The installation's signer: its key from `file`, decrypted by `protector`, or a new key written there. A `protector`
        that does not encrypt gets a key in memory only, and nothing is written; so does one that is locked just now, or that
        the person did not allow to be used: what they make then is still signed, and a kept key stays. A key file this user
        cannot read while the protector works (another user's copy, a damaged file) is replaced by a new key; records signed
        before keep their own public key, so they still verify. `TypeError` for a `protector` that is None. ASVS 5.0 V11.4
        (keys in a key store), V14.2 (data at rest): a kept key is never written over because the store is locked. .NET:
        `DeviceSigner.ForInstallation`."""
        if protector is None:  # pyright: ignore[reportUnnecessaryComparison]
            raise TypeError("protector")
        if not protector.encrypts:
            return cls.ephemeral()
        with _INSTALLING:
            return cls._read_or_make(Path(file), protector)

    @classmethod
    def _read_or_make(cls, path: Path, protector: SecretProtector) -> DeviceSigner:
        kept = cls._read(path, protector)
        if kept is not None:
            return kept
        signer = cls._create(persisted=True)
        try:
            stored = protector.protect(signer._export())
        except Exception:  # each key store has its own kind of exception
            return cls.ephemeral()
        path.parent.mkdir(parents=True, exist_ok=True)
        if write_new_owner_only(path, stored):
            return signer
        if not can_read(protector, stored):
            return cls.ephemeral()  # it encrypts, but decrypts nothing just now: the kept key stays
        theirs = cls._read(path, protector)
        if theirs is not None:
            return theirs  # another app of the person made the key at the same moment: that one is the installation's
        write_owner_only(path, stored)  # a damaged file, or another user's copy
        return signer

    @classmethod
    def _read(cls, path: Path, protector: SecretProtector) -> DeviceSigner | None:
        """The key in the file; None without one, or for one this user cannot read (another user's copy, a damaged file, or a
        key store that is locked just now): whether the store or the file is to blame is asked before anything is written over
        it."""
        try:
            if not path.is_file():
                return None
            stored = read_shared(path)
        except (FileNotFoundError, NotADirectoryError):
            return None
        try:
            plain = protector.unprotect(stored)
        except Exception:  # each key store has its own kind of exception
            return None
        try:
            return cls._load(plain)
        except (ValueError, KeyError, TypeError):
            return None

    @classmethod
    def ephemeral(cls) -> DeviceSigner:
        """A signer whose key lives in memory only."""
        return cls._create(persisted=False)

    @classmethod
    def _create(cls, *, persisted: bool) -> DeviceSigner:
        key = ec.generate_private_key(_CURVE)
        return cls(key, _self_signed(key), persisted)

    def sign(self, payload: object) -> str:
        """The compact JWS over `payload`'s canonical JSON."""
        header = {
            "alg": "ES256",
            "typ": _TYP,
            "kid": self._key_id,
            "x5c": [to_base64(self._certificate)],
        }
        signing_input = to_base64_url(canonical_bytes(header)) + "." + to_base64_url(canonical_bytes(payload))
        r, s = decode_dss_signature(self._key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256())))
        signature = r.to_bytes(_COORDINATE, "big") + s.to_bytes(_COORDINATE, "big")  # IEEE P1363: r || s
        return signing_input + "." + to_base64_url(signature)

    @staticmethod
    def verify(jws: str) -> dict[str, object] | None:
        """Checks a device's or a server's JWS with the key in its `x5c`: its payload when the signature matches, else None. It
        says nothing about who signed: a device's certificate is on no trust list."""
        try:
            parts = jws.split(".")
            if len(parts) != 3:
                return None
            header = _as_object(_parse_json(from_base64_url(parts[0])))
            if header is None:
                return None
            x5c = _as_list(header.get("x5c"))
            if header.get("alg") != "ES256" or x5c is None or len(x5c) == 0 or not isinstance(x5c[0], str):
                return None
            signature = from_base64_url(parts[2])
            if len(signature) != 2 * _COORDINATE:
                return None
            key = serialization.load_der_public_key(_subject_public_key_info(from_base64(x5c[0])))
            if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
                return None
            der_signature = encode_dss_signature(
                int.from_bytes(signature[:_COORDINATE], "big"), int.from_bytes(signature[_COORDINATE:], "big")
            )
            try:
                key.verify(der_signature, f"{parts[0]}.{parts[1]}".encode("ascii"), ec.ECDSA(hashes.SHA256()))
            except InvalidSignature:
                return None
            return _as_object(_parse_json(from_base64_url(parts[1])))
        except Exception:
            return None

    @staticmethod
    def signature_bytes(jws: str) -> bytes:
        """The bytes of the signature part of a JWS (what an RFC 3161 time-stamp covers, as the engine's does)."""
        return from_base64_url(jws[jws.rfind(".") + 1 :])

    def _export(self) -> bytes:
        """The key as .NET writes it before protection: `{"crv","d","x","y","certificate"}`, compact, standard base64, with
        the characters .NET's default JSON encoder escapes (`+` is `\\u002B`)."""
        numbers = self._key.private_numbers()
        public = numbers.public_numbers
        blob = {
            "crv": "P-256",
            "d": to_base64(numbers.private_value.to_bytes(_COORDINATE, "big")),
            "x": to_base64(public.x.to_bytes(_COORDINATE, "big")),
            "y": to_base64(public.y.to_bytes(_COORDINATE, "big")),
            "certificate": to_base64(self._certificate),
        }
        return json.dumps(blob, separators=(",", ":")).replace("+", "\\u002B").encode("utf-8")

    @classmethod
    def _load(cls, stored: bytes) -> DeviceSigner:
        fields = _as_object(json.loads(stored.decode("utf-8")))
        if fields is None:
            raise TypeError("Not an object.")
        if fields["crv"] != "P-256":
            raise ValueError("Not a P-256 key.")
        d = _field_bytes(fields, "d")
        x = _field_bytes(fields, "x")
        y = _field_bytes(fields, "y")
        if len(d) != _COORDINATE or len(x) != _COORDINATE or len(y) != _COORDINATE:
            raise ValueError("Not a P-256 key.")
        key = ec.derive_private_key(int.from_bytes(d, "big"), _CURVE)
        point = key.public_key().public_numbers()
        if point.x != int.from_bytes(x, "big") or point.y != int.from_bytes(y, "big"):
            raise ValueError("The public half is not the private key's.")
        return cls(key, _field_bytes(fields, "certificate"), persisted=True)


def _as_object(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    return {str(k): v for k, v in cast("dict[object, object]", value).items()}


def _as_list(value: object) -> list[object] | None:
    return list(cast("list[object]", value)) if isinstance(value, list) else None


def _field_bytes(fields: Mapping[str, object], name: str) -> bytes:
    value = fields[name]
    if not isinstance(value, str):
        raise TypeError(name)
    return from_base64(value)


def _public_point(public: ec.EllipticCurvePublicKey) -> bytes:
    numbers = public.public_numbers()
    return b"\x04" + numbers.x.to_bytes(_COORDINATE, "big") + numbers.y.to_bytes(_COORDINATE, "big")


def _thumbprint(public: ec.EllipticCurvePublicKey) -> str:
    return hashlib.sha256(_public_point(public)).hexdigest()[:16]


# ---- the self-signed certificate ----


def _name() -> bytes:
    return sequence(set_(sequence(object_identifier("2.5.4.3"), utf8_string("Fadenstack device signer"))))


def _algorithm() -> bytes:
    return sequence(object_identifier(_ECDSA_WITH_SHA256))


def _self_signed(key: ec.EllipticCurvePrivateKey) -> bytes:
    """A self-signed X.509 v3 certificate of the key (CN "Fadenstack device signer", valid for 30 years). It only carries the
    public key: it vouches for nothing."""
    serial = bytearray(secrets.token_bytes(16))
    serial[0] = (serial[0] & 0x7F) | 0x01  # positive, and without a leading zero to strip
    now = datetime.now(UTC)
    not_before = now - timedelta(days=1)
    try:
        not_after = now.replace(year=now.year + 30)
    except ValueError:  # 29 February: JavaScript's setUTCFullYear gives 1 March
        not_after = now.replace(year=now.year + 30, month=3, day=1)
    to_be_signed = sequence(
        explicit0(small_integer(2)),  # v3
        unsigned_integer(bytes(serial)),
        _algorithm(),
        _name(),
        sequence(utc_time(not_before), generalized_time(not_after)),
        _name(),
        sequence(  # SubjectPublicKeyInfo
            sequence(
                object_identifier("1.2.840.10045.2.1"), object_identifier("1.2.840.10045.3.1.7")
            ),  # id-ecPublicKey, prime256v1
            bit_string(_public_point(key.public_key())),
        ),
    )
    r, s = decode_dss_signature(key.sign(to_be_signed, ec.ECDSA(hashes.SHA256())))
    # A DER integer has no redundant leading zero, and r or s starts with one about once in 256: trimmed (`minimal`).
    signature = sequence(
        unsigned_integer(minimal(r.to_bytes(_COORDINATE, "big"))), unsigned_integer(minimal(s.to_bytes(_COORDINATE, "big")))
    )
    return sequence(to_be_signed, _algorithm(), bit_string(signature))


def _subject_public_key_info(certificate: bytes) -> bytes:
    """The certificate's `SubjectPublicKeyInfo`, whole."""
    to_be_signed = DerReader(certificate).open(Tag.SEQUENCE).open(Tag.SEQUENCE)
    if to_be_signed.peek_tag() == Tag.CONTEXT0:
        to_be_signed.next()  # version
    for _ in range(5):
        to_be_signed.next()  # serial, signature, issuer, validity, subject
    return to_be_signed.expect(Tag.SEQUENCE).raw


# ---- canonical JSON and base64 ----

_LONE_SURROGATE: Final = re.compile("[\\ud800-\\udfff]")


def _string(text: str) -> str:
    return _LONE_SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", json.dumps(text, ensure_ascii=False))


def _number(value: float) -> str:
    """A float as JavaScript's `Number.prototype.toString` writes it: the shortest digits that read back as the same float,
    then plain digits for a decimal exponent from -6 up to 20, else an exponent (`1e+21`, `1.5e-7`); -0 is `0`; NaN and the
    infinities are `null`, as `JSON.stringify` writes them."""
    if value != value or value in (float("inf"), float("-inf")):  # noqa: PLR0124 -- NaN
        return "null"
    if value == 0:
        return "0"
    _, found, exponent = Decimal(repr(abs(value))).as_tuple()  # repr gives the shortest digits, as JavaScript does
    digits = "".join(str(d) for d in found)
    stripped = digits.rstrip("0")
    exponent = int(exponent) + len(digits) - len(stripped)
    digits = stripped
    k = len(digits)
    n = k + exponent  # the value is 0.<digits> x 10^n
    if k <= n <= 21:
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        body = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * -n + digits
    else:
        mantissa = digits if k == 1 else digits[0] + "." + digits[1:]
        body = f"{mantissa}e{'+' if n > 0 else '-'}{abs(n - 1)}"
    return ("-" if value < 0 else "") + body


def _sort_key(key: str) -> bytes:
    return key.encode("utf-16-be", "surrogatepass")


def canonical_json(value: object) -> str:
    """The canonical JSON a signature covers: keys sorted (by UTF-16 code unit, as .NET sorts them ordinally), no spaces,
    characters as they are (only what JSON requires is escaped), as the engine's `json.dumps(sort_keys=True, separators=(",",
    ":"), ensure_ascii=False)`. `TypeError` for a value JSON has no form for."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return "[" + ",".join(canonical_json(item) for item in cast("Sequence[object]", value)) + "]"
    if isinstance(value, Mapping):
        items: dict[str, object] = {}
        for key, item in cast("Mapping[object, object]", value).items():
            if not isinstance(key, str):
                raise TypeError("A JSON object's keys are strings.")
            items[key] = item
        return "{" + ",".join(f"{_string(key)}:{canonical_json(items[key])}" for key in sorted(items, key=_sort_key)) + "}"
    raise TypeError(f"{type(value).__name__} has no JSON form.")


def canonical_bytes(value: object) -> bytes:
    return canonical_json(value).encode("utf-8", "replace")


def _parse_json(data: bytes) -> object:
    def refuse(name: str) -> object:
        raise ValueError(name)

    # A leading byte order mark is dropped, as JavaScript's `TextDecoder` does before `JSON.parse`.
    # PARITY: Python's JSON reader also refuses a number of thousands of digits and nesting thousands deep, where
    # JavaScript's reads them (and fails only on a stack overflow); the JWS is then not verified, which is the safe answer.
    result: object = json.loads(data.decode("utf-8-sig"), parse_constant=refuse)
    return result


def to_base64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


_BASE64_SPACE: Final = re.compile("[\t\n\f\r ]")


def from_base64(text: str) -> bytes:
    """Standard base64 to bytes; `ValueError` for text that is not (JavaScript's `atob` throws)."""
    clean = _BASE64_SPACE.sub("", text)
    try:
        return base64.b64decode(clean, validate=True)
    except binascii.Error as error:
        raise ValueError("The string to be decoded is not correctly encoded.") from error


def to_base64_url(data: bytes) -> str:
    return to_base64(data).rstrip("=").replace("+", "-").replace("/", "_")


def from_base64_url(text: str) -> bytes:
    s = text.replace("-", "+").replace("_", "/")
    return from_base64(s + "=" * ((4 - len(s) % 4) % 4))
