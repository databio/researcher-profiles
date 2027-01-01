"""Paging for FastAPI list routes and MCP tools.

Page-based (``page_params``) suits a listing with a real, cheap total.
Token-based (``token_params``) suits a large or changing set, such as a
newest-first feed, and any list that cannot count its total cheaply.

A route names every other query parameter it reads in ``filters``, and any
parameter outside them and the paging names is a 400. FastAPI on its own
ignores unknown parameters, so a caller still sending ``limit`` or ``cursor``
would quietly get page 1 at the default size.

A ``page_size`` above the maximum is lowered to it; one below 1 is a 422.
``pagination.page_size`` reports the value used and ``note`` says when it was
lowered; a route's own ``note`` is added after that. Lowering is the lab's
rule for internal and MCP routes. A public API facing GA4GH clients should
refuse an oversized ``page_size`` with a 400 instead, which this package does
not do yet.

Ranked (semantic or hybrid) search returns one top-N page:
``token_page(rows, req, None, filters)`` with no total.

Sort order is fixed per route and ends in a unique key, so pages do not
overlap. A page-based list can shift if the data changes between pages; say
so in the route's docs.

A page token carries no authority, so every page re-runs the route's authorization.
"""

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from fastapi import Query, Request

from .errors import PagingError, unknown_names_message
from .models import Paged, Pagination
from .tokens import MAX_TOKEN_LENGTH, decode_token, encode_token

T = TypeVar("T")

PAGE_PARAMS: frozenset[str] = frozenset({"page", "page_size"})
TOKEN_PARAMS: frozenset[str] = frozenset({"page_token", "page_size"})


@dataclass(frozen=True)
class PageRequest:
    """What a page-based list was asked for, with ``page_size`` lowered to the maximum.

    Attributes:
        page: The page number, from 0.
        page_size: The page size to use, after lowering to the maximum.
        asked: The page size the caller sent, for the clamp note.
    """

    page: int
    page_size: int
    asked: int


@dataclass(frozen=True)
class TokenRequest:
    """What a token-based list was asked for, with ``page_size`` lowered to the maximum.

    Attributes:
        page_token: The token from the last page, or ``None`` for the first.
        page_size: The page size to use, after lowering to the maximum.
        asked: The page size the caller sent, for the clamp note.
    """

    page_token: str | None
    page_size: int
    asked: int


def _size_query(default: int, maximum: int) -> Any:
    return Query(
        default, ge=1, description=f"Rows per page; above {maximum} it is lowered to {maximum}."
    )


def page_params(
    default: int = 50, maximum: int = 200, *, filters: Iterable[str]
) -> Callable[..., PageRequest]:
    """Make a FastAPI dependency that reads ``?page=`` (from 0) and ``?page_size=``.

    Example:
        @router.get("/people")
        def list_people(
            paging: PageRequest = Depends(page_params(50, 200, filters={"q"})),
            q: str | None = None,
        ) -> Paged[Person]:
            limit, offset = sql_window(paging)
            rows, total = ...  # one page, and COUNT(*)
            return paged_from_sql(rows, total, paging)

    Args:
        default: The page size when the caller sends none.
        maximum: The largest page size; a larger one is lowered to this.
        filters: Every other query parameter the route reads.

    Returns:
        A dependency giving a ``PageRequest``. It raises ``PagingError`` (400)
        on a query parameter outside ``filters`` and the paging names.
    """
    allowed = PAGE_PARAMS | set(filters)

    def dep(
        request: Request, page: int = Query(0, ge=0), page_size: int = _size_query(default, maximum)
    ) -> PageRequest:
        reject_unknown_params(request, allowed)
        return page_request(page, page_size, maximum)

    return dep


def token_params(
    default: int = 50, maximum: int = 200, *, filters: Iterable[str]
) -> Callable[..., TokenRequest]:
    """Make a FastAPI dependency that reads ``?page_token=`` and ``?page_size=``.

    Example:
        @router.get("/events")
        def list_events(
            paging: TokenRequest = Depends(token_params(50, 200, filters={"kind"})),
            kind: str | None = None,
        ) -> Paged[Event]:
            where = token_position(paging, {"kind": kind})  # None on the first page
            rows = ...  # page_size + 1 rows after `where`
            more = len(rows) > paging.page_size
            rows = rows[: paging.page_size]
            nxt = {"k": [rows[-1].created.isoformat(), rows[-1].id]} if more else None
            return token_page(rows, paging, nxt, {"kind": kind})

    Args:
        default: The page size when the caller sends none.
        maximum: The largest page size; a larger one is lowered to this.
        filters: Every other query parameter the route reads.

    Returns:
        A dependency giving a ``TokenRequest``. It raises ``PagingError`` (400)
        on a query parameter outside ``filters`` and the paging names.
    """
    allowed = TOKEN_PARAMS | set(filters)

    def dep(
        request: Request,
        page_token: str | None = Query(None, max_length=MAX_TOKEN_LENGTH),
        page_size: int = _size_query(default, maximum),
    ) -> TokenRequest:
        reject_unknown_params(request, allowed)
        return token_request(page_token, page_size, maximum)

    return dep


def _checked_size(page_size: int, maximum: int) -> int:
    if page_size < 1:
        raise PagingError(
            f"page_size must be 1 or more, got {page_size}", hint=f"Ask for 1 to {maximum}"
        )
    return min(page_size, maximum)


