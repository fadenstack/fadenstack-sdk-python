"""What of an endpoint's own words about an error the SDK keeps, and where (sdk 0.3.1-rc.4; OWASP ASVS 5.0 V16.2, V16.5.1):
they can echo what was sent (Ollama's "error parsing tool call: raw='{...}'"), so they never go into an error's message.
TypeScript: `@fadenstack/client` `endpoints/endpointText.ts`. .NET: the same in `EndpointTransport` (`SafeCode`,
`CleanText`)."""

from __future__ import annotations

import re
from typing import Final

__all__ = ["clean_endpoint_text", "safe_endpoint_code"]

_CODE_PATTERN: Final = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_CONTROL: Final = re.compile("[\u0000-\u001f\u007f-\u009f]")


def safe_endpoint_code(code: str | None) -> str | None:
    """An endpoint's error code when it is a plain token (`A-Za-z0-9_.:-`, at most 64 characters), else None: a code can be
    any text. TypeScript: `safeEndpointCode`."""
    return code if code is not None and _CODE_PATTERN.fullmatch(code) else None


def clean_endpoint_text(text: str | None) -> str | None:
    """The endpoint's text for `FadenstackError.endpoint_message`: control characters out, at most 300 characters; None when
    empty. TypeScript: `cleanEndpointText`."""
    clean = _CONTROL.sub(" ", text or "").strip()
    if clean == "":
        return None
    return clean if len(clean) <= 300 else f"{clean[:300]}..."
