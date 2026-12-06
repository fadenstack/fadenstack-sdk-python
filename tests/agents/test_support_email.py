"""The "Report a problem" address (0.3.1): it must be one plain address, so a policy or an option cannot add a recipient, a bcc
or a body to the draft (OWASP ASVS 5.0 V1). The same rule in the .NET SDK; the UI package tests it again with the sheet.
TypeScript: `test/supportEmail.test.ts`.

Added for the port: the cases of the pattern that the TypeScript test leaves to the .NET one, and the wrong kinds of value.
"""

import pytest

from fadenstack.agents.support_email import DEFAULT_SUPPORT_EMAIL, SUPPORT_EMAIL_MAX_LENGTH, is_support_email


def test_accepts_one_plain_address_and_fadenstack_s_own() -> None:
    assert is_support_email("a@b.example") is True
    assert is_support_email(DEFAULT_SUPPORT_EMAIL) is True


@pytest.mark.parametrize(
    "value",
    [
        "a@b.example?bcc=x@y.example",
        "a@b.example,c@d.example",
        "a b@c.example",
        "a@b.example\n",
        "a@b.example\r\nBcc: x@y.example",
        "100%@b.example",
    ],
)
def test_refuses_what_could_add_a_recipient_a_bcc_or_a_body_to_a_draft(value: str) -> None:
    assert is_support_email(value) is False


def test_allows_254_characters_and_refuses_255() -> None:
    def of(length: int) -> str:
        return f"{'a' * (length - 10)}@b.example"

    assert SUPPORT_EMAIL_MAX_LENGTH == 254
    assert is_support_email(of(254)) is True
    assert is_support_email(of(255)) is False


# Added for the port.


def test_the_default_is_fadenstack_s_support_address() -> None:
    assert DEFAULT_SUPPORT_EMAIL == "support@fadenstack.com"


@pytest.mark.parametrize("value", ["a.b+c_d-e@sub.b-c.example", "A@B.CO", "a@b.c.d.e"])
def test_accepts_the_characters_of_the_pattern(value: str) -> None:
    assert is_support_email(value) is True


@pytest.mark.parametrize(
    "value",
    [
        "",
        "@b.example",
        "a@",
        "a@b",
        "a@.example",
        "a@b..example",
        "a@b.example.",
        "a@@b.example",
        "a@b_c.example",
        " a@b.example",
        "a@b.example ",
        "\ta@b.example",
        "a@b.example\n\n",
        "ä@b.example",
        "a@b.äxample",
        "a@b.example&x=1",
        "a@b.example%0d",
        "<a@b.example>",
    ],
)
def test_refuses_what_the_pattern_does_not_take(value: str) -> None:
    assert is_support_email(value) is False


@pytest.mark.parametrize("value", [None, 7, ["a@b.example"], b"a@b.example", object()])
def test_refuses_what_is_no_text(value: object) -> None:
    assert is_support_email(value) is False
