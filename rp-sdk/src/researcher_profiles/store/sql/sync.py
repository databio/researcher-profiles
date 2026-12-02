"""Change stamps: what a store's change feed reports, taken once per transaction.

A writer only *marks* what it touched, on its own session:
:func:`mark` (``kind``, ``key``; ``content=True`` when the record's content
changed, ``gone=True`` when it no longer exists) and :func:`raise_floor`
("some caller may have just lost a record"). Both only add to
``session.info``; they write nothing and take no lock.

At commit, :func:`flush_marks` (a ``before_commit`` listener that
:func:`install` registers) takes the next ``seq`` with
``UPDATE rp_sync_state SET seq = seq + 1 RETURNING seq``, stamps every mark
into ``rp_changes`` and, when asked, sets ``reset_floor`` to that ``seq``.

The rule that keeps this free of deadlocks and keeps numbers in commit order:
**``rp_sync_state`` and ``rp_changes`` are written only by
:func:`flush_marks`, and it is the last thing a transaction does.** Writers
queue on the one counter row, so a reader that has seen ``seq`` 41 can never
later find a 40 that committed late; and no transaction holds the counter
while it waits for any other row.

A safety net for a forgotten mark: a session that writes a watched table
(:func:`watch`; this store watches its own profile tables, a host adds its
own) and commits with no mark and no floor request raises the floor and logs
a warning naming the table. A forgotten write path then costs each client one
full read instead of a stale copy nobody notices. :data:`strict` turns the
warning into an error (test suites set it).
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
import weakref
from collections.abc import Iterable
from typing import Any, Optional

from sqlalchemy import event, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: Raise :class:`UnmarkedWrite` instead of warning when a watched table is
#: written with no mark. Test suites set it, so a forgotten write path fails.
strict = False

#: Tables whose writes must come with a mark or a floor request.
_WATCHED: set[str] = {"rp_profiles", "rp_papers", "rp_artifacts", "rp_build_state"}
_ENGINES: "weakref.WeakSet[Any]" = weakref.WeakSet()
_INSTALL_LOCK = threading.Lock()
_LISTENING = False
_INFO_KEY = "rp_sync"
_IN_CHUNK = 500
_DML = re.compile(r"^\s*(?:insert\s+into|update|delete\s+from)\s+\"?(\w+)\"?", re.IGNORECASE)


class UnmarkedWrite(RuntimeError):
    """A watched table was written in a transaction that marked nothing (``strict``)."""


def watch(*tables: str) -> None:
    """Add tables whose writes must come with a mark (the safety net)."""
    _WATCHED.update(tables)


def new_epoch() -> str:
    return secrets.token_hex(8)


def _bucket(session: Session) -> dict:
    return session.info.setdefault(_INFO_KEY, {"marks": {}, "floor": False, "touched": set()})


def mark(session: Session, kind: str, key: Any, *, content: bool = False, gone: bool = False):
    """Record that one record changed in this transaction. Writes nothing."""
    marks = _bucket(session)["marks"]
    k = (str(kind), str(key))
    was_content = marks.get(k, (False, False))[0]
    marks[k] = (was_content or content, gone)


def raise_floor(session: Session) -> None:
    """Record that some caller may have lost a record in this transaction."""
    _bucket(session)["floor"] = True


def _bound(session: Session) -> bool:
    bind = session.bind
    engine = getattr(bind, "engine", bind)
    return engine is not None and engine in _ENGINES


def _next_seq(session: Session) -> int:
    bump = text("UPDATE rp_sync_state SET seq = seq + 1 WHERE id = 1 RETURNING seq")
    row = session.execute(bump).first()
    if row is None:
        session.execute(
            text(
                "INSERT INTO rp_sync_state (id, seq, epoch, reset_floor) "
                "VALUES (1, 0, :epoch, 0) ON CONFLICT (id) DO NOTHING"
            ),
            {"epoch": new_epoch()},
        )
        row = session.execute(bump).first()
    return int(row[0])


_UPSERT_CONTENT = text(
    "INSERT INTO rp_changes (kind, key, changed_seq, content_seq, gone) "
    "VALUES (:kind, :key, :seq, :seq, :gone) ON CONFLICT (kind, key) DO UPDATE SET "
    "changed_seq = excluded.changed_seq, content_seq = excluded.content_seq, gone = excluded.gone"
)
_UPSERT_PLAIN = text(
    "INSERT INTO rp_changes (kind, key, changed_seq, content_seq, gone) "
    "VALUES (:kind, :key, :seq, 0, :gone) ON CONFLICT (kind, key) DO UPDATE SET "
    "changed_seq = excluded.changed_seq, gone = excluded.gone"
)


def flush_marks(session: Session) -> Optional[int]:
    """Take one ``seq`` and stamp this transaction's marks. Returns the ``seq``, if any.

    The last thing a transaction does (see the module docstring). A watched
    table written with no mark and no floor request raises the floor and
    warns, or raises :class:`UnmarkedWrite` under :data:`strict`.
    """
    bucket = session.info.get(_INFO_KEY)
    if not bucket:
        return None
    marks, floor, touched = bucket["marks"], bucket["floor"], bucket["touched"]
    if not marks and not floor:
        if not touched:
            session.info.pop(_INFO_KEY, None)
            return None
        what = ", ".join(sorted(touched))
        if strict:
            session.info.pop(_INFO_KEY, None)
            raise UnmarkedWrite(f"a write to {what} committed with no change mark")
        logger.warning("a write to %s committed with no change mark; raising the reset floor", what)
        floor = True
    session.info.pop(_INFO_KEY, None)
    seq = _next_seq(session)
    content = [
        {"kind": k, "key": key, "seq": seq, "gone": g} for (k, key), (c, g) in marks.items() if c
    ]
    plain = [
        {"kind": k, "key": key, "seq": seq, "gone": g}
        for (k, key), (c, g) in marks.items()
        if not c
    ]
    if content:
        session.execute(_UPSERT_CONTENT, content)
    if plain:
        session.execute(_UPSERT_PLAIN, plain)
    if floor:
        session.execute(
            text("UPDATE rp_sync_state SET reset_floor = :seq WHERE id = 1"), {"seq": seq}
        )
    session.info.pop(_INFO_KEY, None)
    return seq


# ---------------------------------------------------------------------------
# Listeners
# ---------------------------------------------------------------------------


def _note(session: Session, table: Optional[str]) -> None:
    if table and table in _WATCHED:
        _bucket(session)["touched"].add(table)


def _table_of(obj: Any) -> Optional[str]:
    return getattr(type(obj), "__tablename__", None)


def _before_flush(session: Session, _ctx, _instances) -> None:
    """A profile row whose ``visibility`` became more restrictive, or whose rid
    moved, may have left some caller: raise the floor."""
    if not _bound(session):
        return
    from ...schema import most_restrictive

    for obj in session.dirty:
        if _table_of(obj) != "rp_profiles":
            continue
        attrs = sa_inspect(obj).attrs
        vis = attrs.visibility.history
        if vis.added and vis.deleted:
            old, new = str(vis.deleted[0]), str(vis.added[0])
            if old != new and most_restrictive(old, new) == new:
                raise_floor(session)
        rid = attrs.rid.history
        if rid.added and rid.deleted and rid.added[0] != rid.deleted[0]:
            raise_floor(session)


def _after_flush(session: Session, _ctx) -> None:
    if not _bound(session):
        return
    for obj in session.new:
        _note(session, _table_of(obj))
    for obj in session.deleted:
        _note(session, _table_of(obj))
    for obj in session.dirty:
        if session.is_modified(obj, include_collections=False):
            _note(session, _table_of(obj))


def _do_orm_execute(state) -> None:
    session = state.session
    if not _bound(session):
        return
    stmt = state.statement
    if getattr(stmt, "is_dml", False):
        _note(session, getattr(getattr(stmt, "table", None), "name", None))
        return
    sql = getattr(stmt, "text", None)
    if isinstance(sql, str):
        m = _DML.match(sql)
        if m:
            _note(session, m.group(1))


def _before_commit(session: Session) -> None:
    if not _bound(session) or session.in_nested_transaction():
        return
    session.flush()
    flush_marks(session)


def _after_soft_rollback(session: Session, previous_transaction) -> None:
    if previous_transaction.parent is None:
        session.info.pop(_INFO_KEY, None)


def install(engine: Any) -> None:
    """Stamp marks at commit on every session bound to ``engine``. Idempotent."""
    global _LISTENING
    with _INSTALL_LOCK:
        _ENGINES.add(engine)
        if _LISTENING:
            return
        event.listen(Session, "before_flush", _before_flush)
        event.listen(Session, "after_flush", _after_flush)
        event.listen(Session, "do_orm_execute", _do_orm_execute)
        event.listen(Session, "before_commit", _before_commit)
        event.listen(Session, "after_soft_rollback", _after_soft_rollback)
        _LISTENING = True


def ensure_state(engine: Any) -> None:
    """Write the one ``rp_sync_state`` row, with a fresh epoch, when it is missing."""
    with engine.begin() as conn:
        found = conn.execute(text("SELECT id FROM rp_sync_state WHERE id = 1")).first()
        if found is None:
            conn.execute(
                text(
                    "INSERT INTO rp_sync_state (id, seq, epoch, reset_floor) "
                    "VALUES (1, 0, :epoch, 0) ON CONFLICT (id) DO NOTHING"
                ),
                {"epoch": new_epoch()},
            )


# ---------------------------------------------------------------------------
# Readers (any session or connection)
# ---------------------------------------------------------------------------


def state(conn: Any) -> tuple[int, str, int]:
    """``(seq, epoch, reset_floor)``: one query."""
    row = conn.execute(
        text("SELECT seq, epoch, reset_floor FROM rp_sync_state WHERE id = 1")
    ).first()
    if row is None:
        return 0, "", 0
    return int(row[0]), str(row[1]), int(row[2])


def stamps(conn: Any, kind: str, keys: Iterable[Any]) -> dict[str, tuple[int, int, bool]]:
    """``{key: (changed_seq, content_seq, gone)}`` for the keys that have a row."""
    wanted = sorted({str(k) for k in keys})
    out: dict[str, tuple[int, int, bool]] = {}
    for start in range(0, len(wanted), _IN_CHUNK):
        chunk = wanted[start : start + _IN_CHUNK]
        names = ", ".join(f":k{i}" for i in range(len(chunk)))
        params = {f"k{i}": k for i, k in enumerate(chunk)}
        params["kind"] = kind
        for key, changed, content, gone in conn.execute(
            text(
                "SELECT key, changed_seq, content_seq, gone FROM rp_changes "
                f"WHERE kind = :kind AND key IN ({names})"
            ),
            params,
        ):
            out[str(key)] = (int(changed), int(content), bool(gone))
    return out


def content_seqs(conn: Any, kind: str, keys: Iterable[Any]) -> dict[str, int]:
    """``{key: content_seq}``; a key with no row is absent (reads as 0)."""
    return {k: v[1] for k, v in stamps(conn, kind, keys).items()}


def changed_since(
    conn: Any,
    since_seq: int,
    after: Optional[tuple[str, str]],
    upto_seq: int,
    kinds: Optional[Iterable[str]],
    limit: int,
) -> list[tuple[int, str, str, bool]]:
    """``[(changed_seq, kind, key, gone)]`` stamped after the position and at
    most ``upto_seq``, ordered ``(changed_seq, kind, key)``, at most ``limit``.

    The position is ``since_seq`` fully delivered, or, with ``after``, the
    rows of ``since_seq`` up to ``after = (kind, key)`` delivered.
    """
    params: dict[str, Any] = {"since": int(since_seq), "upto": int(upto_seq), "lim": int(limit)}
    if after is None:
        where = "changed_seq > :since"
    else:
        where = (
            "(changed_seq > :since OR (changed_seq = :since AND "
            "(kind > :ak OR (kind = :ak AND key > :akey))))"
        )
        params["ak"], params["akey"] = after
    kind_list = sorted(set(kinds or ()))
    if kind_list:
        names = ", ".join(f":kd{i}" for i in range(len(kind_list)))
        where += f" AND kind IN ({names})"
        params.update({f"kd{i}": k for i, k in enumerate(kind_list)})
    rows = conn.execute(
        text(
            "SELECT changed_seq, kind, key, gone FROM rp_changes "
            f"WHERE {where} AND changed_seq <= :upto "
            "ORDER BY changed_seq, kind, key LIMIT :lim"
        ),
        params,
    )
    return [(int(s), str(k), str(key), bool(g)) for s, k, key, g in rows]


def prune_gone(session: Session, before_seq: int) -> int:
    """Forget ``gone`` rows stamped at or below ``before_seq``; raise the floor
    to the highest one forgotten (a cursor older than that gets ``reset``).

    Returns how many were forgotten. Writes ``rp_sync_state`` and
    ``rp_changes`` itself, as the last step of its own transaction, in the
    order :func:`flush_marks` does: the counter row first, so it queues behind
    any writer holding it and never waits on a stamp while holding one.
    """
    session.execute(text("UPDATE rp_sync_state SET seq = seq WHERE id = 1"))  # lock first
    top = session.execute(
        text("SELECT MAX(changed_seq) FROM rp_changes WHERE gone AND changed_seq <= :b"),
        {"b": int(before_seq)},
    ).scalar()
    if top is None:
        return 0
    session.execute(
        text("UPDATE rp_sync_state SET reset_floor = :t WHERE id = 1 AND reset_floor < :t"),
        {"t": int(top)},
    )
    n = session.execute(
        text("DELETE FROM rp_changes WHERE gone AND changed_seq <= :t"), {"t": int(top)}
    ).rowcount
    return int(n or 0)


def rotate_epoch(session: Session) -> str:
    """Give the counter a new random epoch, and return it.

    For a database restored from a backup: its counter may repeat numbers
    clients already hold, so every cursor and ``etag`` made before must stop
    matching. Each client's next poll answers ``reset`` and every ``etag``
    moves. Holds the counter row, like any other write to it.
    """
    epoch = new_epoch()
    updated = session.execute(
        text("UPDATE rp_sync_state SET epoch = :e WHERE id = 1"), {"e": epoch}
    ).rowcount
    if not updated:
        session.execute(
            text(
                "INSERT INTO rp_sync_state (id, seq, epoch, reset_floor) "
                "VALUES (1, 0, :e, 0) ON CONFLICT (id) DO NOTHING"
            ),
            {"e": epoch},
        )
    return epoch


__all__ = [
    "UnmarkedWrite",
    "changed_since",
    "content_seqs",
    "ensure_state",
    "flush_marks",
    "install",
    "mark",
    "prune_gone",
    "raise_floor",
    "rotate_epoch",
    "stamps",
    "state",
    "strict",
    "watch",
]
