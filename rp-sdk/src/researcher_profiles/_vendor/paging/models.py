"""The one list reply: ``{results, pagination, note}``.

A page-based reply sends ``page``, ``page_size``, ``total`` and
``total_pages``. A token-based reply sends ``page_size`` and
``next_page_token`` (``null`` on the last page), plus ``total`` only when it
was counted. The two styles never mix.

Search extras (``search_mode_used``, ``considered``, ``keyword_total``,
``score_floor``) go next to ``results``: subclass ``Paged`` to add them.
"""

from typing import Generic, TypeVar

from pydantic import BaseModel, SerializerFunctionWrapHandler, model_serializer

T = TypeVar("T")


class Pagination(BaseModel):
    """Where one page sits in its list.

    A reply carries the page-based fields or ``next_page_token``, never both.

    Attributes:
        page: Page-based only: this page's number, from 0.
        page_size: The page size used, after clamping.
        total: Matching rows before paging. Always sent page-based;
            token-based only when counted.
        total_pages: Page-based only: how many pages there are.
        next_page_token: Token-based only: pass it back as ``page_token``;
            ``null`` on the last page.
    """

    page: int | None = None
    page_size: int
    total: int | None = None
    total_pages: int | None = None
    next_page_token: str | None = None

    # No return annotation: Pydantic would publish it as this model's OpenAPI
    # schema in place of the fields above.
    @model_serializer(mode="wrap")
    def _one_style(self, handler: SerializerFunctionWrapHandler):
        """Drop the fields of the other paging style from the reply.

        Args:
            handler: Pydantic's default serializer for this model.

        Returns:
            The page-based fields, or ``page_size`` and ``next_page_token``
            with ``total`` only when it was counted.
        """
        out = handler(self)
        if self.page is not None:
            drop = {"next_page_token"}
        else:
            drop = {"page", "total_pages"}
            if self.total is None:
                drop.add("total")
        return {k: v for k, v in out.items() if k not in drop}


class Paged(BaseModel, Generic[T]):
    """One page of a list.

    Attributes:
        results: This page's rows.
        pagination: Where the page sits.
        note: Set when the server lowered ``page_size``, cut a ranked list,
            or fell back to another search.
    """

    results: list[T]
    pagination: Pagination
    note: str | None = None


__all__: list[str] = ["Paged", "Pagination"]
