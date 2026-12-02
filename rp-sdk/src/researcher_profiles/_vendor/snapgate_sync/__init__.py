# SNAPGATE module - do not edit. Overwritten on updates.
"""The shared pieces of the "what changed?" contract a data service offers.

A cursor codec (:mod:`.cursor`), the record version hash and the
``If-None-Match`` check (:mod:`.etag`), and the wire models of
``GET /api/v1/changes`` (:mod:`.models`). It names no app. It imports only
the standard library, pydantic and its own sibling modules, so this folder can
be copied alone into any package (see README.md). Nothing in
``snapgate/__init__.py`` imports it.
"""

from .cursor import Cursor, decode_cursor, encode_cursor, normalize_kinds
from .etag import etag_matches, quote_etag, short_etag
from .models import Change, ChangesPage

__version__ = "11.1.0"

__all__ = [
    "Change",
    "ChangesPage",
    "Cursor",
    "decode_cursor",
    "encode_cursor",
    "etag_matches",
    "normalize_kinds",
    "quote_etag",
    "short_etag",
]
