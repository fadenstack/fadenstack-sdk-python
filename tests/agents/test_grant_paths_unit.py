"""Where a stretch of work's places lead: the text comparisons of `grant_paths`, for Windows and POSIX paths alike. Added for
the port. The cases of `lies`, `named` and `is_local_path` are the ones of TypeScript's `test/grantsServer.test.ts` (group "where
a stretch of work's places lead"; its cases that run a whole agent with a resolver are not part of this module); the rest follows
the source branch by branch.
"""

from __future__ import annotations

import pytest

from fadenstack.agents.grant_paths import is_local_path, lies, named, names_path
from fadenstack.client.grants import GrantTargetType


@pytest.mark.parametrize(
    ("type", "expected"),
    [
        ("document", True),
        ("folder", True),
        ("app", True),
        ("site", False),
        ("desk", False),
        ("", False),
        ("Folder", False),
    ],
)
def test_names_path(type: str, expected: bool) -> None:
    assert names_path(type) is expected


def test_names_path_takes_the_enum_too() -> None:
    assert [names_path(t) for t in GrantTargetType] == [True, True, False, True, False]


def test_tells_a_path_on_a_device_from_a_name() -> None:
    assert [
        is_local_path("/srv/x"),
        is_local_path("C:\\x"),
        is_local_path("C:/x"),
        is_local_path("\\\\server\\share"),
        is_local_path("nextcloud:files:2"),
        is_local_path("https://x/y"),
        is_local_path("relative/x"),
    ] == [True, True, True, True, False, False, False]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("z:\\", True),
        ("Z:/", True),
        ("C:", False),  # no separator after the drive
        ("C:x", False),
        ("1:\\x", False),  # not a drive letter
        ("\\\\", True),
        ("\\x", False),  # one backslash is not a root
        ("/", True),
        ("", False),
        ("//host/share", True),
    ],
)
def test_is_local_path_edges(value: str, expected: bool) -> None:
    assert is_local_path(value) is expected


def test_holds_what_lies_under_a_folder_not_a_folder_whose_name_starts_the_same() -> None:
    assert lies("folder", "/srv/granted", "/srv/granted/plain.txt") is True
    assert lies("folder", "/srv/granted", "/srv/granted/") is True
    assert lies("folder", "/srv/granted", "/srv/granted-other/plain.txt") is False
    assert lies("document", "/srv/granted", "/srv/granted/plain.txt") is False  # a document by identity only
    assert lies("folder", "/", "/srv/granted") is True
    assert lies("folder", "C:\\Docs", "C:\\Docs\\a.txt") is True
    assert lies("folder", "C:\\", "C:\\Docs") is True
    assert lies("folder", "C:\\Docs", "C:\\Docs-other\\a.txt") is False
    assert lies("folder", "/srv/granted", "/srv/Granted/a.txt") is False  # a difference of case asks


def test_a_document_or_an_app_lies_only_as_the_same_path() -> None:
    assert lies("document", "/srv/a.txt", "/srv/a.txt") is True
    assert lies("document", "/srv/a.txt", "/srv/a.txt/") is True  # a trailing separator does not matter
    assert lies("app", "C:\\Apps\\x.exe", "C:\\Apps\\x.exe") is True
    assert lies("app", "C:\\Apps\\x.exe", "C:/Apps/x.exe") is True  # in a Windows path both separators are one
    assert lies("app", "C:\\Apps\\x.exe", "C:\\Apps\\y.exe") is False
    assert lies("site", "/srv", "/srv/a") is False
    assert lies(GrantTargetType.FOLDER, "/srv", "/srv/a") is True


def test_an_equal_path_lies_for_every_type_including_a_root() -> None:
    for type in ("folder", "document", "app", "site", "desk"):
        assert lies(type, "/srv/x", "/srv/x") is True
        assert lies(type, "C:\\", "C:/") is True
        assert lies(type, "/", "/") is True


def test_a_trailing_separator_goes_but_a_root_keeps_its_own() -> None:
    assert lies("folder", "/srv/granted/", "/srv/granted/a") is True
    assert lies("folder", "/srv/granted//", "/srv/granted/a") is True
    assert lies("folder", "C:\\Docs\\", "C:\\Docs\\a.txt") is True
    assert lies("folder", "C:\\", "C:\\") is True
    assert lies("folder", "C:\\", "D:\\a") is False
    assert lies("folder", "/", "") is False  # an empty place is no place


def test_backslashes_are_separators_only_in_a_windows_path() -> None:
    # A POSIX name may hold a backslash: "a\\b" is one name, so it is not under "a".
    assert lies("folder", "/srv/a", "/srv/a\\b") is False
    assert lies("folder", "/srv/a\\b", "/srv/a\\b/c") is True
    assert lies("folder", "C:\\Docs", "C:/Docs/a.txt") is True  # a Windows path is read with "/" for "\\"
    assert lies("folder", "\\\\server\\share", "\\\\server\\share\\a") is True
    assert lies("folder", "\\\\server\\share", "\\\\server\\share2\\a") is False


