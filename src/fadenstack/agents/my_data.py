"""Which of the person's data an export or a removal covers, which apps use it, and what a removal of one app's data takes and
leaves. TypeScript: `@fadenstack/agents` `myData.ts`. .NET: `Fadenstack.Agents/MyData.cs` (`DataScope`, `MyDataApp`, `AppNames`,
`MyDataPlan`, `MyDataApps`).

TypeScript keeps an app's record in the person's small IndexedDB database (`fadenstack-apps`, `IndexedDbAppRecords`); a device
has files, so the records are .NET's: one `apps/<app>.json` in the person's folder (`users/<user>/apps/`), written with the
members `app`, `agents`, `firstSeen`, `lastSeen`, and `displayNames`, `server`, `personFolders`, `exportedFolders` where there
are any, so a Python app and a .NET app of one OS user see each other's records. `FileAppRecords` is TypeScript's
`IndexedDbAppRecords` over those files; `MemoryAppRecords` is TypeScript's. The rest of `MyDataApps` is here as functions:
`try_record`, `list_apps`, `plan_removal`, `remove_app_data`, `agents_with_data`, `recorded`, `chats`, `last_write`,
`forget_reasoning`, `exported_app_folders` and `all_app_folders`.

PARITY: a record's times are read as the instants they are (any SDK's text); an unreadable time is no time, so a damaged record
never makes an identity "last seen" in the year 1 (.NET's default `DateTimeOffset`; TypeScript's `lastOf` skips such times as
this does). A record whose JSON is not an object is damaged and still names its app by its file; a member of the wrong type is
dropped on its own, as TypeScript's reader drops it (.NET's `JsonSerializer` refuses the whole record).
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol, cast
from urllib.parse import urlsplit

from fadenstack.agents import chat_removals
from fadenstack.agents import person_folders as person_folders_of
from fadenstack.agents.approval_store import FileApprovalStore
from fadenstack.agents.store_support import dotnet_json, dotnet_time, parse_instant
from fadenstack.client.storage import paths
from fadenstack.secrets import read_shared, write_owner_only

if TYPE_CHECKING:
    from fadenstack.agents.my_data_identities import MyDataIdentity

__all__ = [
    "APP_LANGUAGES",
    "MAX_DISPLAY_NAME",
    "AppDisplayNames",
    "AppLanguage",
    "AppRecord",
    "AppRecords",
    "DataScope",
    "FileAppRecords",
    "MemoryAppRecords",
    "MyDataApp",
    "MyDataOptions",
    "MyDataPlan",
    "agents_with_data",
    "all_app_folders",
    "app_display_name",
    "app_name_of",
    "chats",
    "clean_display_names",
    "clean_server_url",
    "exported_app_folders",
    "forget_reasoning",
    "json_instant",
    "last_write",
    "list_apps",
    "list_my_data_apps",
    "path_of",
    "plan_my_data",
    "plan_removal",
    "recorded",
    "remove_app_data",
    "try_record",
]


class DataScope(StrEnum):
    """Which of the person's data an export or a removal covers (owner, 16 Nov: "Remove my data…" removes only the calling
    app's data; a separate "Remove all" removes everything; the export follows the same scope). TypeScript: `DataScope`. .NET:
    `DataScope` (`ThisApp`, `AllApps`).

    - `THIS_APP`: this app's own data: the chats and "Allow always" of its agents and their thinking levels, and its record. The
      person's shared data (skills, the MCP list, keys, provenance records, the person's other preferences) only when no
      other Fadenstack app on this device uses the person's data.
    - `ALL_APPS`: all of the person's Fadenstack data on this device: every app's.
    """

    THIS_APP = "thisApp"
    ALL_APPS = "allApps"


@dataclass(frozen=True, slots=True)
class MyDataOptions:
    """The options of an export and a removal of the person's data. TypeScript: `MyDataOptions` (`signal` is the task's
    cancellation here)."""

    scope: DataScope = DataScope.THIS_APP
    """What the call covers. Default `THIS_APP` (since 0.3.0; before, the calls took everything: pass `ALL_APPS` for that)."""
    also_for: tuple[MyDataIdentity, ...] = ()
    """A removal only: other identities of this device whose data in the same scope goes too (the ones the person ticked; from
    `my_data_identities.list_identities`). Each must be one a fresh listing still holds, or nothing is removed. TypeScript:
    `alsoFor`. .NET: `alsoFor`."""


class AppLanguage(StrEnum):
    """The languages the panel's texts come in. TypeScript: `AppLanguage`."""

    EN = "en"
    DE = "de"
    FR = "fr"
    ES = "es"
    ZH_HANS = "zh-Hans"


