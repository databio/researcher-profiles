# SNAPGATE module - do not edit. Overwritten on updates.
"""Record versions (``etag``) and the ``If-None-Match`` check.

An ``etag`` names one state of one record as one caller may read it. Clients
compare it for equality and never parse it. The value of a row's ``etag``
field is exactly the value inside the HTTP ``ETag`` header of a read of that
record.
"""

from __future__ import annotations

import hashlib

#: Stands for ``None`` in :func:`short_etag`, so ``None`` and ``""`` differ.
_NONE = "\x01"


def short_etag(*parts: object) -> str:
    """The one version hash: first 20 hex of SHA-256 over ``parts`` joined with NUL."""
    joined = "\x00".join(_NONE if p is None else str(p) for p in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:20]


def quote_etag(etag: str) -> str:
    """The ``ETag`` header value for ``etag``: a strong, quoted tag."""
    return f'"{etag}"'


def etag_matches(if_none_match: str | None, etag: str | None) -> bool:
    """Does an ``If-None-Match`` header name ``etag``?

    Accepts a quoted or bare value, a ``W/`` prefix, a comma list and ``*``.
    """
    if not if_none_match or not etag:
        return False
    for raw in if_none_match.split(","):
        tag = raw.strip()
        if tag == "*":
            return True
        if tag.startswith("W/"):
            tag = tag[2:]
        if tag.strip('"') == etag:
            return True
    return False


__all__ = ["etag_matches", "quote_etag", "short_etag"]