@pytest.mark.parametrize(
    ("type", "target", "place", "expected"),
    [
        ("site", "https://purchase.example.de", "https://Purchase.example.de/orders/7", True),
        ("site", "https://purchase.example.de", "https://purchase.example.de.evil.test/", False),
        ("site", "https://purchase.example.de", "http://purchase.example.de/", False),
        ("document", "https://d.docs.live.net/1/report.docx", "https://d.docs.live.net/1/Report.docx", True),
        ("folder", "/srv/share", "/srv/share/../etc/passwd", False),
        ("folder", "/srv/share", "/srv/share/orders", True),
        ("app", "excel", "EXCEL", True),
    ],
)
def test_matches_a_place_that_names_no_path_here_by_its_text_as_the_gateway_does(
    type: str, target: str, place: str, expected: bool
) -> None:
    assert named(type, target, place) is expected


def test_a_folder_by_text_is_the_folder_itself_or_below_it_and_never_a_sibling_with_the_same_start() -> None:
    assert named("folder", "/srv/share", "/srv/share") is True
    assert named("folder", "/srv/share/", "/srv/share") is True
    assert named("folder", "/srv/share", "/srv/share/") is True
    assert named("folder", "/srv/share", "/SRV/Share/Orders") is True  # by text, without case
    assert named("folder", "/srv/share", "/srv/share-other") is False
    assert named("folder", "/srv/share", "/srv") is False
    assert named("folder", "C:\\Share", "c:/share/a") is True  # both separators
    assert named("folder", "/srv/share", "/srv/share\\..\\x") is False  # a ".." after a backslash counts too
    assert named("folder", "/srv/share", "/srv/share/..a/b") is True  # only a part that is exactly ".." counts


def test_a_document_by_text_is_the_same_text_apart_from_case_separators_and_a_trailing_one() -> None:
    assert named("document", "a/b.docx", "A\\B.docx") is True
    assert named("document", "a/b.docx", "a/b.docx///") is True
    assert named("document", "a/b.docx", "a/c.docx") is False
    assert named("document", "a/b.docx", "a/b.docx/x") is False


def test_a_site_by_origin_ignores_the_path_the_case_of_the_host_and_a_default_port() -> None:
    assert named("site", "https://x.example", "https://x.example:443/a?b#c") is True
    assert named("site", "http://x.example", "http://x.example:80") is True
    assert named("site", "https://x.example", "https://x.example:8443") is False
    assert named("site", "https://x.example:8443", "https://X.example:8443/a") is True
    assert named("site", "https://x.example", "x.example") is True  # no scheme: https
    assert named("site", "x.example", "https://x.example/page") is True
    assert named("site", "https://x.example", "https://y.example") is False
    assert named("site", "https://x.example", "https://user:pw@x.example/") is True  # a login is no part of the origin
    assert named("site", "https://x.example", "https://x.example@evil.example/") is False  # ...and cannot make the host
    assert named("site", "https://x.example", "https://evil.example\\@x.example") is False  # a web URL reads "\\" as "/"


def test_a_site_that_is_no_url_matches_nothing_not_even_itself() -> None:
    assert named("site", "", "") is False
    assert named("site", "https://", "https://") is False
    assert named("site", "nextcloud:files:2", "nextcloud:files:2") is False
    assert named("site", "https://x y.example", "https://x y.example") is False  # a space cannot be in a host
    assert named("site", "https://x.example:99999", "https://x.example:99999") is False  # a port out of range


def test_a_site_reads_an_address_of_ipv6_and_a_unicode_host() -> None:
    assert named("site", "http://[::1]:8080/a", "http://[::1]:8080/b") is True
    assert named("site", "http://[::1]:8080", "http://[::1]:9090") is False
    assert named("site", "https://" + "m" + chr(0xFC) + "nchen.example", "https://xn--mnchen-3ya.example/") is True


def test_a_scheme_that_is_not_a_web_one_has_an_origin_of_null() -> None:
    # PARITY: as in TypeScript, where `new URL("a://h").origin` is the text "null": two hosts of one such scheme match.
    assert named("site", "app://one", "app://two") is True
    assert named("site", "app://one", "https://one") is False


@pytest.mark.parametrize(
    ("type", "target", "place", "expected"),
    [
        ("app", "excel", "Excel", True),
        ("app", "excel", "excel.exe", False),
        ("desk", "Desk 4", "desk 4", True),
        ("desk", "Desk 4", "Desk 4/", False),  # for the other types the text must be the same
        ("anything", "x", "X", True),
    ],
)
def test_the_other_types_match_by_the_same_text_without_case(type: str, target: str, place: str, expected: bool) -> None:
    assert named(type, target, place) is expected