APP_LANGUAGES: Final = tuple(AppLanguage)
"""The languages the panel's texts come in, as the keys of the display names. .NET: `AppNames.Languages`."""

MAX_DISPLAY_NAME: Final = 200
"""The longest display name kept, in characters (code points here; a cut never splits a character)."""

AppDisplayNames = Mapping[str, str]
"""An app's name as the panel's texts say it, per language (`AppDescription.display_names`); any may be missing. TypeScript:
`AppDisplayNames`."""


def clean_display_names(value: object) -> dict[str, str] | None:
    """The display names with only the known languages and non-blank text (trimmed, cut to 200 characters); None when none is
    left. TypeScript: `cleanDisplayNames`. .NET: `AppNames.CleanDisplayNames`."""
    if not isinstance(value, Mapping):
        return None
    names = cast("Mapping[object, object]", value)
    clean: dict[str, str] = {}
    for language in APP_LANGUAGES:
        text = names.get(str(language))
        if isinstance(text, str) and text.strip():
            clean[str(language)] = text.strip()[:MAX_DISPLAY_NAME]
    return clean or None


def app_display_name(name: str, display_names: AppDisplayNames | None, language: str) -> str:
    """The app's name for the panel's texts in `language` ("de", "zh-Hans"; a region such as "de-AT" counts as "de"): its display
    name in that language, else its `name`. The manifest, the records and the record of tool calls keep `name`. TypeScript:
    `appDisplayName`. .NET: `AppNames.DisplayName`.

    PARITY: .NET trims the language first and takes none (null, blank) as no language; TypeScript, which this follows, does
    not trim.
    """
    if not display_names:
        return name
    wanted = language.lower()
    key = next((str(item) for item in APP_LANGUAGES if str(item).lower() == wanted), None)
    if key is None:
        key = next((str(item) for item in APP_LANGUAGES if wanted.startswith(str(item).lower() + "-")), None)
    shown = display_names.get(key) if key is not None else None
    return shown if shown else name


_HTTP_PORTS: Final = {"http": 80, "https": 443}


