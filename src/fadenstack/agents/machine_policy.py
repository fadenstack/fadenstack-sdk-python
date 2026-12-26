"""What IT set for this machine (F09, D6, R3-8): one vocabulary for every app, read from the app's managed location (a
policy file here, as in .NET; Chrome's `chrome.storage.managed` in TypeScript, handed to `MachinePolicy.from_`). It wins over the
person's settings and is enforced in the SDK (`AgentBuilder.use_machine_policy`), not only in an app's UI, so a third-party app
cannot bypass it. TypeScript: `@fadenstack/agents` `machinePolicy.ts`. .NET: `Fadenstack.Agents/MachinePolicy.cs`
(`MachinePolicy`, `PolicyAccess`, `TimestampingMode`, `TimestampingPolicy`, `PolicyRule`, `MachinePolicyException`) and
`PolicyFileTrust.cs` (`policy_file_trust.py`).

Fail closed: an unknown key is ignored and reported (`warnings`); an unknown value narrows, to forbidden. Where a `server` is set,
standalone, local MCP, local skills and web search are forbidden unless the policy allows them (R3-8): an organisation that runs a
server must not find "Use my own AI" in its users' agents. So are they where the policy names a `server` that is not an http(s)
address: `server` stays None, the defaults stay closed.

The policy file is the .NET SDK's: a Python app and a .NET app read the same file, as an administrator wrote it for either. Where
it lives is the app's choice (Office's `%PROGRAMDATA%\\Fadenstack\\Office\\policy.json`, the desktop's, `/etc/...` on Linux and
macOS); `MachinePolicy.load(path)` reads it as .NET's `MachinePolicy.Load(path)` does. The file is read as UTF-8, UTF-16 or UTF-32
by its byte order mark (as .NET's `File.ReadAllText`), with comments and trailing commas allowed. It counts only when it is IT's:
on Windows by `policy_file_trust.check`, on macOS and Linux by `policy_file_trust.look_posix` (root's, in root's folders, judged
before it is read).

PARITY: .NET's `FromJson` allows comments and trailing commas (`JsonCommentHandling.Skip`, `AllowTrailingCommas`); TypeScript's
`fromJson` is strict (`JSON.parse`). `from_json` here allows them, because the file an administrator wrote for the .NET apps must
read the same here. TypeScript: text that is not JSON throws `SyntaxError`; here it is a `ValueError` (PORTING.md section 5),
which `load` catches and forbids, as .NET's `Load` does with its `JsonException`. A JSON nested deeper than 64 levels is not JSON
here, as in .NET (`JsonDocument`'s `MaxDepth`).

PARITY: the app's own section, `app` (`app_access`, `app_value`, `app_closed`), is .NET's (sdk 0.3.1); TypeScript's
`machinePolicy.ts` has none. It is read here as .NET reads it, because the file is .NET's (PORTING.md section 1) and a lock an
administrator set in it (the desktop's browser lane, screen reading) must hold for a Python app as well. The size of a value is
measured as its compact JSON text (.NET: the text as written in the file).

PARITY: `server` and a time-stamp server are `httpx2.URL`s here (TypeScript: `URL`); the text is normalised as a browser's `URL`
does (`https://ai.example.test` is `https://ai.example.test/`). Only the schemes http, https, ftp, ws and wss are read as
addresses (an entry of `endpoints` with another scheme never matches).

PARITY: `audit_retention_days` and the `chatRetention` limits take a JSON number with no fraction (`90.0`) as the whole number
(TypeScript's `Number.isInteger`); .NET's `TryGetInt32` refuses it.

The builder's `use_machine_policy` applies it (`AgentBuilder`); the TypeScript file's section "enforced in the SDK" is in
`tests/agents/test_machine_policy_agent.py`.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import ClassVar, Final, cast
from urllib.parse import quote

import httpx2

from fadenstack.agents import policy_file_trust
from fadenstack.agents.audit import AuditRetention
from fadenstack.agents.chat_retention import (
    DEFAULT_CHAT_RETENTION,
    ChatRetentionChoice,
    chat_retention_choice,
    is_valid_retention_chats,
    is_valid_retention_days,
)
from fadenstack.agents.support_email import is_support_email
from fadenstack.client.errors import FadenstackError

__all__ = [
    "MachinePolicy",
    "MachinePolicyError",
    "MachinePolicyInit",
    "PolicyAccess",
    "PolicyLoad",
    "PolicyRule",
    "TimestampingMode",
    "TimestampingPolicy",
]


class PolicyAccess(StrEnum):
    """A machine policy's word on a feature: allowed, forbidden, or allowed only for the listed items. The strings are .NET's
    `PolicyAccess` names. TypeScript: `PolicyAccess`."""

    ALLOWED = "Allowed"
    FORBIDDEN = "Forbidden"
    LISTED = "Listed"
    """Allowed only for `PolicyRule.items` (MCP sources, skill folders, endpoints)."""


class TimestampingMode(StrEnum):
    """What the policy's `timestamping` says: on (the app's default authority), off, or the organisation's own server. .NET:
    `TimestampingMode`. TypeScript: `TimestampingMode`."""

    ON = "on"
    OFF = "off"
    OWN_SERVER = "ownServer"
    """The organisation's own time-stamp server (`TimestampingPolicy.server`)."""


