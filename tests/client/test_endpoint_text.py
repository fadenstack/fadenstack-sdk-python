"""What of an endpoint's own words the SDK keeps, and the endpoint's errors. TypeScript: `endpoints/endpointText.ts` and
`endpoints/endpointErrors.ts`, which have no test file of their own (`endpointClient.test.ts` reaches them through the
transport); these cases are written for the port."""

import pytest

from fadenstack.client.endpoints.endpoint_errors import (
    EndpointContextLengthError,
    EndpointKeyRejectedError,
    EndpointModelNotFoundError,
    EndpointNotCompatibleError,
    EndpointOriginRefusedError,
    EndpointPlainHttpRefusedError,
    EndpointUnreachableError,
    PlainHttpRefusal,
    ServerCertificateError,
)
from fadenstack.client.endpoints.endpoint_text import clean_endpoint_text, safe_endpoint_code
from fadenstack.client.errors import FadenstackApiError, FadenstackError, FadenstackUnreachableError


def test_a_code_is_kept_only_when_it_is_a_plain_token() -> None:
    assert safe_endpoint_code("context_length_exceeded") == "context_length_exceeded"
    assert safe_endpoint_code("a" * 64) == "a" * 64
    assert safe_endpoint_code("a" * 65) is None
    assert safe_endpoint_code("raw='{...}'") is None
    assert safe_endpoint_code("ok\n") is None
    assert safe_endpoint_code("") is None
    assert safe_endpoint_code(None) is None


def test_the_text_loses_control_characters_and_is_cut_at_300() -> None:
    assert clean_endpoint_text("  a\x00b\nc\x7fd\x85e  ") == "a b c d e"
    assert clean_endpoint_text("   ") is None
    assert clean_endpoint_text(None) is None
    assert clean_endpoint_text("x" * 300) == "x" * 300
    assert clean_endpoint_text("x" * 301) == "x" * 300 + "..."


@pytest.mark.parametrize(
    ("error", "type_"),
    [
        (EndpointKeyRejectedError(401, "m", "c"), "authentication_error"),
        (EndpointOriginRefusedError(403, "m", "c"), "permission_error"),
        (EndpointNotCompatibleError(404, "m", "c"), "not_compatible"),
        (EndpointModelNotFoundError(404, "m", "c"), "model_not_found"),
        (EndpointContextLengthError(400, "m", "c"), "context_length_exceeded"),
    ],
)
def test_a_status_error_has_its_type_and_code(error: FadenstackApiError, type_: str) -> None:
    assert (error.type, error.code, str(error)) == (type_, "c", "m")


def test_the_other_errors_are_what_they_are_named() -> None:
    assert isinstance(EndpointUnreachableError("x"), FadenstackUnreachableError)
    assert isinstance(ServerCertificateError("x"), FadenstackError)
    refused = EndpointPlainHttpRefusedError(PlainHttpRefusal.NO_OPT_IN, "m")
    assert refused.reason == "noOptIn"
    assert str(refused) == "m"
