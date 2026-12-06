"""How a failed response becomes a typed error. TypeScript: `@fadenstack/client` `http/errorReader.ts`.

It reads an `httpx2.Response` where TypeScript reads a `fetch` `Response`; `Retry-After` is a `timedelta`
(TypeScript: `retryAfterMs`).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, NoReturn, cast

import httpx2

from fadenstack.client.errors import (
    FadenstackApiError,
    FadenstackAuthenticationError,
    FadenstackPermissionError,
    FadenstackRateLimitedError,
)

__all__ = ["ParsedError", "parse_error", "retry_after", "to_api_error"]


@dataclass(frozen=True, slots=True)
class ParsedError:
    """An error body's fields: the gateway's OpenAI shape (`error`) or the backend's `detail`."""

    message: str
    code: str | None = None
    type: str | None = None
    param: str | None = None
    faden: dict[str, Any] | None = None
    """The gateway's `faden` block, e.g. a refusal's `governance`."""


def _str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _obj(value: object) -> dict[str, Any] | None:
    return cast("dict[str, Any]", value) if isinstance(value, dict) else None


def _no_constant(name: str) -> NoReturn:
    raise ValueError(name)  # JSON has no NaN or Infinity


def parse_error(body: str, fallback: str) -> ParsedError:
    """The fields of an error body: the gateway's OpenAI shape, or the backend's `detail` (a message, an object, or
    FastAPI's list of validation errors); the fallback where the body says nothing. TypeScript: `parseError`."""
    try:
        root: object = json.loads("{}" if body.strip() == "" else body, parse_constant=_no_constant)
    except ValueError:
        return ParsedError(message=fallback if body.strip() == "" else _truncate(body))
    top = _obj(root)
    faden = _obj(top.get("faden")) if top is not None else None
    error = _obj(top.get("error")) if top is not None else None
    if error is not None:
        message = _str(error.get("message"))
        return ParsedError(
            message=fallback if message is None else message,
            code=_str(error.get("code")),
            type=_str(error.get("type")),
            param=_str(error.get("param")),
            faden=faden,
        )
    detail = top.get("detail") if top is not None else None
    detail_obj = _obj(detail)
    if detail_obj is not None:
        message = _str(detail_obj.get("message"))
        return ParsedError(message=fallback if message is None else message, code=_str(detail_obj.get("code")), faden=faden)
    if isinstance(detail, str):
        return ParsedError(message=detail, faden=faden)
    if isinstance(detail, list):
        # FastAPI's validation errors: [{ loc, msg, type }, ...]
        messages = [m for d in cast("list[Any]", detail) if (m := _msg(d))]
        return ParsedError(message="; ".join(messages) if messages else fallback, code="validation_error", faden=faden)
    return ParsedError(message=fallback)


def _msg(entry: object) -> str | None:
    found = _obj(entry)
    return _str(found.get("msg")) if found is not None else None


def to_api_error(response: httpx2.Response, body: str) -> FadenstackApiError:
    """The typed error for a failed response, from its status and body. TypeScript: `toApiError`."""
    status = response.status_code
    parsed = parse_error(body, f"{status} {response.reason_phrase}".strip())
    if status == 401:
        return FadenstackAuthenticationError(
            status, parsed.message, code=parsed.code, type="authentication_error", param=parsed.param
        )
    if status == 403:
        return FadenstackPermissionError(status, parsed.message, code=parsed.code, type=parsed.type, param=parsed.param)
    if status == 429:
        return FadenstackRateLimitedError(status, parsed.message, parsed.code, retry_after(response.headers))
    return FadenstackApiError(status, parsed.message, code=parsed.code, type=parsed.type, param=parsed.param)


def retry_after(headers: httpx2.Headers, now: datetime | None = None) -> timedelta | None:
    """`Retry-After` as a duration: seconds, or an HTTP date. TypeScript: `retryAfterMs` (milliseconds)."""
    value = headers.get("retry-after")
    if not value:
        return None
    seconds = _number(value)
    if seconds is not None and math.isfinite(seconds):
        return _non_negative(seconds)
    try:
        date = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if date.tzinfo is None:
        date = date.replace(tzinfo=UTC)
    moment = now if now is not None else datetime.now(UTC)
    return max(timedelta(0), date - moment)


def _number(text: str) -> float | None:
    """JavaScript's `Number(text)` for the plain decimal forms a header carries."""
    stripped = text.strip()
    if stripped == "":
        return 0.0
    if "_" in stripped:
        return None
    try:
        return float(stripped)
    except ValueError:
        return None


def _non_negative(seconds: float) -> timedelta:
    try:
        return timedelta(seconds=max(0.0, seconds))
    except OverflowError:
        return timedelta.max


def _truncate(text: str) -> str:
    return text if len(text) <= 300 else f"{text[:300]}..."