@dataclass(frozen=True, slots=True)
class TimestampingPolicy:
    """The policy's `timestamping` (F09, F10): `on`, `off`, or the address of an own time-stamp server. .NET:
    `TimestampingPolicy`. TypeScript: `TimestampingPolicy`."""

    mode: TimestampingMode
    server: httpx2.URL | None = None
    """The own server's address; set only for `OWN_SERVER`."""

    ON: ClassVar[TimestampingPolicy]
    OFF: ClassVar[TimestampingPolicy]


TimestampingPolicy.ON = TimestampingPolicy(TimestampingMode.ON)
TimestampingPolicy.OFF = TimestampingPolicy(TimestampingMode.OFF)


@dataclass(frozen=True, slots=True)
class PolicyRule:
    """One key of a machine policy: its access and, for a list, the items. .NET: `PolicyRule`. TypeScript: `PolicyRule`."""

    access: PolicyAccess
    items: tuple[str, ...] = ()

    ALLOWED: ClassVar[PolicyRule]
    FORBIDDEN: ClassVar[PolicyRule]

    def __post_init__(self) -> None:
        object.__setattr__(self, "items", tuple(self.items))

    @property
    def allows_any(self) -> bool:
        """Whether anything at all is allowed (a list counts when it names something). TypeScript: `allowsAny`."""
        return self.access == PolicyAccess.ALLOWED or (self.access == PolicyAccess.LISTED and len(self.items) > 0)

    def allows(self, item: str) -> bool:
        """Whether `item` is allowed: everything when allowed, only a listed one when listed (compared without regard to case)."""
        return self.access == PolicyAccess.ALLOWED or (
            self.access == PolicyAccess.LISTED and any(i.lower() == item.lower() for i in self.items)
        )


PolicyRule.ALLOWED = PolicyRule(PolicyAccess.ALLOWED)
PolicyRule.FORBIDDEN = PolicyRule(PolicyAccess.FORBIDDEN)

_KEYS: Final[tuple[str, ...]] = (
    "server",
    "standalone",
    "endpoints",
    "plainHttp",
    "mcp",
    "skills",
    "webSearch",
    "timestamping",
    "chatRetention",
    "contentLogging",
    "auditRetentionDays",
    "supportEmail",
    "app",
    "builtinSkills",
    "acceptCertificates",
)


