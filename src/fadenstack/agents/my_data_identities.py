"""Another identity on this device, in this OS account, that keeps Fadenstack data: the person's own AI, or an account on a server
(owner, 20 Nov 2026: "Remove my data" also offers them, none ticked). TypeScript: `@fadenstack/agents`
`myDataIdentities.ts`. .NET: `Fadenstack.Agents/MyDataIdentities.cs`.

TypeScript finds the other identities by the names of the page's IndexedDB databases (`fadenstack-sessions:<tenant>:<user>`) and
removes their databases and `localStorage` keys; a device has folders, so the other identities are the folders below the data
root's `users`, listed by what is on the disk and removed as .NET removes them: only by a name that a fresh listing still holds,
so a removal never reaches outside `users`, never the identity in use, never a link. `parseStoreName`, `principalOf` and
`IdentityContext` have no meaning here (an identity's folder is the one thing a removal needs, and `MyDataIdentity.folder`
keeps it).

A panel never names an identity by its user name or id: it says "Your own AI", the server's address (`server`), or "An earlier
server connection" when no app recorded an address (data from before 0.3.1). The device cannot tell whether another identity is
the same person, so nothing of it goes without its tick.

PARITY: TypeScript refuses an identity a listing did not make, or one that went since, with a `TypeError`; .NET with an
`ArgumentException`. Here an object that is not a `MyDataIdentity` is a `TypeError` and an identity the fresh listing does not
hold is a `ValueError` (PORTING.md section 5), with the same text in both.
"""

from __future__ import annotations

import os
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime

from fadenstack.agents import person_folders as person_folders_of
from fadenstack.agents.my_data import (
    DataScope,
    agents_with_data,
    all_app_folders,
    chats,
    last_write,
    list_apps,
    plan_removal,
    recorded,
    remove_app_data,
)
from fadenstack.client.storage import paths
from fadenstack.client.storage import person_folders as storage_person_folders

