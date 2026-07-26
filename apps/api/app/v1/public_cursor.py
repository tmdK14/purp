"""Opaque keyset cursor for public, unauthenticated marketplace pagination.

The cursor is a base64url-encoded JSON object ``{"s": sort, "v": value, "i":
id}``: the sort key the page was rendered under, the sort column's value at
the last row of that page (a decimal or datetime string, or ``null`` when the
row's sort value is ``NULL``), and that row's tie-breaking id. Callers must
never construct or parse this by hand -- it carries no guarantee about its
internal shape beyond what these two functions promise.

A cursor minted for one sort key is meaningless against another: paging while
switching ``sort`` would silently reorder mid-scroll and produce a keyset
comparison against the wrong column. ``decode_cursor`` therefore requires the
caller to declare which sort it expects and rejects any mismatch the same way
it rejects a malformed cursor -- a typed 422, never a 500 or a silently wrong
page.
"""
from __future__ import annotations

import base64
import binascii
import json

from .errors import ErrorCode, V1Error


def _cursor_error(message: str) -> V1Error:
    return V1Error(422, ErrorCode.CURSOR_INVALID, message)


def encode_cursor(sort_key: str, value: str | None, last_id: int) -> str:
    """Encode a keyset position as an opaque base64url token."""
    payload = json.dumps(
        {"s": sort_key, "v": value, "i": last_id}, separators=(",", ":")
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(raw: str, *, expected_sort: str) -> tuple[str | None, int]:
    """Decode and validate a cursor minted by ``encode_cursor``.

    Raises a typed 422 ``V1Error`` (never an unhandled exception) when the
    token is malformed, non-JSON, missing a required field, of the wrong
    shape, or was minted under a different ``sort``.
    """
    if not raw:
        raise _cursor_error("cursor is empty")
    padded = raw + "=" * (-len(raw) % 4)
    try:
        payload = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, ValueError) as error:
        raise _cursor_error("cursor is not valid base64url") from error
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise _cursor_error("cursor is not valid JSON") from error
    if not isinstance(data, dict):
        raise _cursor_error("cursor payload must be a JSON object")

    sort_key = data.get("s")
    if sort_key != expected_sort:
        raise _cursor_error(
            f"cursor was minted for sort={sort_key!r}, expected {expected_sort!r}"
        )

    value = data.get("v")
    if value is not None and not isinstance(value, str):
        raise _cursor_error("cursor value must be a string or null")

    last_id = data.get("i")
    if not isinstance(last_id, int) or isinstance(last_id, bool):
        raise _cursor_error("cursor id must be an integer")

    return value, last_id