@dataclass(frozen=True, slots=True, kw_only=True)
class MachinePolicy:
    """What IT set for this machine; every key is optional (the defaults of a policy with no server). See the module docstring.
    TypeScript: `MachinePolicy` (its `MachinePolicyInit` is the keyword arguments here). .NET: `MachinePolicy`."""

    server: httpx2.URL | None = None
    """The organisation's server: the app enrols, and the person signs in at the next start."""
    standalone: PolicyAccess = PolicyAccess.ALLOWED
    """"Use my own AI": forbidden by default where `server` is set, allowed otherwise."""
    endpoints: tuple[str, ...] | None = None
    """The endpoints a standalone agent may use (base URLs or origins); None: any."""
    plain_http: PolicyAccess = PolicyAccess.ALLOWED
    """Plain http in the local network (D3's opt-in): forbidden here removes the opt-in. Loopback stays. TypeScript:
    `plainHttp`."""
    mcp: PolicyRule = PolicyRule.ALLOWED
    """Local MCP servers: allowed, forbidden, or the listed sources only."""
    skills: PolicyRule = PolicyRule.ALLOWED
    """Local skills: allowed, forbidden, or the listed folders only."""
    web_search: PolicyAccess = PolicyAccess.ALLOWED
    """The `web_search` tool. TypeScript: `webSearch`."""
    builtin_skills: PolicyAccess = PolicyAccess.ALLOWED
    """The skills the app ships with (`builtinSkills`, sdk 0.3.1; the owner's decision O-6): allowed when the policy does not say,
    also with a server, as built-in skills are on by default; `FORBIDDEN` keeps them out of every turn. TypeScript:
    `builtinSkills`. .NET: `BuiltinSkills`."""
    accept_certificates: PolicyAccess = PolicyAccess.ALLOWED
    """Trusting a server certificate from an unknown authority in an app's connection step (`acceptCertificates`, sdk 0.3.5; the
    .NET wizard's "Trust this server"): allowed when the policy does not say, forbidden by default where it names a server (IT's
    CA counts there unless IT allows the step); `FORBIDDEN` leaves only the CA IT sets up, and so does a value the SDK does not
    know. The key is read so one policy file serves every app. TypeScript: `acceptCertificates`.
    .NET: `AcceptCertificates`."""
    timestamping: TimestampingPolicy = TimestampingPolicy.ON
    """RFC 3161 time-stamps for records signed on the device (only a hash leaves the device; F10): on, off, or an own server."""
    chat_retention: ChatRetentionChoice | None = None
    """How long a standalone agent keeps old chats, fixed by IT (`chatRetention`: `autoDelete`, `maxAgeDays`, `maxSessions`); None
    when the policy leaves it to the person. A governed agent follows its server instead. TypeScript: `chatRetention`."""
    content_logging: PolicyAccess = PolicyAccess.ALLOWED
    """Content logging (`contentLogging`, 8.1): `FORBIDDEN` means no app can switch prompts and answers into its logs, even for a
    time (`FadenstackAgent.start_content_logging` raises). Absent: allowed, and the app and the person decide. TypeScript:
    `contentLogging`."""
    audit_retention_days: int | None = None
    """How many days entries of the person's record of tool calls are kept (`auditRetentionDays`, 30 to 3650), fixed by IT; None:
    180 days. A value out of bounds or not a whole number is reported and becomes 180. TypeScript: `auditRetentionDays`."""
    support_email: str | None = None
    """The address "Report a problem" writes to (`supportEmail`, sdk 0.3.1): one plain mail address, in both modes, and in
    governed mode the only one the sheet uses. A value that is not one plain address (a `?`, `&`, `%`, `,`, a space, a line break,
    two addresses, over 254 characters) is reported in `warnings` (never the value) and counts as absent. None: absent.
    TypeScript: `supportEmail`."""
    app: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}), hash=False)
    """The app's own keys (`app`, sdk 0.3.1; an organisation holds the desktop's browser lane and screen reading off in a way the
    person cannot lift): an object in the same admin-only policy file, whose keys the app defines and reads with `app_access` or
    `app_value`. The SDK checks the form only: names of 1 to 64 of `A-Z a-z 0-9 _ . -` (others are reported and ignored), at most
    64 keys, each value at most 16 KB (a larger one counts as unreadable). A mistake next to a lock never lifts it: a key given
    twice counts as forbidden, and an `app` that is not an object, or holds more than 64 keys, closes the whole section
    (`app_closed`). It holds against the person's settings, a server's empty tool list and no server at all, as every key of the
    file does. The app can list the names (`app.keys()`), to report one it does not know. Values are the JSON as `json` reads
    it. .NET: `App`."""
    app_closed: bool = False
    """Every app key reads as forbidden: the policy file could not be read (`UNREADABLE`, a file that is not JSON), or its `app`
    is not an object or holds more than 64 keys (such a mistake must not lift a lock). .NET: `AppClosed`."""
    locked: tuple[str, ...] = ()
    """The keys the policy set itself (the app locks them in its UI and never writes them into the person's settings)."""
    warnings: tuple[str, ...] = ()
    """What was ignored or narrowed while reading: unknown keys, unknown values (never a value itself)."""

    NONE: ClassVar[MachinePolicy]
    """No policy at all: everything the person may choose stays theirs. TypeScript: `none`."""
    UNREADABLE: ClassVar[MachinePolicy]
    """For a host whose policy source failed (a policy file it could not open, a managed store that threw): use it instead of
    `NONE`, which allows everything. It forbids what the person could add or turn on (standalone, local MCP, local skills,
    built-in skills, web search, plain http), turns time-stamps off (less leaves the device) and locks those keys; `server` stays
    open, so the person can still sign in to their organisation's server by hand. TypeScript: `unreadable`. .NET: `Unreadable`."""
    KEYS: ClassVar[tuple[str, ...]] = _KEYS
    """The known keys, as a policy names them. TypeScript: `keys` (without `app`, see the module docstring). .NET: `Keys`."""

    def __post_init__(self) -> None:
        object.__setattr__(self, "endpoints", None if self.endpoints is None else tuple(self.endpoints))
        object.__setattr__(self, "support_email", self.support_email if is_support_email(self.support_email) else None)
        object.__setattr__(self, "app", MappingProxyType(dict(self.app)))
        object.__setattr__(self, "locked", tuple(self.locked))
        object.__setattr__(self, "warnings", tuple(self.warnings))

    def app_access(self, key: str) -> PolicyAccess | None:
        """One of the app's own keys as allowed or forbidden (`app`): None when the policy does not set it (the app's own default
        and the person decide); `"allowed"` or `true` is allowed; `"forbidden"`, `"off"` or `false` is forbidden, and so is any
        other value (fail closed, as for the SDK's own keys), and every key when the file could not be read. .NET: `AppAccess`."""
        if self.app_closed:
            return PolicyAccess.FORBIDDEN
        if key not in self.app:
            return None
        value = self.app[key]
        return PolicyAccess.ALLOWED if value is True or value == "allowed" else PolicyAccess.FORBIDDEN

    def app_value(self, key: str) -> object | None:
        """One of the app's own keys as the policy file gives it (`app`); None when not set or when the file could not be read.
        .NET: `AppValue`.

        PARITY: .NET's JSON null is a value; here it is None, as an absent key is: `key in policy.app` tells them apart."""
        return None if self.app_closed else self.app.get(key)

    def allows_endpoint(self, base_url: str | httpx2.URL) -> bool:
        """Whether the policy allows a standalone agent on `base_url`: by its origin, or by the listed base it sits under
        exactly. Raises `ValueError` for an address that is not an absolute http, https, ftp, ws or wss address. TypeScript:
        `allowsEndpoint`. .NET: `AllowsEndpoint`."""
        if self.standalone != PolicyAccess.ALLOWED:
            return False
        if self.endpoints is None:
            return True
        url = _parse_url(str(base_url))
        if url is None:
            raise ValueError(f"'{base_url}' is not an absolute address.")
        origin = url.origin.lower()
        base = url.href.rstrip("/").lower()
        for entry in self.endpoints:
            allowed = _parse_url(entry)
            if allowed is None:
                continue
            if allowed.href.rstrip("/").lower() == base or (allowed.path == "/" and allowed.origin.lower() == origin):
                return True
        return False

    @classmethod
    def from_json(cls, json_text: str) -> MachinePolicy:
        """Reads a policy file's JSON. Never raises on a value: what it does not understand narrows and is reported. Text that
        is not JSON at all raises `ValueError`, as .NET's `FromJson` throws a `JsonException` (its `load` catches that and
        forbids; a caller of `from_json` does the same, or uses `from_` with the parsed object). Comments and trailing commas
        are allowed, as in .NET (see the module docstring). TypeScript: `fromJson`."""
        return cls.from_(_parse_json(json_text))

    @classmethod
    def from_(cls, root: object) -> MachinePolicy:
        """Reads a policy that is already an object (parsed JSON). Anything that is not a plain object forbids what it could
        have allowed. TypeScript: `from`. .NET: `From(JsonElement)`."""
        if not isinstance(root, dict):
            return _closed("The policy is not a JSON object")
        warnings: list[str] = []
        locked: list[str] = []
        values: dict[str, object] = {}
        for name, value in cast("dict[str, object]", root).items():
            if name in _KEYS:
                values[name] = value
                locked.append(name)
            else:
                warnings.append(f"Unknown key '{name}' ignored.")
        server: httpx2.URL | None = None
        if "server" in values:
            given = values["server"]
            url = _parse_url(given) if isinstance(given, str) else None
            if url is not None and url.scheme in ("https", "http"):
                server = httpx2.URL(url.href)
            else:
                warnings.append("'server' is not an http(s) address: ignored.")
        # R3-8: with a server, what the person could add on their own is forbidden unless the policy says otherwise. A `server`
        # that is there but cannot be read counts as one (fail closed): whoever wrote it meant a governed machine.
        governed = server is not None or "server" in values
        by_default = PolicyAccess.FORBIDDEN if governed else PolicyAccess.ALLOWED
        by_default_rule = PolicyRule.FORBIDDEN if governed else PolicyRule.ALLOWED
        app, app_closed = _app_keys(values["app"], warnings) if "app" in values else ({}, False)
        return cls(
            server=server,
            standalone=_access(values, "standalone", by_default, warnings),
            endpoints=tuple(_strings(values["endpoints"], "endpoints", warnings)) if "endpoints" in values else None,
            plain_http=_access(values, "plainHttp", PolicyAccess.ALLOWED, warnings),
            mcp=_rule(values, "mcp", by_default_rule, warnings),
            skills=_rule(values, "skills", by_default_rule, warnings),
            web_search=_access(values, "webSearch", by_default, warnings),
            builtin_skills=_access(values, "builtinSkills", PolicyAccess.ALLOWED, warnings),
            accept_certificates=_access(values, "acceptCertificates", by_default, warnings),
            timestamping=_timestamps(values, warnings),
            chat_retention=_retention(values["chatRetention"], warnings) if "chatRetention" in values else None,
            content_logging=_access(values, "contentLogging", PolicyAccess.ALLOWED, warnings),
            audit_retention_days=_audit_days(values["auditRetentionDays"], warnings) if "auditRetentionDays" in values else None,
            support_email=_support_address(values["supportEmail"], warnings) if "supportEmail" in values else None,
            app=app,
            app_closed=app_closed,
            locked=tuple(locked),
            warnings=tuple(warnings),
        )

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> MachinePolicy:
        """Reads a policy file; none there (no file, no folder) gives `NONE`. A file that is not JSON forbids what it could have
        allowed. So does a file that is there but cannot be read (no access, locked, or hidden from this user by IT), when the
        folders above it are IT's; in folders that are not, it is ignored as a file that is not IT's. A file that is not IT's
        (`policy_file_trust`: on Windows another user of the computer could have written it into `%ProgramData%`; on macOS and
        Linux one that root does not own, or in a folder others may write) is not read at all, as if there were none: nobody
        but IT can narrow or redirect the app, and a policy that forbids would let that user switch this person's own AI off.
        .NET: `Load(path)` (its check off Windows is open)."""
        return cls.load_reporting(path).policy

    @classmethod
    def load_reporting(cls, path: str | os.PathLike[str], *, untrusted: Callable[[str], str | None] | None = None) -> PolicyLoad:
        """As `load`; the result's `ignored` says why a file was not read, for the app's log. `untrusted` is why a file is not
        IT's, or None when it is; when not given, on Windows `policy_file_trust.check` below `%ProgramData%` and
        `policy_file_trust.check_folders` for a file that cannot be read (a test passes its own, which judges both). On macOS
        and Linux, when not given, the file is looked at before it is read (`policy_file_trust.look_posix`). .NET:
        `Load(path, untrusted, out ignored)`."""
        text = os.fspath(path)
        if untrusted is None and sys.platform != "win32":
            return cls._load_posix(text)
        try:
            # Opened, never asked whether it is there first: `os.path.isfile` says no for a file this user may not see.
            with open(text, "rb") as stream:
                data = stream.read()
        except (FileNotFoundError, NotADirectoryError):
            return PolicyLoad(cls.NONE, None)
        except OSError:
            if os.path.isdir(text):
                return PolicyLoad(cls.NONE, None)  # a folder is no file
            where = (untrusted if untrusted is not None else _folders_not_its)(text)
            if where is not None:
                return PolicyLoad(cls.NONE, where)  # in folders that are not IT's, a file nobody can read is not IT's lock
            return PolicyLoad(_closed("The policy file could not be read"), None)
        why = (untrusted if untrusted is not None else _not_its)(text)
        if why is not None:
            return PolicyLoad(cls.NONE, why)  # not IT's: read as if there were no file
        try:
            return PolicyLoad(cls.from_json(_decode(data)), None)
        except (ValueError, RecursionError):
            return PolicyLoad(_closed("The policy file is not valid JSON"), None)

    @classmethod
    def _load_posix(cls, path: str) -> PolicyLoad:
        """macOS and Linux: not IT's, ignored with the reason; hidden from this user by a folder of IT's, or IT's but not
        readable, closed. An owner, mode or ACL that cannot be read, for whatever reason: not IT's. .NET: `LoadPosix`."""
        try:
            look = policy_file_trust.look_posix(path)
        except Exception as error:  # whatever it is, the file is not IT's
            return PolicyLoad(cls.NONE, f"{path}: its owner and permissions could not be read ({type(error).__name__})")
        if look.find is policy_file_trust.PosixFind.NONE:
            return PolicyLoad(cls.NONE, None)
        if look.find is policy_file_trust.PosixFind.IGNORED:
            return PolicyLoad(cls.NONE, look.why)
        if look.find is policy_file_trust.PosixFind.HIDDEN or look.path is None:
            return PolicyLoad(_closed("The policy file could not be read"), None)
        try:
            with open(look.path, "rb") as stream:  # the judged path: no link left in it
                data = stream.read()
        except (FileNotFoundError, NotADirectoryError):
            return PolicyLoad(cls.NONE, None)  # IT took it away since
        except OSError:
            return PolicyLoad(_closed("The policy file could not be read"), None)  # IT's file, not for this user: IT's lock
        try:
            return PolicyLoad(cls.from_json(_decode(data)), None)
        except (ValueError, RecursionError):
            return PolicyLoad(_closed("The policy file is not valid JSON"), None)


