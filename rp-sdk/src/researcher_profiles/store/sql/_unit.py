"""One session for a run of store calls: a unit of work.

Each :class:`SqlProfileStore` method, and each read and write unit of a
:class:`SqlArtifactStorage`, opens its own session by default. Inside
:func:`unit_of_work` they take turns on one session instead, so a run of calls
(one web request, one command) uses one connection, and skips the checkout,
BEGIN and ROLLBACK each call would otherwise cost. The unit keeps that
connection across commits too, until it closes. A host's own data code on
the same engine can take part through :func:`session_for`.

Every call keeps the meaning it had on a session of its own:

- Calls take turns. A call that starts while the session is in use (a call
  nested inside another, or one from a second thread) gets its own session,
  as before.
- When a call ends, whatever it wrote and did not commit is rolled back, and
  every object it loaded is detached: the same end as closing its own session.
  So between calls the session holds no uncommitted write and no row lock;
  only plain reads share its transaction.
- Commits happen where they always did.

A unit also carries a memo for lookups repeated within it (:func:`memo_for`).
Any write on the engine inside the unit clears it, when the statement runs and
again at commit or rollback, so a lookup never answers from before a write.

Never hold a unit across slow outside work: :func:`release_connection` gives
the connection back to the pool between calls.
"""

from __future__ import annotations

import threading
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Optional

from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session

#: The unit open in this context, if any.
_UNIT: ContextVar[Optional["UnitOfWork"]] = ContextVar("rp_unit_of_work", default=None)

#: Key on a connection's ``info``: its transaction ran a write or took a lock.
_WROTE = "rp_unit_wrote"

#: Engines whose statements the units watch (see :func:`_watch`).
_WATCHED: "weakref.WeakSet[Any]" = weakref.WeakSet()
_WATCH_LOCK = threading.Lock()


def _plain_read(statement: str) -> bool:
    """Whether ``statement`` only reads: a SELECT that locks nothing."""
    return statement.startswith("SELECT") and not (
        "FOR UPDATE" in statement or "FOR SHARE" in statement or "FOR NO KEY" in statement
    )


