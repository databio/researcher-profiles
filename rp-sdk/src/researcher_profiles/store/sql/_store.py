"""``SqlProfileStore``: a :class:`~researcher_profiles.store.ProfileStore` over an engine."""

import dataclasses
import json
import logging
import weakref
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from pydantic import ValidationError
from sqlalchemy import and_, bindparam, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import QueryableAttribute
from sqlmodel import Session, select

from ...build_state import BuildState
from ...errors import ProfileError, ProfileWriteError
from ...profile import ResearcherProfile
from ...profile.storage import ArtifactStorage
from ...schema import ArtifactRef, GrantRecord, PaperRecord, ProfileDocument
from ...schema.jsonld import canonical_dumps
from ...utils.paths import cache_dir
from .._analytics import _AnalyticsAccessors
from ..config import redact_database_url
from ..db import (
    ArtifactRow,
    BuildStateRow,
    ChunkVectorRow,
    ExpertiseTopicRow,
    GrantRow,
    PaperRow,
    ProfileRow,
    ProfileVectorRow,
    RidAliasRow,
    SlugAliasRow,
    create_all,
    new_content_token,
)
from ..hooks import _HookedStore
from ..protocol import (
    LIST_ROW_FIELDS,
    IngestResult,
    ListRow,
    ProfileNotFoundError,
    ProfileRef,
    RetiredRidError,
    UploadError,
)
from . import _vectors
from ._shared import (
    RENDERED_URLS,
    _is_memory_sqlite,
    _is_text,
    artifact_rows,
    delete_rows,
    insert_rows,
    list_columns_for,
    render_collection,
)
from ._storage import SqlArtifactStorage
from ._unit import memo_for, release_connection, session_for, unit_of_work

if TYPE_CHECKING:  # pragma: no cover - typing only
    import numpy as np

    from ...embeddings.protocol import VectorIndex

logger = logging.getLogger(__name__)

#: Ids per ``IN (...)`` clause; keeps every backend under its bound-parameter limit.
_IN_CHUNK = 500

#: A memo miss, told apart from a remembered ``None``.
_MISSING = object()

# Prebuilt statements for the lookups most calls start with. Building a SELECT
# and its cache key takes about 40 us, longer than the database takes to
# answer it, so each is built once and takes its values as bound parameters.
_PROFILE_BY_SLUG = select(ProfileRow).where(ProfileRow.slug == bindparam("slug"))
_PROFILE_BY_RID = select(ProfileRow).where(ProfileRow.rid == bindparam("rid"))
_PROFILE_ID_BY_RID = select(ProfileRow.profile_id).where(ProfileRow.rid == bindparam("rid"))

#: ``(by profile_id, by slug, by rid)`` SELECTs per column list (:func:`_resolve_statements`).
#: :meth:`SqlProfileStore.held_artifacts`: the artifact rows that hold a body
#: (a rendered collection, or a ``text`` or ``data`` body) and their sizes.
_HELD_COLUMNS = (
    ArtifactRow.content_url,
    ArtifactRow.size_bytes,
    func.length(ArtifactRow.text),
    func.length(ArtifactRow.data),
)
_HOLDS_BODY = or_(
    ArtifactRow.rendered == True,  # noqa: E712 - SQL expression
    ArtifactRow.text.is_not(None),
    ArtifactRow.data.is_not(None),
)
_HELD_ARTIFACTS = (
    select(*_HELD_COLUMNS)
    .where(ArtifactRow.profile_id == bindparam("profile_id"))
    .where(_HOLDS_BODY)
)
_HELD_ARTIFACTS_OF_RECORD = (
    select(ProfileRow.profile_id, *_HELD_COLUMNS)
    .outerjoin(ArtifactRow, and_(ArtifactRow.profile_id == ProfileRow.profile_id, _HOLDS_BODY))
    .where(ProfileRow.profile_id == bindparam("profile_id"))
)

_RESOLVE_STATEMENTS: dict[tuple[int, ...], tuple[Any, Any, Any]] = {}


def _resolve_statements(columns: list[Any]) -> tuple[Any, Any, Any]:
    """The three SELECTs of ``columns`` :meth:`SqlProfileStore._resolve` runs.

    Built once per list of mapped columns; a list holding any other
    expression is built fresh each time, so the cache cannot grow.
    """
    key = tuple(id(c) for c in columns)
    found = _RESOLVE_STATEMENTS.get(key)
    if found is None:
        found = (
            select(*columns).where(ProfileRow.profile_id == bindparam("profile_id")),
            select(*columns).where(ProfileRow.slug == bindparam("slug")),
            select(*columns).where(ProfileRow.rid == bindparam("rid")),
        )
        if all(isinstance(c, QueryableAttribute) for c in columns):
            _RESOLVE_STATEMENTS[key] = found
    return found


#: What a ``ref`` may be: a slug (or a retired slug), a rid (or a retired rid),
#: an integer ``profile_id`` (the record key), or ``"#<profile_id>"``.
Ref = str | int


def _as_profile_id(ref: Any) -> Optional[int]:
    """The ``profile_id`` a ref spells, or ``None`` when it is a slug."""
    if isinstance(ref, bool):
        return None
    if isinstance(ref, int):
        return ref
    if isinstance(ref, str) and ref.startswith("#") and ref[1:].isdigit():
        return int(ref[1:])
    return None


#: The :class:`ListRow` columns, in :data:`LIST_ROW_FIELDS` order.
_LIST_COLUMNS = [getattr(ProfileRow, name) for name in LIST_ROW_FIELDS]


def _list_row(values: Any) -> ListRow:
    """A :class:`ListRow` from one selected row of :data:`LIST_ROW_FIELDS`."""
    row = dict(zip(LIST_ROW_FIELDS, values))
    # A row the backfill has not reached yet: every tier missing (private).
    row["list_tiers"] = dict(row.get("list_tiers") or {})
    return ListRow(**row)


def _remember_list_row(memo: dict, ref: Ref, found: Any) -> None:
    """Remember one selected :data:`LIST_ROW_FIELDS` row under ``ref`` and its ``profile_id``."""
    for key in {ref, int(found.profile_id)}:
        memo[("rp.key", key)] = found
        memo[("rp.list_row", key)] = _list_row(found)


def _copy_row(row: ListRow) -> ListRow:
    """A copy of a remembered :class:`ListRow`, so no caller changes another's."""
    return dataclasses.replace(row, list_tiers=dict(row.list_tiers))


