"""The device block of the manifest: the operating system it names, the plugins and MCP programs it lists, and the limits it
is cut to. TypeScript: `test/device.test.ts`.

Adaptations: the operating system comes from an `OsSource` of the `platform` and `sys` modules' data in Node's words
(TypeScript: the browser's `navigator` and Node's `process`); the three browser cases (`navigator.userAgentData`,
`navigator.platform`, the user agent) have no Python counterpart, and the case of an empty source says `unknown` (the
`# PARITY:` note in `describe_device_os`). Node's `getBuiltinModule` that throws is an `os_info` that raises.

Added for the port (at the end): `default_os_source`, `DeviceDropReason`, and the branches of `plugin_problem`,
`mcp_program_problem` and `build_device` the TypeScript cases do not reach.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.builder import AppDescription
from fadenstack.agents.device import (
    DeviceDropReason,
    DeviceInput,
    OsSource,
    build_device,
    default_os_source,
    describe_device_os,
    mcp_program_problem,
    plugin_problem,
)
from fadenstack.client import (
    DEVICE_LIMITS,
    AppManifest,
    ManifestDevice,
    ManifestMcpProgram,
    ManifestPlugin,
    to_wire_manifest,
)
from fadenstack.client.errors import FadenstackApiError
from fadenstack.client.manifest import ManifestApp
from fadenstack.client.storage import paths
from fadenstack.testing.fake_gateway import FakeReply

from .agent_level_support import approve
from .helpers import setup, until
from .my_data_support import ListLogger

SHA = "a" * 64
NBSP = chr(0xA0)
IDEOGRAPHIC_SPACE = chr(0x3000)


class TestTheOperatingSystemTheDeviceBlockNames:
    def test_is_nodes_own_type_release_and_architecture_and_never_longer_than_100_characters(self) -> None:
        text = describe_device_os(OsSource(platform="win32", arch="x64", os_info=lambda: ("Windows_NT", "10.0.26100")))
        assert text == "Windows_NT 10.0.26100 x64"
        long = describe_device_os(OsSource(arch="x64", os_info=lambda: ("X" * 300, "1")))
        assert len(long) == DEVICE_LIMITS.os

    def test_is_nodes_platform_and_architecture_where_node_cannot_name_the_system(self) -> None:
        assert describe_device_os(OsSource(arch="arm64", platform="darwin")) == "darwin arm64"

        def refuses() -> tuple[str, str]:
            raise OSError("no")

        assert describe_device_os(OsSource(arch="arm64", platform="linux", os_info=refuses)) == "linux arm64"

    def test_is_unknown_for_a_source_that_knows_nothing(self) -> None:
        # PARITY: TypeScript says "Browser" here (no runtime data); .NET says "unknown".
        assert describe_device_os(OsSource()) == "unknown"


class TestTheDeviceBlock:
    def test_holds_the_os_the_apps_version_the_declared_plugins_and_no_mcp_program_cut_to_the_limits(self) -> None:
        device = build_device(
            DeviceInput(
                os="O" * 150,
                app_version="9" * 80,
                plugins=[ManifestPlugin(name="contoso-crm", version="1.0.0", sha256=SHA.upper())],
            )
        )
        assert device.os is not None
        assert device.app_version is not None
        assert len(device.os) == 100
        assert len(device.app_version) == 50
        assert device.plugins == [ManifestPlugin(name="contoso-crm", version="1.0.0", sha256=SHA)]
        assert device.mcp_programs == []

    def test_leaves_out_a_plugin_that_does_not_fit_says_only_its_kind_and_why_and_keeps_the_others(self) -> None:
        told: list[str] = []
        device = build_device(
            DeviceInput(
                os="x",
                app_version="1",
                plugins=[
                    ManifestPlugin(name="", version="1", sha256=SHA),
                    ManifestPlugin(name="n" * 129, version="1", sha256=SHA),
                    ManifestPlugin(name="long-version", version="v" * 51, sha256=SHA),
                    ManifestPlugin(name="short-hash", version="1", sha256="abc"),
                    ManifestPlugin(name="not-hex", version="1", sha256="g" * 64),
                    ManifestPlugin(name="good", version="", sha256=SHA),
                ],
            ),
            lambda kind, reason: told.append(f"{kind}:{reason}"),
        )
        assert [p.name for p in device.plugins or []] == ["good"]
        assert told == [
            "plugin:name_invalid",
            "plugin:name_invalid",
            "plugin:version_too_long",
            "plugin:sha256_invalid",
            "plugin:sha256_invalid",
        ]

    def test_takes_at_most_100_plugins_and_100_mcp_programs_and_an_mcp_program_is_a_file_name_with_its_hash(self) -> None:
        many = [ManifestPlugin(name=f"p{i}", version="1", sha256=SHA) for i in range(130)]
        programs = [ManifestMcpProgram(name=f"s{i}", program="server.exe", sha256=SHA) for i in range(130)]
        told: list[str] = []
        device = build_device(
            DeviceInput(os="x", app_version="1", plugins=many, mcp_programs=programs),
            lambda kind, reason: told.append(f"{kind}:{reason}"),
        )
        assert len(device.plugins or []) == 100
        assert len(device.mcp_programs or []) == 100
        assert len([t for t in told if t == "plugin:too_many"]) == 30
        assert mcp_program_problem(ManifestMcpProgram(name="files", program="", sha256=SHA)) == "program_invalid"
        assert mcp_program_problem(ManifestMcpProgram(name="files", program="x" * 256, sha256=SHA)) == "program_invalid"
        assert mcp_program_problem(ManifestMcpProgram(name="files", program="server.exe", sha256=SHA)) is None
        assert plugin_problem(ManifestPlugin(name="p", version="1", sha256=SHA)) is None

    def test_goes_onto_the_wire_in_the_servers_names_with_the_lists_always_present(self) -> None:
        wire = to_wire_manifest(
            AppManifest(
                app=ManifestApp(name="A", version="1"),
                tools=[],
                device=ManifestDevice(
                    os="Windows",
                    app_version="1",
                    plugins=[ManifestPlugin(name="p", version="2", sha256=SHA)],
                    mcp_programs=[],
                ),
            )
        )
        assert wire["device"] == {
            "os": "Windows",
            "app_version": "1",
            "plugins": [{"name": "p", "version": "2", "sha256": SHA}],
            "mcp_programs": [],
        }
        assert "device" not in to_wire_manifest(AppManifest(app=ManifestApp(name="A"), tools=[]))


# --- Added for the port ----------------------------------------------------------------------------------------------


class TestDefaultOsSource:
    def test_names_the_running_system_in_nodes_words(self) -> None:
        source = default_os_source()
        assert source.platform
        assert not source.platform[-1].isdigit() or source.platform == "win32"
        assert source.arch is not None
        assert source.arch == source.arch.lower()
        assert source.os_info is not None
        os_type, release = source.os_info()
        assert os_type
        assert release

    def test_describes_itself_within_the_limit_and_without_control_characters(self) -> None:
        text = describe_device_os()
        assert 0 < len(text) <= DEVICE_LIMITS.os
        assert all(ord(c) >= 0x20 and ord(c) != 0x7F for c in text)

    def test_describes_the_same_when_given_as_the_source(self) -> None:
        assert describe_device_os(default_os_source()) == describe_device_os()


class TestDescribeDeviceOs:
    def test_falls_back_to_node_when_only_the_architecture_is_known(self) -> None:
        assert describe_device_os(OsSource(arch="x64")) == "node x64"

    def test_an_empty_platform_stays_empty_as_nullish_coalescing_keeps_it(self) -> None:
        assert describe_device_os(OsSource(platform="", arch="x64")) == "x64"

    def test_a_platform_without_an_architecture_is_trimmed(self) -> None:
        assert describe_device_os(OsSource(platform="linux")) == "linux"

    def test_control_characters_become_spaces_and_the_ends_are_trimmed(self) -> None:
        text = describe_device_os(OsSource(arch="x64", os_info=lambda: ("Lin\nux", "6.1\t")))
        assert text == "Lin ux 6.1  x64"

    def test_is_cut_to_100_code_points_without_splitting_a_character(self) -> None:
        emoji = chr(0x1F600)
        text = describe_device_os(OsSource(arch="x64", os_info=lambda: (emoji * 150, "1")))
        assert text == emoji * 100


class TestDropReasons:
    def test_have_the_values_the_log_says(self) -> None:
        assert [r.value for r in DeviceDropReason] == [
            "name_invalid",
            "version_too_long",
            "program_invalid",
            "sha256_invalid",
            "too_many",
        ]


class TestPluginProblem:
    @pytest.mark.parametrize("name", ["", "   ", NBSP, IDEOGRAPHIC_SPACE, "\t\n", "n" * 129])
    def test_refuses_a_name_that_is_blank_to_javascript_or_too_long(self, name: str) -> None:
        assert plugin_problem(ManifestPlugin(name=name, version="1", sha256=SHA)) == DeviceDropReason.NAME_INVALID

    def test_takes_a_name_of_128_characters(self) -> None:
        assert plugin_problem(ManifestPlugin(name="n" * 128, version="1", sha256=SHA)) is None

    def test_takes_a_version_of_50_characters_and_refuses_51(self) -> None:
        assert plugin_problem(ManifestPlugin(name="p", version="v" * 50, sha256=SHA)) is None
        assert plugin_problem(ManifestPlugin(name="p", version="v" * 51, sha256=SHA)) == DeviceDropReason.VERSION_TOO_LONG

    def test_takes_an_upper_case_hash_and_refuses_one_that_is_not_64_hex_characters(self) -> None:
        assert plugin_problem(ManifestPlugin(name="p", version="1", sha256=SHA.upper())) is None
        for bad in ("", "a" * 63, "a" * 65, "g" * 64, SHA + "\n"):
            assert plugin_problem(ManifestPlugin(name="p", version="1", sha256=bad)) == DeviceDropReason.SHA256_INVALID

    def test_refuses_a_value_that_is_not_text_by_the_same_reasons(self) -> None:
        wrong = ManifestPlugin(name=None, version=None, sha256=None)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
        assert plugin_problem(wrong) == DeviceDropReason.NAME_INVALID
        no_version = ManifestPlugin(name="p", version=None, sha256=SHA)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
        assert plugin_problem(no_version) == DeviceDropReason.VERSION_TOO_LONG
        no_hash = ManifestPlugin(name="p", version="1", sha256=None)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
        assert plugin_problem(no_hash) == DeviceDropReason.SHA256_INVALID


class TestMcpProgramProblem:
    def test_refuses_a_blank_or_long_name(self) -> None:
        for name in ("", "  ", "n" * 129):
            assert (
                mcp_program_problem(ManifestMcpProgram(name=name, program="a.exe", sha256=SHA)) == DeviceDropReason.NAME_INVALID
            )

    def test_takes_a_program_of_255_characters_and_refuses_256_and_empty(self) -> None:
        assert mcp_program_problem(ManifestMcpProgram(name="n", program="p" * 255, sha256=SHA)) is None
        assert (
            mcp_program_problem(ManifestMcpProgram(name="n", program="p" * 256, sha256=SHA)) == DeviceDropReason.PROGRAM_INVALID
        )
        assert mcp_program_problem(ManifestMcpProgram(name="n", program="", sha256=SHA)) == DeviceDropReason.PROGRAM_INVALID

    def test_refuses_a_bad_hash_after_the_other_checks(self) -> None:
        assert mcp_program_problem(ManifestMcpProgram(name="n", program="p", sha256="xyz")) == DeviceDropReason.SHA256_INVALID

    def test_refuses_a_value_that_is_not_text(self) -> None:
        entry = ManifestMcpProgram(name="n", program=None, sha256=SHA)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
        assert mcp_program_problem(entry) == DeviceDropReason.PROGRAM_INVALID


class TestBuildDevice:
    def test_works_without_a_callback_and_leaves_the_entries_out(self) -> None:
        device = build_device(DeviceInput(os="x", app_version=None, plugins=[ManifestPlugin(name="", version="1", sha256=SHA)]))
        assert device.plugins == []
        assert device.mcp_programs == []

    def test_a_missing_app_version_is_an_empty_text(self) -> None:
        assert build_device(DeviceInput(os="x", app_version=None, plugins=[])).app_version == ""

    def test_keeps_the_order_of_the_entries_that_fit(self) -> None:
        plugins = [ManifestPlugin(name=n, version="1", sha256=SHA) for n in ("b", "a", "c")]
        assert [p.name for p in build_device(DeviceInput(os="x", app_version="1", plugins=plugins)).plugins or []] == [
            "b",
            "a",
            "c",
        ]

    def test_lower_cases_the_hash_of_a_program_and_names_its_kind_when_it_is_left_out(self) -> None:
        told: list[tuple[str, DeviceDropReason]] = []
        device = build_device(
            DeviceInput(
                os="x",
                app_version="1",
                plugins=[],
                mcp_programs=[
                    ManifestMcpProgram(name="files", program="server.exe", sha256=SHA.upper()),
                    ManifestMcpProgram(name="bad", program="", sha256=SHA),
                ],
            ),
            lambda kind, reason: told.append((kind, reason)),
        )
        assert device.mcp_programs == [ManifestMcpProgram(name="files", program="server.exe", sha256=SHA)]
        assert told == [("mcp_program", DeviceDropReason.PROGRAM_INVALID)]

    def test_the_101st_program_is_too_many(self) -> None:
        told: list[tuple[str, DeviceDropReason]] = []
        programs = [ManifestMcpProgram(name=f"s{i}", program="a", sha256=SHA) for i in range(101)]
        build_device(DeviceInput(os="x", app_version="1", plugins=[], mcp_programs=programs), lambda k, r: told.append((k, r)))
        assert told == [("mcp_program", DeviceDropReason.TOO_MANY)]

    def test_cuts_the_text_the_way_the_server_counts_it(self) -> None:
        device = build_device(DeviceInput(os="  a" + "\n" + "b  ", app_version="\t1\t", plugins=[]))
        assert device.os == "a b"
        assert device.app_version == "1"

    def test_only_these_four_things_are_in_the_block(self) -> None:
        device = build_device(DeviceInput(os="x", app_version="1", plugins=[]))
        assert device == ManifestDevice(os="x", app_version="1", plugins=[], mcp_programs=[])


# ---- what the agent reports about the device, and the fake gateway's device block (through a whole agent) ----


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def ok(_request: object) -> FakeReply:
    return FakeReply(text="ok")


class TestWhatTheAgentReportsAboutTheDevice:
    async def test_sends_the_block_with_the_manifest_at_start_os_the_apps_version_the_declared_plugins_and_no_mcp_program(
        self,
    ) -> None:
        s = await setup(
            {"model": ok},
            approve,
            lambda b: b.describe_app(AppDescription(name="Viewer add-in", version="2.1.0")).describe_plugins(
                [ManifestPlugin(name="contoso-crm", version="1.0.0", sha256=SHA)]
            ),
        )
        await s.agent.start()
        await until(lambda: len(s.gateway.manifests) > 0)
        device = s.gateway.device_of("docs")
        assert device is not None
        assert device["app_version"] == "2.1.0"
        assert isinstance(device["os"], str)
        assert len(device["os"]) > 0
        assert device["plugins"] == [{"name": "contoso-crm", "version": "1.0.0", "sha256": SHA}]
        assert device["mcp_programs"] == []

    async def test_never_puts_a_path_a_user_name_or_an_environment_value_into_it(self) -> None:
        s = await setup(
            {"model": ok},
            approve,
            lambda b: b.describe_app(AppDescription(name="Viewer add-in", version="2.1.0")),
        )
        await s.agent.start()
        await until(lambda: len(s.gateway.manifests) > 0)
        device = s.gateway.device_of("docs")
        assert device is not None
        text = json.dumps(device)
        for secret in [os.environ.get("USERNAME"), os.environ.get("USER"), os.environ.get("HOME"), os.getcwd()]:
            if secret and len(secret) > 3:
                assert secret not in text
        assert sorted(device) == ["app_version", "mcp_programs", "os", "plugins"]

    async def test_leaves_a_plugin_that_does_not_fit_out_logs_the_kind_and_the_reason_only_and_the_manifest_still_goes_through(
        self,
    ) -> None:
        logger = ListLogger()
        s = await setup(
            {"model": ok},
            approve,
            lambda b: b.use_logging(logger).describe_plugins(
                [
                    ManifestPlugin(name="secret-plugin-name", version="1", sha256="not-a-hash"),
                    ManifestPlugin(name="good", version="1", sha256=SHA),
                ]
            ),
        )
        await s.agent.start()
        await until(lambda: len(s.gateway.manifests) > 0)
        device = s.gateway.device_of("docs")
        assert device is not None
        assert [p["name"] for p in device["plugins"]] == ["good"]
        dropped = logger.of(2018)
        assert [dict(e.fields) for e in dropped] == [{"Kind": "plugin", "Reason": "sha256_invalid"}]
        assert "secret-plugin-name" not in json.dumps([{"m": e.message, "f": dict(e.fields)} for e in logger.events])

    async def test_sends_no_block_when_event_reporting_is_off_as_it_sends_no_manifest(self) -> None:
        s = await setup(
            {"model": ok},
            approve,
            lambda b: b.use_event_reporting(False).describe_plugins([ManifestPlugin(name="p", version="1", sha256=SHA)]),
        )
        await s.agent.start()
        await asyncio.sleep(0.02)
        assert s.gateway.device_of("docs") is None


class TestTheFakeGatewaysDeviceBlock:
    async def test_checks_the_block_as_core_071_does_a_bad_block_is_a_400_and_a_good_one_is_kept_as_sent(
        self,
    ) -> None:
        s = await setup({"model": ok})
        resource = s.client.agent
        assert resource is not None
        plugin = ManifestPlugin(name="p", version="1", sha256=SHA)

        def manifest(device: ManifestDevice) -> AppManifest:
            return AppManifest(app=ManifestApp(name="A", version="1"), tools=[], device=device)

        await resource.report_manifest(
            manifest(ManifestDevice(os="Windows 11", app_version="1", plugins=[plugin], mcp_programs=[]))
        )
        assert s.gateway.device_of("docs") == {
            "os": "Windows 11",
            "app_version": "1",
            "plugins": [{"name": "p", "version": "1", "sha256": SHA}],
            "mcp_programs": [],
        }

        # The SDK itself never sends these; a host that bypassed it would be refused, as core refuses it.
        bad = [
            ManifestDevice(os="o" * 101),
            ManifestDevice(app_version="v" * 51),
            ManifestDevice(plugins=[ManifestPlugin(name="p", version="1", sha256="ABC")]),
            ManifestDevice(plugins=[ManifestPlugin(name=f"p{i}", version="1", sha256=SHA) for i in range(101)]),
            ManifestDevice(mcp_programs=[ManifestMcpProgram(name="f", program="p" * 256, sha256=SHA)]),
        ]
        for device in bad:
            with pytest.raises(FadenstackApiError) as refused:
                await resource.report_manifest(manifest(device))
            assert refused.value.status == 400
        assert len(s.gateway.manifests) == 1

    async def test_leaves_a_manifest_without_a_block_alone_as_an_older_sdk_sends_it(self) -> None:
        s = await setup({"model": ok})
        assert s.client.agent is not None
        await s.client.agent.report_manifest(AppManifest(app=ManifestApp(name="A"), tools=[]))
        assert len(s.gateway.manifests) == 1
        assert s.gateway.device_of("docs") is None