def page_request(page: int = 0, page_size: int = 50, maximum: int = 200) -> PageRequest:
    """Build a ``PageRequest`` outside FastAPI, such as in an MCP tool.

    Args:
        page: The page number, from 0.
        page_size: The rows asked for.
        maximum: The largest page size; a larger one is lowered to this.

    Returns:
        The request, with ``page_size`` lowered to ``maximum`` if needed. Pass
        it to ``sql_window`` and ``paged_from_sql``, or to ``paginate``.

    Raises:
        PagingError: If ``page`` is below 0 or ``page_size`` below 1.
    """
    if page < 0:
        raise PagingError(f"page must be 0 or more, got {page}", hint="The first page is 0")
    return PageRequest(page, _checked_size(page_size, maximum), page_size)


def token_request(
    page_token: str | None = None, page_size: int = 50, maximum: int = 200
) -> TokenRequest:
    """Build a ``TokenRequest`` outside FastAPI, such as in an MCP tool.

    Args:
        page_token: The token from the last page, or ``None`` for the first.
        page_size: The rows asked for.
        maximum: The largest page size; a larger one is lowered to this.

    Returns:
        The request, with ``page_size`` lowered to ``maximum`` if needed. Pass
        it to ``token_position`` and ``token_page``.

    Raises:
        PagingError: If ``page_size`` is below 1.
    """
    return TokenRequest(page_token or None, _checked_size(page_size, maximum), page_size)


def reject_unknown_params(request: Request, allowed: Iterable[str]) -> None:
    """Refuse a query parameter the route does not read.

    Args:
        request: The incoming request.
        allowed: Every query parameter the route reads, paging names included.

    Raises:
        PagingError: ``invalid_argument``, naming each unknown parameter and
            the new name for an old one.
    """
    allowed = set(allowed)
    message = unknown_names_message(request.query_params, allowed, "query parameter")
    if message:
        raise PagingError(message, hint=f"This route accepts: {', '.join(sorted(allowed))}")


def clamp_note(asked: int, used: int, hint: str = "walk pages or add a filter") -> str | None:
    """Write the ``note`` for a lowered ``page_size``.

    Args:
        asked: The page size the caller sent.
        used: The page size used.
        hint: How to see more rows, for the end of the note.

    Returns:
        The note, or ``None`` when nothing was lowered.
    """
    if asked > used:
        return f"page_size clamped to {used}; {hint}"
    return None


def sql_window(req: PageRequest) -> tuple[int, int]:
    """Give the ``(LIMIT, OFFSET)`` for a SQL-backed page.

    Args:
        req: The page-based request.

    Returns:
        The page size and the number of rows to skip.
    """
    return req.page_size, req.page * req.page_size


def paged_from_sql(rows: Sequence[T], total: int, req: PageRequest) -> Paged[T]:
    """Wrap one page-based page and its real total.

    Args:
        rows: This page's rows, fetched with ``sql_window`` or sliced.
        total: All matching rows before paging.
        req: The page-based request.

    Returns:
        The reply, with a ``note`` if ``page_size`` was lowered.
    """
    return Paged(
        results=list(rows),
        pagination=Pagination(
            page=req.page,
            page_size=req.page_size,
            total=total,
            total_pages=math.ceil(total / req.page_size),
        ),
        note=clamp_note(req.asked, req.page_size),
    )


def paginate(rows: Sequence[T], req: PageRequest) -> Paged[T]:
    """Page an in-memory list that is already filtered and sorted.

    Args:
        rows: Every matching row.
        req: The page-based request.

    Returns:
        The reply for the requested page.
    """
    limit, offset = sql_window(req)
    return paged_from_sql(rows[offset : offset + limit], len(rows), req)


def token_position(req: TokenRequest, filters: dict[str, Any]) -> dict[str, Any] | None:
    """Read where this page starts.

    Args:
        req: The token-based request.
        filters: This request's filters, which must match the token's.

    Returns:
        The position the last page gave ``token_page``, or ``None`` on the
        first page.

    Raises:
        PagingError: ``page_token_mismatch`` for a token from another query.
    """
    return decode_token(req.page_token, filters) if req.page_token else None


def token_page(
    rows: Sequence[T],
    req: TokenRequest,
    next_position: dict[str, Any] | None,
    filters: dict[str, Any],
    *,
    total: int | None = None,
    note: str | None = None,
) -> Paged[T]:
    """Wrap one token-based page.

    Args:
        rows: This page's rows.
        req: The token-based request.
        next_position: Where the next page starts, such as
            ``{"k": [created, id]}``; ``None`` on the last page.
        filters: This request's filters, bound into the next token.
        total: All matching rows, only if counted.
        note: The route's own note, added after any clamp note. On the last
            page the clamp note says to add a filter, since there are no
            more pages to walk.

    Returns:
        The reply, with ``next_page_token`` set unless this is the last page.
    """
    token = encode_token(next_position, filters) if next_position is not None else None
    clamped = clamp_note(
        req.asked, req.page_size, "walk pages or add a filter" if token else "add a filter"
    )
    return Paged(
        results=list(rows),
        pagination=Pagination(page_size=req.page_size, next_page_token=token, total=total),
        note="; ".join(n for n in (clamped, note) if n) or None,
    )


__all__: list[str] = [
    "PAGE_PARAMS",
    "TOKEN_PARAMS",
    "PageRequest",
    "TokenRequest",
    "clamp_note",
    "page_params",
    "page_request",
    "paged_from_sql",
    "paginate",
    "reject_unknown_params",
    "sql_window",
    "token_page",
    "token_params",
    "token_position",
    "token_request",
]