class SqlProfileStore(_HookedStore, _AnalyticsAccessors):
    """A set of profiles living in SQL tables.

    ``engine_or_url`` may be a SQLAlchemy ``Engine`` or a connection URL. The
    store owns no per-profile state: every operation opens its own session, and
    the :class:`SqlArtifactStorage` behind a profile handed out by :meth:`get` opens
    its own for each read and each write unit.

    ``one_profile_per_rid`` (default ``True``) holds at most one record per
    person, like a directory corpus: a create about a rid that already has a
    record is refused, and a rid is a ref. A host that keeps several records
    about one person passes ``False``; then a bare rid is not a ref here: the
    host says which record it means (the API's ``hooks.resolve_ref``),
    :meth:`profiles_about` lists them, and records are addressed by slug or
    key.
    """

    def __init__(self, engine_or_url: Any, *, one_profile_per_rid: bool = True):
        if isinstance(engine_or_url, str):
            from sqlmodel import create_engine

            kwargs: dict[str, Any] = {}
            if engine_or_url.startswith("sqlite"):
                kwargs["connect_args"] = {"check_same_thread": False}
                if _is_memory_sqlite(engine_or_url):
                    # An in-memory database is private per connection, and the
                    # default pool gives each thread its own, so threads would
                    # see different empty databases. StaticPool shares one.
                    from sqlalchemy.pool import StaticPool

                    kwargs["poolclass"] = StaticPool
            self.engine = create_engine(engine_or_url, **kwargs)
        else:
            self.engine = engine_or_url
        # Display only (messages, ``location``): never the password.
        engine_url = getattr(self.engine, "url", None)
        if isinstance(engine_or_url, str) or not hasattr(engine_url, "render_as_string"):
            self.url = redact_database_url(str(engine_or_url))
        else:
            self.url = engine_url.render_as_string(hide_password=True)
        # Profiles already handed out, held weakly so a later hook reaches
        # them without the store keeping anything alive.
        self._live: "weakref.WeakSet[ResearcherProfile]" = weakref.WeakSet()
        self.one_profile_per_rid = one_profile_per_rid
        self._init_hooks()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"SqlProfileStore(url={self.url!r})"

    # --- identity of the store ---------------------------------------------

    @property
    def location(self) -> str:
        """The database URL. Display only."""
        return self.url

    @property
    def root(self) -> None:
        """Always ``None``: this store is not a directory."""
        return None

    # --- hooks --------------------------------------------------------------

    def _live_profiles(self):
        return list(self._live)

    def _admit(self, prof: ResearcherProfile) -> ResearcherProfile:
        self._thread_hooks(prof)
        self._live.add(prof)
        return prof

    def evict(self, ref: Ref) -> None:  # noqa: ARG002 - protocol signature
        """Bump the write generation. There are no cached rows to drop.

        The analytics hold a view that could be pre-write; the bump drops it.
        """
        self._bump_generation()

    # --- lifecycle ----------------------------------------------------------

    def create_all(self) -> None:
        """Create the ``rp_*`` tables if absent. Fresh-instance convenience."""
        create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """A session for one call: the open unit of work's, else a new one."""
        with session_for(self.engine) as s:
            yield s

    def unit_of_work(self):
        """Run a block of calls on this store as one unit of work (one session).

        See :func:`~researcher_profiles.store.sql._unit.unit_of_work`.
        """
        return unit_of_work(self.engine)

    def release_connection(self) -> None:
        """Give the open unit's connection back to the pool before slow outside work.

        See :func:`~researcher_profiles.store.sql._unit.release_connection`.
        """
        release_connection(self.engine)

    # --- lookup -------------------------------------------------------------

    def _row_for(self, s: Session, ref: Ref) -> Optional[ProfileRow]:
        """The live row ``ref`` names, or ``None``.

        An integer (or ``"#<id>"``) is a ``profile_id``; a string is a slug,
        then a retired slug (``rp_slug_aliases``), then, on a store that holds
        one record per person, a rid (a retired rid through
        ``rp_rid_aliases``). A slug can never be mistaken for a rid: the slug
        is tried first. On a store with several records per person a bare rid
        names nothing here; the host says which record it means.
        """
        profile_id = _as_profile_id(ref)
        if profile_id is not None:
            return s.get(ProfileRow, profile_id)
        if not isinstance(ref, str) or not ref:
            return None
        row = self._slug_row(s, ref)
        if row is not None or not self.one_profile_per_rid:
            return row
        target = self._rid_successor(s, ref) or ref
        return s.exec(_PROFILE_BY_RID, params={"rid": target}).first()

    @staticmethod
    def _slug_row(s: Session, slug: str) -> Optional[ProfileRow]:
        """The live row ``slug`` names: the live slug, then a retired slug."""
        row = s.exec(_PROFILE_BY_SLUG, params={"slug": slug}).first()
        if row is not None:
            return row
        alias = s.get(SlugAliasRow, slug)
        return None if alias is None else s.get(ProfileRow, alias.profile_id)

    @staticmethod
    def _former_slug_error(slug: str, live: ProfileRow, rid: Optional[str]) -> RetiredRidError:
        """The refusal for a write at ``slug``, a former slug of the record ``live``."""
        about = f"; this write is about {rid!r}" if rid else ""
        return RetiredRidError(
            slug,
            live.rid,
            rid=rid,
            slug=slug,
            message=(
                f"{slug!r} is a former slug of {live.slug!r} (renamed, or merged into it), "
                f"which is about {live.rid!r}{about}; a former slug cannot be reused"
            ),
        )

    def _refuse_second_record(self, s: Session, rid: str, slug: str) -> None:
        """Refuse a create about a rid that already has a record, on a store
        that holds one record per person (``one_profile_per_rid``)."""
        if not self.one_profile_per_rid:
            return
        if s.exec(_PROFILE_ID_BY_RID, params={"rid": rid}).first() is not None:
            raise ProfileWriteError(
                self.url,
                f"cannot create {slug!r}: a profile with rid {rid!r} already exists, "
                "and this store holds one record per person",
            )

    def _require_row(self, s: Session, ref: Ref) -> ProfileRow:
        """:meth:`_row_for`, raising :class:`ProfileNotFoundError` on a miss."""
        row = self._row_for(s, ref)
        if row is None:
            raise self._not_found(ref)
        return row

    def _not_found(self, ref: Ref) -> ProfileNotFoundError:
        """The miss :meth:`_require_row` and :meth:`_require_key` raise."""
        profile_id = _as_profile_id(ref)
        tried = (
            f"no rp_profiles row with profile_id={profile_id}"
            if profile_id is not None
            else (
                f"no rp_profiles row with slug={ref!r}, no retired slug {ref!r}, "
                f"and no profile whose rid is {ref!r}"
                if self.one_profile_per_rid
                else f"no rp_profiles row with slug={ref!r}, and no retired slug {ref!r}"
            )
        )
        return ProfileNotFoundError(f"nothing in {self.url} matches {ref!r}: {tried}")

    def _resolve(self, s: Session, ref: Ref, columns: list[Any]) -> Any:
        """:meth:`_row_for`'s answer as a row of ``columns`` (two or more), or ``None``.

        The same lookups in the same order, selecting only ``columns``: a
        lookup that needs a key or a list column never reads the document.
        """
        by_id, by_slug, by_rid = _resolve_statements(columns)
        profile_id = _as_profile_id(ref)
        if profile_id is not None:
            return s.exec(by_id, params={"profile_id": profile_id}).first()
        if not isinstance(ref, str) or not ref:
            return None
        found = s.exec(by_slug, params={"slug": ref}).first()
        if found is None:
            alias = s.get(SlugAliasRow, ref)
            if alias is not None:
                found = s.exec(by_id, params={"profile_id": alias.profile_id}).first()
        if found is not None or not self.one_profile_per_rid:
            return found
        target = self._rid_successor(s, ref) or ref
        return s.exec(by_rid, params={"rid": target}).first()

    def _key_for(self, s: Session, ref: Ref, *extra: Any) -> Any:
        """``(profile_id, slug, *extra)`` of the record ``ref`` names, or ``None``.

        ``(profile_id, slug)`` alone is remembered for the open unit of work.
        There it reads the whole :class:`ListRow` in the same ``SELECT`` and
        remembers that too, since a request that resolves a ref usually lists
        or checks the record next (:meth:`row_for`).
        """
        memo = None if extra else memo_for(self.engine)
        if memo is None:
            return self._resolve(s, ref, [ProfileRow.profile_id, ProfileRow.slug, *extra])
        found = memo.get(("rp.key", ref))
        if found is None:
            found = self._resolve(s, ref, _LIST_COLUMNS)
            if found is not None:
                _remember_list_row(memo, ref, found)
        return found

    def _require_key(self, s: Session, ref: Ref, *extra: Any) -> Any:
        """:meth:`_key_for`, raising :class:`ProfileNotFoundError` on a miss."""
        found = self._key_for(s, ref, *extra)
        if found is None:
            raise self._not_found(ref)
        return found

    def profile_id_for(self, ref: Ref) -> int:
        """The ``profile_id`` of the record ``ref`` names."""
        with self.session() as s:
            return int(self._require_key(s, ref).profile_id)

    @staticmethod
    def _rid_successor(s: Session, rid: str) -> Optional[str]:
        """The successor of a retired rid, or ``None`` (a live rid wins).

        Remembered for the open unit of work, misses included: most rids were
        never retired.
        """
        memo = memo_for(s.get_bind().engine)
        if memo is not None:
            found = memo.get(("rp.successor", rid), _MISSING)
            if found is not _MISSING:
                return found
        successor = None
        alias = s.get(RidAliasRow, rid)
        if alias is not None and s.exec(_PROFILE_ID_BY_RID, params={"rid": rid}).first() is None:
            successor = alias.successor_rid
        if memo is not None:
            memo[("rp.successor", rid)] = successor
        return successor

    @staticmethod
    def _refuse_retired(s: Session, rid: Optional[str], slug: Optional[str]) -> None:
        """Raise :class:`RetiredRidError` if a write would reuse a retired rid or slug.

        Rid and slug are checked in their own namespaces: ``rp_rid_aliases``
        and ``rp_slug_aliases``. A live record always beats an alias.
        """
        if rid:
            successor = SqlProfileStore._rid_successor(s, rid)
            if successor is not None:
                raise RetiredRidError(rid, successor, rid=rid, slug=slug)
        if slug:
            alias = s.get(SlugAliasRow, slug)
            if (
                alias is not None
                and s.exec(select(ProfileRow.profile_id).where(ProfileRow.slug == slug)).first()
                is None
            ):
                target = s.get(ProfileRow, alias.profile_id)
                if target is None:
                    raise RetiredRidError(slug, "?", rid=rid, slug=slug)
                raise SqlProfileStore._former_slug_error(slug, target, rid)

    def successor_rid(self, rid: str) -> Optional[str]:
        """See :meth:`~researcher_profiles.store.ProfileStore.successor_rid`."""
        with self.session() as s:
            return self._rid_successor(s, rid)

    def profiles_about(self, rid: str) -> list[ProfileRef]:
        """See :meth:`~researcher_profiles.store.ProfileStore.profiles_about`.

        By ``profile_id`` (oldest first). Selects the identity columns only,
        never a document.
        """
        with self.session() as s:
            target = self._rid_successor(s, rid) or rid
            rows = s.exec(
                select(ProfileRow.profile_id, ProfileRow.rid, ProfileRow.slug)
                .where(ProfileRow.rid == target)
                .order_by(ProfileRow.profile_id)
            ).all()
        return [ProfileRef(profile_id=pid, rid=r, slug=slug) for pid, r, slug in rows]

    def alias_slugs(self) -> set[str]:
        """Every retired slug."""
        with self.session() as s:
            return set(s.exec(select(SlugAliasRow.old_slug)).all())

    def rids_with_email(self, email: str) -> list[str]:
        """Reads the ``rp_profiles.email`` projection."""
        needle = (email or "").strip().lower()
        if not needle:
            return []
        with self.session() as s:
            return list(
                s.exec(
                    select(ProfileRow.rid)
                    .where(func.lower(func.trim(ProfileRow.email)) == needle)
                    .order_by(ProfileRow.rid)
                ).all()
            )

    def exists(self, ref: Ref) -> bool:
        with self.session() as s:
            return self._key_for(s, ref) is not None

    def resolve_slug(self, ref: Ref) -> str:
        """Map a ref (a slug, a rid, either retired, or a ``profile_id``) to the live slug."""
        with self.session() as s:
            return self._require_key(s, ref).slug

    def write_lookup_index(self) -> None:
        """``None``: no directory. :meth:`profiles_about` answers the same question."""
        return None

    def list_slugs(self) -> list[str]:
        """Every profile's display handle, sorted. Selects one column only."""
        with self.session() as s:
            return list(s.exec(select(ProfileRow.slug).order_by(ProfileRow.slug)).all())

    def list_profiles(self) -> list[ProfileRow]:
        """Every profile row in the store, ordered by slug."""
        with self.session() as s:
            return list(s.exec(select(ProfileRow).order_by(ProfileRow.slug)).all())

    def list_rows(
        self,
        *,
        rids: Optional[Iterable[str]] = None,
        profile_ids: Optional[Iterable[int]] = None,
    ) -> list[ListRow]:
        """See :meth:`~researcher_profiles.store.ProfileStore.list_rows`.

        One ``SELECT`` of exactly the :class:`ListRow` columns (never
        ``document``), in ``IN`` chunks when filtered. ``rids`` follows a
        retired rid to its successor, as :meth:`profiles_about` does.
        """
        columns = [getattr(ProfileRow, name) for name in LIST_ROW_FIELDS]
        base = select(*columns).order_by(ProfileRow.slug)
        with self.session() as s:
            if rids is not None:
                targets = self._rid_targets(s, rids)
                if not targets:
                    return []
                base = base.where(ProfileRow.rid.in_(sorted(targets)))
            if profile_ids is None:
                found = list(s.exec(base).all())
            else:
                ids = sorted({int(i) for i in profile_ids})
                found = []
                for start in range(0, len(ids), _IN_CHUNK):
                    chunk = ids[start : start + _IN_CHUNK]
                    found.extend(s.exec(base.where(ProfileRow.profile_id.in_(chunk))).all())
        rows = [_list_row(values) for values in found]
        rows.sort(key=lambda r: r.slug)
        return rows

    def row_for(self, ref: Ref) -> ListRow:
        """See :meth:`~researcher_profiles.store.ProfileStore.row_for`.

        Resolves ``ref`` as :meth:`_row_for` does, selecting exactly the
        :class:`ListRow` columns: one ``SELECT`` for a live slug or a
        ``profile_id``, never the document.
        """
        memo = memo_for(self.engine)
        held = None if memo is None else memo.get(("rp.list_row", ref))
        if held is not None:
            return _copy_row(held)
        with self.session() as s:
            found = self._resolve(s, ref, _LIST_COLUMNS)
        if found is None:
            raise ProfileNotFoundError(f"nothing in {self.url} matches {ref!r}")
        if memo is not None:
            _remember_list_row(memo, ref, found)
        return _list_row(found)

    def _rid_targets(self, s: Session, rids: Iterable[str]) -> set[str]:
        """The rids whose records ``rids`` name: a live rid as is, a retired one
        as its successor (:meth:`_rid_successor`, for many at once)."""
        wanted = sorted({r for r in rids if r})
        live: set[str] = set()
        for start in range(0, len(wanted), _IN_CHUNK):
            chunk = wanted[start : start + _IN_CHUNK]
            live.update(s.exec(select(ProfileRow.rid).where(ProfileRow.rid.in_(chunk))).all())
        retired = [r for r in wanted if r not in live]
        successors: set[str] = set()
        for start in range(0, len(retired), _IN_CHUNK):
            chunk = retired[start : start + _IN_CHUNK]
            successors.update(
                s.exec(
                    select(RidAliasRow.successor_rid).where(RidAliasRow.old_rid.in_(chunk))
                ).all()
            )
        return live | successors

    def rebuild_list_columns(self, *, batch: int = 200) -> int:
        """Recompute every profile's list columns from its rows. Returns how many.

        The backfill after the columns were added to an existing database, and
        the repair if they are ever suspected wrong. Every write keeps them
        correct on its own (``list_columns_for``), so this is never part of a
        write. One transaction per ``batch`` profiles; no hook fires, since no
        content changes.
        """
        with self.session() as s:
            ids = list(s.exec(select(ProfileRow.profile_id).order_by(ProfileRow.profile_id)))
        done = 0
        for start in range(0, len(ids), batch):
            with self.session() as s:
                for profile_id in ids[start : start + batch]:
                    row = s.get(ProfileRow, profile_id)
                    if row is None:  # deleted since the id list was read
                        continue
                    for name, value in list_columns_for(s, profile_id, row.document).items():
                        setattr(row, name, value)
                    # The list row may now read differently.
                    row.content_token = new_content_token()
                    s.add(row)
                    done += 1
                s.commit()
        return done

    def get(self, ref: Ref, *, eager: bool = False) -> ResearcherProfile:
        """Load one profile, backed by a :class:`SqlArtifactStorage` over its rows.

        Inside a unit of work the row is read once per ref; each call still
        gets a profile object of its own.
        """
        memo = memo_for(self.engine)
        found = None if memo is None else memo.get(("rp.row", ref))
        if found is None:
            with self.session() as s:
                row = self._require_row(s, ref)
                found = (int(row.profile_id), row.slug, row.rid, row.document)
            if memo is not None:
                memo[("rp.row", ref)] = found
        profile_id, slug, rid, document = found
        if memo is not None:
            # What ``load_persisted_document`` compares a new document against.
            memo[("rp.doc", profile_id)] = document
        return self._profile_from(profile_id, slug, rid, document, eager=eager)

    def _profile_from_row(self, row: ProfileRow, *, eager: bool = False) -> ResearcherProfile:
        """A profile over ``row``, primed with the document already read."""
        return self._profile_from(int(row.profile_id), row.slug, row.rid, row.document, eager=eager)

    def _profile_from(
        self, profile_id: int, slug: str, rid: str, document: Any, *, eager: bool = False
    ) -> ResearcherProfile:
        storage = SqlArtifactStorage(self, profile_id, slug=slug, rid=rid, document=document)
        return self._admit(ResearcherProfile(storage, eager=eager))

    def get_many(self, profile_ids: Iterable[int]) -> dict[int, ResearcherProfile]:
        """The live profiles among ``profile_ids``, keyed by id, in one read.

        Each is built as :meth:`get` builds it. Missing ids are absent.
        """
        ids = sorted({int(i) for i in profile_ids})
        rows: list[ProfileRow] = []
        with self.session() as s:
            for start in range(0, len(ids), _IN_CHUNK):
                chunk = ids[start : start + _IN_CHUNK]
                rows.extend(
                    s.exec(select(ProfileRow).where(ProfileRow.profile_id.in_(chunk))).all()
                )
            return {int(r.profile_id): self._profile_from_row(r) for r in rows}

    # --- ingest -------------------------------------------------------------

    def put(
        self,
        profile: ResearcherProfile,
        *,
        slug: Optional[str] = None,
        include_binary: bool = False,
    ) -> int:
        """Write ``profile`` into the store, in one transaction. Returns its ``profile_id``.

        Takes any ``ResearcherProfile``. Keyed on the slug: a live slug is a
        replace (same record, same ``profile_id``; the rid must match), and so
        is a former slug (renamed or merged) whose record is about the same
        rid, which keeps that record's live slug. A new slug is a create. Every
        child row is replaced rather than diffed, so the rows always equal
        the source.

        Artifacts come from the profile's recorded manifest when it has one
        (see :meth:`_manifest_of`), else from walking the directory.

        ``include_binary`` opts into storing binary bodies; without it a binary
        artifact keeps its manifest row and loses only its bytes. Vectors are
        shredded on every put regardless.

        The store's pre-commit hooks run in the same transaction, after the
        rows are written, as one write unit of kind ``import`` (so an upload
        is a write like any other); a hook that raises rolls the upload back.
        Post-commit hooks fire once it has landed.

        Raises :class:`RetiredRidError` when a create would reuse a rid a
        merge retired, or a former slug's record is about another rid;
        ``ProfileWriteError`` when a live slug's rid differs, or when a store
        that holds one record per person already holds one about the rid.
        That covers
        :meth:`commit_directory` and :meth:`import_directory`.
        """
        handle = slug or profile.slug
        with self.session() as s:
            profile_id = self._write_profile_rows(
                s, profile, slug=handle, include_binary=include_binary
            )
            storage = SqlArtifactStorage(self, profile_id, slug=handle, rid=profile.metadata.rid)
            # Bound before the unit opens: the unit runs on this session, so
            # the hooks see the rows just written and commit with them.
            storage.session = s
            # Hooks threaded, not admitted: this profile object lives only for
            # the upload, and a live one would shadow later handed-out copies.
            prof = ResearcherProfile(storage)
            self._thread_hooks(prof)
            with prof.write_unit("import") as ctx:
                storage.refresh_derived(ctx)
                prof._run_pre_commit_hooks(ctx)
        self._bump_generation()
        return profile_id

    def _write_profile_rows(
        self,
        s: Session,
        profile: ResearcherProfile,
        *,
        slug: str,
        include_binary: bool,
        row: Optional[ProfileRow] = None,
    ) -> int:
        """Write ``profile``'s rows on ``s``. Flushes, never commits. Returns the ``profile_id``.

        ``row`` (else the live row ``slug`` names, through a former slug
        too) is replaced in place: its identity columns stay, its live slug
        included, and its content and children are rewritten. With no live
        row a new one is inserted. The parent is never deleted and re-inserted, which would
        mint a new ``profile_id`` and orphan every host row keyed on it.
        Shared by :meth:`put` and :meth:`merge_into`.
        """
        meta = profile.metadata
        rid = meta.rid
        document = profile.persisted_document() or json.loads(
            canonical_dumps(meta.model_dump(mode="json"))
        )
        soul = profile.soul or ""
        parts = self._manifest_of(profile)
        fresh = ProfileRow.from_document(meta, slug=slug, document=document, soul=soul)

        live = row if row is not None else self._slug_row(s, slug)
        if live is not None:
            if live.rid != rid and live.slug != slug:
                raise self._former_slug_error(slug, live, rid)
            if live.rid != rid:
                raise ProfileWriteError(
                    self.url,
                    f"cannot replace {slug!r}: staged rid {rid!r} does not match "
                    f"existing rid {live.rid!r}",
                )
            live.take_content(fresh)
            s.add(live)
            profile_id = int(live.profile_id)
            self._delete_children(s, profile_id)
        else:
            self._refuse_retired(s, rid, slug)
            self._refuse_second_record(s, rid, slug)
            fresh.rid = rid
            fresh.slug = slug
            s.add(fresh)
            # Flush the parent BEFORE any child. These tables have FK columns but
            # no `relationship()`, so SQLAlchemy may otherwise insert children
            # first, and Postgres FKs are not deferrable. A refusal by a host's
            # own constraints is a write error, not a crash.
            try:
                s.flush()
            except IntegrityError as e:
                raise ProfileWriteError(
                    self.url, f"cannot create {slug!r}: refused by the database: {e.orig}"
                ) from e
            profile_id = int(fresh.profile_id)
        s.flush()

        # The child rows, one INSERT per table (nothing reads their keys back).
        children: list[Any] = [
            PaperRow.from_record(profile_id, paper, ordinal=ordinal)
            for ordinal, paper in enumerate(profile.papers)
        ]
        children += [
            GrantRow.from_record(profile_id, grant, ordinal=ordinal)
            for ordinal, grant in enumerate(profile.grants)
        ]
        children += [
            ExpertiseTopicRow(profile_id=profile_id, ordinal=ordinal, topic=topic)
            for ordinal, topic in enumerate(meta.expertise)
        ]

        seen: set[str] = set()
        for slot, part, ordinal in parts:
            if part.content_url in seen:
                continue
            seen.add(part.content_url)
            children.append(
                self._artifact_row(
                    profile_id, part, slot, ordinal, profile.storage, include_binary=include_binary
                )
            )

        state = profile.build_state
        if state is not None and (state.papers or state.build.completed_phases):
            children.append(
                BuildStateRow(
                    profile_id=profile_id,
                    schema_version=int(state.schema_version),
                    state=state.model_dump(mode="json", exclude_none=True),
                )
            )

        # Vectors: shredded into queryable rows; see ``_vectors``.
        children += list(_vectors.shred_profile(profile_id, profile))
        insert_rows(s, children)

        # The list columns count the child rows just written.
        target = live if live is not None else fresh
        for name, value in list_columns_for(s, profile_id, meta).items():
            setattr(target, name, value)
        s.add(target)
        s.flush()
        return profile_id

    def import_directory(self, path: str | Path, *, include_binary: bool = False) -> int:
        """Sugar for ``put(ResearcherProfile.from_files(path))``. Returns the ``profile_id``."""
        return self.put(ResearcherProfile.from_files(path), include_binary=include_binary)

    def commit_directory(
        self, slug: str, staging: Path, *, build_missing_index: bool = False
    ) -> IngestResult:
        """Make a fully-staged profile directory live in this store.

        One transaction, so a new record and its child rows commit together or
        not at all. A live ``slug`` is a replace, and so is a former slug about
        the same rid (see :meth:`put`); the result names the live slug.

        A staged ``.cache/embeddings.sqlite`` is shredded into vector rows and
        reported as ``indexed=True``. Ingest is the only moment a vector can
        enter this store, so ``build_missing_index`` builds one first
        (best-effort; failure leaves the profile committed but unindexed).
        """
        try:
            staged = ResearcherProfile.from_files(staging)
            name = staged.metadata.name
            level = str(staged.level)
        except (OSError, ValueError, ProfileError, ValidationError) as e:
            raise UploadError(f"staged profile failed to load: {e}") from e
        indexed = (cache_dir(staging) / "embeddings.sqlite").is_file()
        if not indexed and build_missing_index:
            indexed = self._try_build_index(Path(staging))
            if indexed:
                staged = ResearcherProfile.from_files(staging)
        profile_id = self.put(staged, slug=slug, include_binary=True)
        return IngestResult(
            slug=self.resolve_slug(profile_id),
            rid=staged.metadata.rid,
            name=name,
            level=level,
            indexed=indexed,
            profile_id=profile_id,
        )

    def merge_into(
        self,
        retired_ref: Ref,
        staging: Path,
        *,
        survivor_ref: Optional[Ref],
        survivor_rid: str,
        survivor_slug: str,
        build_missing_index: bool = True,
    ) -> IngestResult:
        """Retire one record into another, in ONE write unit.

        See :meth:`~researcher_profiles.store.ProfileStore.merge_into`. Hooks
        run on the unit's own session, so a host can re-key its rows in the
        same transaction.

        Raises :class:`ProfileWriteError` when the retired and survivor
        records are the same, the survivor is not about ``survivor_rid``, a
        convert keeps the rid, or the staged rid is not ``survivor_rid``; :class:`RetiredRidError` when
        ``survivor_rid`` was itself retired or ``survivor_slug`` redirects to
        another record; :class:`ProfileNotFoundError` when a ref names no live
        record; :class:`UploadError` when the staged directory does not load.
        """
        with self.session() as s:
            retired = self._row_for(s, retired_ref)
            if retired is None:
                raise ProfileNotFoundError(f"no live profile {retired_ref!r} in {self.url}")
            retired_pid, retired_rid, retired_slug = (
                int(retired.profile_id),
                retired.rid,
                retired.slug,
            )
            survivor_pid: Optional[int] = None
            survivor_old_slug: Optional[str] = None
            if survivor_ref is not None:
                survivor = self._row_for(s, survivor_ref)
                if survivor is None:
                    raise ProfileNotFoundError(f"no live profile {survivor_ref!r} in {self.url}")
                if int(survivor.profile_id) == retired_pid:
                    raise ProfileWriteError(self.url, "cannot merge a profile into itself")
                if survivor.rid != survivor_rid:
                    raise ProfileWriteError(
                        self.url,
                        f"survivor {survivor.slug!r} is about {survivor.rid!r}, "
                        f"not {survivor_rid!r}",
                    )
                survivor_pid, survivor_old_slug = int(survivor.profile_id), survivor.slug
            elif survivor_rid == retired_rid:
                raise ProfileWriteError(
                    self.url, f"a convert must change the rid; {retired_rid!r} is unchanged"
                )
            # A merge must never make a retired rid live again, nor take a slug
            # that still redirects to (or names) another record.
            self._refuse_retired(s, survivor_rid, None)
            ours = {retired_pid, survivor_pid}
            slug_alias = s.get(SlugAliasRow, survivor_slug)
            if slug_alias is not None and slug_alias.profile_id not in ours:
                self._refuse_retired(s, survivor_rid, survivor_slug)
            holder = s.exec(
                select(ProfileRow.profile_id).where(ProfileRow.slug == survivor_slug)
            ).first()
            if holder is not None and holder not in ours:
                raise ProfileWriteError(
                    self.url, f"slug {survivor_slug!r} names another profile in this store"
                )
        try:
            staged = ResearcherProfile.from_files(staging)
            name = staged.metadata.name
            level = str(staged.level)
        except (OSError, ValueError, ProfileError, ValidationError) as e:
            raise UploadError(f"staged profile failed to load: {e}") from e
        if staged.metadata.rid != survivor_rid:
            raise ProfileWriteError(
                self.url,
                f"staged rid {staged.metadata.rid!r} is not the survivor rid {survivor_rid!r}",
            )
        indexed = (cache_dir(staging) / "embeddings.sqlite").is_file()
        if not indexed and build_missing_index:
            indexed = self._try_build_index(Path(staging))
            if indexed:
                staged = ResearcherProfile.from_files(staging)

        target_pid = survivor_pid if survivor_pid is not None else retired_pid
        storage = SqlArtifactStorage(self, target_pid, slug=survivor_slug, rid=survivor_rid)
        storage.context_extra = {
            "retired_profile_id": retired_pid if survivor_pid is not None else None,
            "retired_rid": retired_rid if retired_rid != survivor_rid else None,
            "retired_slug": retired_slug,
        }
        prof = self._admit(ResearcherProfile(storage))
        try:
            self._merge_unit(
                prof,
                storage,
                staged,
                retired_pid=retired_pid,
                retired_rid=retired_rid,
                retired_slug=retired_slug,
                survivor_pid=survivor_pid,
                survivor_rid=survivor_rid,
                survivor_slug=survivor_slug,
                survivor_old_slug=survivor_old_slug,
            )
        finally:
            storage.context_extra = {}
        self._bump_generation()
        return IngestResult(
            slug=survivor_slug,
            rid=survivor_rid,
            name=name,
            level=level,
            indexed=indexed,
            profile_id=target_pid,
        )

    def _merge_unit(
        self,
        prof: ResearcherProfile,
        storage: SqlArtifactStorage,
        staged: ResearcherProfile,
        *,
        retired_pid: int,
        retired_rid: str,
        retired_slug: str,
        survivor_pid: Optional[int],
        survivor_rid: str,
        survivor_slug: str,
        survivor_old_slug: Optional[str],
    ) -> None:
        """The one write unit behind :meth:`merge_into`.

        A regular merge (``survivor_pid`` given) deletes the retired record and
        rewrites the survivor; a convert rewrites the retired record under the
        new rid. Either way the record that survives keeps its ``profile_id``,
        and every slug it or the retired record was known by keeps resolving
        to it.
        """
        with prof.write_unit("merge") as ctx:
            s = ctx.session
            if survivor_pid is not None:
                # The retired record's old handles follow it onto the survivor.
                for alias in s.exec(
                    select(SlugAliasRow).where(SlugAliasRow.profile_id == retired_pid)
                ).all():
                    alias.profile_id = survivor_pid
                    s.add(alias)
                s.flush()
                self._delete_children(s, retired_pid)
                gone = s.get(ProfileRow, retired_pid)
                if gone is not None:
                    s.delete(gone)
                s.flush()
                row = s.get(ProfileRow, survivor_pid)
            else:
                row = s.get(ProfileRow, retired_pid)
                row.rid = survivor_rid
            row.slug = survivor_slug
            s.add(row)
            try:
                s.flush()
            except IntegrityError as e:
                raise ProfileWriteError(self.url, f"merge refused by the database: {e.orig}") from e
            target_pid = int(row.profile_id)
            self._write_profile_rows(s, staged, slug=survivor_slug, row=row, include_binary=True)

            if retired_rid != survivor_rid:
                # Every other record about the retired person follows the rid.
                for other in s.exec(select(ProfileRow).where(ProfileRow.rid == retired_rid)).all():
                    other.rid = survivor_rid
                    s.add(other)
                try:
                    s.flush()
                except IntegrityError as e:
                    raise ProfileWriteError(
                        self.url,
                        f"cannot move the records about {retired_rid!r} to {survivor_rid!r}: {e.orig}",
                    ) from e
                # A live rid beats an alias; collapse chains onto the survivor.
                stale = s.get(RidAliasRow, survivor_rid)
                if stale is not None:
                    s.delete(stale)
                for chained in s.exec(
                    select(RidAliasRow).where(RidAliasRow.successor_rid == retired_rid)
                ).all():
                    chained.successor_rid = survivor_rid
                    s.add(chained)
                s.flush()
                alias = s.get(RidAliasRow, retired_rid)
                if alias is None:
                    s.add(RidAliasRow(old_rid=retired_rid, successor_rid=survivor_rid))
                else:
                    alias.successor_rid = survivor_rid
                    s.add(alias)

            # Retired handles redirect to the record that survives; a live slug
            # beats an alias.
            for old in {retired_slug, survivor_old_slug} - {None, survivor_slug}:
                alias = s.get(SlugAliasRow, old)
                if alias is None:
                    s.add(SlugAliasRow(old_slug=old, profile_id=target_pid))
                else:
                    alias.profile_id = target_pid
                    s.add(alias)
            live_alias = s.get(SlugAliasRow, survivor_slug)
            if live_alias is not None:
                s.delete(live_alias)
            s.flush()
            storage.refresh_derived(ctx)
            prof._run_pre_commit_hooks(ctx)

    @staticmethod
    def _try_build_index(staging: Path) -> bool:
        """Build the staged directory's index, best-effort."""
        try:
            from ...embeddings import build_index

            build_index(staging)
        # Boundary: anything the embedding stack raises leaves the profile
        # committed but unindexed.
        except Exception:
            logger.warning("post-ingest index build failed for %s", staging, exc_info=True)
        return (cache_dir(staging) / "embeddings.sqlite").is_file()

    def refresh_vectors(self, ref: Ref) -> bool:
        """Rebuild one profile's vector rows from its current papers.

        Exports the stored profile to a temp directory, builds the embedding
        index there, shreds the result back into ``rp_chunk_vectors`` /
        ``rp_profile_vectors``, and cleans up. Best-effort: returns ``True``
        on success, ``False`` when the embedding stack is unavailable or the
        build fails for any reason. Never raises.
        """
        import shutil
        import tempfile

        tmp = None
        try:
            profile_id = self.profile_id_for(ref)
            tmp = Path(tempfile.mkdtemp(prefix="rp_refresh_"))
            staging = self.export_directory(profile_id, tmp / "profile")
            if not self._try_build_index(staging):
                return False
            staged = ResearcherProfile.from_files(staging)
            new_rows = _vectors.shred_profile(profile_id, staged)
            if not new_rows:
                return False
            with self.session() as s:
                for old in s.exec(
                    select(ChunkVectorRow).where(ChunkVectorRow.profile_id == profile_id)
                ).all():
                    s.delete(old)
                for old in s.exec(
                    select(ProfileVectorRow).where(ProfileVectorRow.profile_id == profile_id)
                ).all():
                    s.delete(old)
                s.flush()
                for row in new_rows:
                    s.add(row)
                s.commit()
            self._bump_generation()
            return True
        except Exception:
            logger.warning("refresh_vectors failed for %s", ref, exc_info=True)
            return False
        finally:
            if tmp is not None:
                shutil.rmtree(tmp, ignore_errors=True)

    def _new_profile(self, document: ProfileDocument, *, slug: str) -> ResearcherProfile:
        """A profile whose bare row is inserted when its first write unit opens.

        Refuses a taken slug, a retired slug and a retired rid, and, on a store
        that holds one record per person, a rid that already has a record.
        """
        rid = document.rid
        with self.session() as s:
            self._refuse_retired(s, rid, slug)
            if s.exec(select(ProfileRow.profile_id).where(ProfileRow.slug == slug)).first():
                raise ProfileWriteError(
                    self.url,
                    f"cannot create {slug!r}: a profile with that slug already exists in this store",
                )
            self._refuse_second_record(s, rid, slug)
        storage = SqlArtifactStorage(self, None, slug=slug, rid=rid)
        storage.pending_row = ProfileRow(
            rid=rid,
            slug=slug,
            document={},
            name=document.name,
            provenance=str(document.provenance),
        )
        return self._admit(ResearcherProfile(storage))

    def create(self, document: ProfileDocument, *, slug: str) -> ResearcherProfile:
        """Create a new profile from a validated document, in one write unit.

        The row is inserted bare and then written through
        :meth:`ResearcherProfile.save_profile`, so it takes the same path as
        every other write, and a pre-commit hook can write a host's own rows
        about it (an ownership row) in the same transaction.
        """
        prof = self._new_profile(document, slug=slug)
        with prof.write_unit("create"):
            prof.save_profile(document)
        return prof

    def create_bundle(
        self,
        document: ProfileDocument,
        *,
        slug: str,
        expertise: str | None = None,
        soul: str | None = None,
        artifacts: dict[str, str] | None = None,
        papers: list[PaperRecord] | None = None,
        grants: list[GrantRecord] | None = None,
    ) -> ResearcherProfile:
        """Create a document, its authored artifacts and its records in one transaction."""
        prof = self._new_profile(document, slug=slug)
        with prof.write_unit("create"):
            prof.save_profile(document)
            if papers is not None:
                prof.save_papers(papers)
            if grants is not None:
                prof.save_grants(grants)
            if expertise is not None:
                prof.save_expertise(expertise)
            if soul is not None:
                prof.save_soul(soul)
            for content_url, text in (artifacts or {}).items():
                part = next(
                    (
                        p
                        for p in (*document.has_part, *document.subject_of)
                        if p.content_url == content_url
                    ),
                    None,
                )
                if part is None:
                    raise ProfileWriteError(
                        self.url, f"artifact {content_url!r} is not in manifest"
                    )
                prof.storage.write_artifact(
                    content_url,
                    text,
                    role=part.role or "artifact",
                    name=part.name or content_url,
                    manifest_slot="hasPart" if part in document.has_part else "subjectOf",
                    encoding_format=part.encoding_format or "text/plain",
                )
        return prof

    def put_document(self, slug: str, document: ProfileDocument) -> ResearcherProfile:
        """See :meth:`~researcher_profiles.store.ProfileStore.put_document`.

        A former slug (renamed or merged) whose record is about the document's
        rid replaces that record, which keeps its live slug; one about
        another rid is a :class:`RetiredRidError`.
        """
        with self.session() as s:
            live = self._slug_row(s, slug)
            if live is not None and live.slug != slug and live.rid != document.rid:
                raise self._former_slug_error(slug, live, document.rid)
            existing = None if live is None else (int(live.profile_id), live.rid)
        if existing is None:
            return self.create(document, slug=slug)
        profile_id, existing_rid = existing
        if document.rid != existing_rid:
            raise ProfileWriteError(
                self.url,
                f"cannot replace {slug!r}: document rid {document.rid!r} does not "
                f"match existing rid {existing_rid!r}",
            )
        prof = self.get(profile_id)
        prof.save_profile(document)
        return prof

    @staticmethod
    def _manifest_of(profile: ResearcherProfile) -> list[tuple[str, ArtifactRef, int]]:
        """``(manifest_slot, part, ordinal)`` for every artifact of ``profile``.

        The recorded manifest wins when there is one: it is what the published
        document claims, and regenerating it would rewrite a published record.
        A file it does not list is not persisted, so for a directory source the
        omissions are logged.
        """
        meta = profile.metadata
        recorded = [*meta.has_part, *meta.subject_of]
        if recorded:
            SqlProfileStore._warn_unlisted(profile, {p.content_url for p in recorded})
            return [
                *[("hasPart", p, i) for i, p in enumerate(meta.has_part)],
                *[("subjectOf", p, i) for i, p in enumerate(meta.subject_of)],
            ]
        parts, subjects = profile.storage.build_manifest()
        return [
            *[("hasPart", p, i) for i, p in enumerate(parts)],
            *[("subjectOf", p, i) for i, p in enumerate(subjects)],
        ]

    @staticmethod
    def _warn_unlisted(profile: ResearcherProfile, recorded_urls: set[str]) -> None:
        """Log the files the source directory holds that the manifest omits."""
        root = getattr(profile.storage, "_root", None)
        if root is None:
            return
        try:
            parts, subjects = profile.storage.build_manifest()
        # Boundary: a diagnostic must never fail an ingest.
        except Exception:  # noqa: BLE001
            return
        unlisted = sorted({p.content_url for p in (*parts, *subjects)} - recorded_urls)
        if unlisted:
            logger.warning(
                "%s: %d file(s) in %s are not in the recorded manifest and will "
                "not be persisted: %s",
                profile.slug,
                len(unlisted),
                root,
                unlisted[:5],
            )

    @staticmethod
    def _artifact_row(
        profile_id: int,
        part: ArtifactRef,
        slot: str,
        ordinal: int,
        bodies: "ArtifactStorage",
        *,
        include_binary: bool,
    ) -> ArtifactRow:
        """One ``rp_artifacts`` row, with its body read off the source backend.

        ``bodies`` is the source profile's own storage. An absent body keeps
        the manifest row and loses only its bytes.
        """
        if part.content_url in RENDERED_URLS:
            return ArtifactRow.from_part(
                profile_id,
                part,
                manifest_slot=slot,
                ordinal=ordinal,
                rendered=True,
                envelope=bodies.collection_envelope(part.content_url),
            )
        if _is_text(part.encoding_format, part.content_url):
            return ArtifactRow.from_part(
                profile_id,
                part,
                manifest_slot=slot,
                ordinal=ordinal,
                text=bodies.artifact_text(part.content_url),
            )
        data = bodies.artifact_bytes(part.content_url) if include_binary else None
        return ArtifactRow.from_part(
            profile_id, part, manifest_slot=slot, ordinal=ordinal, data=data
        )

    # --- identity ------------------------------------------------------------

    def rename(self, ref: Ref, new_slug: str) -> None:
        """Change a profile's display handle. One update; no child row moves.

        The old slug is kept in ``rp_slug_aliases``, so links to it keep
        resolving. The unique constraint on ``slug`` still applies, and a slug
        that redirects to another record is refused.
        """
        with self.session() as s:
            row = self._require_row(s, ref)
            old = row.slug
            if old == new_slug:
                return
            alias = s.get(SlugAliasRow, new_slug)
            if alias is not None:
                if alias.profile_id != row.profile_id:
                    self._refuse_retired(s, None, new_slug)
                s.delete(alias)
                s.flush()
            row.slug = new_slug
            row.content_token = new_content_token()
            s.add(row)
            s.flush()
            s.add(SlugAliasRow(old_slug=old, profile_id=row.profile_id))
            s.commit()
        self._bump_generation()

    def delete(self, ref: Ref) -> str:
        """Remove a profile, every child row and its slug aliases. Returns its rid."""
        with self.session() as s:
            row = self._require_row(s, ref)
            profile_id, rid = int(row.profile_id), row.rid
            self._delete_children(s, profile_id)
            for alias in s.exec(
                select(SlugAliasRow).where(SlugAliasRow.profile_id == profile_id)
            ).all():
                s.delete(alias)
            s.flush()
            s.delete(row)
            s.commit()
        self._bump_generation()
        return rid

    @staticmethod
    def _delete_children(s: Session, profile_id: int) -> None:
        for model in (
            PaperRow,
            GrantRow,
            ExpertiseTopicRow,
            ArtifactRow,
            ChunkVectorRow,
            ProfileVectorRow,
            BuildStateRow,
        ):
            delete_rows(s, model, profile_id)

    # --- the manifest ---------------------------------------------------------

    def manifest_from_rows(self, ref: Ref) -> tuple[list[ArtifactRef], list[ArtifactRef]]:
        """``(hasPart, subjectOf)`` from ``rp_artifacts``.

        The row-based twin of ``build_manifest``.
        """
        with self.session() as s:
            rows = artifact_rows(s, int(self._require_key(s, ref).profile_id))
        parts = [r.to_part() for r in rows if r.manifest_slot != "subjectOf"]
        subjects = [r.to_part() for r in rows if r.manifest_slot == "subjectOf"]
        return parts, subjects

    # --- vectors (the ``VectorStore`` capability) ----------------------------

    @property
    def backend_spec(self) -> str | None:
        """The embedding space this store's vectors live in, or ``None``.

        One row off ``rp_chunk_vectors``.
        """
        with self.session() as s:
            return _vectors.backend_spec(s)

    def has_vector_index(self, ref: Ref) -> bool:
        """Whether ``ref`` has chunk vectors. A ``LIMIT 1``, never a fetch."""
        with self.session() as s:
            row = self._key_for(s, ref)
            return row is not None and _vectors.has_vectors(s, int(row.profile_id))

    def vector_index(self, ref: Ref) -> "VectorIndex":
        """The profile's chunk-level index, built from its rows.

        The rows are serialized into the published byte shapes and read back by
        :class:`~researcher_profiles.embeddings.flat.FlatEmbeddingIndex`, the
        single read implementation behind all backends.
        """
        with self.session() as s:
            payload = _vectors.flat_bytes(s, int(self._require_key(s, ref).profile_id))
        if payload is None:
            from ...embeddings._sqlite import IndexNotBuiltError

            raise IndexNotBuiltError(
                f"profile {ref!r} in {self.url} has no rows in rp_chunk_vectors: "
                "it was ingested without a built index, or every chunk was private"
            )

        from ...embeddings.flat import FlatEmbeddingIndex

        return FlatEmbeddingIndex.from_bytes(*payload)

    def centroid(self, ref: Ref) -> "np.ndarray":
        """The profile's stored centroid: one row, already normalized.

        Not derived from :meth:`vector_index`: the centroid covers the whole
        index, private chunks included (one averaged vector is not invertible,
        spec section 6), while the chunk rows are the public subset.
        """
        with self.session() as s:
            profile_id = int(self._require_key(s, ref).profile_id)
            vec = _vectors.centroid(s, profile_id)
        if vec is None:
            return self.vector_index(profile_id).centroid()
        return vec

    def centroids_matrix(self) -> "tuple[list[str], np.ndarray] | None":
        """The whole roster's centroids in one ``SELECT``, or ``None``."""
        with self.session() as s:
            return _vectors.centroids_matrix(s)

    # --- export --------------------------------------------------------------

    def export_directory(self, ref: Ref, dest: str | Path, *, with_build: bool = False) -> Path:
        """Materialize a stored profile as a directory. Returns the directory.

        ``profile.jsonld`` is ``canonical_dumps(document)``; every artifact body
        is written to its own ``contentUrl``; the works and grants collections
        are re-rendered from ``rp_papers`` / ``rp_grants`` inside their stored
        ``envelope``, so the collection metadata (``about``, ``dateModified``,
        ``@context``) survives the round trip.

        Vectors are written as the published flat form, regenerated from the
        rows (see :meth:`_write_flat_export`). No ``.cache/embeddings.sqlite``
        is reconstituted.

        Build state is written only when ``with_build=True``, into the build
        root beside the directory, never inside it.
        """
        out = Path(dest).expanduser()
        out.mkdir(parents=True, exist_ok=True)

        with self.session() as s:
            row = self._require_row(s, ref)
            profile_id = int(row.profile_id)
            # ``newline=""`` throughout, so ``\n`` is never translated and the
            # export stays verbatim on every platform.
            (out / "profile.jsonld").write_text(
                canonical_dumps(row.document or {}), encoding="utf-8", newline=""
            )

            for art in artifact_rows(s, profile_id):
                target = out / art.content_url
                target.parent.mkdir(parents=True, exist_ok=True)
                if art.rendered:
                    body = render_collection(s, profile_id, art)
                    if body is not None:
                        target.write_text(body, encoding="utf-8", newline="")
                elif art.text is not None:
                    target.write_text(art.text, encoding="utf-8", newline="")
                elif art.data is not None:
                    target.write_bytes(art.data)

            self._write_flat_export(s, profile_id, out)

            if with_build:
                state_row = s.get(BuildStateRow, profile_id)
                if state_row is not None:
                    BuildState.model_validate(state_row.state or {}).save(out)
        return out

    @staticmethod
    def _write_flat_export(s: Session, profile_id: int, out: Path) -> None:
        """Write ``embeddings/`` from the vector rows. No-op without any.

        The rows are the authority, not the ``embeddings/index.json`` artifact
        body, whose ``sha256`` may describe a different blob. Regenerating both
        together keeps the pair consistent.
        """
        payload = _vectors.flat_bytes(s, profile_id)
        if payload is None:
            return
        index_json, blob, chunks_json = payload
        name = str(json.loads(index_json)["file"])
        d = out / "embeddings"
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.json").write_bytes(index_json)
        (d / name).write_bytes(blob)
        (d / f"{Path(name).stem}.chunks.json").write_bytes(chunks_json)

    # --- bytes ----------------------------------------------------------------

    def document_bytes(self, ref: Ref) -> bytes:
        """The canonical ``profile.jsonld`` bytes for ``ref``.

        Serialized on demand from the stored ``document``.
        :func:`researcher_profiles.schema.jsonld.canonical_dumps` is a pure
        function of the mapping, so these are the bytes ``save_profile``
        persisted.
        """
        with self.session() as s:
            row = self._require_row(s, ref)
            return canonical_dumps(row.document or {}).encode("utf-8")

    def held_artifacts(self, ref: Ref) -> dict[str, int | None]:
        """One ``SELECT`` over the ``rp_artifacts`` rows that hold a body (two for a slug).

        A rendered collection always has one (it is regenerated on the way
        out); any other row needs a ``text`` or ``data`` body. The size is the
        row's ``size_bytes``, else the stored body's length.
        """
        profile_id = _as_profile_id(ref)
        with self.session() as s:
            if profile_id is None:
                profile_id = int(self._require_key(s, ref).profile_id)
                rows = s.exec(_HELD_ARTIFACTS, params={"profile_id": profile_id}).all()
            else:
                # A record key needs no lookup. The join to the profile row
                # still tells a missing record (no row) from an empty one.
                found = s.exec(_HELD_ARTIFACTS_OF_RECORD, params={"profile_id": profile_id}).all()
                if not found:
                    raise self._not_found(ref)
                rows = [r[1:] for r in found if r[1] is not None]
        return {
            url: size if size is not None else (n_text or n_data)
            for url, size, n_text, n_data in rows
        }

    def artifact_bytes(self, ref: Ref, content_url: str) -> bytes:
        """One manifest artifact's bytes.

        No traversal check is needed: ``content_url`` is a row key, not a path.
        A ``rendered`` collection is regenerated from the tables.
        """
        with self.session() as s:
            profile_id = int(self._require_key(s, ref).profile_id)
            row = s.exec(
                select(ArtifactRow)
                .where(ArtifactRow.profile_id == profile_id)
                .where(ArtifactRow.content_url == content_url)
            ).first()
            if row is None:
                raise ProfileNotFoundError(
                    f"artifact {content_url!r} is not an artifact of {ref!r} in {self.url}"
                )
            if row.rendered:
                body = render_collection(s, profile_id, row)
                if body is None:  # pragma: no cover - only two collections render
                    raise ProfileNotFoundError(
                        f"artifact {content_url!r} of {ref!r} has no renderer"
                    )
                return body.encode("utf-8")
            if row.text is not None:
                return row.text.encode("utf-8")
            if row.data is not None:
                return bytes(row.data)
        raise ProfileNotFoundError(
            f"artifact {content_url!r} of {ref!r} has a manifest row but no stored "
            "body (binary bodies are opt-in: re-ingest with include_binary=True)"
        )

    def content_hash(self, ref: Ref) -> str:
        """The stored ``content_hash`` column, not a recompute."""
        with self.session() as s:
            row = self._require_key(s, ref, ProfileRow.content_hash)
            profile_id = int(row.profile_id)
            if row.content_hash:
                return row.content_hash
        return self.get(profile_id).content_hash()