__all__ = [
    "HostDataRemoval",
    "MyDataIdentity",
    "confirm_identities",
    "current_folder_name",
    "list_identities",
    "remove_identity",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class MyDataIdentity:
    """Another identity on this device, in this OS account, that keeps Fadenstack data. `list_identities` lists them;
    `confirm_identities` and `remove_identity` remove the data of those the person ticked. TypeScript: `MyDataIdentity` (which
    keeps the tenant and user out of reach; here the folder is the one thing kept, and it is never shown). .NET:
    `MyDataIdentity`."""

    folder: str = field(default="", repr=False)
    """Its folder below the data root's `users` (derived from the user's id: never shown, never taken from outside a listing).
    .NET: `Folder` (internal)."""
    is_own_ai: bool = False
    """The person's own AI (standalone mode): the folder of this OS account's own AI. TypeScript: `isOwnAi`."""
    server: str | None = None
    """The server the identity uses, as an app on 0.3.1 or later recorded it (the address the app connects to, an http or https
    address; a host forgets that identity's kept sign-in with it). None for the own AI and for older data."""
    chats: int = 0
    """Its chats in the scope it was listed for: this app's agents' (`THIS_APP`) or every app's."""
    last_seen: datetime | None = None
    """When an app last started for it, as its records say; else when its chats were last written; None when neither is known.
    TypeScript: `lastSeen`."""
    agents: tuple[str, ...] = ()
    """This app's agents for that identity: those its records name and those with data there (their slugs). A host forgets their
    kept sign-ins with `server`; an agent can be signed in without a chat, so the records count too."""
    shares_sign_in_with_current: bool = False
    """The identity's server is the one the identity in use connects to: a kept sign-in is keyed by the server and the agent, not
    by the person, so forgetting this identity's would sign the person out of the identity in use. A host skips its sign-ins.
    TypeScript: `sharesSignInWithCurrent`."""
    set_aside: bool = False
    """A folder the SDK set aside unopened (`aside.<time>.<name>`): earlier data that two identities may share, or that no app
    record names this identity's server for. It is offered like any other identity, never ticked; a panel adds a note that it
    holds earlier data the app set aside, and that it may hold another identity's data. .NET: `SetAside`."""


@dataclass(frozen=True, slots=True)
class HostDataRemoval:
    """What a host's own removal is told: the scope, and the other identities the person ticked, whose data the SDK has just
    removed. A host that keeps something per identity (a sign-in per server) removes theirs too, with each one's `server` and
    `agents`, but not for one that `shares_sign_in_with_current`: that sign-in is the one in use. TypeScript: `HostDataRemoval`.
    .NET: `HostDataRemoval`."""

    scope: DataScope
    other_identities: tuple[MyDataIdentity, ...] = ()
    """TypeScript: `otherIdentities`."""


def _users() -> str:
    return os.path.join(paths.data_root(), "users")


def current_folder_name(user_id: str | None) -> str | None:
    """The folder name of the identity in use below the data root's `users`; None when the server names no user. .NET:
    `FadenstackAgent.CurrentFolderName`."""
    return None if user_id is None else os.path.basename(paths.user_folder(user_id))


def _is_link(folder: str) -> bool:
    try:
        attributes: int = getattr(os.lstat(folder), "st_file_attributes", 0)
        return os.path.islink(folder) or bool(attributes & 0x400)
    except OSError:
        return True  # unreadable: treated as not ours to touch


def _same_sign_in_server(a: str, b: str) -> bool:
    """The same server as a sign-in's key sees it (scheme, host, port and path; one trailing slash does not count)."""
    return a.rstrip("/").lower() == b.rstrip("/").lower()


def list_identities(
    current: str | None, scope: DataScope, this_app: str, this_agent: str, current_server: str | None = None
) -> list[MyDataIdentity]:
    """The identities other than `current` (the folder name of the identity in use; None when none) with data in `scope`:
    `THIS_APP`, those where this app ran or its agent has data; `ALL_APPS`, every folder with anything in it. The own AI first,
    then by when they were last used, newest first. Nothing is created and nothing of what a chat says is read (the chats are
    counted by their files). TypeScript: `listIdentityEntries`. .NET: `MyDataIdentities.List`."""
    users = _users()
    if not os.path.isdir(users):
        return []
    with os.scandir(users) as scanned:
        folders = sorted((entry.name, entry.path) for entry in scanned if entry.is_dir(follow_symlinks=True))
    listed: list[MyDataIdentity] = []
    for name, folder in folders:
        set_aside = name.lower().startswith(storage_person_folders.ASIDE_PREFIX)
        if (
            (current is not None and name.lower() == current.lower())
            or _is_link(folder)
            or (not set_aside and not storage_person_folders.is_listable(folder))
            or not os.listdir(folder)
        ):
            continue
        apps = list_apps(folder, this_app, this_agent)
        own = [a for a in apps if a.is_this_app]
        with_data = set(agents_with_data(folder))
        own_agents = [a for a in dict.fromkeys(x for app in own for x in app.agents) if paths.safe_name(a) in with_data]
        ran = any(a.recorded for a in own)
        sign_in_agents = list(dict.fromkeys([*(x for app in own if app.recorded for x in app.agents), *own_agents]))
        if scope is DataScope.THIS_APP and not ran and not own_agents:
            continue  # this app never ran for that identity
        server, last_seen = recorded(folder, this_app)
        is_own_ai = name == paths.STANDALONE_USER_ID
        listed.append(
            MyDataIdentity(
                folder=name,
                is_own_ai=is_own_ai,
                set_aside=set_aside,
                server=None if is_own_ai else server,
                chats=chats(folder, own_agents if scope is DataScope.THIS_APP else None),
                last_seen=last_seen or last_write(folder),
                agents=tuple(sign_in_agents),
                shares_sign_in_with_current=(
                    not is_own_ai
                    and server is not None
                    and current_server is not None
                    and _same_sign_in_server(server, current_server)
                ),
            )
        )
    return sorted(
        listed,
        key=lambda i: (0 if i.is_own_ai else 1, -(i.last_seen.timestamp() if i.last_seen is not None else float("-inf"))),
    )


def confirm_identities(
    wanted: Collection[MyDataIdentity],
    current: str | None,
    scope: DataScope,
    this_app: str,
    this_agent: str,
    *,
    current_server: str | None = None,
) -> list[MyDataIdentity]:
    """The folders of `wanted` that a fresh listing in `scope` still holds. Anything else is refused before anything is removed:
    an identity from another listing, the identity in use, a folder that went or became a link. Raises `TypeError` for
    something that is no list or holds something that is no identity, and `ValueError` for an identity the listing does not hold.
    TypeScript: `confirmIdentities`. .NET: `MyDataIdentities.Confirm`."""
    if isinstance(wanted, str | bytes) or not isinstance(wanted, Collection):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError("also_for must be a list of identities from my_data_identities.")
    if len(wanted) == 0:
        return []
    fresh = {i.folder.lower(): i for i in list_identities(current, scope, this_app, this_agent, current_server)}
    confirmed: dict[str, MyDataIdentity] = {}
    for identity in wanted:
        if not isinstance(identity, MyDataIdentity):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("An identity to remove is not one this device lists now; nothing was removed.")
        found = fresh.get(identity.folder.lower())
        if found is None:
            raise ValueError("An identity to remove is not one this device lists now; nothing was removed.")
        confirmed[found.folder.lower()] = found
    return list(confirmed.values())


def remove_identity(
    identity: MyDataIdentity,
    scope: DataScope,
    this_app: str,
    this_agent: str,
    declared_folders: list[str] | None = None,
) -> tuple[int, int]:
    """Removes a confirmed identity's data in `scope`, as for the identity in use: `THIS_APP`, this app's part (its shared data
    and folder only when no other app uses them); `ALL_APPS`, its whole folder. Says how many items went and how many of the
    apps' own folders had to stay (a file in use). TypeScript: `removeIdentity`. .NET: `MyDataIdentities.Remove`."""
    users = os.path.normpath(_users())
    folder = os.path.normpath(os.path.join(users, identity.folder))
    if (
        not identity.folder
        or os.path.basename(folder) != identity.folder
        or os.path.dirname(folder) != users  # one folder directly below `users`: no "..", no separator
        or not os.path.isdir(folder)
        or _is_link(folder)
    ):
        return 0, 0
    if scope is DataScope.ALL_APPS:
        return person_folders_of.remove_whole(folder, all_app_folders(folder, declared_folders))
    return remove_app_data(folder, this_app, plan_removal(folder, this_app, this_agent, declared_folders))
