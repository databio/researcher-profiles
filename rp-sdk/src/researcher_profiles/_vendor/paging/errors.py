"""The error a server raises when it refuses a paging request.

``PagingError`` is an ``HTTPException``, so FastAPI answers it with no setup:
``{"detail": {"code": ..., "message": ..., "hint": ...}}``. An app with its
own error body registers a handler for ``PagingError`` and reads ``code``,
``message`` and ``hint``. Raised in an MCP tool on a server guarded by
``paging.mcp.refuse_unknown_arguments``, its text carries all three.

Codes: ``invalid_argument`` (unknown or bad parameter) and
``page_token_mismatch`` (a token from another query, or not a token).
"""

from collections.abc import Iterable

from fastapi import HTTPException

# Old paging names and the names that replace them, best first.
RENAMED: dict[str, tuple[str, ...]] = {
    "limit": ("page_size",),
    "cursor": ("page_token", "page"),
    "token": ("page_token",),
    "offset": ("page", "page_token"),
}


class PagingError(HTTPException):
    """The server refuses a paging request: a 400 with a stable code.

    The client's error is ``paging.client.PagingReplyError``, raised when a
    reply cannot be followed.

    Args:
        message: What was wrong, with the value received.
        code: ``invalid_argument`` or ``page_token_mismatch``.
        hint: How to fix it, such as the parameters the route accepts.
    """

    def __init__(
        self, message: str, *, code: str = "invalid_argument", hint: str | None = None
    ) -> None:
        self.message = message
        self.code = code
        self.hint = hint
        super().__init__(status_code=400, detail={"code": code, "message": message, "hint": hint})

    def __str__(self) -> str:
        hint = f". {self.hint}" if self.hint else ""
        return f"400: {self.message}{hint} ({self.code})"


def unknown_names_message(names: Iterable[str], allowed: Iterable[str], noun: str) -> str | None:
    """Name the parameters outside ``allowed``, with the new name for an old one.

    An old paging name gets its replacement only if ``allowed`` holds it, so
    the message is right when followed literally.

    Example:
        >>> unknown_names_message(["limit", "q"], {"page_size", "q"}, "query parameter")
        'unknown query parameter(s): limit (use page_size)'

    Args:
        names: The names the caller sent.
        allowed: The names this route or tool takes.
        noun: What to call a name in the message, such as ``"argument"``.

    Returns:
        The message, or ``None`` when every name is allowed.
    """
    allowed = set(allowed)
    unknown = sorted(set(names) - allowed)
    if not unknown:
        return None

    def named(name: str) -> str:
        new = next((n for n in RENAMED.get(name, ()) if n in allowed), None)
        return f"{name} (use {new})" if new else name

    return f"unknown {noun}(s): {', '.join(named(n) for n in unknown)}"


__all__: list[str] = ["RENAMED", "PagingError", "unknown_names_message"]
