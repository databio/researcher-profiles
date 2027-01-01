"""Walk a paged list endpoint: page-based or token-based, one loop.

The code is the shared ``paging`` package's (``_vendor/paging/client.py``),
which raises :class:`PagingReplyError` on a reply it cannot follow rather than
returning a short list. rp-sdk asks for 1000 rows a page; servers clamp.
"""

from __future__ import annotations

from typing import Any, Callable, Iterator, Optional

from .._vendor.paging import client as _shared
from .._vendor.paging.client import PagingReplyError


def walk_pages(
    fetch: Callable[[dict[str, Any]], dict],
    params: Optional[dict[str, Any]] = None,
    *,
    page_size: int = 1000,
) -> Iterator[Any]:
    """Yield every row of a ``{results, pagination}`` list.

    ``fetch(query)`` returns one page's parsed JSON. Follows
    ``pagination.next_page_token`` when the server sends one, else
    ``page`` up to ``total_pages``.
    """
    return _shared.walk_pages(fetch, params, page_size=page_size)


def iter_results(
    http: Any,
    path: str,
    params: Optional[dict[str, Any]] = None,
    *,
    page_size: int = 1000,
) -> Iterator[Any]:
    """Yield every row of a paged list at ``path`` on an ``httpx.Client``.

    Raises ``PermissionError`` on 401 and the client's error on any other
    HTTP failure.
    """
    return _shared.iter_results(http, path, params, page_size=page_size)


__all__ = ["PagingReplyError", "iter_results", "walk_pages"]