@dataclass(frozen=True, slots=True)
class PolicyLoad:
    """What `MachinePolicy.load_reporting` returns: the policy and, when a file was not read, why. .NET: the `out ignored`."""

    policy: MachinePolicy
    ignored: str | None = field(default=None)
    """Why the file was not read (it is not IT's); None when there was none or it was read."""


class MachinePolicyError(FadenstackError):
    """The machine policy refused what the app asked for (nothing was built). TypeScript: `MachinePolicyError`. .NET:
    `MachinePolicyException`."""

    def __init__(self, key: str, message: str) -> None:
        super().__init__(message)
        self.key = key
        """The policy key that refused it (`standalone`, `endpoints`, ...)."""


MachinePolicyInit = MachinePolicy
"""TypeScript: `MachinePolicyInit`, the options object of the constructor: here the constructor's keyword arguments."""


def _closed(why: str) -> MachinePolicy:
    """An administrator's policy the SDK cannot read: fail closed, as for an unknown value."""
    return MachinePolicy(
        standalone=PolicyAccess.FORBIDDEN,
        plain_http=PolicyAccess.FORBIDDEN,
        mcp=PolicyRule.FORBIDDEN,
        skills=PolicyRule.FORBIDDEN,
        web_search=PolicyAccess.FORBIDDEN,
        builtin_skills=PolicyAccess.FORBIDDEN,
        accept_certificates=PolicyAccess.FORBIDDEN,
        timestamping=TimestampingPolicy.OFF,
        content_logging=PolicyAccess.FORBIDDEN,
        chat_retention=DEFAULT_CHAT_RETENTION,  # old chats are deleted as by default; the person cannot turn it off
        audit_retention_days=AuditRetention.DEFAULT_DAYS,
        app_closed=True,  # the app's own keys read as forbidden: its browser lane and screen reading stay off
        locked=tuple(k for k in _KEYS if k != "server"),
        warnings=(
            f"{why}: standalone, local MCP, local skills, built-in skills, web search, plain http and trusting a server "
            "certificate in the wizard are forbidden; time-stamps are off.",
        ),
    )