def _watch(engine: Any) -> None:
    """Mark writes on ``engine``'s connections, and clear an open unit's memo on each."""
    with _WATCH_LOCK:
        if engine in _WATCHED:
            return
        _WATCHED.add(engine)

    def before(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        unit = _UNIT.get()
        if unit is None or unit.engine is not engine or _plain_read(statement):
            return
        conn.info[_WROTE] = True
        unit.forget()

    def ended(conn):
        if conn.info.pop(_WROTE, False):
            unit = _UNIT.get()
            if unit is not None and unit.engine is engine:
                unit.forget()

    def checkin(dbapi_connection, record):  # noqa: ARG001
        record.info.pop(_WROTE, None)

    event.listen(engine, "before_cursor_execute", before)
    event.listen(engine, "commit", ended)
    event.listen(engine, "rollback", ended)
    event.listen(engine, "checkin", checkin)


class _UnitSession(Session):
    """A unit's shared session; ``info["rp_unit"]`` is its :class:`UnitOfWork`.

    The unit hears when the session's transaction starts and ends through
    listeners set once on this class (below), not on each new session.
    """


@event.listens_for(_UnitSession, "after_begin")
def _unit_began(session, transaction, connection) -> None:
    session.info["rp_unit"]._on_begin(session, transaction, connection)


@event.listens_for(_UnitSession, "after_transaction_end")
def _unit_ended(session, transaction) -> None:
    session.info["rp_unit"]._on_end(session, transaction)


class UnitOfWork:
    """A lazily opened session that calls on one engine share, one at a time.

    Built by :func:`unit_of_work`; data code reaches it through
    :func:`session_for` and :func:`memo_for`.
    """

    def __init__(self, engine: Any):
        self.engine = engine
        #: Lookups repeated in this unit. Cleared by any write (see the module docs).
        self.memo: dict = {}
        self._memos: list[dict] = []
        self._lock = threading.Lock()
        self._session: Optional[Session] = None
        #: The pooled connection the session is bound to, checked out with it.
        self._connection: Any = None
        #: The connection the session's open transaction holds, if any.
        self._conn: Any = None
        #: No more sharing: calls get their own sessions again.
        self.closed = False
        _watch(engine)

    def new_memo(self) -> dict:
        """A further memo dict that any write clears along with :attr:`memo`."""
        memo: dict = {}
        self._memos.append(memo)
        return memo

    def forget(self) -> None:
        """Clear every memo of this unit."""
        self.memo.clear()
        for memo in self._memos:
            memo.clear()

    # --- the shared session ---------------------------------------------------

    def acquire(self, *, expire_on_commit: bool = True) -> Optional[Session]:
        """The shared session, or ``None`` when it is closed or in use."""
        if self.closed or not self._lock.acquire(blocking=False):
            return None
        if self.closed:
            self._lock.release()
            return None
        s = self._session
        if s is None:
            try:
                self._connection = self.engine.connect()
            except BaseException:
                self._lock.release()
                raise
            s = self._session = _UnitSession(bind=self._connection, info={"rp_unit": self})
        s.expire_on_commit = expire_on_commit
        return s

    def release(self, s: Session, error: Optional[BaseException] = None) -> None:
        """End one call on the shared session, as closing its own session would."""
        try:
            if self._needs_rollback(s, error):
                s.rollback()
            s.expunge_all()
        except Exception:  # noqa: BLE001 - a session that cannot reset is dropped
            self._drop_session()
        finally:
            if self.closed:
                self._drop_session()
            self._lock.release()

    def _needs_rollback(self, s: Session, error: Optional[BaseException]) -> bool:
        if error is not None and (isinstance(error, SQLAlchemyError) or not s.is_active):
            return True
        if s.new or s.dirty or s.deleted:
            return True
        return self._conn is not None and bool(self._conn.info.get(_WROTE))

    def _on_begin(self, session, transaction, connection) -> None:  # noqa: ARG002
        self._conn = connection

    def _on_end(self, session, transaction) -> None:  # noqa: ARG002
        if transaction.parent is None:
            self._conn = None

    @property
    def holds_connection(self) -> bool:
        """Whether the unit holds a pooled connection."""
        return self._connection is not None

    def release_connection(self) -> None:
        """Give the connection back to the pool, if no call is using the session.

        The next call checks one out again. Use before slow outside work, so
        a waiting request never holds a pooled connection idle.
        """
        if self._session is None or not self._lock.acquire(blocking=False):
            return
        try:
            self._drop_session()
        finally:
            self._lock.release()

    def close(self) -> None:
        """Stop sharing, and close the session once no call is using it."""
        self.closed = True
        if self._lock.acquire(blocking=False):
            try:
                self._drop_session()
            finally:
                self._lock.release()

    def _drop_session(self) -> None:
        s, self._session, self._conn = self._session, None, None
        conn, self._connection = self._connection, None
        if s is not None:
            try:
                s.close()
            except Exception:  # noqa: BLE001 - a broken connection is discarded below
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - a broken connection is discarded by the pool
                try:
                    conn.invalidate()
                except Exception:  # noqa: BLE001
                    pass


def current_unit(engine: Any) -> Optional[UnitOfWork]:
    """The open unit on ``engine`` in this context, or ``None``."""
    unit = _UNIT.get()
    if unit is None or unit.closed or unit.engine is not engine:
        return None
    return unit


@contextmanager
def unit_of_work(engine: Any) -> Iterator[UnitOfWork]:
    """Run the block's calls on ``engine`` as one unit of work.

    Inside an open unit on the same engine this joins it. The unit closes when
    the block ends; :meth:`UnitOfWork.close` closes it sooner.
    """
    open_unit = current_unit(engine)
    if open_unit is not None:
        yield open_unit
        return
    unit = UnitOfWork(engine)
    token = _UNIT.set(unit)
    try:
        yield unit
    finally:
        unit.close()
        try:
            _UNIT.reset(token)
        except ValueError:  # pragma: no cover - reset from another context
            _UNIT.set(None)


@contextmanager
def session_for(engine: Any, *, expire_on_commit: bool = True) -> Iterator[Session]:
    """A session on ``engine`` for one call: the open unit's, or a new one.

    A new one when no unit is open on ``engine``, or when its session is in
    use (a nested call, another thread). Either way the call ends as if it had
    closed a session of its own.
    """
    unit = current_unit(engine)
    s = unit.acquire(expire_on_commit=expire_on_commit) if unit is not None else None
    if s is None:
        with Session(engine, expire_on_commit=expire_on_commit) as own:
            yield own
        return
    try:
        yield s
    except BaseException as e:
        unit.release(s, e)  # type: ignore[union-attr]
        raise
    unit.release(s)  # type: ignore[union-attr]


def memo_for(engine: Any) -> Optional[dict]:
    """The open unit's memo on ``engine``, or ``None`` outside a unit."""
    unit = current_unit(engine)
    return None if unit is None else unit.memo


def release_connection(engine: Any = None) -> None:
    """:meth:`UnitOfWork.release_connection` on the open unit, if any.

    With no ``engine``, on whichever unit is open in this context. Call it
    before slow outside work (an HTTP call), so the request does not hold a
    pooled connection while it waits.
    """
    unit = _UNIT.get() if engine is None else current_unit(engine)
    if unit is not None and not unit.closed:
        unit.release_connection()


__all__ = [
    "UnitOfWork",
    "current_unit",
    "memo_for",
    "release_connection",
    "session_for",
    "unit_of_work",
]
