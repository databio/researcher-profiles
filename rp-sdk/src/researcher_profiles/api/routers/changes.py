"""``GET /api/v1/changes``: what changed for this caller since a cursor.

A client polls it in the background and applies each row by ``etag`` (same:
skip; different: replace; ``removed``: delete), follows ``more``, and answers
``reset`` with a full read of its lists. See :func:`..service.changes`.
"""

from typing import Optional

from fastapi import Depends, Query, Request, Response

from .. import service as svc
from .._projection import VARY_ON_CREDENTIALS
from ..caller import Caller
from ..deps import get_read_caller, get_service
from ..paging import reject_unknown_params
from ..service import Service
from ._routers import public_router
from .read import READ_CALLER_PARAMS, _public_origin


@public_router.get("/changes")
def get_changes(
    request: Request,
    service: Service = Depends(get_service),
    caller: Caller = Depends(get_read_caller),
    since: Optional[str] = None,
    kind: list[str] = Query([]),
    limit: Optional[int] = Query(None, ge=1),
) -> Response:
    """``{cursor, more, reset, changes}``; always 200, never cached anywhere.

    ``since`` is the cursor from the last call (omitted: the current cursor
    and no rows, how a first sync starts). ``kind`` (repeatable) narrows the
    kinds reported. ``limit``: at most this many rows (default 500, at most
    1000).
    """
    reject_unknown_params(request, READ_CALLER_PARAMS | {"since", "kind", "limit"})
    page = svc.changes(
        service,
        caller,
        since=since,
        kinds=kind,
        limit=limit,
        origin=_public_origin(request),
    )
    return Response(
        content=page.model_dump_json(),
        media_type="application/json",
        headers={"Cache-Control": "private, no-store", "Vary": VARY_ON_CREDENTIALS},
    )
