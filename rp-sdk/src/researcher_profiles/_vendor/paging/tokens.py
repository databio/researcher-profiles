"""Page tokens: where the next page starts, usable only with the query that made it.

A token carries where the last page stopped plus a hash of the filters it was
made under. Reusing it with other filters is a ``page_token_mismatch``, never
a page of another query's results. Anyone can decode a token, so it carries no
authority: every page re-runs the route's checks.

The position is yours to choose: a keyset ``{"k": [year, id]}`` does not skip
or repeat rows when data changes; an offset ``{"o": 40}`` may. ``page_size``
is not in the hash, so the server does not refuse a token when ``page_size``
changes; the GA4GH paging guide tells clients to start again from the first
page if they change it. Tokens do not expire, but that guide tells clients to
assume one lasts 48 hours.
"""

import base64
import hashlib
import json
from typing import Any

from .errors import PagingError

# The GA4GH paging guide: tokens must not exceed 1024 characters.
MAX_TOKEN_LENGTH: int = 1024


def _filters_hash(filters: dict[str, Any]) -> str:
    canonical = json.dumps(
        filters, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def encode_token(position: dict[str, Any], filters: dict[str, Any]) -> str:
    """Make the ``page_token`` for the next page.

    Example:
        >>> token = encode_token({"o": 40}, {"q": "cells"})
        >>> decode_token(token, {"q": "cells"})
        {'o': 40}

    Args:
        position: Where the next page starts, as JSON-ready values. The key
            ``q`` is reserved for the filters hash.
        filters: The query's filters; dates and the like are hashed as ``str``.

    Returns:
        An opaque URL-safe token of at most ``MAX_TOKEN_LENGTH`` characters.

    Raises:
        ValueError: If ``position`` uses the key ``q``, or the token would be
            longer than ``MAX_TOKEN_LENGTH``.
    """
    if "q" in position:
        raise ValueError(
            "a token position may not use the key 'q', which holds the filters hash; "
            'use another key, such as {"k": [created, id]}'
        )
    payload = {**position, "q": _filters_hash(filters)}
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    if len(token) > MAX_TOKEN_LENGTH:
        raise ValueError(
            f"page token is {len(token)} characters, over {MAX_TOKEN_LENGTH}; "
            "keep the position smaller, such as a sort key and an id"
        )
    return token


def _token_error(message: str) -> PagingError:
    return PagingError(message, code="page_token_mismatch", hint="Start again without a page_token")


def decode_token(token: str, filters: dict[str, Any]) -> dict[str, Any]:
    """Read the position a ``page_token`` carries.

    Args:
        token: The ``page_token`` the caller sent.
        filters: This request's filters, which must match the token's.

    Returns:
        The position given to ``encode_token``.

    Raises:
        PagingError: ``page_token_mismatch`` if the token is not one this
            server made, or was made under other filters.
    """
    shown = token if len(token) <= 40 else token[:40] + "..."
    try:
        pad = "=" * (-len(token) % 4)
        payload = json.loads(base64.urlsafe_b64decode(token + pad))
    except (ValueError, TypeError) as e:
        raise _token_error(f"page_token {shown!r} is not a token this server made") from e
    if not isinstance(payload, dict) or payload.pop("q", None) != _filters_hash(filters):
        raise _token_error(f"page_token {shown!r} was made for another query or other filters")
    return payload


__all__: list[str] = ["MAX_TOKEN_LENGTH", "decode_token", "encode_token"]
