# SNAPGATE module - do not edit. Overwritten on updates.
"""The change-feed cursor: an opaque token a client stores and sends back unchanged.

A cursor names a point in one service's history of changes, for one caller.
It is URL-safe base64 of compact JSON:

- ``s``: the change sequence number fully delivered (``seq``);
- ``e``: the store's epoch, a random id replaced when a database is restored;
- ``f``: a fingerprint of the caller (which key, principals, scopes);
- ``k``: the sorted kind filter (empty: every kind);
- ``a``: optional ``[kind, key]``, set only when a page ended inside ``s``:
  the rows stamped ``s`` up to and including that position were delivered.

Anyone can decode a cursor, so it carries no authority. A token that cannot
be decoded is ``None``, which a server answers with ``reset``.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass


@dataclass(frozen=True)
class Cursor:
    """A decoded cursor."""

    seq: int
    epoch: str
    fingerprint: str
    kinds: tuple[str, ...] = ()
    #: ``(kind, key)``: the last row delivered inside ``seq``, or ``None``
    #: when every row stamped ``seq`` or lower was delivered.
    after: tuple[str, str] | None = None

    @property
    def delivered(self) -> int:
        """The highest sequence number whose rows were all delivered."""
        return self.seq if self.after is None else self.seq - 1


def normalize_kinds(kinds) -> tuple[str, ...]:
    """A kind filter in the one order a cursor stores it."""
    return tuple(sorted({str(k) for k in (kinds or ()) if k}))


def encode_cursor(
    seq: int,
    epoch: str,
    fingerprint: str,
    kinds=(),
    after: tuple[str, str] | None = None,
) -> str:
    """The token for one point in the history, for one caller and kind filter."""
    payload: dict = {
        "s": int(seq),
        "e": str(epoch),
        "f": str(fingerprint),
        "k": list(normalize_kinds(kinds)),
    }
    if after is not None:
        payload["a"] = [str(after[0]), str(after[1])]
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(token: str | None) -> Cursor | None:
    """The cursor a token carries, or ``None`` when it is not a cursor at all."""
    if not token or not isinstance(token, str) or len(token) > 4096:
        return None
    try:
        pad = "=" * (-len(token) % 4)
        payload = json.loads(base64.urlsafe_b64decode(token + pad))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    seq, epoch, fp, kinds = payload.get("s"), payload.get("e"), payload.get("f"), payload.get("k")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
        return None
    if not isinstance(epoch, str) or not isinstance(fp, str):
        return None
    if not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds):
        return None
    after = payload.get("a")
    if after is not None:
        if not (
            isinstance(after, list) and len(after) == 2 and all(isinstance(x, str) for x in after)
        ):
            return None
        after = (after[0], after[1])
    return Cursor(seq, epoch, fp, normalize_kinds(kinds), after)


__all__ = ["Cursor", "decode_cursor", "encode_cursor", "normalize_kinds"]