MachinePolicy.NONE = MachinePolicy()
MachinePolicy.UNREADABLE = _closed("The machine policy could not be read")


# ---- the file ------------------------------------------------------------------------------------------------------------


def _not_its(path: str) -> str | None:  # pyright: ignore[reportUnusedFunction]  # used on Windows only
    """This computer's check for `MachinePolicy.load` on Windows: below `%ProgramData%`."""
    if sys.platform != "win32":
        return f"{path}: this check is for Windows"  # not reached: load looks with look_posix there; never "IT's"
    try:
        return policy_file_trust.check(path, policy_file_trust.common_application_data())
    except Exception as error:  # ACLs that cannot be read: not IT's
        return f"{path}: its owner and permissions could not be read ({type(error).__name__})"


def _folders_not_its(path: str) -> str | None:  # pyright: ignore[reportUnusedFunction]  # used on Windows only
    """This computer's check on Windows of the folders above a file that cannot be read: below `%ProgramData%`."""
    if sys.platform != "win32":
        return f"{path}: this check is for Windows"  # not reached: load looks with look_posix there; never "IT's"
    try:
        return policy_file_trust.check_folders(path, policy_file_trust.common_application_data())
    except Exception as error:  # ACLs that cannot be read: not IT's
        return f"{path}: the owner and permissions of its folders could not be read ({type(error).__name__})"


