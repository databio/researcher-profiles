"""``SqlArtifactStorage``: one profile's ``rp_*`` rows as a
:class:`~researcher_profiles.profile.storage.ArtifactStorage`.
"""

import hashlib
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING, Any, Optional

from pydantic import ValidationError
from sqlalchemy import bindparam, func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlmodel import Session, select

from ...build_state import BuildState
from ...errors import ProfileError, ProfileLoadError, ProfileWriteError
from ...profile import ResearcherProfile
from ...profile.storage import ArtifactStorage, LazySummaries, NoLocalIndex
from ...profile.write_unit import WriteContext
from ...schema import (
    CITATIONS_URL,
    EXPERTISE_URL,
    GRANTS_URL,
    PAPERS_URL,
    SOUL_URL,
    SUMMARY_SUFFIX,
    ArtifactRef,
    GrantRecord,
    GrantsDocument,
    PaperRecord,
    PapersDocument,
    ProfileDocument,
    ProfilePath,
)
from ...schema.jsonld import canonicalize
from ..db import (
    DEFAULT_MANIFEST_SLOT,
    ArtifactRow,
    BuildStateRow,
    GrantRow,
    PaperRow,
    ProfileRow,
    content_hash_for,
    new_content_token,
)
from ._shared import (
    _GRANT_RECORDS,
    _PAPER_RECORDS,
    SUMMARY_ROLES,
    _summary_id,
    artifact_rows,
    delete_rows,
    insert_rows,
    list_columns_for,
    render_collection,
)
from ._unit import UnitOfWork, current_unit, memo_for

if TYPE_CHECKING:  # pragma: no cover
    from ._store import SqlProfileStore

#: One artifact row, prebuilt: building a SELECT costs more than running it.
_ARTIFACT_ROW = select(ArtifactRow).where(
    ArtifactRow.profile_id == bindparam("profile_id"),
    ArtifactRow.content_url == bindparam("content_url"),
)
#: The document column alone (:meth:`SqlArtifactStorage._stored_document`).
_DOCUMENT = select(ProfileRow.profile_id, ProfileRow.document).where(
    ProfileRow.profile_id == bindparam("profile_id")
)
#: :meth:`SqlArtifactStorage.held`'s read: every row that holds a body.
_HELD = (
    select(
        ArtifactRow.content_url,
        ArtifactRow.size_bytes,
        func.length(ArtifactRow.text),
        func.length(ArtifactRow.data),
    )
    .where(ArtifactRow.profile_id == bindparam("profile_id"))
    .where(
        or_(
            ArtifactRow.rendered == True,  # noqa: E712 - SQL expression
            ArtifactRow.text.is_not(None),
            ArtifactRow.data.is_not(None),
        )
    )
)
#: :meth:`SqlArtifactStorage.load_summaries`'s read.
_SUMMARY_ROWS = select(
    ArtifactRow.content_url,
    ArtifactRow.role,
    ArtifactRow.paper_id,
    ArtifactRow.rendered,
    ArtifactRow.text,
).where(ArtifactRow.profile_id == bindparam("profile_id"))
#: What :meth:`SqlArtifactStorage.artifact_text` needs of the row, without
#: loading it as an object.
_ARTIFACT_BODY = select(ArtifactRow.rendered, ArtifactRow.text).where(
    ArtifactRow.profile_id == bindparam("profile_id"),
    ArtifactRow.content_url == bindparam("content_url"),
)


