"""HTTP helpers of the connection layer. TypeScript: `@fadenstack/client` `http/`."""

from fadenstack.client.http.route_template import route_template
from fadenstack.client.http.transport import (
    BYPASS_SUPPORTS,
    CLIENT_SUPPORTS_HEADER,
    FadenstackTransport,
    RequestSpec,
    is_loopback,
    is_step_up_challenge,
    json_request,
    redirect_error,
    require_secure_url,
)

__all__ = [
    "BYPASS_SUPPORTS",
    "CLIENT_SUPPORTS_HEADER",
    "FadenstackTransport",
    "RequestSpec",
    "is_loopback",
    "is_step_up_challenge",
    "json_request",
    "redirect_error",
    "require_secure_url",
    "route_template",
]