def _decode(data: bytes) -> str:
    """Text as .NET's `File.ReadAllText` reads it: UTF-8, UTF-16 or UTF-32 by the byte order mark, else UTF-8; a byte that is not
    text becomes U+FFFD."""
    if data.startswith(b"\xff\xfe\x00\x00"):
        return data[4:].decode("utf-32-le", "replace")
    if data.startswith(b"\x00\x00\xfe\xff"):
        return data[4:].decode("utf-32-be", "replace")
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le", "replace")
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", "replace")
    return data.decode("utf-8-sig", "replace")


_MAX_DEPTH: Final = 64


def _reject_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON.")


def _parse_json(text: str) -> object:
    """JSON as .NET's `FromJson` reads it: comments and trailing commas allowed, nested at most 64 deep. `ValueError` when it is
    not JSON."""
    value: object = json.loads(_without_extras(text), parse_constant=_reject_constant, object_pairs_hook=_JsonObject)
    if _depth(value) > _MAX_DEPTH:
        raise ValueError("The JSON is nested too deeply.")
    return value


class _JsonObject(dict[str, object]):
    """A JSON object read from text: the last value of a name given twice, as `json` keeps it, and every member in order
    (`pairs`), as .NET's `EnumerateObject` gives them, so the app's section finds a key given twice."""

    __slots__ = ("pairs",)

    def __init__(self, pairs: list[tuple[str, object]]) -> None:
        super().__init__(pairs)
        self.pairs: tuple[tuple[str, object], ...] = tuple(pairs)


_APP_KEY_NAME: Final = re.compile("[A-Za-z0-9_.-]{1,64}")
_MAX_APP_KEYS: Final = 64
"""The most keys of the app's own section. .NET: `MaxAppKeys`."""
_MAX_APP_VALUE_CHARS: Final = 16 * 1024
"""The largest value of one app key, as JSON text. .NET: `MaxAppValueChars`."""
_UNREADABLE: Final = "unreadable"


def _app_keys(section: object, warnings: list[str]) -> tuple[dict[str, object], bool]:
    """The app's own section, checked for its form: a name the app cannot mean is reported and ignored; a value too large, or a
    key given twice, is kept as unreadable (it reads as forbidden); a section that is not an object, or holds more than 64 keys,
    is closed whole (every key forbidden). So a lock is never lifted by a mistake next to it. Never a value in a warning. .NET:
    `AppKeys`."""
    keys: dict[str, object] = {}
    if not isinstance(section, dict):
        warnings.append("'app' is not an object: every app key reads as forbidden.")
        return keys, True
    members = section.pairs if isinstance(section, _JsonObject) else tuple(cast("dict[str, object]", section).items())
    twice: set[str] = set()
    for name, value in members:
        if _APP_KEY_NAME.fullmatch(name) is None:
            warnings.append("An 'app' key with a name of other characters, or longer than 64, ignored.")
            continue
        if name in keys:
            if name not in twice:
                twice.add(name)
                warnings.append(f"'app.{name}' is given more than once: it counts as forbidden.")
            keys[name] = _UNREADABLE
            continue
        if len(keys) >= _MAX_APP_KEYS:
            warnings.append(f"'app' holds more than {_MAX_APP_KEYS} keys: every app key reads as forbidden.")
            return {}, True
        if len(json.dumps(value, ensure_ascii=False, separators=(",", ":"))) > _MAX_APP_VALUE_CHARS:
            warnings.append(f"'app.{name}' is larger than the SDK reads: it counts as forbidden.")
            keys[name] = _UNREADABLE
            continue
        keys[name] = value
    return keys, False


def _depth(value: object) -> int:
    depth = 0
    stack: list[tuple[object, int]] = [(value, 1)]
    while stack:
        item, level = stack.pop()
        if isinstance(item, dict):
            depth = max(depth, level)
            stack.extend((member, level + 1) for member in cast("dict[str, object]", item).values())
        elif isinstance(item, list):
            depth = max(depth, level)
            stack.extend((member, level + 1) for member in cast("list[object]", item))
    return depth


