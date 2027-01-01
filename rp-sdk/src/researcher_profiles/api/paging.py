"""GA4GH paging for every list endpoint: ``{results, pagination}``.

Two kinds, one envelope (GA4GH-REC-01 and the GA4GH schema registry's
``PagedResponse``):

- page-based, ``?page=`` (from 0) and ``?page_size=``, answered with
  ``pagination.page``, ``page_size``, ``total`` and ``total_pages``: for
  listings with a real total;
- token-based, ``?page_token=`` and ``?page_size=``, answered with
  ``pagination.next_page_token`` (``null`` on the last page): for large or
  changing sets.

``page_size`` is clamped, never refused; ``pagination.page_size`` is the value
used and ``note`` says when it was lowered.

Filters are exact matches on the field of the same name in the result row.
Different parameters AND together; a repeated parameter ORs its values.
Identifiers match exactly; human text (an affiliation) matches after trimming,
ignoring case. A query parameter a route does not know is a 400
``invalid_argument``, never silently ignored.

Sort order is fixed per endpoint and ends in a unique key, so pages do not
overlap. A page-based list can shift if the data changes between pages. Every
page re-runs the route's authorization; nothing here caches per caller.

The code is the lab's shared ``paging`` package, vendored from api-vitals
into ``_vendor/paging`` (re-vendor with ``scripts/vendor-paging.sh``). This
module keeps rp-sdk's names, and its errors are rp-sdk's :class:`Invalid`.
"""

from __future__ import annotations

from typing import Iterable, Optional

from fastapi import Query, Request

from .._vendor.paging import server as _shared
from .._vendor.paging.errors import PagingError
from .._vendor.paging.server import (
    PAGE_PARAMS,
    TOKEN_PARAMS,
    PageRequest,
    clamp_note,
    paged_from_sql,
    paginate,
    sql_window,
)
from ..errors import Invalid
from ..models.api import Paged, Pagination


def as_invalid(e: PagingError) -> Invalid:
    """The shared package's error as rp-sdk's :class:`Invalid`, same code and hint."""
    return Invalid(e.message, code=e.code, hint=e.hint)


def page_params(default: int = 100, maximum: int = 500, filters: Optional[Iterable[str]] = None):
    """FastAPI dependency: ``?page=`` (from 0) and ``?page_size=``, clamped to ``maximum``.

    With ``filters`` (the route's own query parameter names), any other
    parameter is a 400 first (:func:`reject_unknown_params`). Without, the
    route checks its parameters itself.
    """
    allowed = None if filters is None else PAGE_PARAMS | set(filters)

    def dep(
        request: Request,
        page: int = Query(0, ge=0),
        page_size: int = Query(default, ge=1),
    ) -> PageRequest:
        if allowed is not None:
            reject_unknown_params(request, allowed)
        return PageRequest(page=page, page_size=min(page_size, maximum), asked=page_size)

    return dep


def page_request(page: int = 0, page_size: int = 100, maximum: int = 1000) -> PageRequest:
    """A :class:`PageRequest` built outside FastAPI (MCP tools, in-process callers)."""
    try:
        return _shared.page_request(page, page_size, maximum)
    except PagingError as e:
        raise as_invalid(e) from None


def reject_unknown_params(request: Request, allowed: Iterable[str]) -> None:
    """400 ``invalid_argument`` on a query parameter this route does not know.

    FastAPI ignores unknown parameters, which let a caller send ``?orcid=``
    believing it filtered. A typo'd filter must fail loudly, not return
    everything.
    """
    try:
        _shared.reject_unknown_params(request, allowed)
    except PagingError as e:
        raise as_invalid(e) from None


__all__ = [
    "PAGE_PARAMS",
    "TOKEN_PARAMS",
    "PageRequest",
    "Paged",
    "Pagination",
    "as_invalid",
    "clamp_note",
    "page_params",
    "page_request",
    "paged_from_sql",
    "paginate",
    "reject_unknown_params",
    "sql_window",
]
