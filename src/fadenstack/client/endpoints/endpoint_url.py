"""The routes of an OpenAI-compatible endpoint, relative to its base (which includes `/v1`, the OpenAI convention):
`{base}/chat/completions` and `{base}/models`, with or without a trailing slash on the base. Azure OpenAI's v1 API is the
same shape under `https://{resource}.openai.azure.com/openai/v1`. Never the transport's `gateway()`, which puts `v1/...` under
the server and would double it here.

TypeScript: `@fadenstack/client` `endpoints/endpointUrl.ts`. .NET: `EndpointUrl`.

A bad address is a `ValueError` (TypeScript: a `TypeError`), as for the other bad arguments of this SDK.
"""

from __future__ import annotations

import re
from typing import Final

import httpx2

__all__ = ["endpoint_base", "endpoint_chat_completions", "endpoint_models", "endpoint_origin", "endpoint_root", "endpoint_route"]

_ADDRESS: Final = "An endpoint's address is an absolute http or https URL."
_DEFAULT_PORTS: Final = {"http": 80, "https": 443, "ws": 80, "wss": 443, "ftp": 21}
_LEADING_SLASHES: Final = re.compile(r"^/+")


def _without_trailing_slashes(path: str) -> str:
    """`re.sub("/+$", "", path)` in one pass: as in `re`, `$` also matches before a final line feed, which stays."""
    feed = path.endswith("\n")
    return (path[:-1] if feed else path).rstrip("/") + ("\n" if feed else "")


def _origin(url: httpx2.URL) -> str:
    """The origin of a parsed URL as a browser writes it: scheme, host and a port that is not the scheme's own."""
    scheme = url.scheme
    if scheme not in _DEFAULT_PORTS or url.raw_host == b"":
        return "null"
    host = url.raw_host.decode("ascii").lower()
    if ":" in host:
        host = f"[{host}]"
    port = url.port
    return f"{scheme}://{host}" if port is None or port == _DEFAULT_PORTS[scheme] else f"{scheme}://{host}:{port}"


def endpoint_base(base_url: str | httpx2.URL) -> httpx2.URL:
    """The base with exactly one trailing slash; raises a `ValueError` for anything but an absolute http(s) URL without
    query, fragment or user info. TypeScript: `endpointBase` (a `TypeError`)."""
    text = str(base_url)
    try:
        url = httpx2.URL(text)
    except httpx2.InvalidURL:
        raise ValueError(_ADDRESS) from None
    if url.scheme not in ("http", "https") or url.raw_host == b"":
        raise ValueError(_ADDRESS)
    if "?" in text or "#" in text:
        raise ValueError("An endpoint's address has no query or fragment: give its base, such as https://host/v1.")
    if url.username != "" or url.password != "":
        # A key in the address would be written wherever the address is (settings, logs): it goes into the key provider.
        raise ValueError("An endpoint's address carries no user name or password: give the key separately.")
    path = url.raw_path.decode("ascii") or "/"
    return httpx2.URL(f"{_origin(url)}{_without_trailing_slashes(path)}/")


def endpoint_chat_completions(base_url: str | httpx2.URL) -> httpx2.URL:
    """`{base}/chat/completions`. TypeScript: `endpointChatCompletions`."""
    return endpoint_route(base_url, "chat/completions")


def endpoint_models(base_url: str | httpx2.URL) -> httpx2.URL:
    """`{base}/models`. TypeScript: `endpointModels`."""
    return endpoint_route(base_url, "models")


def endpoint_route(base_url: str | httpx2.URL, relative: str) -> httpx2.URL:
    """A route under the base: `endpoint_route(base, "models")`. TypeScript: `endpointRoute`."""
    return endpoint_base(base_url).join(_LEADING_SLASHES.sub("", relative))


def endpoint_root(base_url: str | httpx2.URL, relative: str) -> httpx2.URL:
    """A route at the server's root rather than under the OpenAI base: Ollama's `/api/show`, vLLM's `/version`, LM Studio's
    `/api/v0/models/{model}`. The base's last `/v1` (and anything after it) is left out; a base without one keeps its path.
    TypeScript: `endpointRoot`."""
    base = endpoint_base(base_url)
    path = base.raw_path.decode("ascii")
    at = path.lower().rfind("/v1/")
    root = path[: at + 1] if at >= 0 else path
    return httpx2.URL(f"{_origin(base)}{root}").join(_LEADING_SLASHES.sub("", relative))


def endpoint_origin(url: str | httpx2.URL) -> str:
    """The origin (scheme, host, port) a key may go to: requests and redirects never leave it. TypeScript:
    `endpointOrigin`."""
    try:
        parsed = httpx2.URL(str(url))
    except httpx2.InvalidURL:
        raise ValueError("Invalid URL") from None
    return _origin(parsed).lower()
