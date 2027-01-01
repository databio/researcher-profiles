"""Read every row of a paged list, page-based or token-based, with only the standard library.

It fails loudly instead of returning a short list: a reply without
``results`` and ``pagination``, a page-based reply with ``total_pages`` but no
``page`` or the reverse, a server that ignores ``page`` or hands back the same
``page_token`` twice. Each of those would otherwise end the walk early or loop
forever without an error. A reply with neither ``page`` nor
``next_page_token`` is read as the last page of a token-based list, since a
server may leave out a null token.
"""

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import httpx


class PagingReplyError(RuntimeError):
    """A server's reply is not a paged list this client can follow.

    The server's error is ``paging.errors.PagingError``, raised when it
    refuses a request.

    Args:
        message: What the reply lacked or got wrong.
    """

    def __init__(
        self,
        message: str = "the reply is not a paged list this client can follow; "
        "check that the server uses the GA4GH paging names",
    ) -> None:
        super().__init__(message)


def walk_pages(
    fetch: Callable[[dict[str, Any]], dict[str, Any]],
    params: dict[str, Any] | None = None,
    *,
    page_size: int = 200,
) -> Iterator[Any]:
    """Yield every row of a ``{results, pagination}`` list.

    Example:
        >>> fetch = lambda q: http.get("/api/v1/people", params=q).json()
        >>> rows = list(walk_pages(fetch))

    Follows ``pagination.next_page_token`` when the server sends one, else
    ``page`` up to ``total_pages``. The server may lower ``page_size``.

    Args:
        fetch: Gets one page: takes the query parameters, returns the parsed JSON.
        params: Other query parameters, sent with every page. Paging names in
            it are dropped.
        page_size: The rows to ask for per page.

    Yields:
        Each row, in the server's order.

    Raises:
        PagingReplyError: If a reply cannot be followed to the end.
    """
    base = {k: v for k, v in (params or {}).items() if k not in ("page", "page_token", "page_size")}
    page, token, seen = 0, None, set()
    while True:
        query = {**base, "page_size": page_size}
        if token:
            query["page_token"] = token
        elif page:
            query["page"] = page
        results, pagination = _rows_and_pagination(fetch(query))
        yield from results
        token = pagination.get("next_page_token")
        if token:
            if token in seen:
                raise PagingReplyError(
                    f"the server sent page_token {token[:40]!r} twice, so the walk would loop; "
                    "each token must encode where the next page starts"
                )
            seen.add(token)
            continue
        page = _next_page(pagination, page)
        if page is None:
            return


def _rows_and_pagination(body: Any) -> tuple[list[Any], dict[str, Any]]:
    """Split a reply into its rows and its ``pagination``.

    Args:
        body: One page's parsed JSON.

    Returns:
        The rows and the ``pagination`` object.

    Raises:
        PagingReplyError: If the reply lacks either one.
    """
    try:
        return body["results"], body["pagination"]
    except (KeyError, TypeError) as e:
        got = sorted(body) if isinstance(body, dict) else type(body).__name__
        raise PagingReplyError(
            f"expected a reply with results and pagination, got {got}; "
            "check that the server uses the GA4GH paging names"
        ) from e


def _next_page(pagination: dict[str, Any], page: int) -> int | None:
    """Check a reply without a ``next_page_token`` and give the next page number.

    Args:
        pagination: The reply's ``pagination``.
        page: The page number that was asked for.

    Returns:
        The next page number, or ``None`` after the last page.

    Raises:
        PagingReplyError: If the reply cannot be followed.
    """
    if pagination.get("page") is None:
        if pagination.get("total_pages") is None:
            # The last page of a token-based list, which may leave out a null
            # next_page_token.
            return None
        raise PagingReplyError(
            f"page-based reply has total_pages={pagination['total_pages']} but no page; "
            "the server must send pagination.page"
        )
    if pagination["page"] != page:
        raise PagingReplyError(
            f"asked for page {page}, got page {pagination['page']}; "
            "the server must read the page query parameter"
        )
    total_pages = pagination.get("total_pages")
    if total_pages is None:
        raise PagingReplyError(
            f"page-based reply for page {page} has no total_pages, so the walk cannot "
            "know when to stop; the server must send it"
        )
    return page + 1 if page + 1 < total_pages else None


def iter_results(
    http: "httpx.Client",
    path: str,
    params: dict[str, Any] | None = None,
    *,
    page_size: int = 200,
) -> Iterator[Any]:
    """Yield every row of a paged list, over an HTTP client.

    Example:
        >>> for person in iter_results(httpx.Client(base_url=URL), "/api/v1/people"):
        ...     print(person["name"])

    Args:
        http: An ``httpx.Client``, or anything with the same ``get``.
        path: The list's path on that client.
        params: Other query parameters, sent with every page.
        page_size: The rows to ask for per page.

    Returns:
        An iterator over every row, in the server's order.

    Raises:
        PermissionError: If the server answers 401.
        httpx.HTTPStatusError: If the server answers any other error.
        PagingReplyError: If a reply cannot be followed to the end.
    """

    def fetch(query: dict[str, Any]) -> dict[str, Any]:
        resp = http.get(path, params=query)
        if resp.status_code == 401:
            raise PermissionError(f"401 from {path}: {resp.text}; pass a client that signs in")
        resp.raise_for_status()
        return resp.json()

    return walk_pages(fetch, params, page_size=page_size)


__all__: list[str] = ["PagingReplyError", "iter_results", "walk_pages"]