def _without_extras(text: str) -> str:
    """The JSON text without its comments (`//` to the end of the line, `/* */`) and the commas before a closing `}` or `]`,
    which a strict reader refuses and .NET's reader allows. Strings are left as they are."""
    kept: list[str] = []
    in_string = False
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if in_string:
            kept.append(c)
            if c == "\\" and i + 1 < n:
                kept.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_string = False
            i += 1
            continue
        if c == '"':
            in_string = True
        elif c == "/" and text.startswith("//", i):
            end = i
            while end < n and text[end] not in "\r\n":
                end += 1
            i = end
            continue
        elif c == "/" and text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                raise ValueError("A comment is not closed.")
            kept.append(" ")
            i = end + 2
            continue
        kept.append(c)
        i += 1
    return _without_trailing_commas("".join(kept))


def _without_trailing_commas(text: str) -> str:
    kept: list[str] = []
    in_string = False
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if in_string:
            kept.append(c)
            if c == "\\" and i + 1 < n:
                kept.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_string = False
            i += 1
            continue
        if c == '"':
            in_string = True
        elif c == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
        kept.append(c)
        i += 1
    return "".join(kept)


# ---- addresses, as a browser's URL reads them -----------------------------------------------------------------------------

_DEFAULT_PORTS: Final = {"http": 80, "https": 443, "ftp": 21, "ws": 80, "wss": 443}
_SCHEME: Final = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*):", re.ASCII)
_C0_AND_SPACE: Final = "".join(chr(code) for code in range(0x21))
_HOST_FORBIDDEN: Final = frozenset(" #%/:<>?@[\\]^|")


@dataclass(frozen=True, slots=True)
class _Url:
    scheme: str
    username: str
    password: str
    host: str
    port: int | None
    path: str
    query: str | None
    fragment: str | None

    @property
    def origin(self) -> str:
        return f"{self.scheme}://{self.host}" + ("" if self.port is None else f":{self.port}")

    @property
    def href(self) -> str:
        credentials = ""
        if self.username or self.password:
            credentials = self.username + (f":{self.password}" if self.password else "") + "@"
        return (
            f"{self.scheme}://{credentials}{self.host}"
            + ("" if self.port is None else f":{self.port}")
            + self.path
            + ("" if self.query is None else f"?{self.query}")
            + ("" if self.fragment is None else f"#{self.fragment}")
        )


def _encode(text: str, extra: str) -> str:
    """Percent-encodes what a browser's URL does in a path, query or fragment: control characters, space, the characters in
    `extra` and everything outside ASCII."""
    return "".join(quote(c, safe="") if ord(c) <= 0x20 or ord(c) >= 0x7F or c in extra else c for c in text)


def _dot_segments(path: str) -> str:
    out: list[str] = []
    segments = path.split("/")[1:]
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        lowered = segment.lower()
        if lowered in (".", "%2e"):
            if last:
                out.append("")
        elif lowered in ("..", ".%2e", "%2e.", "%2e%2e"):
            if out:
                out.pop()
            if last:
                out.append("")
        else:
            out.append(segment)
    return "/" + "/".join(out)


def _parse_url(text: str) -> _Url | None:
    """An absolute http, https, ftp, ws or wss address as a browser's `new URL(text)` reads it; None when it is not one."""
    cleaned = text.strip(_C0_AND_SPACE)
    for dropped in ("\t", "\n", "\r"):
        cleaned = cleaned.replace(dropped, "")
    found = _SCHEME.match(cleaned)
    if found is None:
        return None
    scheme = found.group(1).lower()
    if scheme not in _DEFAULT_PORTS:
        return None
    rest = cleaned[found.end() :].replace("\\", "/").lstrip("/")
    rest, has_fragment, fragment = rest.partition("#")
    rest, has_query, query = rest.partition("?")
    slash = rest.find("/")
    authority, path = (rest, "") if slash < 0 else (rest[:slash], rest[slash:])
    username = password = ""
    if "@" in authority:
        userinfo, _, authority = authority.rpartition("@")
        name, _, secret = userinfo.partition(":")
        username, password = _encode(name, '"<>`{}/:;=@[\\]^|'), _encode(secret, '"<>`{}/:;=@[\\]^|')
    host, port_text = authority, ""
    if authority.startswith("["):
        end = authority.find("]")
        if end < 0:
            return None
        host, remainder = authority[: end + 1].lower(), authority[end + 1 :]
        if remainder and not remainder.startswith(":"):
            return None
        port_text = remainder[1:]
    elif ":" in authority:
        host, _, port_text = authority.partition(":")
    port: int | None = None
    if port_text:
        if not (port_text.isascii() and port_text.isdigit()) or int(port_text) > 65535:
            return None
        port = None if int(port_text) == _DEFAULT_PORTS[scheme] else int(port_text)
    if not host:
        return None
    if not host.startswith("["):
        host = host.lower()
        if not host.isascii():
            try:
                host = host.encode("idna").decode("ascii")
            except UnicodeError:
                return None
        if any(c in _HOST_FORBIDDEN or ord(c) <= 0x20 or ord(c) == 0x7F for c in host):
            return None
    return _Url(
        scheme,
        username,
        password,
        host,
        port,
        _dot_segments(_encode(path, '"<>`{}') if path else "/"),
        _encode(query, "\"<>'") if has_query else None,
        _encode(fragment, '"<>`') if has_fragment else None,
    )


