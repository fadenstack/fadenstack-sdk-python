"""The Fadenstack server connection: the gateway's chat, agent sign-in, the agent resource, typed errors.
TypeScript: `@fadenstack/client`. .NET: `Fadenstack.Client`.

The names exported here are the TypeScript package's `index.ts` exports, in `snake_case` for functions (see PORTING.md).
"""

from fadenstack.client.errors import (
    ErrorCodes,
    FadenstackApiError,
    FadenstackAuthenticationError,
    FadenstackBadCredentialsError,
    FadenstackError,
    FadenstackHttpsRequiredError,
    FadenstackPairingPageElsewhereError,
    FadenstackPermissionError,
    FadenstackRateLimitedError,
    FadenstackSignInRequiredError,
    FadenstackStreamError,
    FadenstackUnreachableError,
    PictureRefusal,
    host_transport_error,
    is_agent_disabled,
    is_cancelled_error,
    is_images_disabled,
    is_network_failure,
    picture_refusal_of,
)
from fadenstack.client.governance import ChatOutcome, GovernanceNotice, is_refusal, read_notice

__all__ = [
    "ChatOutcome",
    "ErrorCodes",
    "FadenstackApiError",
    "FadenstackAuthenticationError",
    "FadenstackBadCredentialsError",
    "FadenstackError",
    "FadenstackHttpsRequiredError",
    "FadenstackPairingPageElsewhereError",
    "FadenstackPermissionError",
    "FadenstackRateLimitedError",
    "FadenstackSignInRequiredError",
    "FadenstackStreamError",
    "FadenstackUnreachableError",
    "GovernanceNotice",
    "PictureRefusal",
    "host_transport_error",
    "is_agent_disabled",
    "is_cancelled_error",
    "is_images_disabled",
    "is_network_failure",
    "is_refusal",
    "picture_refusal_of",
    "read_notice",
]
