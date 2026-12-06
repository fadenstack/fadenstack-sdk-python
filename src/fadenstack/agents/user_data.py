"""Whose data the stores keep: the person's tenant and user, the name a store gets for them, and the move of the data an older SDK
kept in the shared folder into the user's own. TypeScript: `@fadenstack/agents` `userData.ts`. .NET:
`Fadenstack.Agents/UserDataMigration.cs`.

`personalLocalEntries`, `deletePersonalLocalEntries`, `pageLocalStorage`, `PersonalLocalEntry` and `SHARED_LOCAL_NAMES` are
about the browser's `localStorage` and are left out: a device has no such storage, its preferences are files in the person's
folder (`fadenstack.agents.reasoning`, `fadenstack.agents.chat_retention`). `user_local_key` is kept, as TypeScript exports it.

The person's own AI (standalone) and a governed server's user `standalone` never share a store. OWASP ASVS 5.0 V8 (data
separation).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Final, Protocol
from urllib.parse import quote

from fadenstack.agents.log import AgentLog
from fadenstack.agents.store_support import failure_kind
from fadenstack.client.logging import FadenstackLogger, write_log
from fadenstack.client.storage import paths

__all__ = [
    "STANDALONE_PRINCIPAL",
    "PrincipalIds",
    "StorePrincipal",
    "adopt_user_data",
    "user_data_folder",
    "user_local_key",
    "user_store_name",
]


class StorePrincipal(Protocol):
    """Who the stores are kept for: the tenant and the user of the profile's principal (`AgentPrincipal` is one). TypeScript:
    `StorePrincipal`."""

    @property
    def tenant_id(self) -> str: ...

    @property
    def user_id(self) -> str: ...


@dataclass(frozen=True, slots=True)
class PrincipalIds:
    """A `StorePrincipal` that is only the two ids. TypeScript: the object `{ tenantId, userId }`."""

    tenant_id: str
    user_id: str


STANDALONE_PRINCIPAL: Final[StorePrincipal] = PrincipalIds(tenant_id="standalone", user_id="standalone")
"""The standalone principal (`LocalBackend`'s): the person of an app without a Fadenstack server. Its data is apart from any
governed person's."""

# What `encodeURIComponent` leaves as it is, besides letters and digits.
_URI_COMPONENT_SAFE: Final = "-_.!~*'()"


def _encode_component(text: str) -> str:
    """JavaScript's `encodeURIComponent`."""
    return quote(text, safe=_URI_COMPONENT_SAFE)


def user_store_name(base: str, principal: StorePrincipal | None) -> str:
    """The name a signed-in user keeps their chats or "Allow always" under: `base` for a gateway that names no user (the shared
    name an older SDK used), else the base with the tenant and the user, each escaped so that no two users share a name. Two
    people who sign in one after the other on one device never see each other's. TypeScript: `userStoreName`."""
    if principal is None:
        return base
    return f"{base}:{_encode_component(principal.tenant_id)}:{_user_segment(principal.user_id)}"


def _user_segment(user_id: str) -> str:
    """The user's part of a store name. A user id that starts with `GOVERNED_MARKER` (the client gives it to a governed person
    whose tenant and user are both `standalone`, the standalone principal's own pair) keeps the marker's colon unescaped, and
    `encodeURIComponent` always escapes a colon: no other id can make the same name, `standalone` included."""
    marker = paths.GOVERNED_MARKER
    if user_id.startswith(marker):
        return marker + _encode_component(user_id[len(marker) :])
    return _encode_component(user_id)


def user_local_key(name: str, principal: StorePrincipal | None) -> str:
    """The key a person's choice is kept under: `fadenstack.<name>` for a server that names no user, else the name with the
    tenant and the user, each escaped as `user_store_name` does. TypeScript: `userLocalKey`."""
    return user_store_name(f"fadenstack.{name}", principal)


def user_data_folder(name: str, principal: StorePrincipal | None) -> str:
    """One of the stores' folders: `users/<user>/<name>` in the data root for a signed-in person, the shared `<name>` there for a
    gateway that names no user. Created, owner only. .NET: `FadenstackAgent.Folder` (the local function of `UseDefaultStores`)."""
    return paths.data(name) if principal is None else paths.user(principal.user_id, name)


# The preferences last: they hold no content, so a move that fails there still leaves the chats and approvals moved.
_FOLDERS: Final = ("sessions", "approvals", "preferences")


def adopt_user_data(user_id: str, logger: FadenstackLogger | None = None) -> None:
    """Adopts the sessions, approvals and preferences (the thinking level) an older SDK kept in the shared data folder: the first
    user the SDK learns of on a device, before any user has a folder of their own, gets them. Once any user folder exists
    nothing moves again -- one person's data must never go to another. The standalone principal never adopts them, and its
    folder does not count as a user's: a governed person signing in later still gets their older chats, and a standalone start
    never takes them. Logs the result (folder count or failure kind; never the user or a path). .NET:
    `UserDataMigration.Adopt`.

    PARITY: TypeScript moves nothing to a user; what an older SDK kept in its shared databases stays there. The folders are
    .NET's, which both SDKs read, so the move is .NET's."""
    if user_id == paths.STANDALONE_USER_ID:
        return
    try:
        root = paths.data_root()
        legacy = [path for path in (os.path.join(root, name) for name in _FOLDERS) if os.path.isdir(path)]
        users = os.path.join(root, "users")
        standalone = os.path.basename(paths.user_folder(paths.STANDALONE_USER_ID))
        if not legacy or (os.path.isdir(users) and _has_other_user(users, standalone)):
            return
        partition = paths.user(user_id)
        for folder in legacy:
            target = os.path.join(partition, os.path.basename(folder))
            if os.path.exists(target):
                raise FileExistsError(target)  # as `Directory.Move`: the target is not replaced
            os.rename(folder, target)
        write_log(logger, AgentLog.DATA_ADOPTED, {"Folders": len(legacy)})
    except OSError as error:
        write_log(logger, AgentLog.DATA_ADOPTION_FAILED, {"ErrorType": failure_kind(error)})


def _has_other_user(users: str, standalone: str) -> bool:
    with os.scandir(users) as entries:
        return any(entry.is_dir() and entry.name != standalone for entry in entries)