# ---- the keys ------------------------------------------------------------------------------------------------------------


def _access(values: Mapping[str, object], key: str, fallback: PolicyAccess, warnings: list[str]) -> PolicyAccess:
    if key not in values:
        return fallback
    value = values[key]
    if value == "allowed":
        return PolicyAccess.ALLOWED
    if value == "forbidden":
        return PolicyAccess.FORBIDDEN
    warnings.append(f"'{key}' has a value the SDK does not know: forbidden.")
    return PolicyAccess.FORBIDDEN


def _timestamps(values: Mapping[str, object], warnings: list[str]) -> TimestampingPolicy:
    """`on`, `off`, or an http(s) address without user info; anything else narrows to `off` (less leaves the device). .NET:
    `Timestamps`."""
    if "timestamping" not in values:
        return TimestampingPolicy.ON
    value = values["timestamping"]
    text = value.strip() if isinstance(value, str) else None
    if text == "on":
        return TimestampingPolicy.ON
    if text == "off":
        return TimestampingPolicy.OFF
    server = None if text is None else _parse_url(text)
    if server is not None and server.scheme in ("https", "http") and server.username == "" and server.password == "":
        return TimestampingPolicy(TimestampingMode.OWN_SERVER, httpx2.URL(server.href))
    warnings.append("'timestamping' is neither on, off nor an http(s) address: off.")
    return TimestampingPolicy.OFF


def _whole(value: object) -> bool:
    """A JSON number with no fraction (not a `bool`): JavaScript's `Number.isInteger`."""
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and value.is_integer())


def _audit_days(value: object, warnings: list[str]) -> int:
    """How long the record of tool calls is kept, or the default with a warning."""
    if _whole(value) and AuditRetention.is_valid(int(cast("float", value))):
        return int(cast("float", value))
    warnings.append(
        f"'auditRetentionDays' is not a whole number from {AuditRetention.MIN_DAYS} to {AuditRetention.MAX_DAYS}: "
        f"the default ({AuditRetention.DEFAULT_DAYS})."
    )
    return AuditRetention.DEFAULT_DAYS


def _support_address(value: object, warnings: list[str]) -> str | None:
    """One plain mail address, or nothing: a value that is not one is reported (never itself) and counts as absent (OWASP ASVS
    5.0 V1)."""
    if is_support_email(value):
        return value
    warnings.append("'supportEmail' is not one plain mail address: ignored.")
    return None


def _retention(value: object, warnings: list[str]) -> ChatRetentionChoice:
    """`{ "autoDelete": true, "maxAgeDays": 30, "maxSessions": 100 }`. What it leaves out is the default (on, 90 days, 50 chats);
    a value that is not understood or out of bounds is reported and also becomes the default, so chats are not kept longer than
    that."""
    if not isinstance(value, dict):
        warnings.append("'chatRetention' is not an object: the defaults (on, 90 days, 50 chats) apply.")
        return DEFAULT_CHAT_RETENTION
    auto_delete = True
    days = DEFAULT_CHAT_RETENTION.max_age_days
    chats = DEFAULT_CHAT_RETENTION.max_sessions
    for name, member in cast("dict[str, object]", value).items():
        if name == "autoDelete":
            if isinstance(member, bool):
                auto_delete = member
            else:
                warnings.append("'chatRetention.autoDelete' is not true or false: on.")
        elif name == "maxAgeDays":
            if is_valid_retention_days(member):
                days = int(cast("float", member))
            else:
                warnings.append(f"'chatRetention.maxAgeDays' is not a whole number within its bounds: the default ({days}).")
        elif name == "maxSessions":
            if is_valid_retention_chats(member):
                chats = int(cast("float", member))
            else:
                warnings.append(f"'chatRetention.maxSessions' is not a whole number within its bounds: the default ({chats}).")
        else:
            warnings.append(f"Unknown key 'chatRetention.{name}' ignored.")
    return chat_retention_choice(auto_delete=auto_delete, max_age_days=days, max_sessions=chats)


def _rule(values: Mapping[str, object], key: str, fallback: PolicyRule, warnings: list[str]) -> PolicyRule:
    if key not in values:
        return fallback
    value = values[key]
    if isinstance(value, list):
        return PolicyRule(PolicyAccess.LISTED, tuple(_strings(cast("list[object]", value), key, warnings)))
    return (
        PolicyRule.ALLOWED
        if _access(values, key, PolicyAccess.FORBIDDEN, warnings) == PolicyAccess.ALLOWED
        else PolicyRule.FORBIDDEN
    )


def _strings(value: object, key: str, warnings: list[str]) -> list[str]:
    if not isinstance(value, list):
        warnings.append(f"'{key}' is not a list: nothing is allowed.")
        return []
    items: list[str] = []
    for item in cast("list[object]", value):
        # Stripped before the check: an entry of spaces alone is left out, not kept as an empty entry.
        text = item.strip() if isinstance(item, str) else ""
        if text:
            items.append(text)
        else:
            warnings.append(f"'{key}' holds an entry that is not text: left out.")
    return items
