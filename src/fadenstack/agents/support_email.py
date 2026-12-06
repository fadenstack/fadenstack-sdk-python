"""The address a "Report a problem" mail goes to (0.3.1). It must be one plain address, so that a machine policy or a host option
cannot add a recipient, a bcc or a body to the draft (OWASP ASVS 5.0 V1). TypeScript: `@fadenstack/agents` `supportEmail.ts`.
.NET: `Fadenstack.Agents/SupportAddress.cs` (`SupportEmail`). The same rule in the .NET SDK.
"""

from __future__ import annotations

import re
from typing import Final, TypeGuard

__all__ = ["DEFAULT_SUPPORT_EMAIL", "SUPPORT_EMAIL_MAX_LENGTH", "is_support_email"]

DEFAULT_SUPPORT_EMAIL: Final = "support@fadenstack.com"
"""The address of Fadenstack's own support: the standalone default (never used in governed mode)."""

SUPPORT_EMAIL_MAX_LENGTH: Final = 254
"""The longest address, in characters (RFC 5321)."""

# Used with `fullmatch`: Python's `$` would also match before a final line break, which JavaScript's does not.
_PATTERN: Final = re.compile(r"[A-Za-z0-9._+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")


def is_support_email(value: object) -> TypeGuard[str]:
    r"""Whether `value` is one plain mail address: `^[A-Za-z0-9._+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$`, at most 254 chars.
    A `?`, `&`, `%`, `,`, a space, a line break or a second address makes it false. No trimming: a value with a space around it
    is refused. TypeScript: `isSupportEmail`."""
    return isinstance(value, str) and len(value) <= SUPPORT_EMAIL_MAX_LENGTH and _PATTERN.fullmatch(value) is not None
