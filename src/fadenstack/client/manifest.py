"""What an app brings to the agent it runs (`PUT /v1/agents/{agent}/manifest`): its host tools, its context and its default
greeting. The server keeps it for review; nothing in it changes what the agent may do. TypeScript: `@fadenstack/client`
`manifest.ts`. .NET: `AppManifest`.

`SDK_LANGUAGE` and `SDK_VERSION` name this SDK (TypeScript: `typescript`, and its own package version).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Final

from fadenstack._version import __version__
from fadenstack.client.chat.types import JsonSchema
from fadenstack.client.provenance.contract import EditKind
from fadenstack.client.tools.tool_modes import ToolClass

__all__ = [
    "DEVICE_LIMITS",
    "SDK_LANGUAGE",
    "SDK_VERSION",
    "SHA256_PATTERN",
    "AppManifest",
    "DeviceLimits",
    "ManifestApp",
    "ManifestContext",
    "ManifestDevice",
    "ManifestMcpProgram",
    "ManifestPlugin",
    "ManifestSdk",
    "ManifestTool",
    "ManifestToolOutput",
    "ManifestUi",
    "to_wire_manifest",
]

SDK_LANGUAGE: Final = "python"
"""This SDK, as manifests name it."""
SDK_VERSION: Final = __version__
"""This SDK's version, as manifests name it."""


@dataclass(frozen=True, slots=True)
class ManifestToolOutput:
    """What a tool writes for people to read: the argument, its media type and the edit kind (left out when the tool decides
    it per call). A write tool without one is one the server's admins may ask about. Sent as a list of one: `"outputs":
    [{ "argument", "media_type", "edit_kind"? }]`."""

    argument: str
    media_type: str
    """TypeScript: `mediaType`."""
    edit_kind: EditKind | None = None
    """TypeScript: `editKind`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ManifestTool:
    """A host tool as the app's developer describes it: its class is a suggestion the server's admins review."""

    name: str
    description: str | None = None
    parameters: JsonSchema | None = None
    tool_class: ToolClass | None = None
    """TypeScript: `toolClass`."""
    open_world: bool | None = None
    """TypeScript: `openWorld`."""
    output: ManifestToolOutput | None = None


@dataclass(frozen=True, slots=True)
class ManifestContext:
    """Something the app offers the agent to read, by its id (`page:document`)."""

    id: str
    title: str | None = None
    kind: str | None = None


@dataclass(frozen=True, slots=True)
class ManifestPlugin:
    """A plugin of the app, as the app declares it: its name, version and the SHA-256 of its file (64 lowercase hex). .NET:
    `ManifestPlugin`."""

    name: str
    version: str
    sha256: str


@dataclass(frozen=True, slots=True)
class ManifestMcpProgram:
    """A local MCP server's program: the server's label, the program's file name (never its folder) and its SHA-256. .NET:
    `ManifestMcpProgram`."""

    name: str
    program: str
    sha256: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ManifestDevice:
    """What the app reports about the device it runs on (`device` of `PUT /v1/agents/{agent}/manifest`): a short description
    of the operating system, the app's version, its plugins and the MCP programs it runs. Never a path, a user name, an
    argument or an environment value. The limits are the server's (see `DEVICE_LIMITS`). .NET: `ManifestDevice`."""

    os: str | None = None
    app_version: str | None = None
    """TypeScript: `appVersion`."""
    plugins: list[ManifestPlugin] | None = None
    mcp_programs: list[ManifestMcpProgram] | None = None
    """TypeScript: `mcpPrograms`."""


@dataclass(frozen=True, slots=True)
class DeviceLimits:
    """The longest each text of the device block may be, and how many entries it may hold."""

    os: int
    app_version: int
    entries: int
    name: int
    version: int
    program: int


DEVICE_LIMITS: Final = DeviceLimits(os=100, app_version=50, entries=100, name=128, version=50, program=255)
"""The server's limits for the device block (core 0.7.1): the SDK cuts to them before it sends."""

SHA256_PATTERN: Final = re.compile(r"^[0-9a-f]{64}$")
"""A SHA-256 as the server takes it: 64 lowercase hex characters. Match with `fullmatch`."""


@dataclass(frozen=True, slots=True)
class ManifestApp:
    """The app: its name and, where it has one, its version."""

    name: str
    version: str | None = None


@dataclass(frozen=True, slots=True)
class ManifestSdk:
    """The SDK the app runs on."""

    language: str
    version: str


@dataclass(frozen=True, slots=True)
class ManifestUi:
    """What the SDKs show: a greeting and suggestions."""

    greeting: str | None = None
    suggestions: list[str] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class AppManifest:
    """What an app brings to the agent it runs (`PUT /v1/agents/{agent}/manifest`): its host tools, its context and its
    default greeting. The server keeps it for review; nothing in it changes what the agent may do."""

    app: ManifestApp
    tools: list[ManifestTool]
    sdk: ManifestSdk | None = None
    context: list[ManifestContext] | None = None
    ui: ManifestUi | None = None
    device: ManifestDevice | None = None
    """What the app reports about the device (see `ManifestDevice`)."""


def to_wire_manifest(manifest: AppManifest) -> dict[str, Any]:
    """The manifest as the gateway reads it (snake_case, `class`). TypeScript: `toWireManifest`."""

    def tool(t: ManifestTool) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": t.name,
            "class": (t.tool_class if t.tool_class is not None else ToolClass.UNKNOWN).value,
        }
        if t.description is not None:
            out["description"] = t.description
        if t.parameters is not None:
            out["parameters"] = t.parameters.to_wire()
        if t.open_world is not None:
            out["open_world"] = t.open_world
        # On the wire a list, as the .NET SDK sends it (a tool may write several arguments): `outputs`.
        if t.output is not None:
            output: dict[str, Any] = {"argument": t.output.argument, "media_type": t.output.media_type}
            if t.output.edit_kind is not None:
                output["edit_kind"] = t.output.edit_kind.value
            out["outputs"] = [output]
        return out

    def context(c: ManifestContext) -> dict[str, Any]:
        item: dict[str, Any] = {"id": c.id}
        if c.title is not None:
            item["title"] = c.title
        if c.kind is not None:
            item["kind"] = c.kind
        return item

    wire: dict[str, Any] = {
        "app": {"name": manifest.app.name, "version": manifest.app.version if manifest.app.version is not None else ""},
        "tools": [tool(t) for t in manifest.tools],
        "context": [context(c) for c in manifest.context] if manifest.context is not None else [],
    }
    if manifest.sdk is not None:
        wire["sdk"] = {"language": manifest.sdk.language, "version": manifest.sdk.version}
    if manifest.ui is not None:
        ui: dict[str, Any] = {}
        if manifest.ui.greeting is not None:
            ui["greeting"] = manifest.ui.greeting
        if manifest.ui.suggestions is not None:
            ui["suggestions"] = manifest.ui.suggestions
        wire["ui"] = ui
    if manifest.device is not None:
        device = manifest.device
        wire["device"] = {
            "os": device.os if device.os is not None else "",
            "app_version": device.app_version if device.app_version is not None else "",
            "plugins": [{"name": p.name, "version": p.version, "sha256": p.sha256} for p in device.plugins or []],
            "mcp_programs": [{"name": p.name, "program": p.program, "sha256": p.sha256} for p in device.mcp_programs or []],
        }
    return wire
