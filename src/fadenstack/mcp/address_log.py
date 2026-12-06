"""Keeps the address of an MCP server's connection out of the logs: its query, its fragment and any user name or password, which
is where a token is often put. Python-only.

`httpx2` logs every request at INFO (`HTTP Request: POST http://host/mcp?token=... "HTTP/1.1 200 OK"`) and the `mcp` package logs
the endpoint it connects to. TypeScript logs no address. A `logging.Filter` on those two loggers rewrites a record that carries
the address of one of this module's open connections; nothing else in the process is touched, and no logger's level is changed.

PARITY: TypeScript logs no address at all, so there is nothing there to take out.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from typing import Final

import httpx2

__all__ = ["install_address_filter", "watch_address"]

_LOGGERS: Final = ("httpx2", "mcp.client.streamable_http")
"""The loggers that print an address: the HTTP client's request line, and the `mcp` client's "Connecting to ... endpoint"."""

_URL: Final = re.compile(r"https?://[^\s\"'<>]+")

_Key = tuple[str, str, int, str]

_open: dict[_Key, int] = {}
_gate = threading.Lock()


def _key_of(url: httpx2.URL) -> _Key | None:
    if url.scheme not in ("http", "https") or url.host == "":
        return None
    port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
    return url.scheme, url.host.lower(), port, url.path.rstrip("/") or "/"


def watch_address(url: httpx2.URL) -> Callable[[], None]:
    """Notes that a connection to `url` is open, so its address is shortened wherever the two loggers print it; returns the call
    that says it is closed (safe to call twice)."""
    key = _key_of(url)
    if key is None:
        return lambda: None
    with _gate:
        _open[key] = _open.get(key, 0) + 1
    done = False

    def release() -> None:
        nonlocal done
        if done:
            return
        done = True
        with _gate:
            left = _open.get(key, 0) - 1
            if left > 0:
                _open[key] = left
            else:
                _open.pop(key, None)

    return release


def _shortened(text: str) -> str:
    """`text` with the address of every open connection in it, without the user name, password, query and fragment."""

    def one(found: re.Match[str]) -> str:
        raw = found.group(0)
        try:
            url = httpx2.URL(raw)
        except httpx2.InvalidURL:
            return raw
        key = _key_of(url)
        with _gate:
            ours = key is not None and key in _open
        if not ours:
            return raw
        return str(url.copy_with(query=None, fragment=None, userinfo=b""))

    return _URL.sub(one, text)


class _AddressFilter(logging.Filter):
    """Rewrites the message of a record that has the address of one of this module's connections in it."""

    def filter(self, record: logging.LogRecord) -> bool:
        with _gate:
            nothing_open = not _open
        if nothing_open:
            return True
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            return True  # a record the logger itself cannot format is not ours to touch
        if "://" not in message:
            return True
        shortened = _shortened(message)
        if shortened != message:
            record.msg = shortened
            record.args = ()
        return True


def install_address_filter() -> None:
    """Puts the filter on the two loggers, once (a second call changes nothing). A logger's level and handlers are left as the
    app set them."""
    for name in _LOGGERS:
        logger = logging.getLogger(name)
        if not any(isinstance(f, _AddressFilter) for f in logger.filters):
            logger.addFilter(_AddressFilter())
