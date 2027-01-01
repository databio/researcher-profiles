"""Opaque page tokens, bound to the query that made them.

A ``page_token`` carries where the last page stopped plus a hash of the filters it was
made under. Reusing it with different filters is a 400 ``page_token_mismatch``,
not a page of some other query's results. A token can be decoded by anyone,
so it carries no authority: every page re-runs the route's gates.

A keyset token, ``{"k": [year, paper_id], "q": hash}``, does not skip or
repeat rows when the corpus changes between pages. ``page_size`` is not part
of the hash, so a caller may change it between pages.

The code is the shared ``paging`` package's (``_vendor/paging/tokens.py``);
here its errors are rp-sdk's :class:`Invalid`.
"""

from __future__ import annotations

from typing import Any

from .._vendor.paging import tokens as _shared
from .._vendor.paging.errors import PagingError
from .._vendor.paging.tokens import encode_token
from .paging import as_invalid


def decode_token(token: str, filters: dict[str, Any]) -> dict[str, Any]:
    """The position a token carries; ``Invalid(code="page_token_mismatch")`` if not this query's."""
    try:
        return _shared.decode_token(token, filters)
    except PagingError as e:
        raise as_invalid(e) from None


__all__ = ["decode_token", "encode_token"]
