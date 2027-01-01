"""paging: one request and reply shape for every list, after the GA4GH paging guide.

GA4GH is the Global Alliance for Genomics and Health; its paging guide is
GA4GH-REC-01. Copied byte for byte into each app (see the api-vitals README);
never edit a copy. Change it in api-vitals and copy it again. The files import
each other only relatively, so the package works at any path: ``src/paging``
in an app, ``<pkg>/_vendor/paging`` in a package other apps install.

- ``paging.models``: ``Pagination`` and ``Paged[T]``, the reply
  ``{results, pagination, note}``.
- ``paging.server``: FastAPI dependencies and page builders, page-based and
  token-based. Unknown query parameters are a 400.
- ``paging.tokens``: page tokens bound to the query that made them.
- ``paging.errors``: ``PagingError``, a 400 that FastAPI answers with no setup.
- ``paging.client``: ``walk_pages`` and ``iter_results``, every row of a paged
  list, standard library only. It fails loudly on a reply it cannot follow.
- ``paging.mcp``: make MCP (Model Context Protocol) tools refuse arguments
  they do not declare. Needs the MCP SDK.

Names: request ``page`` (from 0) + ``page_size``, or ``page_token`` +
``page_size``. Reply ``pagination.page``, ``page_size``, ``total``,
``total_pages`` (page-based) or ``pagination.next_page_token`` (token-based,
``null`` when done). The GA4GH guide calls the request parameter ``token``;
``page_token`` matches ``next_page_token``.

Import from the modules; this file exports nothing. ``__version__`` lives here
because a copied package has no ``pyproject.toml`` to read it from.
"""

__all__: list[str] = []
__version__: str = "0.1.0"
