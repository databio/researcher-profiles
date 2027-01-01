"""The content hash: the version an owner edit is checked against."""

from __future__ import annotations

import hashlib
from typing import Any

from .schema.jsonld import canonical_dumps


def content_hash_for(document: dict[str, Any] | None, soul: str, expertise: str) -> str:
    """``"sha256:<hex>"`` over a profile's editable content.

    Spans three artifacts, NUL-separated: the canonical profile document, the
    SOUL text and the expertise narrative (``expertise.md``). Those are what an
    owner edit can change, so two edits made against one hash cannot both
    land. The one definition, so every backend agrees.
    """
    h = hashlib.sha256()
    h.update(canonical_dumps(document or {}).encode("utf-8"))
    h.update(b"\x00")
    h.update((soul or "").encode("utf-8"))
    h.update(b"\x00")
    h.update((expertise or "").encode("utf-8"))
    return f"sha256:{h.hexdigest()}"
