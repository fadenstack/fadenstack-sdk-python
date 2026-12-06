"""What an app brings to the agent it runs. TypeScript: `manifest.ts`, which has no test file of its own; these cases are written
for the port."""

from fadenstack.client.chat.types import JsonSchema
from fadenstack.client.manifest import (
    DEVICE_LIMITS,
    SDK_LANGUAGE,
    SHA256_PATTERN,
    AppManifest,
    ManifestApp,
    ManifestContext,
    ManifestDevice,
    ManifestMcpProgram,
    ManifestPlugin,
    ManifestSdk,
    ManifestTool,
    ManifestToolOutput,
    ManifestUi,
    to_wire_manifest,
)
from fadenstack.client.provenance.contract import EditKind
from fadenstack.client.tools.tool_modes import ToolClass


def test_a_bare_manifest_has_an_empty_version_and_context_and_unknown_class() -> None:
    assert to_wire_manifest(AppManifest(app=ManifestApp("app"), tools=[ManifestTool(name="t")])) == {
        "app": {"name": "app", "version": ""},
        "tools": [{"name": "t", "class": "unknown"}],
        "context": [],
    }


def test_a_full_manifest_is_written_in_the_gateways_shape() -> None:
    sha = "a" * 64
    manifest = AppManifest(
        app=ManifestApp("app", "1.0"),
        sdk=ManifestSdk(SDK_LANGUAGE, "0.3.2"),
        tools=[
            ManifestTool(
                name="fill",
                description="d",
                parameters=JsonSchema.model_validate(
                    {"type": "object", "properties": {"a": {"type": "string"}}, "additionalProperties": False}
                ),
                tool_class=ToolClass.WRITE,
                open_world=False,
                output=ManifestToolOutput("a", "text/html", EditKind.GENERATED),
            ),
            ManifestTool(name="x", output=ManifestToolOutput("b", "text/plain")),
        ],
        context=[ManifestContext("page:document", title="T"), ManifestContext("c", kind="k")],
        ui=ManifestUi(greeting="Hi"),
        device=ManifestDevice(
            os="Windows", plugins=[ManifestPlugin("p", "1", sha)], mcp_programs=[ManifestMcpProgram("m", "m.exe", sha)]
        ),
    )
    wire = to_wire_manifest(manifest)
    assert wire["sdk"] == {"language": "python", "version": "0.3.2"}
    assert wire["tools"][0] == {
        "name": "fill",
        "class": "write",
        "description": "d",
        "parameters": {"type": "object", "properties": {"a": {"type": "string"}}, "additionalProperties": False},
        "open_world": False,
        "outputs": [{"argument": "a", "media_type": "text/html", "edit_kind": "generated"}],
    }
    assert wire["tools"][1]["outputs"] == [{"argument": "b", "media_type": "text/plain"}]
    assert wire["context"] == [{"id": "page:document", "title": "T"}, {"id": "c", "kind": "k"}]
    assert wire["ui"] == {"greeting": "Hi"}
    assert wire["device"] == {
        "os": "Windows",
        "app_version": "",
        "plugins": [{"name": "p", "version": "1", "sha256": sha}],
        "mcp_programs": [{"name": "m", "program": "m.exe", "sha256": sha}],
    }


def test_the_device_limits_and_the_sha_pattern_are_the_servers() -> None:
    assert (DEVICE_LIMITS.os, DEVICE_LIMITS.app_version, DEVICE_LIMITS.entries) == (100, 50, 100)
    assert (DEVICE_LIMITS.name, DEVICE_LIMITS.version, DEVICE_LIMITS.program) == (128, 50, 255)
    assert SHA256_PATTERN.fullmatch("a" * 64)
    assert not SHA256_PATTERN.fullmatch("A" * 64)
    assert not SHA256_PATTERN.fullmatch("a" * 64 + "\n")
