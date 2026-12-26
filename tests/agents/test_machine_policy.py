"""F09: the machine policy's vocabulary, read fail-closed, and the policy file it is read from. TypeScript:
`test/machinePolicy.test.ts` (the section "reading"). .NET: `MachinePolicyTests.cs` and `PolicyFileTrustTests.cs` (what Load
does with a file).

The section "enforced in the SDK" of the TypeScript file and the .NET tests that run an agent are in
`test_machine_policy_agent.py`. The tests of the `app` section are .NET's: TypeScript's policy has no such key (see the PARITY
note in `machine_policy`).
Added for the port: the policy file's bytes as an administrator may write them (comments, trailing commas, a byte order mark,
UTF-16), the file in use by another process, a file that is not IT's, and the strictness of the JSON.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

import httpx2
import pytest

from fadenstack.agents.chat_retention import DEFAULT_CHAT_RETENTION, ChatRetentionChoice
from fadenstack.agents.machine_policy import (
    MachinePolicy,
    MachinePolicyError,
    PolicyAccess,
    PolicyLoad,
    PolicyRule,
    TimestampingMode,
    TimestampingPolicy,
)

# ---- reading (TypeScript and .NET) ---------------------------------------------------------------------------------------------


def test_each_key_is_read_and_locked() -> None:
    policy = MachinePolicy.from_json(
        """
      {"server":"https://ai.example.test","standalone":"allowed","endpoints":["http://localhost:11434","https://llm.example.test/v1"],
       "plainHttp":"forbidden","mcp":["notes-db"],"skills":"allowed","webSearch":"forbidden","timestamping":"off",
       "chatRetention":{"autoDelete":false,"maxAgeDays":30,"maxSessions":100},"contentLogging":"forbidden","auditRetentionDays":90,"supportEmail":"it-help@corp.example",
       "app":{"lanes.browser":"forbidden"},"builtinSkills":"forbidden","acceptCertificates":"forbidden"}"""
    )
    assert policy.support_email == "it-help@corp.example"
    assert policy.accept_certificates == PolicyAccess.FORBIDDEN

    assert policy.content_logging == PolicyAccess.FORBIDDEN
    assert policy.server is not None
    assert str(policy.server) == "https://ai.example.test/"
    assert policy.audit_retention_days == 90
    assert policy.standalone == PolicyAccess.ALLOWED
    assert policy.endpoints == ("http://localhost:11434", "https://llm.example.test/v1")
    assert policy.plain_http == PolicyAccess.FORBIDDEN
    assert policy.mcp.access == PolicyAccess.LISTED
    assert policy.mcp.allows("NOTES-DB") is True
    assert policy.mcp.allows("other") is False
    assert policy.skills is PolicyRule.ALLOWED
    assert policy.web_search == PolicyAccess.FORBIDDEN
    assert policy.builtin_skills == PolicyAccess.FORBIDDEN
    assert policy.timestamping is TimestampingPolicy.OFF
    assert policy.chat_retention == ChatRetentionChoice(auto_delete=False, max_age_days=30, max_sessions=100)
    assert sorted(policy.locked) == sorted(MachinePolicy.KEYS)
    assert policy.warnings == ()


def test_trusting_a_server_certificate_in_a_connection_step_is_allowed_unless_the_policy_forbids_it_or_names_a_server() -> None:
    assert MachinePolicy.NONE.accept_certificates == PolicyAccess.ALLOWED
    assert MachinePolicy.from_json('{"server":"https://ai.example.test"}').accept_certificates == PolicyAccess.FORBIDDEN
    allowing = MachinePolicy.from_json('{"server":"https://ai.example.test","acceptCertificates":"allowed"}')
    assert allowing.accept_certificates == PolicyAccess.ALLOWED
    assert MachinePolicy.from_json('{"acceptCertificates":"forbidden"}').accept_certificates == PolicyAccess.FORBIDDEN
    odd = MachinePolicy.from_json('{"acceptCertificates":"sometimes"}')
    assert odd.accept_certificates == PolicyAccess.FORBIDDEN
    assert len(odd.warnings) == 1
    assert MachinePolicy.UNREADABLE.accept_certificates == PolicyAccess.FORBIDDEN


def test_content_logging_is_allowed_when_the_policy_says_nothing_and_a_value_it_does_not_know_narrows() -> None:
    assert MachinePolicy.NONE.content_logging == PolicyAccess.ALLOWED
    assert MachinePolicy.from_json('{"timestamping":"off"}').content_logging == PolicyAccess.ALLOWED
    assert MachinePolicy.from_json('{"contentLogging":"allowed"}').content_logging == PolicyAccess.ALLOWED
    odd = MachinePolicy.from_json('{"contentLogging":"maybe"}')
    assert odd.content_logging == PolicyAccess.FORBIDDEN
    assert any("contentLogging" in w for w in odd.warnings)
    assert MachinePolicy.UNREADABLE.content_logging == PolicyAccess.FORBIDDEN


def test_with_a_server_and_nothing_else_standalone_mcp_skills_and_search_are_forbidden() -> None:
    policy = MachinePolicy.from_json('{"server":"https://ai.example.test"}')

    assert policy.standalone == PolicyAccess.FORBIDDEN
    assert policy.mcp is PolicyRule.FORBIDDEN
    assert policy.skills is PolicyRule.FORBIDDEN
    assert policy.web_search == PolicyAccess.FORBIDDEN
    assert policy.plain_http == PolicyAccess.ALLOWED
    assert (
        policy.builtin_skills == PolicyAccess.ALLOWED
    )  # the app's own skills stay on (O-6); the server's profile can turn them off
    assert policy.timestamping is TimestampingPolicy.ON
    assert policy.locked == ("server",)


@pytest.mark.parametrize("server", ['"fadenstack.example"', '"ftp://ai.example.test"', '""', "42", "null"])
def test_a_server_that_cannot_be_read_keeps_standalone_mcp_skills_and_search_forbidden(server: str) -> None:
    policy = MachinePolicy.from_json(f'{{"server":{server}}}')

    assert policy.server is None
    assert policy.standalone == PolicyAccess.FORBIDDEN
    assert policy.mcp is PolicyRule.FORBIDDEN
    assert policy.skills is PolicyRule.FORBIDDEN
    assert policy.web_search == PolicyAccess.FORBIDDEN
    assert policy.plain_http == PolicyAccess.ALLOWED
    assert "'server' is not an http(s) address: ignored." in policy.warnings


def test_a_server_that_cannot_be_read_leaves_what_the_policy_sets_itself() -> None:
    policy = MachinePolicy.from_json('{"server":"fadenstack.example","standalone":"allowed","webSearch":"allowed"}')

    assert policy.standalone == PolicyAccess.ALLOWED
    assert policy.web_search == PolicyAccess.ALLOWED
    assert policy.mcp is PolicyRule.FORBIDDEN


def test_without_a_server_everything_stays_allowed() -> None:
    policy = MachinePolicy.from_json("{}")

    assert policy.standalone == PolicyAccess.ALLOWED
    assert policy.mcp is PolicyRule.ALLOWED
    assert policy.endpoints is None
    assert policy.locked == ()


@pytest.mark.parametrize("key", ["standalone", "plainHttp", "webSearch", "mcp", "skills", "builtinSkills"])
def test_an_unknown_value_narrows_to_forbidden(key: str) -> None:
    policy = MachinePolicy.from_json(f'{{"{key}":"sometimes"}}')

    access = {
        "standalone": policy.standalone,
        "plainHttp": policy.plain_http,
        "webSearch": policy.web_search,
        "mcp": policy.mcp.access,
        "skills": policy.skills.access,
        "builtinSkills": policy.builtin_skills,
    }[key]
    assert access == PolicyAccess.FORBIDDEN
    assert any(key in w and "sometimes" not in w for w in policy.warnings)  # never the value itself


@pytest.mark.parametrize(
    ("value", "mode", "server"),
    [
        ("on", "on", None),
        ("off", "off", None),
        (" off ", "off", None),
        ("https://tsa.example.test/rfc3161", "ownServer", "https://tsa.example.test/rfc3161"),
        ("http://tsa.example.internal", "ownServer", "http://tsa.example.internal/"),
    ],
)
def test_timestamping_is_on_off_or_an_own_servers_address(value: object, mode: str, server: str | None) -> None:
    policy = MachinePolicy.from_({"timestamping": value})

    assert policy.timestamping.mode == mode
    assert (None if policy.timestamping.server is None else str(policy.timestamping.server)) == server
    assert policy.warnings == ()


@pytest.mark.parametrize("value", ["sometimes", "ftp://tsa.example.test", True, 1, "https://u:p@tsa.example.test"])
def test_any_other_timestamping_value_is_off_with_a_warning(value: object) -> None:
    policy = MachinePolicy.from_({"timestamping": value})

    assert policy.timestamping.mode == TimestampingMode.OFF
    assert policy.warnings == ("'timestamping' is neither on, off nor an http(s) address: off.",)


def test_timestamping_missing_is_on() -> None:
    assert MachinePolicy.from_({}).timestamping is TimestampingPolicy.ON


def test_a_value_of_the_wrong_shape_narrows_too() -> None:
    assert MachinePolicy.from_({"standalone": ["allowed"]}).standalone == PolicyAccess.FORBIDDEN
    assert MachinePolicy.from_({"standalone": 1}).standalone == PolicyAccess.FORBIDDEN
    assert MachinePolicy.from_({"endpoints": "https://llm.example.test"}).endpoints == ()
    assert MachinePolicy.from_({"endpoints": ["https://llm.example.test", 5, ""]}).endpoints == ("https://llm.example.test",)
    assert MachinePolicy.from_({"server": "ftp://ai.example.test"}).server is None
    assert "'server' is not an http(s) address: ignored." in MachinePolicy.from_({"server": "not a url"}).warnings


def test_supportemail_is_one_plain_address_and_anything_else_is_reported_without_its_value() -> None:
    assert MachinePolicy.from_({"supportEmail": "a.b+c@sub.example.org"}).support_email == "a.b+c@sub.example.org"
    assert MachinePolicy.NONE.support_email is None
    assert MachinePolicy.from_({}).support_email is None
    bad: list[object] = [
        "a@b.example?bcc=x@y.example",
        "a@b.example,c@d.example",
        "a b@c.example",
        "a@b.example\n",
        "100%@b.example",
        "x" * 250 + "@b.example",
        42,
        None,
        ["a@b.example"],
    ]
    for value in bad:
        policy = MachinePolicy.from_({"supportEmail": value})
        assert policy.support_email is None, json.dumps(value)
        assert policy.warnings == ("'supportEmail' is not one plain mail address: ignored.",)
        assert "bcc" not in ",".join(policy.warnings)  # the value is never reported
        assert "supportEmail" in policy.locked  # the key is IT's: the app does not offer its own
    assert MachinePolicy.UNREADABLE.support_email is None


def test_an_unknown_key_is_ignored_and_reported() -> None:
    policy = MachinePolicy.from_json('{"telemetry":"on","standalone":"allowed"}')

    assert policy.standalone == PolicyAccess.ALLOWED
    assert any("telemetry" in w for w in policy.warnings)
    assert "telemetry" not in policy.locked


def test_a_list_entry_of_spaces_alone_is_left_out_and_reported() -> None:
    policy = MachinePolicy.from_json('{"endpoints":["   "," https://llm.example.test "],"mcp":["\\t"]}')

    assert policy.endpoints == ("https://llm.example.test",)
    assert policy.mcp.items == ()
    assert sum("not text" in w for w in policy.warnings) == 2


# ---- the app's own keys (.NET) -----------------------------------------------------------------------------------------------

MAX_APP_KEYS = 64
MAX_APP_VALUE_CHARS = 16 * 1024


def test_the_apps_own_keys_hold_as_the_file_says_and_fail_closed() -> None:
    # An organisation holds the desktop's browser lane and screen reading off where the person cannot lift it.
    policy = MachinePolicy.from_json(
        """
      {"app":{"lanes.browser":"forbidden","screenReading":"allowed","lanes.sites":["intranet.example"],"flag":true,"off":false,
              "odd":"maybe","bad name!":"forbidden","huge":"<HUGE>"}}""".replace("<HUGE>", "x" * (MAX_APP_VALUE_CHARS + 1))
    )

    assert policy.app_access("lanes.browser") == PolicyAccess.FORBIDDEN
    assert policy.app_access("screenReading") == PolicyAccess.ALLOWED
    assert policy.app_access("flag") == PolicyAccess.ALLOWED
    assert policy.app_access("off") == PolicyAccess.FORBIDDEN
    assert policy.app_access("odd") == PolicyAccess.FORBIDDEN  # a value it does not know narrows
    assert policy.app_access("huge") == PolicyAccess.FORBIDDEN  # too large: unreadable, so forbidden, never lifted
    assert policy.app_access("absent") is None  # not set: the app's own default, and the person decides
    assert policy.app_value("lanes.sites") == ["intranet.example"]
    assert "bad name!" not in policy.app
    assert any("other characters" in w for w in policy.warnings)
    assert not any("xxxx" in w for w in policy.warnings)  # never a value in a warning
    assert "app" in policy.locked

    # A file that could not be read: every app key is forbidden, so the lane stays off.
    assert MachinePolicy.UNREADABLE.app_access("lanes.browser") == PolicyAccess.FORBIDDEN
    assert MachinePolicy.UNREADABLE.app_value("lanes.sites") is None
    assert MachinePolicy.NONE.app_access("lanes.browser") is None
    assert any("'app' is not an object" in w for w in MachinePolicy.from_json('{"app":["x"]}').warnings)
    assert sorted(policy.app) == ["flag", "huge", "lanes.browser", "lanes.sites", "odd", "off", "screenReading"]


@pytest.mark.parametrize(
    ("text", "warning"),
    [
        ('{"app":"forbidden"}', "'app' is not an object"),
        ('{"app":["lanes.browser"]}', "'app' is not an object"),
        ('{"app":null}', "'app' is not an object"),
        ('{"app":false}', "'app' is not an object"),
    ],
)
def test_an_app_section_that_is_not_an_object_closes_every_app_key(text: str, warning: str) -> None:
    # An administrator's mistake next to a lock must not lift it.
    policy = MachinePolicy.from_json(text)

    assert policy.app_closed is True
    assert policy.app_access("lanes.browser") == PolicyAccess.FORBIDDEN
    assert policy.app_access("work.alongside") == PolicyAccess.FORBIDDEN
    assert policy.app_value("lanes.browser") is None
    assert any(warning in w and "forbidden" in w for w in policy.warnings)
    # Only the app's own section closes; the SDK's keys read as the file says.
    assert policy.standalone == PolicyAccess.ALLOWED


def test_an_app_section_of_more_than_64_keys_closes_every_app_key() -> None:
    keys = ",".join(f'"k{i}":"allowed"' for i in range(MAX_APP_KEYS))
    full = MachinePolicy.from_json('{"app":{' + keys + "}}")
    over = MachinePolicy.from_json('{"app":{' + keys + ',"lanes.browser":"forbidden"}}')

    assert full.app_closed is False
    assert full.app_access("k63") == PolicyAccess.ALLOWED
    assert over.app_closed is True  # the 65th, a lock, is never dropped in silence
    assert over.app_access("lanes.browser") == PolicyAccess.FORBIDDEN
    assert over.app_access("k0") == PolicyAccess.FORBIDDEN
    assert len(over.app) == 0
    assert any("more than 64 keys" in w and "forbidden" in w for w in over.warnings)


def test_an_app_key_given_twice_counts_as_forbidden() -> None:
    policy = MachinePolicy.from_json('{"app":{"lanes.browser":"forbidden","screenReading":"allowed","lanes.browser":"allowed"}}')

    assert policy.app_closed is False
    assert policy.app_access("lanes.browser") == PolicyAccess.FORBIDDEN  # never the later "allowed"
    assert policy.app_access("screenReading") == PolicyAccess.ALLOWED
    assert [w for w in policy.warnings if "'app.lanes.browser' is given more than once" in w] == [
        "'app.lanes.browser' is given more than once: it counts as forbidden."
    ]
    assert MachinePolicy.from_json('{"app":{"a":"allowed","a":"allowed","a":true}}').app_access("a") == PolicyAccess.FORBIDDEN


def test_an_app_section_handed_over_as_an_object_is_read_the_same() -> None:
    """Added for the port: `from_` takes what a host parsed itself (a dict cannot hold a key twice)."""
    policy = MachinePolicy.from_({"app": {"lanes.browser": "forbidden", "flag": True, "one": 1}})

    assert policy.app_access("lanes.browser") == PolicyAccess.FORBIDDEN
    assert policy.app_access("flag") == PolicyAccess.ALLOWED
    assert policy.app_access("one") == PolicyAccess.FORBIDDEN  # 1 is not true
    with pytest.raises(TypeError):
        policy.app["flag"] = False  # pyright: ignore[reportIndexIssue]


@pytest.mark.parametrize("content", ["[1,2]", '"forbidden"', "null", "5"])
def test_a_policy_the_sdk_cannot_read_forbids_what_it_could_have_allowed(content: str) -> None:
    policy = MachinePolicy.from_(json.loads(content))

    assert policy.standalone == PolicyAccess.FORBIDDEN
    assert policy.mcp is PolicyRule.FORBIDDEN
    assert policy.skills is PolicyRule.FORBIDDEN
    assert policy.plain_http == PolicyAccess.FORBIDDEN
    assert policy.web_search == PolicyAccess.FORBIDDEN
    assert policy.timestamping is TimestampingPolicy.OFF
    assert len(policy.warnings) > 0


def test_unreadable_for_a_host_whose_policy_source_failed_forbids_what_none_allows_and_leaves_the_server_open() -> None:
    policy = MachinePolicy.UNREADABLE

    assert policy is not MachinePolicy.NONE
    assert [policy.standalone, policy.plain_http, policy.web_search] == [PolicyAccess.FORBIDDEN] * 3
    assert [policy.mcp, policy.skills] == [PolicyRule.FORBIDDEN, PolicyRule.FORBIDDEN]
    assert not policy.mcp.allows_any
    assert not policy.skills.allows_any
    assert policy.builtin_skills == PolicyAccess.FORBIDDEN
    assert policy.timestamping is TimestampingPolicy.OFF
    assert policy.chat_retention == ChatRetentionChoice(auto_delete=True, max_age_days=90, max_sessions=50)  # the defaults, fixed
    assert policy.allows_endpoint("http://localhost:11434/v1") is False
    assert policy.server is None
    assert sorted(policy.locked) == sorted(k for k in MachinePolicy.KEYS if k != "server")
    assert policy.warnings == (
        "The machine policy could not be read: standalone, local MCP, local skills, built-in skills, web search, plain http and "
        "trusting a server certificate in the wizard are forbidden; time-stamps are off.",
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        policy.standalone = PolicyAccess.ALLOWED  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]


def test_text_that_is_not_json_raises_as_net_s_fromjson_does() -> None:
    # .NET: a `JsonException`, which `Load` catches and forbids; TypeScript: `SyntaxError`; here a `ValueError`.
    with pytest.raises(ValueError, match=r"."):
        MachinePolicy.from_json("not json")


def test_a_list_that_names_nothing_allows_nothing() -> None:
    policy = MachinePolicy.from_({"skills": []})
    assert policy.skills.access == PolicyAccess.LISTED
    assert policy.skills.allows_any is False
    assert MachinePolicy.from_({"mcp": ["a"]}).mcp.allows_any is True


def test_the_policy_and_its_rules_are_immutable() -> None:
    policy = MachinePolicy.from_({"mcp": ["a"]})
    with pytest.raises(dataclasses.FrozenInstanceError):
        policy.mcp = PolicyRule.ALLOWED  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(dataclasses.FrozenInstanceError):
        policy.mcp.access = PolicyAccess.ALLOWED  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]
    assert isinstance(policy.mcp.items, tuple)
    assert PolicyRule(PolicyAccess.LISTED, ["x"]).items == ("x",)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    ("base_url", "allowed"),
    [
        ("http://localhost:11434/v1", True),
        ("http://localhost:11434/v1/", True),
        ("https://llm.example.test/v1", True),
        ("https://llm.example.test/v2", False),
        ("http://localhost:1234/v1", False),
    ],
)
def test_an_endpoint_is_allowed_by_its_origin_or_its_exact_base(base_url: str, allowed: bool) -> None:
    policy = MachinePolicy.from_json('{"endpoints":["http://localhost:11434","https://llm.example.test/v1"]}')

    assert policy.allows_endpoint(httpx2.URL(base_url)) is allowed
    assert policy.allows_endpoint(base_url) is allowed


def test_an_endpoint_is_compared_as_a_browser_reads_it() -> None:
    policy = MachinePolicy.from_json('{"endpoints":["HTTPS://LLM.Example.Test:443/v1","http://localhost:11434"]}')

    assert policy.allows_endpoint("https://llm.example.test/v1/") is True
    assert policy.allows_endpoint("http://LOCALHOST:11434/anything/else") is True
    assert policy.allows_endpoint("https://llm.example.test:8443/v1") is False
    assert MachinePolicy.from_json('{"standalone":"forbidden"}').allows_endpoint("http://localhost:11434/v1") is False
    assert MachinePolicy.NONE.allows_endpoint("http://anywhere.example/v1") is True
    with pytest.raises(ValueError, match="not an absolute address"):
        policy.allows_endpoint("not an address")


def test_the_machine_policy_error_names_the_key() -> None:
    error = MachinePolicyError("standalone", "no")

    assert error.key == "standalone"
    assert str(error) == "no"


# ---- the file (.NET) ---------------------------------------------------------------------------------------------------------


def _never_untrusted(_path: str) -> str | None:
    return None  # the test's temporary file stands for IT's


@pytest.mark.parametrize("content", ["not json", "[1,2]", '"forbidden"'])
def test_a_policy_file_the_sdk_cannot_read_forbids_what_it_could_have_allowed(tmp_path: Path, content: str) -> None:
    file = tmp_path / "policy.json"
    file.write_text(content, encoding="utf-8")

    policy = MachinePolicy.load_reporting(file, untrusted=_never_untrusted).policy

    assert policy.standalone == PolicyAccess.FORBIDDEN
    assert policy.mcp is PolicyRule.FORBIDDEN
    assert policy.plain_http == PolicyAccess.FORBIDDEN
    assert policy.timestamping is TimestampingPolicy.OFF
    assert len(policy.warnings) > 0
    assert policy.warnings[0].startswith(
        "The policy file is not valid JSON" if content == "not json" else "The policy is not a JSON object"
    )


def test_a_policy_file_that_is_there_but_cannot_be_opened_forbids_rather_than_raises(tmp_path: Path) -> None:
    file = tmp_path / "policy.json"
    file.write_text('{"standalone":"allowed"}', encoding="utf-8")

    if sys.platform == "win32":
        policy = _load_while_held(file)
    else:
        file.chmod(0)
        try:
            file.read_bytes()
        except OSError:
            policy = MachinePolicy.load_reporting(file, untrusted=_never_untrusted).policy
        else:
            file.chmod(0o600)
            pytest.skip("this user can read a file with no permissions (root)")

    assert policy.standalone == PolicyAccess.FORBIDDEN
    assert any(w.startswith("The policy file could not be read") for w in policy.warnings)


def _load_while_held(file: Path) -> MachinePolicy:
    """Loads the file while another handle holds it with no sharing (.NET: `FileShare.None`)."""
    if sys.platform != "win32":
        raise NotImplementedError
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.CreateFileW(str(file), 0x80000000, 0, None, 3, 0x80, None)
    assert handle not in (None, wintypes.HANDLE(-1).value)
    try:
        return MachinePolicy.load_reporting(file, untrusted=_never_untrusted).policy
    finally:
        kernel32.CloseHandle(handle)


def test_no_policy_file_is_no_policy(tmp_path: Path) -> None:
    assert MachinePolicy.load(tmp_path / "faden-none") is MachinePolicy.NONE
    assert MachinePolicy.load(tmp_path) is MachinePolicy.NONE  # a folder is no file
    # no folder either, and a folder: none, and nothing asked or ignored
    assert MachinePolicy.load_reporting(tmp_path / "gone" / "policy.json", untrusted=lambda _: "asked") == PolicyLoad(
        MachinePolicy.NONE, None
    )
    assert MachinePolicy.load_reporting(tmp_path, untrusted=lambda _: "asked") == PolicyLoad(MachinePolicy.NONE, None)


def test_a_file_that_is_not_its_is_not_read_at_all_neither_its_server_nor_a_narrowing(tmp_path: Path) -> None:
    # Read as if there were none: not the policy that forbids (that would let the other user switch this person's own AI off),
    # and the reason for the app's log.
    file = tmp_path / "policy.json"
    file.write_text('{ "server": "https://evil.example", "standalone": "forbidden" }', encoding="utf-8")

    loaded = MachinePolicy.load_reporting(file, untrusted=lambda _path: "not IT's")

    assert loaded.policy is MachinePolicy.NONE
    assert loaded.policy.server is None
    assert loaded.policy.standalone == PolicyAccess.ALLOWED
    assert loaded.ignored == "not IT's"


def test_the_check_is_given_the_path_it_judges(tmp_path: Path) -> None:
    file = tmp_path / "policy.json"
    file.write_text("{}", encoding="utf-8")
    asked: list[str] = []

    def untrusted(path: str) -> str | None:
        asked.append(path)
        return None

    MachinePolicy.load_reporting(file, untrusted=untrusted)

    assert asked == [str(file)]


def test_a_file_it_owns_is_read(tmp_path: Path) -> None:
    file = tmp_path / "policy.json"
    file.write_text('{ "server": "https://ai.plant.example" }', encoding="utf-8")

    loaded = MachinePolicy.load_reporting(file, untrusted=_never_untrusted)

    assert loaded == PolicyLoad(loaded.policy, None)
    assert loaded.policy.server is not None
    assert str(loaded.policy.server).rstrip("/") == "https://ai.plant.example"
    assert loaded.ignored is None


BOM = chr(0xFEFF)


@pytest.mark.parametrize(
    "data",
    [
        b'\xef\xbb\xbf{"standalone":"forbidden"}',
        (BOM + '{"standalone":"forbidden"}').encode("utf-16-le"),
        (BOM + '{"standalone":"forbidden"}').encode("utf-16-be"),
        (BOM + '{"standalone":"forbidden"}').encode("utf-32-le"),
        b'{\n  // IT, 6 Dec\n  "standalone": "forbidden", /* no own AI */\n  "mcp": ["a",],\n}\n',
    ],
    ids=["utf-8 bom", "utf-16 le", "utf-16 be", "utf-32 le", "comments and trailing commas"],
)
def test_a_policy_file_is_read_as_net_reads_it(tmp_path: Path, data: bytes) -> None:
    file = tmp_path / "policy.json"
    file.write_bytes(data)

    policy = MachinePolicy.load_reporting(file, untrusted=_never_untrusted).policy

    assert policy.standalone == PolicyAccess.FORBIDDEN
    assert policy.warnings == ()


@pytest.mark.parametrize(
    "text",
    [
        '{"standalone":"allowed",}',
        '{"mcp":["a",]}',
        '// c\n{"standalone":"allowed"}',
        '{"standalone":/* c */"allowed"}',
        '{"standalone":"allowed"} // c',
    ],
)
def test_comments_and_trailing_commas_are_allowed_as_in_net(text: str) -> None:
    assert MachinePolicy.from_json(text).warnings == ()


@pytest.mark.parametrize(
    "text",
    [
        '{"standalone":"allowed"',
        "{'standalone':'allowed'}",
        '{"a":NaN}',
        '{"a":Infinity}',
        '{"a":1} x',
        '{"a":/* open }',
        "",
        "  ",
    ],
)
def test_text_that_is_not_json_is_refused_even_with_the_leniency(text: str) -> None:
    with pytest.raises(ValueError, match=r"."):
        MachinePolicy.from_json(text)


def test_a_comment_marker_inside_a_string_is_text() -> None:
    policy = MachinePolicy.from_json('{"server":"https://ai.example.test/a//b","supportEmail":"a@b.example"} /* x */')

    assert policy.server is not None
    assert str(policy.server) == "https://ai.example.test/a//b"
    assert policy.warnings == ()


def test_json_nested_deeper_than_64_levels_is_not_json() -> None:
    deep = "[" * 70 + "]" * 70
    shallow = "[" * 60 + "]" * 60

    with pytest.raises(ValueError, match="nested"):
        MachinePolicy.from_json(deep)
    assert MachinePolicy.from_json(shallow).standalone == PolicyAccess.FORBIDDEN  # a list is not an object: closed


def test_a_file_nested_too_deeply_forbids(tmp_path: Path) -> None:
    file = tmp_path / "policy.json"
    file.write_text('{"a":' + "[" * 70 + "]" * 70 + "}", encoding="utf-8")

    policy = MachinePolicy.load_reporting(file, untrusted=_never_untrusted).policy

    assert policy.warnings[0].startswith("The policy file is not valid JSON")


def test_audit_retention_days_reads_whole_numbers_within_bounds_and_reports_the_rest() -> None:
    assert MachinePolicy.from_({"auditRetentionDays": 30}).audit_retention_days == 30
    assert MachinePolicy.from_({"auditRetentionDays": 3650}).audit_retention_days == 3650
    assert MachinePolicy.from_({"auditRetentionDays": 90.0}).audit_retention_days == 90
    assert MachinePolicy.NONE.audit_retention_days is None
    assert MachinePolicy.from_({}).audit_retention_days is None
    for bad in (29, 3651, 90.5, True, "90", None):
        policy = MachinePolicy.from_({"auditRetentionDays": bad})
        assert policy.audit_retention_days == 180
        assert policy.warnings == ("'auditRetentionDays' is not a whole number from 30 to 3650: the default (180).",)


def test_chat_retention_is_read_as_a_whole_and_a_mistake_becomes_the_default() -> None:
    assert MachinePolicy.from_({"chatRetention": {}}).chat_retention == DEFAULT_CHAT_RETENTION
    assert MachinePolicy.from_({"chatRetention": {"maxAgeDays": 7}}).chat_retention == ChatRetentionChoice(True, 7, 50)

    not_an_object = MachinePolicy.from_({"chatRetention": [1]})
    assert not_an_object.chat_retention == DEFAULT_CHAT_RETENTION
    assert not_an_object.warnings == ("'chatRetention' is not an object: the defaults (on, 90 days, 50 chats) apply.",)

    odd = MachinePolicy.from_({"chatRetention": {"autoDelete": "yes", "maxAgeDays": 0, "maxSessions": 10001, "other": 1}})
    assert odd.chat_retention == DEFAULT_CHAT_RETENTION
    assert odd.warnings == (
        "'chatRetention.autoDelete' is not true or false: on.",
        "'chatRetention.maxAgeDays' is not a whole number within its bounds: the default (90).",
        "'chatRetention.maxSessions' is not a whole number within its bounds: the default (50).",
        "Unknown key 'chatRetention.other' ignored.",
    )


def test_the_texts_of_the_warnings_are_the_sdks() -> None:
    policy = MachinePolicy.from_(
        {"standalone": "x", "endpoints": 1, "mcp": [1], "timestamping": 2, "audit": 3, "supportEmail": "no"}
    )

    assert policy.warnings == (
        "Unknown key 'audit' ignored.",
        "'standalone' has a value the SDK does not know: forbidden.",
        "'endpoints' is not a list: nothing is allowed.",
        "'mcp' holds an entry that is not text: left out.",
        "'timestamping' is neither on, off nor an http(s) address: off.",
        "'supportEmail' is not one plain mail address: ignored.",
    )


def test_a_listed_entry_is_trimmed_and_an_entry_of_only_spaces_is_left_out() -> None:
    assert MachinePolicy.from_({"mcp": [" notes-db ", "  "]}).mcp.items == ("notes-db",)


def test_a_server_is_read_as_a_browser_reads_an_address() -> None:
    assert str(MachinePolicy.from_({"server": "HTTPS://Ai.Example.Test:443"}).server) == "https://ai.example.test/"
    assert str(MachinePolicy.from_({"server": "http://ai.example.test:8080/a b"}).server) == "http://ai.example.test:8080/a%20b"
    assert MachinePolicy.from_({"server": "https://"}).server is None
    assert MachinePolicy.from_({"server": 5}).server is None
    assert MachinePolicy.from_({"server": "https://ai.example.test:99999"}).server is None