class SqlArtifactStorage(ArtifactStorage):
    """One profile's ``rp_*`` rows.

    The whole write unit (every ``save_*``, the derived-state refresh, and
    every pre-commit hook) commits or rolls back together. :attr:`directory` is
    ``None``; capabilities that need one refuse.
    """

    def __init__(
        self,
        store: "SqlProfileStore",
        profile_id: Optional[int],
        *,
        slug: str,
        rid: str,
        document: Optional[dict[str, Any]] = None,
    ):
        self._store = store
        #: The document the store already read with the row (``get``), used by
        #: the first :meth:`load_document` outside a write unit instead of a
        #: second read. Used once; any write clears it.
        self._primed_document = document
        #: The record key. ``None`` only for a profile being created, until its
        #: first write unit inserts :attr:`pending_row`.
        self._profile_id = profile_id
        self._rid = rid
        self._slug = slug
        #: The bare ``rp_profiles`` row a create inserts when its first write
        #: unit opens, on that unit's session (see :meth:`new_write_context`).
        self.pending_row: Optional[ProfileRow] = None
        #: The session of the open write unit, or ``None``. Every writer goes
        #: through this; a second connection inside a unit would deadlock
        #: against rows the unit already holds.
        self.session: Optional[Session] = None
        #: The unit of work whose session this storage's open write unit
        #: borrowed (see :mod:`._unit`), or ``None`` when it opened its own.
        self._lent_by: Optional[UnitOfWork] = None
        #: :meth:`refresh_derived` already gave the open unit's row a new token.
        self._token_stamped = False
        #: The unit's own ``rp_profiles`` row, held while the unit is open. A
        #: session keeps its objects only weakly, so without this hold each
        #: lookup in the unit would read the row from the database again.
        self._unit_row: Optional[ProfileRow] = None
        #: Extra :class:`WriteContext` fields for the next unit this storage
        #: opens (``merge_into`` sets ``retired_profile_id``, ``retired_rid``
        #: and ``retired_slug``).
        self.context_extra: dict[str, Any] = {}

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"SqlArtifactStorage(url={self._store.url!r}, profile_id={self._profile_id!r}, "
            f"rid={self._rid!r})"
        )

    # ------------------------------------------------------------------
    # Identity
    # ------------------------------------------------------------------

    @property
    def key(self) -> str:
        if self._profile_id is None:  # a create whose row is not inserted yet
            return f"db:{self._store.url}#new:{self._slug}"
        return f"db:{self._store.url}#{self._profile_id}"

    @property
    def profile_id(self) -> Optional[int]:
        """The ``rp_profiles`` record key."""
        return self._profile_id

    @property
    def slug(self) -> str:
        return self._slug

    @property
    def rid_hint(self) -> str:
        """The subject's rid, known without reading a document.

        Lets a write unit name the profile while its document is replaced.
        """
        return self._rid

    @property
    def directory(self) -> None:
        """Always ``None``: rows are not a directory."""
        return None

    def locate(self, *parts: str) -> str:
        """Display-only locator: a ``db://`` reference naming the row."""
        tail = "/".join(parts)
        base = f"db://{self._store.url}#{self._profile_id}"
        return f"{base}/{tail}" if tail else base

    # ------------------------------------------------------------------
    # Session plumbing
    # ------------------------------------------------------------------

    @contextmanager
    def _read(self) -> Iterator[Session]:
        """A session for a read. Joins the open write unit's session if any.

        A read inside a unit must see its uncommitted rows, or
        :meth:`refresh_derived` would hash the pre-write document.
        """
        if self.session is not None:
            yield self.session
            return
        with self._store.session() as s:
            yield s

    def _require_session(self, what: str) -> Session:
        if self.session is None:  # pragma: no cover - every writer opens a unit
            raise ProfileWriteError(
                self.locate(what),
                "no open write unit; every persistence path must go through "
                "ResearcherProfile.write_unit",
            )
        return self.session

    def _get_row(self, s: Session) -> Optional[ProfileRow]:
        if self._profile_id is None:
            return None
        row = s.get(ProfileRow, self._profile_id)
        if s is self.session:
            self._unit_row = row
        return row

    def _stored_document(self, s: Session, *, required: bool = False) -> Any:
        """The row's ``document`` column, read on a session of the call's own.

        That session holds no row yet, so the column is what the row would
        hold, without loading it as an object. ``None`` when there is no row,
        unless ``required``, which raises as :meth:`_profile_row` does.
        """
        found = None
        if self._profile_id is not None:
            found = s.exec(_DOCUMENT, params={"profile_id": self._profile_id}).first()
        if found is None:
            if required:
                raise ProfileLoadError(
                    self.locate("profile.jsonld"),
                    f"no rp_profiles row with profile_id={self._profile_id!r}",
                )
            return None
        return found.document

    def _profile_row(self, s: Session) -> ProfileRow:
        row = self._get_row(s)
        if row is None:
            raise ProfileLoadError(
                self.locate("profile.jsonld"),
                f"no rp_profiles row with profile_id={self._profile_id!r}",
            )
        return row

    # ------------------------------------------------------------------
    # The profile document
    # ------------------------------------------------------------------

    def load_persisted_document(self) -> dict[str, Any]:
        """The document currently in the store; ``{}`` when absent.

        Comparison basis for ``dateModified``, not a load path: errors are
        swallowed.

        Empty ``hasPart``/``subjectOf`` slots are dropped to match the model
        dump, which omits them. Otherwise every identical re-push would look
        like an edit and break ``If-Match`` sync.
        """
        memo = memo_for(self._store.engine) if self.session is None else None
        held = None if memo is None else memo.get(("rp.doc", self._profile_id))
        try:
            if held is not None:
                # Read by ``get`` in this unit of work; no write since.
                doc = dict(held)
            else:
                with self._read() as s:
                    if s is self.session:
                        row = self._get_row(s)
                        doc = dict(row.document or {}) if row is not None else {}
                    else:
                        doc = dict(self._stored_document(s) or {})
        except SQLAlchemyError:  # pragma: no cover - an unreadable predecessor is no predecessor
            return {}
        for slot in ("hasPart", "subjectOf"):
            if not doc.get(slot):
                doc.pop(slot, None)
        return doc

    def load_document(self) -> ProfileDocument:
        primed, self._primed_document = self._primed_document, None
        if primed is not None and self.session is None:
            data = primed
        elif self.session is not None:
            data = self._profile_row(self.session).document or {}
        else:
            with self._read() as s:
                found = self._stored_document(s, required=True)
            data = found or {}
        try:
            return ProfileDocument.model_validate(data)
        except (ValidationError, ValueError) as e:
            raise ProfileLoadError(self.locate("profile.jsonld"), f"schema error: {e}", e) from e

    def save_document(self, data: Mapping[str, Any]) -> None:
        """Persist the document, and keep it consistent with ``rp_artifacts``.

        In order (the order is the contract):

        1. The incoming manifest is applied onto the artifact rows.
        2. ``hasPart`` / ``subjectOf`` are regenerated from the rows, so the
           document and the rows cannot disagree.
        3. The result is written onto the row through
           :meth:`ProfileRow.content_from_document`; :meth:`refresh_derived`
           then sets ``content_hash``.

        ``data`` arrives already stamped, canonicalized and re-validated.
        """
        self._primed_document = None
        s = self._require_session("profile.jsonld")
        row = self._profile_row(s)
        payload = dict(data)

        ordered = artifact_rows(s, self._profile_id)
        rows = {r.content_url: r for r in ordered}
        try:
            incoming = ProfileDocument.model_validate(payload)
        except (ValidationError, ValueError) as e:  # pragma: no cover - save_profile validated
            raise ProfileWriteError(
                self.locate("profile.jsonld"), f"refusing to persist: {e}", e
            ) from e
        for part in [*incoming.has_part, *incoming.subject_of]:
            existing = rows.get(part.content_url)
            if existing is not None:
                existing.apply_part(part)
                s.add(existing)
        s.flush()

        # ``apply_part`` leaves the sort columns alone, so ``ordered`` is still
        # the manifest order :meth:`_manifest_rows` would read back.
        payload["hasPart"] = [
            r.to_part().model_dump(mode="json") for r in ordered if r.manifest_slot != "subjectOf"
        ]
        payload["subjectOf"] = [
            r.to_part().model_dump(mode="json") for r in ordered if r.manifest_slot == "subjectOf"
        ]
        # Canonical key order, as a JSON round trip of canonical_dumps would give.
        payload = canonicalize(payload)
        meta = ProfileDocument.model_validate(payload)

        # No content_hash here: :meth:`refresh_derived`, which every write
        # unit runs before its hooks, computes it from the row and the SOUL.
        fresh = ProfileRow.content_from_document(meta, slug=row.slug, document=payload, soul=None)
        # Not flushed here: :meth:`refresh_derived` writes the row once, with
        # everything derived from it. Reads in the unit see it already (the
        # unit holds this object), and any query before then flushes it.
        row.take_values(fresh)
        s.add(row)

    def _manifest_rows(self, s: Session) -> tuple[list[ArtifactRef], list[ArtifactRef]]:
        rows = artifact_rows(s, self._profile_id)
        return (
            [r.to_part() for r in rows if r.manifest_slot != "subjectOf"],
            [r.to_part() for r in rows if r.manifest_slot == "subjectOf"],
        )

    def content_hash(self) -> str:
        """The stored ``content_hash`` column, refreshed by :meth:`refresh_derived`."""
        with self._read() as s:
            row = self._get_row(s)
            if row is None or not row.content_hash:
                return content_hash_for(
                    (row.document if row is not None else {}) or {},
                    self.artifact_text(SOUL_URL) or "",
                    self.artifact_text(EXPERTISE_URL) or "",
                )
            return row.content_hash

    # ------------------------------------------------------------------
    # Free-form artifacts
    # ------------------------------------------------------------------

    def _artifact_row(self, s: Session, content_url: ProfilePath) -> Optional[ArtifactRow]:
        return s.exec(
            _ARTIFACT_ROW, params={"profile_id": self._profile_id, "content_url": content_url}
        ).first()

    def held(self) -> Mapping[ProfilePath, Optional[int]]:
        """One ``SELECT`` over the ``rp_artifacts`` rows that hold a body.

        A rendered collection always has one (it is regenerated on the way
        out); any other row needs a ``text`` or ``data`` body. The size is the
        row's ``size_bytes``, else the stored body's length.
        """
        with self._read() as s:
            rows = s.exec(_HELD, params={"profile_id": self._profile_id}).all()
        return {
            ProfilePath(url): size if size is not None else (n_text or n_data)
            for url, size, n_text, n_data in rows
        }

    def artifact_text(self, content_url: ProfilePath) -> Optional[str]:
        """One artifact's stored text body, or ``None``.

        A ``rendered`` collection has no stored body; it is regenerated from
        ``rp_papers`` / ``rp_grants`` on the way out.
        """
        with self._read() as s:
            found = s.exec(
                _ARTIFACT_BODY, params={"profile_id": self._profile_id, "content_url": content_url}
            ).first()
            if found is None:
                return None
            if found.rendered:
                return self._row_text(s, self._artifact_row(s, content_url))
            return found.text

    def _row_text(self, s: Session, row: Optional[ArtifactRow]) -> Optional[str]:
        """:meth:`artifact_text` for a row already read on ``s``."""
        if row is None:
            return None
        if row.rendered:
            return render_collection(s, self._profile_id, row)
        return row.text

    def artifact_bytes(self, content_url: ProfilePath) -> Optional[bytes]:
        with self._read() as s:
            row = self._artifact_row(s, content_url)
            if row is None:
                return None
            if row.rendered:
                body = render_collection(s, self._profile_id, row)
                return None if body is None else body.encode("utf-8")
            if row.text is not None:
                return row.text.encode("utf-8")
            return bytes(row.data) if row.data is not None else None

    def collection_envelope(self, content_url: ProfilePath) -> dict:
        """A collection node minus ``hasPart``, so a re-render is faithful."""
        with self._read() as s:
            row = self._artifact_row(s, content_url)
            if row is not None and row.envelope:
                return {k: v for k, v in dict(row.envelope).items() if k != "hasPart"}
        return self._empty_envelope(content_url)

    def _empty_envelope(self, content_url: ProfilePath) -> dict:
        about = None
        try:
            about = self.load_document().id_
        except ProfileError:  # pragma: no cover - a profile mid-creation
            pass
        doc = (
            PapersDocument(about=about, has_part=[])
            if content_url == PAPERS_URL
            else GrantsDocument(about=about, has_part=[])
        )
        return {k: v for k, v in doc.model_dump(mode="json").items() if k != "hasPart"}

    def write_artifact(
        self,
        content_url: ProfilePath,
        text: Optional[str],
        *,
        role: str,
        name: str,
        encoding_format: str = "text/plain",
        manifest_slot: str = DEFAULT_MANIFEST_SLOT,
        paper_id: Optional[str] = None,
    ) -> None:
        """Upsert one artifact row, creating its manifest entry when new.

        The descriptive arguments become the manifest row, since rows cannot be
        rediscovered by walking. ``paper_id`` is for summary rows. The row's
        ``sha256`` and size follow the text on every write, so a manifest built
        from rows names the bytes the store holds.
        """
        s = self._require_session(content_url)
        row = self._artifact_row(s, content_url)
        if row is None:
            part = ArtifactRef(
                **{
                    "@type": "DigitalDocument",
                    "name": name,
                    "encodingFormat": encoding_format,
                    "contentUrl": content_url,
                    "role": role,
                    "paperId": paper_id,
                }
            )
            ordinal = self._next_ordinal(s, manifest_slot)
            row = ArtifactRow.from_part(
                self._profile_id, part, manifest_slot=manifest_slot, ordinal=ordinal, text=text
            )
        else:
            row.text = text
        body = None if text is None else text.encode("utf-8")
        row.sha256 = None if body is None else hashlib.sha256(body).hexdigest()
        row.size_bytes = None if body is None else len(body)
        s.add(row)
        s.flush()

    def _next_ordinal(self, s: Session, manifest_slot: str) -> int:
        rows = [r for r in artifact_rows(s, self._profile_id) if r.manifest_slot == manifest_slot]
        return (max((r.ordinal for r in rows), default=-1)) + 1

    def delete_artifact(self, content_url: ProfilePath) -> None:
        """Delete one artifact row (and so its manifest entry); absent is fine."""
        s = self._require_session(content_url)
        row = self._artifact_row(s, content_url)
        if row is not None:
            s.delete(row)
            s.flush()

    # --- persona documents -----------------------------------------------

    def load_expertise(self) -> str:
        return self.artifact_text(EXPERTISE_URL) or ""

    def save_expertise(self, text: str) -> None:
        self.write_artifact(
            EXPERTISE_URL,
            text,
            role="expertise",
            name="Expertise",
            encoding_format="text/markdown",
            manifest_slot="subjectOf",
        )

    def load_soul(self) -> str:
        return self.artifact_text(SOUL_URL) or ""

    def save_soul(self, text: str) -> None:
        self.write_artifact(
            SOUL_URL,
            text,
            role="soul",
            name="SOUL",
            encoding_format="text/markdown",
            manifest_slot="subjectOf",
        )

    # --- collections -------------------------------------------------------

    def load_papers(self) -> list[PaperRecord]:
        with self._read() as s:
            records = list(s.exec(_PAPER_RECORDS, params={"profile_id": self._profile_id}).all())
        try:
            return [PaperRecord.model_validate(r) for r in records]
        except (ValidationError, ValueError) as e:
            raise ProfileLoadError(self.locate(PAPERS_URL), f"schema error: {e}", e) from e

    def save_papers(self, papers: list[PaperRecord]) -> None:
        s = self._require_session(PAPERS_URL)
        delete_rows(s, PaperRow, self._profile_id)
        insert_rows(
            s,
            [
                PaperRow.from_record(self._profile_id, paper, ordinal=ordinal)
                for ordinal, paper in enumerate(papers)
            ],
        )
        self._ensure_rendered_row(s, PAPERS_URL, name="Works", role="works")
        s.flush()

    def load_grants(self) -> list[GrantRecord]:
        with self._read() as s:
            records = list(s.exec(_GRANT_RECORDS, params={"profile_id": self._profile_id}).all())
        try:
            return [GrantRecord.model_validate(r) for r in records]
        except (ValidationError, ValueError) as e:
            raise ProfileLoadError(self.locate(GRANTS_URL), f"schema error: {e}", e) from e

    def save_grants(self, grants: list[GrantRecord]) -> None:
        s = self._require_session(GRANTS_URL)
        delete_rows(s, GrantRow, self._profile_id)
        insert_rows(
            s,
            [
                GrantRow.from_record(self._profile_id, grant, ordinal=ordinal)
                for ordinal, grant in enumerate(grants)
            ],
        )
        self._ensure_rendered_row(s, GRANTS_URL, name="Grants", role="grants")
        s.flush()

    def _ensure_rendered_row(
        self, s: Session, content_url: ProfilePath, *, name: str, role: str
    ) -> None:
        """A collection always keeps its manifest row, envelope and all."""
        row = self._artifact_row(s, content_url)
        if row is not None:
            return
        part = ArtifactRef(
            **{
                "@type": "Collection",
                "name": name,
                "encodingFormat": "application/ld+json",
                "contentUrl": content_url,
                "role": role,
            }
        )
        s.add(
            ArtifactRow.from_part(
                self._profile_id,
                part,
                manifest_slot="hasPart",
                ordinal=self._next_ordinal(s, "hasPart"),
                rendered=True,
                envelope=self._empty_envelope(content_url),
            )
        )

    # --- citations and summaries -------------------------------------------

    def load_citations(self) -> Any:
        raw = self.artifact_text(CITATIONS_URL)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise ProfileLoadError(self.locate(CITATIONS_URL), f"JSON parse error: {e}", e) from e

    def save_citations(self, data: Any) -> None:
        """Write the citation graph; ``None`` DELETES the artifact.

        ``None`` means absent to :meth:`load_citations`, so it is not stored.
        """
        if data is None:
            self.delete_artifact(CITATIONS_URL)
            return
        self.write_artifact(
            CITATIONS_URL,
            json.dumps(data, indent=2),
            role="citations",
            name="Citations",
            encoding_format="application/json",
        )

    def load_summaries(self) -> Mapping[str, str]:
        """The summaries, keyed by paper id, with their stored bodies.

        One read of the columns the keys need plus ``text``. A stored body is
        kept, so reading every summary (a paper list) is not one query per
        paper; a rendered row is still fetched on access.
        """
        with self._read() as s:
            rows = s.exec(_SUMMARY_ROWS, params={"profile_id": self._profile_id}).all()
        chosen: dict[str, Any] = {}
        for row in rows:
            if row.role in SUMMARY_ROLES or row.content_url.endswith(SUMMARY_SUFFIX):
                sid = _summary_id(row)
                if sid:
                    chosen[sid] = row
        keys = {sid: ProfilePath(row.content_url) for sid, row in chosen.items()}
        bodies = {sid: row.text or "" for sid, row in chosen.items() if not row.rendered}
        return LazySummaries(keys, lambda k: self.artifact_text(keys[k]) or "", bodies)

    def save_summary(self, paper_id: str, text: str) -> None:
        self.write_artifact(
            self._summary_path(paper_id),
            text,
            role="paper_summary",
            name=f"Summary: {paper_id}",
            encoding_format="text/markdown",
            paper_id=paper_id,
        )

    def delete_summary(self, paper_id: str) -> None:
        self.delete_artifact(self._summary_path(paper_id))

    # --- build state ---------------------------------------------------------

    def load_build_state(self) -> BuildState:
        """Build state from ``rp_build_state``; an empty state when absent.

        A missing table counts as absent, so dropping ``rp_build_state`` is
        safe.
        """
        from sqlalchemy.exc import DatabaseError

        try:
            with self._read() as s:
                row = s.get(BuildStateRow, self._profile_id)
                data = dict(row.state or {}) if row is not None else None
        except DatabaseError:
            return BuildState()
        if not data:
            return BuildState()
        return BuildState.model_validate(data)

    def save_build_state(self, state: BuildState) -> None:
        s = self._require_session("build_state.json")
        row = s.get(BuildStateRow, self._profile_id)
        payload = state.model_dump(mode="json", exclude_none=True)
        if row is None:
            row = BuildStateRow(profile_id=self._profile_id)
        row.schema_version = int(state.schema_version)
        row.state = payload
        s.add(row)
        s.flush()

    # ------------------------------------------------------------------
    # Manifest
    # ------------------------------------------------------------------

    def build_manifest(self) -> tuple[list[ArtifactRef], list[ArtifactRef]]:
        """Generate the manifest from ``rp_artifacts``."""
        with self._read() as s:
            return self._manifest_rows(s)

    # ------------------------------------------------------------------
    # Transaction
    # ------------------------------------------------------------------

    def new_write_context(self, profile: ResearcherProfile, kind: str) -> WriteContext:
        """Open a transaction and hand it to the unit.

        ``atomic=True``: everything inside this unit, hooks included, commits
        or rolls back together. A profile being created inserts its bare row
        (:attr:`pending_row`) here, on the unit's session, so the context
        already carries its ``profile_id``; a database refusal (a second self
        profile for the rid or the owner) is a ``ProfileWriteError``.

        A session the store bound before opening the unit (``put`` writes its
        rows first, then runs the hooks in the same transaction) becomes the
        unit's; otherwise the unit opens its own.
        """
        self._primed_document = None
        if self.session is None:
            unit = current_unit(self._store.engine)
            lent = unit.acquire() if unit is not None else None
            if lent is not None:
                self.session, self._lent_by = lent, unit
            else:
                self.session = Session(self._store.engine)
        if self.pending_row is not None:
            row, self.pending_row = self.pending_row, None
            try:
                self.session.add(row)
                self.session.flush()
            except IntegrityError as e:
                self.session.rollback()
                self._end_session()
                raise ProfileWriteError(
                    self.locate("profile.jsonld"), f"create refused by the database: {e.orig}", e
                ) from e
            self._profile_id = int(row.profile_id)
            self._unit_row = row
        return WriteContext(
            profile=profile,
            slug=self._slug,
            rid=self._rid,
            kind=kind,
            session=self.session,
            atomic=True,
            profile_id=self._profile_id,
            **self.context_extra,
        )

    def refresh_derived(self, ctx: WriteContext) -> None:  # noqa: ARG002
        """Recompute ``content_hash`` and the list columns inside the unit, before the hooks run.

        The write unit's job, not :meth:`save_document`'s, because a soul-only
        or narrative-only write changes the digest too, and a paper, summary or build-state
        write changes the counts (``list_columns_for``).
        """
        s = self.session
        if s is None:  # pragma: no cover - only reachable outside a unit
            return
        row = self._get_row(s)
        if row is None:
            return
        # Every other write in the unit flushed as it went. When this row is
        # the only change still pending, the reads below (child tables only)
        # need not flush it, so the row is written once, with its new token.
        only_row = not s.new and not s.deleted and all(o is row for o in s.dirty)
        with s.no_autoflush if only_row else nullcontext():
            soul = self.artifact_text(SOUL_URL) or ""
            expertise = self.artifact_text(EXPERTISE_URL) or ""
            columns = list_columns_for(s, int(row.profile_id), row.document or {})
        row.content_hash = content_hash_for(row.document or {}, soul, expertise)
        for name, value in columns.items():
            setattr(row, name, value)
        row.content_token = new_content_token()
        self._token_stamped = True
        s.add(row)
        s.flush()

    def commit(self, ctx: WriteContext) -> None:  # noqa: ARG002
        if self.session is None:  # pragma: no cover
            return
        # Every write unit gets a new token: here, unless refresh_derived gave it one.
        if not self._token_stamped:
            row = self._get_row(self.session)
            if row is not None:
                row.content_token = new_content_token()
                self.session.add(row)
        try:
            self.session.commit()
        finally:
            self._end_session()

    def rollback(self, ctx: WriteContext) -> None:  # noqa: ARG002
        """A real rollback: nothing this unit wrote survives."""
        if self.session is None:  # pragma: no cover
            return
        try:
            self.session.rollback()
        finally:
            self._end_session()

    def _end_session(self) -> None:
        """Close the unit's session, or hand a borrowed one back to its unit of work."""
        s, unit = self.session, self._lent_by
        self.session, self._lent_by, self._unit_row = None, None, None
        self._token_stamped = False
        if s is None:
            return
        if unit is not None:
            unit.release(s)
        else:
            s.close()

    # ------------------------------------------------------------------
    # Capabilities that need a directory
    # ------------------------------------------------------------------

    #: What every directory-needing capability says on this backend.
    EXPORT_REMEDY = (
        "export this profile with SqlProfileStore.export_folder (or "
        "`rp db pull`) and load the result with ResearcherProfile.from_files"
    )

    def index(self, profile: ResearcherProfile) -> NoLocalIndex:  # noqa: ARG002
        """No directory, so no sqlite index handle: every operation refuses."""
        return NoLocalIndex(self.EXPORT_REMEDY)