def clean_server_url(value: object) -> str | None:
    """The address as the records keep it: an http or https URL, normalised (the scheme and host in lower case, the default port
    left out, `/` for an empty path), without a user and password, a query or a fragment, where a secret can stand (the export
    copies the record, and its README says no secret goes out: Compliance's blind review, 22 Dec); None for anything else. The
    person's folder is keyed without them too (`server_key`), so a record still names its server. A record an earlier version
    wrote is read through this as well. TypeScript: `cleanServerUrl`. .NET: `MyDataApps.StoredAddress`."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parts = urlsplit(value.strip())
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if scheme not in _HTTP_PORTS or not host:
        return None
    shown = f"[{host}]" if ":" in host else host
    if port is not None and port != _HTTP_PORTS[scheme]:
        shown = f"{shown}:{port}"
    return f"{scheme}://{shown}{parts.path or '/'}"


def json_instant(moment: datetime) -> str:
    """A time as System.Text.Json writes a `DateTimeOffset`: the fraction without its trailing zeros, the offset as `+00:00`."""
    return dotnet_time(moment)


@dataclass(frozen=True, slots=True)
class MyDataApp:
    """An app that uses the person's data on this device: its name (what the host described, else the agent's slug), its agents,
    when it last started, whether it is the calling app, and whether it recorded itself (`recorded` False: an app on an older
    SDK, known only by an agent's data, named by that agent). TypeScript: `MyDataApp`. .NET: `MyDataApp`."""

    name: str
    agents: tuple[str, ...]
    last_seen: datetime | None
    """TypeScript: `lastSeen` (ISO 8601 text there); None for an app that never recorded itself."""
    is_this_app: bool
    """TypeScript: `isThisApp`."""
    recorded: bool
    display_names: AppDisplayNames | None = None
    """The name in the panel's languages, when the app gave them (`describe_app`); only the panel's texts use it. TypeScript:
    `displayNames`."""


@dataclass(frozen=True, slots=True)
class MyDataPlan:
    """What a removal of `THIS_APP` takes and leaves, worked out before anything is deleted. TypeScript: `MyDataPlan`. .NET:
    `MyDataPlan`."""

    own_agents: tuple[str, ...]
    """This app's agents that no other app uses: their data goes. TypeScript: `ownAgents`."""
    kept_agents: tuple[str, ...]
    """This app's agents another app also uses: their data stays. TypeScript: `keptAgents`."""
    other_apps: tuple[MyDataApp, ...]
    """TypeScript: `otherApps`."""
    own_folders: tuple[str, ...] = ()
    """This app's own folders in the person's folder (`UsePersonFolders`) that go: those no other app's record names. .NET:
    `OwnFolders`."""
    kept_folders: tuple[str, ...] = ()
    """This app's folders another app's record names too: they stay. .NET: `KeptFolders`."""
    all_folders: tuple[str, ...] = ()
    """Every app folder the records and this app name: removed on their own before the whole folder goes. .NET:
    `AllFolders`."""
    shared_goes: bool | None = None
    """No other app uses the person's data: the shared data goes too, and with it the person's whole folder. Never for a server
    that names no user (`no_user`). None (the default) is `not other_apps`, as .NET's default. TypeScript: `sharedGoes`."""

    def __post_init__(self) -> None:
        if self.shared_goes is None:
            object.__setattr__(self, "shared_goes", not self.other_apps)

    @staticmethod
    def no_user(agent: str) -> MyDataPlan:
        """A server that names no user: the shared folders of an older SDK hold no app records, and every agent on the device
        uses them. This app's part is the agent's own data (its chats, "Allow always" and thinking level); the rest stays, for
        the removal and the export alike. .NET: `MyDataPlan.NoUser`."""
        return MyDataPlan((agent,), (), (), shared_goes=False)


# ---- the records ------------------------------------------------------------------------------------------------------------

_APPS: Final = "apps"
"""The folder of the records in the person's folder. .NET: `MyDataApps.Folder`."""


@dataclass(frozen=True, slots=True)
class AppRecord:
    """The small record each agent start keeps per person and app: names and times, no content. TypeScript: `AppRecord`. .NET:
    `apps/<app>.json` (`MyDataApps.AppRecord`)."""

    app: str
    agents: tuple[str, ...] = ()
    first_seen: datetime | None = None
    """TypeScript: `firstSeen`."""
    last_seen: datetime | None = None
    """TypeScript: `lastSeen`."""
    display_names: AppDisplayNames | None = None
    """The app's display names (`describe_app`), so another app that lists the apps shows this one in its language. TypeScript:
    `displayNames`."""
    server: str | None = None
    """The server the person's identity uses (the address the agent's client connects to, 0.3.1 and later; None for the person's
    own AI and for a record from before): how another identity's "Remove my data" names this one. Only an http or https address
    is kept."""
    gateway: str | None = None
    """The gateway address of that server (the client's `server_url`, 0.3.4 and later), which keys the person's folder. Another
    app that does not know this app's API address still knows the record is its server's. An older SDK ignores it. .NET:
    `Gateway`."""
    person_folders: tuple[str, ...] | None = None
    """The folders the app keeps for itself in the person's folder (`UsePersonFolders`, 0.3.1-rc.4 and later; the latest
    start's), so a removal from another identity or another app knows them. .NET: `PersonFolders`."""
    exported_folders: tuple[str, ...] | None = None
    """Those of `person_folders` that "Export my data" carries; the latest start's. .NET: `ExportedFolders`."""


def _record_json(record: AppRecord) -> str:
    """The record as .NET writes it: camelCase members in the class's order, a null member left out, indented."""
    members: dict[str, object] = {
        "app": record.app,
        "agents": list(record.agents),
        "firstSeen": record.first_seen or datetime.min.replace(tzinfo=UTC),
        "lastSeen": record.last_seen or datetime.min.replace(tzinfo=UTC),
    }
    if record.display_names is not None:
        members["displayNames"] = dict(record.display_names)
    if record.server is not None:
        members["server"] = record.server
    if record.gateway is not None:
        members["gateway"] = record.gateway
    if record.person_folders is not None:
        members["personFolders"] = list(record.person_folders)
    if record.exported_folders is not None:
        members["exportedFolders"] = list(record.exported_folders)
    return dotnet_json(members, indented=True)


def _strings(value: object) -> tuple[str, ...]:
    return tuple(item for item in cast("list[object]", value) if isinstance(item, str)) if isinstance(value, list) else ()


def _strings_or_none(value: object) -> tuple[str, ...] | None:
    return _strings(cast("object", value)) if isinstance(value, list) else None


def _record_of(text: bytes, key: str) -> AppRecord | None:
    """The record a file holds; None when it is not JSON or not an object (damaged)."""
    try:
        root: object = json.loads(text.decode("utf-8-sig"))
    except ValueError:
        return None
    if not isinstance(root, dict):
        return None
    row = cast("dict[str, object]", root)
    app = row.get("app")
    first = row.get("firstSeen")
    last = row.get("lastSeen")
    folders = row.get("personFolders")
    exported = row.get("exportedFolders")
    return AppRecord(
        app=app if isinstance(app, str) else key,
        agents=_strings(row.get("agents")),
        first_seen=parse_instant(first) if isinstance(first, str) else None,
        last_seen=parse_instant(last) if isinstance(last, str) else None,
        display_names=clean_display_names(row.get("displayNames")),
        server=clean_server_url(row.get("server")),
        gateway=clean_server_url(row.get("gateway")),
        person_folders=_strings_or_none(folders),
        exported_folders=_strings_or_none(exported),
    )


def _read_record(path: str, key: str) -> AppRecord | None:
    """.NET `MyDataApps.Read`: None when there is no such file, or it cannot be read or is not a record."""
    try:
        if not os.path.isfile(path):
            return None
        return _record_of(read_shared(path), key)
    except OSError:
        return None


def path_of(person_folder: str, app: str) -> str:
    """The record of an app in the person's folder: `apps/<safe name>.json`. .NET: `MyDataApps.PathOf`."""
    return os.path.join(person_folder, _APPS, paths.safe_name(app) + ".json")


def _records(person_folder: str) -> dict[str, AppRecord]:
    """The records in the person's folder, by file name; a damaged record still names its app (by the file), with no agents."""
    records: dict[str, AppRecord] = {}
    folder = os.path.join(person_folder, _APPS)
    if not os.path.isdir(folder):
        return records
    with os.scandir(folder) as entries:
        names = sorted(entry.name for entry in entries if entry.is_file() and entry.name.endswith(".json"))
    for name in names:
        key = name[: -len(".json")]
        records[key] = _read_record(os.path.join(folder, name), key) or AppRecord(app=key)
    return records


def app_name_of(described_name: str | None, slug: str) -> str:
    """The app's name as the records and the removal use it: what the host described, else the agent's slug. TypeScript:
    `appNameOf`. .NET: `MyDataApps.NameOf`."""
    name = described_name.strip() if described_name is not None else ""
    return name if name else slug


def _merged(
    old: AppRecord | None,
    app: str,
    agent: str,
    now: datetime,
    *,
    display_names: AppDisplayNames | None,
    server: str | None,
    gateway: str | None = None,
) -> AppRecord:
    agents = list(old.agents) if old is not None else []
    if agent not in agents:
        agents.append(agent)
    names = clean_display_names(display_names)  # the latest start says what the app calls itself now
    # a start without a server keeps the earlier one
    address = clean_server_url(server) or (old.server if old is not None else None)
    return AppRecord(
        app=app,
        agents=tuple(agents),
        first_seen=old.first_seen if old is not None and old.first_seen is not None else now,
        last_seen=now,
        display_names=names,
        server=address,
        gateway=clean_server_url(gateway) or (old.gateway if old is not None else None),
        person_folders=old.person_folders if old is not None else None,
        exported_folders=old.exported_folders if old is not None else None,
    )


def try_record(
    person_folder: str,
    app: str,
    agent: str,
    now: datetime,
    *,
    display_names: AppDisplayNames | None = None,
    server: str | None = None,
    person_folders: Sequence[str] | None = None,
    exported_folders: Sequence[str] | None = None,
    gateway: str | None = None,
) -> None:
    """Records that `app` ran `agent` for the person. Never fails the start: a record that cannot be written leaves the app to be
    inferred from its data, which keeps the shared data (the safe side). `server` is the address the app's client connects to,
    and `gateway` the server's gateway address (only an http or https address is kept; None keeps what an earlier start
    recorded). .NET: `MyDataApps.TryRecord`."""
    try:
        path = path_of(person_folder, app)
        merged = _merged(_read_record(path, app), app, agent, now, display_names=display_names, server=server, gateway=gateway)
        folders = person_folders_of.valid(person_folders)  # the latest start says which folders the app keeps now
        lowered = {name.lower() for name in folders}
        exported = [name for name in person_folders_of.valid(exported_folders) if name.lower() in lowered]
        record = AppRecord(
            app=merged.app,
            agents=merged.agents,
            first_seen=merged.first_seen,
            last_seen=merged.last_seen,
            display_names=merged.display_names,
            server=merged.server,
            gateway=merged.gateway,
            person_folders=tuple(folders) if folders else None,
            exported_folders=tuple(exported) if exported else None,
        )
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_owner_only(path, _record_json(record).encode("utf-8"))
    except (OSError, ValueError):
        pass  # inferred from its data instead


class AppRecords(Protocol):
    """Where the app records live. TypeScript: `AppRecords`."""

    async def record(
        self,
        app: str,
        agent: str,
        now: datetime,
        display_names: AppDisplayNames | None = None,
        server: str | None = None,
        *,
        gateway: str | None = None,
    ) -> None:
        """Records that `app` ran `agent` for the person (a new record, or the agent added and the time moved)."""
        ...

    async def list(self) -> list[AppRecord]: ...

    async def remove(self, app: str) -> bool:
        """Forgets the app's record; whether there was one."""
        ...


class MemoryAppRecords:
    """The records in memory only. TypeScript: `MemoryAppRecords`."""

    def __init__(self) -> None:
        self._records: dict[str, AppRecord] = {}

    async def record(
        self,
        app: str,
        agent: str,
        now: datetime,
        display_names: AppDisplayNames | None = None,
        server: str | None = None,
        *,
        gateway: str | None = None,
    ) -> None:
        self._records[app] = _merged(
            self._records.get(app), app, agent, now, display_names=display_names, server=server, gateway=gateway
        )

    async def list(self) -> list[AppRecord]:
        return list(self._records.values())

    async def remove(self, app: str) -> bool:
        return self._records.pop(app, None) is not None


class FileAppRecords:
    """The records as files in the person's folder, one `apps/<app>.json` each, as .NET keeps them: every app on this device that
    signs the same person in writes there, which is how one app knows that another uses the person's data. Names, agent slugs
    and times only. TypeScript: `IndexedDbAppRecords` (its `name` is the person's folder here)."""

    def __init__(self, person_folder: str | os.PathLike[str]) -> None:
        self._folder = os.fspath(person_folder)

    async def record(
        self,
        app: str,
        agent: str,
        now: datetime,
        display_names: AppDisplayNames | None = None,
        server: str | None = None,
        *,
        gateway: str | None = None,
    ) -> None:
        try_record(self._folder, app, agent, now, display_names=display_names, server=server, gateway=gateway)

    async def list(self) -> list[AppRecord]:
        return list(_records(self._folder).values())

    async def remove(self, app: str) -> bool:
        return await asyncio.to_thread(self._remove, app)

    def _remove(self, app: str) -> bool:
        path = path_of(self._folder, app)
        if not os.path.isfile(path):
            return False
        os.remove(path)
        return True


# ---- the apps and the plan ----------------------------------------------------------------------------------------------------


def list_my_data_apps(
    records: Sequence[AppRecord],
    agents_with_data: Sequence[str],
    this_app: str,
    this_agent: str,
    this_display_names: AppDisplayNames | None = None,
    *,
    this_key: str | None = None,
) -> list[MyDataApp]:
    """The apps that use the person's data, this app first: the records, then each agent with data that no record names (an app
    on an older SDK writes no record: it is known by an agent's data, named by that agent). TypeScript: `listMyDataApps`. .NET:
    `MyDataApps.List` (which reads the records and the agents from the person's folder: `list_apps`).

    `this_key` is how a record is matched with this app: the record's own name (TypeScript), or, as .NET matches it, the safe
    name of the app (the record's file); `list_apps` passes the latter.
    """
    this = this_key if this_key is not None else this_app

    def key_of(record: AppRecord) -> str:
        return paths.safe_name(record.app) if this_key is not None else record.app

    apps: list[MyDataApp] = []
    named: set[str] = set()
    ordered = sorted(records, key=lambda r: (0 if key_of(r) == this else 1, key_of(r)))
    for record in ordered:
        is_this = key_of(record) == this
        agents = list(dict.fromkeys([*record.agents, this_agent] if is_this else record.agents))
        named.update(paths.safe_name(a) for a in agents)
        display_names = (
            clean_display_names(this_display_names) or record.display_names if is_this else record.display_names
        )  # this app's own, current
        apps.append(MyDataApp(record.app, tuple(agents), record.last_seen, is_this, True, clean_display_names(display_names)))
    if not any(key_of(r) == this for r in records):
        named.add(paths.safe_name(this_agent))
        apps.insert(0, MyDataApp(this_app, (this_agent,), None, True, False, clean_display_names(this_display_names)))
    for agent in sorted({a for a in agents_with_data if a not in named}):
        apps.append(MyDataApp(agent, (agent,), None, False, False))
    return apps


def plan_my_data(apps: Sequence[MyDataApp]) -> MyDataPlan:
    """What a removal of this app's data takes: its agents' data, except an agent another app's record also names (that one
    stays); the shared data only when no other app -- recorded, or inferred from an agent's data -- uses the person's data.
    TypeScript: `planMyData`. .NET: `MyDataApps.Plan` (which lists the apps from the person's folder: `plan_removal`)."""
    mine = list(dict.fromkeys(a for app in apps if app.is_this_app for a in app.agents))
    others = tuple(app for app in apps if not app.is_this_app)
    theirs = {paths.safe_name(a) for app in others for a in app.agents}
    return MyDataPlan(
        tuple(a for a in mine if paths.safe_name(a) not in theirs),
        tuple(a for a in mine if paths.safe_name(a) in theirs),
        others,
        shared_goes=not others,
    )


def list_apps(
    person_folder: str, this_app: str, this_agent: str, this_display_names: AppDisplayNames | None = None
) -> list[MyDataApp]:
    """The apps that use the person's data in the person's folder, this app first: the records, then each agent with data that no
    record names. .NET: `MyDataApps.List`."""
    return list_my_data_apps(
        list(_records(person_folder).values()),
        sorted(agents_with_data(person_folder)),
        this_app,
        this_agent,
        this_display_names,
        this_key=paths.safe_name(this_app),
    )


def plan_removal(person_folder: str, this_app: str, this_agent: str, declared_folders: Sequence[str] | None = None) -> MyDataPlan:
    """What a removal of this app's data takes in the person's folder (see `plan_my_data`), and which of this app's own folders
    (`declared_folders`, and what its record names) go with it: those no other app's record names. .NET: `MyDataApps.Plan`."""
    apps = list_apps(person_folder, this_app, this_agent)
    base = plan_my_data(apps)
    records = _records(person_folder)
    this_key = paths.safe_name(this_app)
    this_record = records.get(this_key)
    mine = person_folders_of.valid([*(declared_folders or ()), *((this_record.person_folders or ()) if this_record else ())])
    theirs = {
        name.lower()
        for name in person_folders_of.valid(f for key, r in records.items() if key != this_key for f in (r.person_folders or ()))
    }
    return MyDataPlan(
        base.own_agents,
        base.kept_agents,
        base.other_apps,
        own_folders=tuple(f for f in mine if f.lower() not in theirs),
        kept_folders=tuple(f for f in mine if f.lower() in theirs),
        all_folders=tuple(person_folders_of.valid([*mine, *sorted(theirs)])),
        shared_goes=base.shared_goes,
    )


def exported_app_folders(person_folder: str, declared_exported: Sequence[str] | None) -> list[str]:
    """The app folders an export carries as files: what this app declares so now (`declared_exported`) and what a record marks so
    for a folder it names. Any other app folder is named in the README only. .NET: `MyDataApps.ExportedAppFolders`."""
    marked = [
        f
        for r in _records(person_folder).values()
        for f in (r.exported_folders or ())
        if f.lower() in {p.lower() for p in (r.person_folders or ())}
    ]
    return person_folders_of.valid([*(declared_exported or ()), *marked])


def all_app_folders(person_folder: str, declared_folders: Sequence[str] | None) -> list[str]:
    """The app folders every record in the person's folder names, and `declared_folders`: what a removal of all of it takes on its
    own first. .NET: `MyDataApps.AllAppFolders`."""
    return person_folders_of.valid(
        [*(declared_folders or ()), *(f for r in _records(person_folder).values() for f in (r.person_folders or ()))]
    )


def _delete_file(path: str) -> int:
    if not os.path.isfile(path):
        return 0
    os.remove(path)
    return 1


def remove_app_data(person_folder: str, this_app: str, plan: MyDataPlan) -> tuple[int, int]:
    """Removes what `plan` takes from the person's folder and says how many items went and how many app folders were left: each
    own agent's sessions and "Allow always", its thinking level, this app's own folders, this app's record; with
    `plan.shared_goes`, the whole folder. The approvals' seal key goes once no approvals are left. An app folder that cannot go
    (a file in use) is counted as left and the rest still goes; so is what a link in the person's folder leads to: it may be
    another person's data, so nothing is removed through one (`person_folders.link_on`; OWASP ASVS 5.0 V5.3.2). .NET:
    `MyDataApps.Remove`."""
    if plan.shared_goes:
        return person_folders_of.remove_whole(person_folder, plan.all_folders)
    chat_removals.removing(person_folder, plan.own_agents)
    if person_folders_of.is_link(person_folder):
        return 0, 1  # the person's folder is itself a link: nothing behind it is this person's for certain
    removed, left = person_folders_of.remove(person_folder, plan.own_folders)
    linked: set[str] = set()

    def reached(*parts: str) -> bool:
        link = person_folders_of.link_on(person_folder, *parts)
        if link is None:
            return True
        linked.add(link)
        return False

    for agent in plan.own_agents:
        safe = paths.safe_name(agent)
        sessions = os.path.join(person_folder, "sessions", safe)
        if reached("sessions", safe) and os.path.isdir(sessions):
            paths.delete_under_data(sessions)
            removed += 1
        if reached("approvals", safe + ".json"):
            removed += _delete_file(os.path.join(person_folder, "approvals", safe + ".json"))
    if reached("preferences", "reasoning.json"):
        removed += forget_reasoning(os.path.join(person_folder, "preferences", "reasoning.json"), plan.own_agents)
    record = path_of(person_folder, this_app)
    if reached(os.path.basename(os.path.dirname(record)), os.path.basename(record)):
        removed += _delete_file(record)
    approvals = os.path.join(person_folder, "approvals")
    if (
        reached("approvals", FileApprovalStore.SEAL_KEY_NAME)
        and os.path.isdir(approvals)
        and not any(name.endswith(".json") for name in os.listdir(approvals))
    ):
        removed += _delete_file(os.path.join(approvals, FileApprovalStore.SEAL_KEY_NAME))
    return removed, left + len(linked)


def agents_with_data(person_folder: str) -> list[str]:
    """The agents with data in the person's folder, by their file names (`safe_name`), in order: a chat folder with anything in
    it, an "Allow always" file, a thinking level. .NET: `MyDataApps.AgentsWithData`."""
    agents: set[str] = set()
    sessions = os.path.join(person_folder, "sessions")
    if os.path.isdir(sessions):
        with os.scandir(sessions) as entries:
            for entry in entries:
                if entry.is_dir() and len(os.listdir(entry.path)) > 0:
                    agents.add(entry.name)
    approvals = os.path.join(person_folder, "approvals")
    if os.path.isdir(approvals):
        agents.update(name[: -len(".json")] for name in os.listdir(approvals) if name.endswith(".json"))
    agents.update(paths.safe_name(agent) for agent in _reasoning(os.path.join(person_folder, "preferences", "reasoning.json")))
    return sorted(agents)


def recorded(person_folder: str, this_app: str) -> tuple[str | None, datetime | None]:
    """What the records in a person's folder say about the identity: the server it uses (this app's record first, else any; None
    when no record names one: the own AI, or data from before 0.3.1) and when an app last started for it. .NET:
    `MyDataApps.Recorded`."""
    records = _records(person_folder)
    own = records.get(paths.safe_name(this_app))
    address = own.server if own is not None and own.server else None
    if address is None:
        address = next((r.server for r in records.values() if r.server), None)
    times = [r.last_seen for r in records.values() if r.last_seen is not None]
    return clean_server_url(address), (max(times) if times else None)


def chats(person_folder: str, agents: Iterable[str] | None) -> int:
    """The chats (session files) of `agents` in a person's folder; of every agent when None. .NET: `MyDataApps.Chats`."""
    sessions = os.path.join(person_folder, "sessions")
    if not os.path.isdir(sessions):
        return 0
    if agents is None:
        with os.scandir(sessions) as entries:
            folders = [entry.path for entry in entries if entry.is_dir()]
    else:
        folders = [
            p for p in (os.path.join(sessions, a) for a in dict.fromkeys(paths.safe_name(x) for x in agents)) if os.path.isdir(p)
        ]
    total = 0
    for folder in folders:
        with os.scandir(folder) as entries:
            total += sum(1 for entry in entries if entry.is_file() and entry.name.endswith(".jsonl"))
    return total


def last_write(person_folder: str, agent: str | None = None) -> datetime | None:
    """When the chats of a person's folder (or of one agent, by its file name) were last written; None when it has none. .NET:
    `MyDataApps.LastWrite`."""
    sessions = os.path.join(person_folder, "sessions") if agent is None else os.path.join(person_folder, "sessions", agent)
    return datetime.fromtimestamp(os.stat(sessions).st_mtime, UTC) if os.path.isdir(sessions) else None


def _reasoning(path: str) -> dict[str, str | None]:
    """The thinking levels in the file; none when it is missing, unreadable, not an object or not all text."""
    try:
        if os.path.isfile(path):
            with open(path, "rb") as stream:
                parsed: object = json.loads(stream.read().decode("utf-8-sig"))
            if isinstance(parsed, dict):
                picks = cast("dict[str, object]", parsed)
                if all(value is None or isinstance(value, str) for value in picks.values()):
                    return cast("dict[str, str | None]", dict(picks))
    except (ValueError, OSError):
        pass
    return {}


def forget_reasoning(path: str, agents: Sequence[str]) -> int:
    """Removes the agents' thinking levels from the file; the file goes when nothing is left in it. Says how many items went.
    .NET: `MyDataApps.ForgetReasoning`."""
    everything = _reasoning(path)
    wanted = {paths.safe_name(a) for a in agents}
    gone = [key for key in everything if paths.safe_name(key) in wanted]
    if not gone:
        return 0
    for key in gone:
        del everything[key]
    if not everything:
        return _delete_file(path)
    with open(path, "wb") as stream:
        stream.write(dotnet_json(everything).encode("utf-8"))
    return len(gone)
