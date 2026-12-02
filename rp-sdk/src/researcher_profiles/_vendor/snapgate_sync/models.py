# SNAPGATE module - do not edit. Overwritten on updates.
"""The wire shape of ``GET /api/v1/changes``.

``{"cursor", "more", "reset", "changes": [...]}``. Each change is either
``{"kind", "id", "etag", "record"}`` (the record as this caller reads it now)
or ``{"kind", "id", "removed": true}`` (delete your copy), never both.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, model_serializer, model_validator


class Change(BaseModel):
    """One changed record."""

    kind: str
    #: Always a string, stable for the life of the record.
    id: str
    etag: str | None = None
    #: Exactly the row the kind's list route returns.
    record: dict[str, Any] | None = None
    #: ``True``: delete your copy. No ``etag``, no ``record``, no reason.
    removed: bool | None = None

    @model_validator(mode="after")
    def _one_form(self) -> Change:
        if self.removed:
            if self.etag is not None or self.record is not None:
                raise ValueError("a removed change carries no etag and no record")
        elif self.etag is None or self.record is None:
            raise ValueError("a change carries etag and record, or removed: true")
        return self

    @model_serializer(mode="plain")
    def _wire(self) -> dict[str, Any]:
        if self.removed:
            return {"kind": self.kind, "id": self.id, "removed": True}
        return {"kind": self.kind, "id": self.id, "etag": self.etag, "record": self.record}

    @classmethod
    def row(cls, kind: str, id: str, etag: str, record: dict[str, Any]) -> Change:
        return cls(kind=kind, id=str(id), etag=etag, record=record)

    @classmethod
    def gone(cls, kind: str, id: str) -> Change:
        return cls(kind=kind, id=str(id), removed=True)


class ChangesPage(BaseModel):
    """One answer of the change feed."""

    #: Pass back as ``since`` next time; equal to the one sent when nothing changed.
    cursor: str
    #: More rows are waiting: call again now with this cursor.
    more: bool = False
    #: This copy cannot be patched: read the lists again in full, then go on
    #: from this cursor. ``changes`` is empty.
    reset: bool = False
    changes: list[Change] = Field(default_factory=list)


__all__ = ["Change", "ChangesPage"]
