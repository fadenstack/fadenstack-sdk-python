"""The route a request is logged with. TypeScript: `@fadenstack/client` `http/routeTemplate.ts`. .NET:
`Fadenstack.Client/Http/RouteTemplate.cs`."""

from __future__ import annotations

import re
from typing import Final
from urllib.parse import urlsplit

import httpx2

__all__ = ["route_template"]

_VERSION: Final = re.compile(r"v[0-9]+")
_WORD: Final = re.compile(r"[a-z_-]+")


def route_template(url: str | httpx2.URL) -> str:
    """A request's route as it may be logged: the path without its query, with every segment that is not a plain
    lower-case word (an id, a file name, anything with a digit or a capital) replaced by `{id}`:
    `/v1/sessions/{id}/messages`. The other SDKs do the same, so all log the same `Route` field. Ids and names stay out
    of the log, and so does a key that some proxies keep in an endpoint's base path."""
    path = url.raw_path.decode("ascii").split("?", 1)[0] if isinstance(url, httpx2.URL) else urlsplit(url).path
    segments = ["{id}" if not _is_word(segment) else segment for segment in path.split("/") if segment]
    return "/" + "/".join(segments)


def _is_word(segment: str) -> bool:
    """A name of the API (`agents`, `agent-tokens`, `v1`), or an agent's slug without digits."""
    if len(segment) == 0 or len(segment) > 40:
        return False
    if _VERSION.fullmatch(segment):
        return True
    return _WORD.fullmatch(segment) is not None
