"""The service layer: plain functions that hold the logic and every check.

Each function takes a :class:`~researcher_profiles.api.service.Service` (the
store, the host hooks, and the app's caches, bound once per app), an explicit
:class:`~researcher_profiles.api.caller.Caller`, and its arguments. It checks
permission itself (through the hooks), does the work, and raises only the
typed errors in :mod:`researcher_profiles.errors`. The HTTP routes and a
host's MCP tools are two thin adapters over these functions; neither holds a
check of its own.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import Any, Literal, Optional

from ..errors import (
    CapabilityUnavailableError,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unauthenticated,
)
from ..models.api import (
    ArtifactTier,
    EditResult,
    FileList,
    NotInterestedAddResult,
    Pagination,
    PaperPage,
    PrivateDocAddResult,
    ProfileSummary,
    SectionTierReport,
    SeedAddResult,
    SummaryBatch,
    TextSection,
    VisibilityReport,
)
from ..privacy import (
    SECTION_FIELDS,
    ViewerTier,
    effective_tiers,
    explain_tiers,
    narrow_viewer,
    profile_visible,
    section_tiers,
    tier_allows,
)
from ..profile.edit import EditError, WorkNotFoundError, paper_version
from ..schema import (
    EXPERTISE_URL,
    NOT_INTERESTED_PAPERS_URL,
    PAPERS_URL,
    PRIVATE_DOCUMENT_TEXT_MAX,
    PRIVATE_DOCUMENT_TEXT_MIN,
    PRIVATE_DOCUMENT_TITLE_MAX,
    PRIVATE_DOCUMENTS_MAX,
    PRIVATE_DOCUMENTS_URL,
    PROFILE_DOCUMENT,
    SEED_PAPERS_URL,
    SOUL_URL,
    NotInterestedPaperRecord,
    PaperRecord,
    PrivateDocumentAddedVia,
    PrivateDocumentKind,
    PrivateDocumentRecord,
    ProfilePath,
    SeedPaperRecord,
    fulltext_path,
    most_restrictive,
    new_private_doc_id,
)
from ..store import ListRow, ProfileNotFoundError, ProfileStore
from ..utils.paths import STORE_CACHE_DIRNAME
from ._limits import BATCH_IDS_CAP, PAPERS_LIMIT, clamp
from ._page_token import decode_token, encode_token
from ._passages import paper_passages, profile_passages
from ._projection import (
    _content_hash,
    _is_hard_floor,
    artifact_visible,
    row_visible,
    served_document_bytes,
    short_etag,
    summary_from_row,
    withheld,
)
from ._records import paper_record_view, paper_row, profile_record, summary_text
from ._sizes import SizeIndex
from ._text import page_text, sections_of
from .caller import Caller
from .deps import TierFloor
from .hooks import Hooks, RowAccess
from .paging import clamp_note

logger = logging.getLogger(__name__)


def profile_missing(ref: str) -> NotFound:
    """The not-found for "no such profile" and for "not for you": the same sentence."""
    return NotFound(f"profile {ref!r} not found")


def etag_for(row: ListRow, access: RowAccess) -> str:
    """This caller's version of one profile: the one formula every route uses.

    A hash of the record's content version (``row.content_token``, new on
    every write) and this caller's access to it (viewer tier, floor, what the
    row declares for it, and the host's opaque ``RowAccess.key``). Computed
    from the slim row and the host's answer only, never from the document, so
    it is known before a record is built. If what this caller is served of
    the record can differ, some input differs.
    """
    declared = access.declared
    if declared is not None:
        visibility, tiers = declared.visibility, declared.list_tiers
    else:
        visibility, tiers = row.visibility, row.list_tiers
    return short_etag(
        "profile",
        row.key,
        row.content_token,
        access.viewer,
        access.floor,
        visibility,
        json.dumps(dict(tiers), sort_keys=True),
        access.key,
    )


class Service:
    """The store, the hooks, and the two caches every request shares. One per app."""

    def __init__(
        self, store: ProfileStore, hooks: Optional[Hooks] = None, *, open_mode: bool = False
    ):
        self.store = store
        self.hooks = hooks if hooks is not None else Hooks()
        #: No operator token is configured (dev mode): with no ``edit_gate``
        #: installed, anyone may edit. ``create_app`` sets it from its token.
        self.open_mode = open_mode
        #: The profile graph, built lazily by ``deps.get_graph``.
        self.graph: Any = None
        #: The temp directory a rootless store is exported to for the graph.
        self.registry_tempdir: Any = None

    def check(self, caller: Caller, ref: str) -> Optional[tuple[ListRow, RowAccess, str]]:
        """``(row, access, etag)`` for a profile this caller may see, else ``None``.

        The cheap half of a single read: resolve ``ref`` to a slim row
        (``store.row_for``, then ``hooks.resolve_ref``), one
        :meth:`list_access`, the profile gate, the :func:`etag_for`. Never
        loads the document, so an unchanged record answers ``304`` for a few
        indexed reads.
        """
        store = self.store
        try:
            row = store.row_for(ref)
        except (ProfileNotFoundError, KeyError):
            hook = self.hooks.resolve_ref
            alt = hook(store, ref, caller) if hook is not None else None
            if alt is None:
                return None
            try:
                row = store.row_for(alt)
            except (ProfileNotFoundError, KeyError):
                return None
        acc = self.list_access(caller, [row]).get(row.key)
        if acc is None or not row_visible(row, acc):
            return None
        return row, acc, etag_for(row, acc)

    # -- the hooks, with their defaults ------------------------------------

    def store_for(self, caller: Caller) -> ProfileStore:
        """The store as this caller reads it. Never used by an edit."""
        hook = self.hooks.store_for
        return self.store if hook is None else hook(caller, self.store)

    def viewer(self, caller: Caller, slug: Optional[str]) -> ViewerTier:
        """This caller's viewer tier for one profile, preview cap applied."""
        tier: ViewerTier = self.hooks.viewer_resolver(caller, slug)
        if caller.viewer_cap is not None:
            tier = narrow_viewer(tier, caller.viewer_cap)
        return tier

    def floor(self, caller: Caller, prof: Any, slug: Optional[str] = None) -> TierFloor:
        """The host's floor for this profile, and why: never ``None``."""
        return self.hooks.profile_tier_floor(caller, prof, slug) or TierFloor()

    def list_access(self, caller: Caller, rows: Sequence[ListRow]) -> dict[Any, RowAccess]:
        """``{row.key: RowAccess}`` for many rows: one ``hooks.list_access`` call.

        With no such hook, each row is answered from ``viewer_resolver`` and
        ``profile_tier_floor``, so rp-sdk alone behaves as before. The preview
        cap applies to every answer, as in :meth:`viewer`. A row missing from
        the answer is hidden.
        """
        return self._row_access(caller, rows, None)

    def _row_access(
        self, caller: Caller, rows: Sequence[ListRow], subjects: Optional[dict[Any, Any]]
    ) -> dict[Any, RowAccess]:
        """:meth:`list_access`; ``subjects`` (``{row.key: profile}``) are the
        loaded profiles the per-profile floor hook is handed instead of rows."""
        hook = self.hooks.list_access
        if hook is not None:
            answers = dict(hook(caller, rows))
        else:
            answers = {}
            for row in rows:
                subject = row if subjects is None else subjects[row.key]
                answers[row.key] = RowAccess(
                    viewer=self.hooks.viewer_resolver(caller, row.slug),
                    floor=self.floor(caller, subject, row.slug).tier,
                )
        cap = caller.viewer_cap
        if cap is None:
            return answers
        return {k: replace(a, viewer=narrow_viewer(a.viewer, cap)) for k, a in answers.items()}

    def visible_many(self, caller: Caller, profs: Sequence[Any]) -> list[tuple[bool, ViewerTier]]:
        """:meth:`visible` for many already loaded profiles, in order: one :meth:`list_access`.

        A walk over many profiles (a batched read, a ranking) asks the host
        once instead of once per profile. Same fail-closed rule: an object
        that cannot answer for its own tier is hidden.
        """
        rows: list[Optional[ListRow]] = [
            ListRow.from_profile(p, gate_only=True)
            if getattr(p, "metadata", None) is not None
            else None
            for p in profs
        ]
        live = [r for r in rows if r is not None]
        subjects = {r.key: p for r, p in zip(rows, profs) if r is not None}
        answers = self._row_access(caller, live, subjects) if live else {}
        out: list[tuple[bool, ViewerTier]] = []
        for row in rows:
            acc = answers.get(row.key) if row is not None else None
            out.append((False, "public") if acc is None else (row_visible(row, acc), acc.viewer))
        return out

    def proofs(self, rid: str) -> list:
        """The registry-issued proofs for ``rid``; ``[]`` when none or the hook fails.

        A proof failure must never fail a public read, so a raising hook is
        logged and treated as ``[]``.
        """
        hook = self.hooks.registry_proofs
        if hook is None or not rid:
            return []
        try:
            return list(hook(rid) or [])
        # Boundary: whatever the host's hook raises, the read still succeeds.
        except Exception:
            logger.warning("registry_proofs hook failed for %r", rid, exc_info=True)
            return []

    def invalidate(self, slug: str) -> None:
        """Drop every cache that could still reflect the pre-edit profile.

        Covers the cached profile, the graph, and the on-disk ``.cache`` memos
        (the same set a tarball push drops). ``store.evict`` also bumps the
        store's write generation, which invalidates ranking. Cache only:
        dependent state belongs on the write hooks. Failures are swallowed
        because a rebuild is cheap and re-eviction is idempotent.
        """
        store = self.store
        store.evict(slug)
        self.graph = None
        tempdir = self.registry_tempdir
        if tempdir is not None:
            cleanup = getattr(tempdir, "cleanup", None)
            if callable(cleanup):
                try:
                    cleanup()
                except OSError:
                    pass
            self.registry_tempdir = None
        root = store.root
        if root is None:
            return
        # Literal names so this works without importing the analytics modules.
        for cache_name in ("centroids.npz", "topics.json", "graph.sqlite"):
            fp = root / STORE_CACHE_DIRNAME / cache_name
            if fp.exists():
                try:
                    fp.unlink()
                except OSError:
                    pass

    # -- the one entry point every read starts from -------------------------

    def load_visible(self, caller: Caller, ref: str) -> tuple[Any, ViewerTier]:
        """``(profile, viewer tier)`` for a profile this caller may see, else ``NotFound``."""
        _store, prof, viewer = self.read(caller, ref)
        return prof, viewer

    def lookup(self, store: ProfileStore, ref: str, caller: Caller) -> Any:
        """The profile ``ref`` names in ``store``: the store's own lookup (a
        slug or a rid), then the host's ``hooks.resolve_ref`` for a ref the
        store does not resolve (a host that keeps several records about one
        person maps a pasted rid to the record it means, which may depend on
        who asks). Raises ``ProfileNotFoundError``.
        """
        try:
            return store.get(ref)
        except (ProfileNotFoundError, KeyError):
            hook = self.hooks.resolve_ref
            alt = hook(store, ref, caller) if hook is not None else None
            if alt is None:
                raise
            return store.get(alt)

    def read(self, caller: Caller, ref: str) -> tuple[ProfileStore, Any, ViewerTier]:
        """:meth:`load_visible`, plus the store view the profile came from."""
        store = self.store_for(caller)
        try:
            prof = self.lookup(store, ref, caller)
        except (ProfileNotFoundError, KeyError) as e:
            raise profile_missing(ref) from e
        viewer = self._admit_read(caller, prof)
        if viewer is None:
            raise profile_missing(ref)
        return store, prof, viewer

    def read_many(
        self, caller: Caller, profile_ids: Iterable[int]
    ) -> dict[int, tuple[Any, ViewerTier]]:
        """:meth:`read` for many record keys at once: ``{id: (profile, viewer tier)}``.

        One ``store.get_many`` on the caller's store view, then the gate
        :meth:`read` applies, for all of them at once (:meth:`visible_many`).
        A missing or hidden id is simply absent.
        """
        loaded = list(self.store_for(caller).get_many(profile_ids).items())
        gates = self.visible_many(caller, [prof for _pid, prof in loaded])
        return {pid: (prof, viewer) for (pid, prof), (ok, viewer) in zip(loaded, gates) if ok}

    def _admit_read(self, caller: Caller, prof: Any) -> Optional[ViewerTier]:
        """The caller's tier for ``prof`` when the read gate admits it, else ``None``."""
        # The live slug, not the ref sent: a retired slug or a host-resolved
        # ref (a rid) names the same record, and the tier is per record.
        ok, viewer = self.visible(caller, prof, prof.slug)
        return viewer if ok else None

    def visible(
        self, caller: Caller, prof: Any, slug: Optional[str] = None
    ) -> tuple[bool, ViewerTier]:
        """``(may this caller be told about prof, their tier for it)``: the profile gate.

        The tier is resolved per profile (a grant is held on one profile, not
        on the rest), so a walk over many profiles asks this for each one.
        Fail-closed: an object that cannot answer for its own tier is hidden.
        """
        md = getattr(prof, "metadata", None)
        if md is None:
            return False, "public"
        slug = slug if slug is not None else getattr(prof, "slug", None)
        viewer = self.viewer(caller, slug)
        return profile_visible(md, viewer, floor=self.floor(caller, prof, slug).tier), viewer


# ---------------------------------------------------------------------------
# Reads
#
# Every read starts from ``Service.read``. A profile or a part this caller may
# not see is the same ``NotFound`` as one that does not exist, so a refusal
# never confirms that something hidden exists.
# ---------------------------------------------------------------------------

View = Literal["record", "full"]

#: The narrative's two parts, in reading order: ``(section name, contentUrl, role)``.
_NARRATIVE = (("soul", SOUL_URL, "soul"), ("expertise", EXPERTISE_URL, "expertise"))


def _works_visible(prof, viewer: ViewerTier) -> bool:
    return artifact_visible(
        explain_tiers(prof.metadata), prof.metadata, PAPERS_URL, "works", viewer
    )


def _year_key(record: PaperRecord) -> int:
    return record.year if isinstance(record.year, int) else -1


def split_ids(ids: str) -> list[str]:
    """A comma list of ids, stripped, deduplicated, in order."""
    out: list[str] = []
    for raw in ids.split(","):
        pid = raw.strip()
        if pid and pid not in out:
            out.append(pid)
    return out


def _find_paper(prof, paper_id: str, ref: str) -> PaperRecord:
    for record in prof.papers:
        if record.paper_id == paper_id:
            return record
    raise NotFound(f"paper {paper_id!r} not found in profile {ref!r}")


def _text_of(store: ProfileStore, ref: str, content_url: ProfilePath) -> str:
    """One artifact's stored text; a ``NotFound`` that says so when its body was never pushed."""
    try:
        return store.artifact_bytes(ref, content_url).decode("utf-8", errors="replace")
    except (ProfileNotFoundError, KeyError) as e:
        raise NotFound(
            f"{content_url!r} is listed for {ref!r} but its content was not uploaded"
        ) from e


def _unknown_section(valid: list[str]) -> Invalid:
    return Invalid(
        "that section does not exist in this text", code="unknown_section", valid=list(valid)
    )


def get_profile(service: Service, caller: Caller, ref: str, *, view: View = "record"):
    """One profile, sized for this caller (a :class:`ProfileRecord`).

    ``view="record"`` is the trimmed record (under 8 KB); ``view="full"``
    carries every metadata field untrimmed plus the ``soul`` and ``expertise``
    bodies. A field this caller may not see is ``null`` and named in
    ``withheld``.
    """
    store, prof, viewer = service.read(caller, ref)
    record = profile_record(
        prof, viewer, view=view, proofs=service.proofs(prof.metadata.rid), store=store
    )
    hook = service.hooks.record_fields
    if hook is not None:
        for name, value in (hook(prof) or {}).items():
            setattr(record, name, value)
    return record


def works_visible(service: Service, caller: Caller, ref: str) -> tuple[Any, ViewerTier]:
    """``(profile, viewer tier)`` when this caller may read the profile's works list.

    The works artifact has its own tier; a caller below it gets the profile's
    ``NotFound``.
    """
    prof, viewer = service.load_visible(caller, ref)
    if not _works_visible(prof, viewer):
        raise profile_missing(ref)
    return prof, viewer


def list_profiles(
    service: Service,
    caller: Caller,
    *,
    rids: Optional[list[str]] = None,
    profile_ids: Optional[Iterable[int]] = None,
    clinical: Optional[bool] = None,
    affiliation: Optional[str] = None,
) -> list[ProfileSummary]:
    """Every profile this caller may see, summarized, in slug order. The one listing walk.

    One slim read of the rows (``store.list_rows``, never a document), one
    :meth:`Service.list_access` for all of them, then per row the profile gate
    and :func:`~researcher_profiles.api._projection.summary_from_row`. The cost
    is a fixed handful of queries however many profiles the store holds.

    Filters are exact matches and AND together: ``rids`` (any of these
    identities; a rid that is unknown or not visible is simply absent),
    ``profile_ids`` (these record keys), ``clinical``, and ``affiliation``
    (trimmed, ignoring case). They run on the projected summary, so a section
    the caller may not see never matches.

    Reads the raw store, not ``store_for(caller)``: a host that serves some
    callers a per-audience view of a profile says what the row declares for
    that caller through ``RowAccess.declared``.

    A row that fails to summarize is logged and counted, never mistaken for a
    private one; the listing still answers for the rest.
    """
    rows = service.store.list_rows(rids=rids, profile_ids=profile_ids)
    access = service.list_access(caller, rows)
    want_aff = affiliation.strip().casefold() if affiliation is not None else None
    out: list[ProfileSummary] = []
    failed = 0
    for row in rows:
        acc = access.get(row.key)
        try:
            if acc is None or not row_visible(row, acc):
                continue
            summary = summary_from_row(row, acc)
            summary.profile_id = row.profile_id
            summary.content_hash = row.content_hash
            summary.etag = etag_for(row, acc)
        # Boundary: one row's summary projection; the listing still answers.
        except Exception:
            failed += 1
            logger.exception("could not summarize profile %s", row.slug)
            continue
        if clinical is not None and summary.clinical != clinical:
            continue
        if want_aff is not None and (summary.affiliation or "").strip().casefold() != want_aff:
            continue
        out.append(summary)
    if failed:
        logger.warning("listing omitted %d profile(s) that failed to summarize", failed)
    out.sort(key=lambda r: r.slug)
    return out


#: The served name of the collection's centroid blob, beside its ``index.json``.
#: Fixed, unlike a static site's ``<backend>.bin``, so a host's cache purge can
#: name the URL without knowing the backend. Clients resolve the blob through
#: ``index.json``'s ``file`` field (spec: embeddings section 3), never by name.
COLLECTION_CENTROIDS_FILE = "centroids.bin"


@dataclass(frozen=True)
class CollectionCentroids:
    """The stored centroids of the profiles one caller may see, as one blob.

    The same bytes a static site writes to ``collection/embeddings/``: rows
    are slugs, the matrix is L2-normalized little-endian float32.
    """

    backend_spec: str
    dim: int
    rows: list[str]
    blob: bytes

    def index(self) -> dict[str, Any]:
        """The blob's ``index.json``."""
        from ..publish._centroids import centroid_index

        return centroid_index(
            self.backend_spec, COLLECTION_CENTROIDS_FILE, self.rows, self.blob, self.dim
        )


def collection_centroids(
    service: Service,
    caller: Caller,
    summaries: Optional[list[ProfileSummary]] = None,
) -> Optional[CollectionCentroids]:
    """The centroids of the profiles this caller may see, or ``None`` when there are none.

    A row is served exactly when its profile's card is: membership is
    :func:`list_profiles` (pass its ``summaries`` to skip a second walk). The
    matrix is ``store.centroids.stacked()``, memoized per write generation, so
    only the row selection runs per request. A centroid may average private
    chunks, which one vector cannot give back (spec: embeddings section 6).
    ``None`` too when the store keeps no vectors or the install lacks numpy.
    """
    try:
        stacked = service.store.centroids.stacked()
    except (ImportError, CapabilityUnavailableError):
        return None
    if stacked is None:
        return None
    backend_spec, slugs, matrix = stacked
    if summaries is None:
        summaries = list_profiles(service, caller)
    visible = {s.slug for s in summaries}
    keep = [i for i, slug in enumerate(slugs) if slug in visible]
    if not keep:
        return None
    import numpy as np

    rows = np.ascontiguousarray(matrix[keep], dtype="<f4")
    return CollectionCentroids(
        backend_spec=backend_spec,
        dim=int(rows.shape[1]),
        rows=[slugs[i] for i in keep],
        blob=rows.tobytes(),
    )


def profile_topic_labels(metadata: Any) -> list[str]:
    """The OpenAlex topics a profile document claims, as the labels a topics index groups by.

    The effective research interests (one entry per concept) coded in the
    OpenAlex topics vocabulary, whether inferred from the papers or declared
    by the owner. A neutral (``0``) or negative weight is left out: the person
    said the topic is not theirs. Labels are lowercased and stripped, as a
    static site's ``collection/topics.json`` keys them.
    """
    from ..schema import effective_interests
    from ..vocab import OPENALEX_SYSTEM

    out: list[str] = []
    for e in effective_interests(metadata.research_interests):
        if e.concept.system != OPENALEX_SYSTEM:
            continue
        if e.weight is not None and e.weight <= 0:
            continue
        label = e.concept.text.lower().strip()
        if label and label not in out:
            out.append(label)
    return out


def collection_topics(
    service: Service,
    caller: Caller,
    summaries: Optional[list[ProfileSummary]] = None,
) -> dict[str, list[str]]:
    """``{topic label: [slug, ...]}`` over the profiles this caller may see.

    Membership is :func:`list_profiles` (pass its ``summaries`` to skip a
    second walk), and a profile counts only where this caller's tier reaches
    its ``focus`` section, the one that holds ``research_interests``: a
    topic never says more about a person than their own record would.
    Topics are :func:`profile_topic_labels`. The profiles load in one
    :meth:`Service.read_many` where the store has record keys. Labels and
    slugs are sorted.
    """
    if summaries is None:
        summaries = list_profiles(service, caller)
    loaded: list[tuple[Any, ViewerTier]] = []
    ids = [s.profile_id for s in summaries if s.profile_id is not None]
    if ids:
        loaded.extend(service.read_many(caller, ids).values())
    for s in summaries:
        if s.profile_id is not None:
            continue
        try:
            _store, prof, viewer = service.read(caller, s.slug)
        except NotFound:
            continue
        loaded.append((prof, viewer))
    index: dict[str, set[str]] = {}
    for prof, viewer in loaded:
        md = prof.metadata
        if not tier_allows(viewer, section_tiers(md)["focus"]):
            continue
        for label in profile_topic_labels(md):
            index.setdefault(label, set()).add(prof.slug)
    return {label: sorted(slugs) for label, slugs in sorted(index.items())}


def list_files(service: Service, caller: Caller, ref: str) -> FileList:
    """The manifest, each entry labeled with its effective tier and slot, plus ``withheld``."""
    _store, prof, viewer = service.read(caller, ref)
    explain = explain_tiers(prof.metadata)
    files = []
    for slot, parts in (
        ("hasPart", prof.metadata.has_part),
        ("subjectOf", prof.metadata.subject_of),
    ):
        for part in parts:
            entry = part.model_dump(mode="json")
            detail = explain.get(part.content_url)
            entry["effective_visibility"] = (
                detail.effective if detail is not None else part.visibility
            )
            entry["slot"] = slot
            files.append(entry)
    return FileList(files=files, withheld=withheld(explain, viewer))


def get_summaries(service: Service, caller: Caller, ref: str, ids: str) -> SummaryBatch:
    """Up to 20 generated summaries, each gated on its own tier; the rest say why not."""
    store, prof, viewer = service.read(caller, ref)
    wanted = split_ids(ids)
    taken, rest = wanted[:BATCH_IDS_CAP], wanted[BATCH_IDS_CAP:]
    sizes = SizeIndex(prof, viewer)
    summaries = prof.summaries
    out: dict[str, str] = {}
    unavailable: dict[str, str] = {}
    for pid in taken:
        size = sizes.summary(pid)
        if size.available and pid in summaries:
            out[pid] = summaries[pid]
        else:
            unavailable[pid] = size.reason or "none"
    return SummaryBatch(
        summaries=out, unavailable=unavailable, limit_applied=len(taken), not_processed=rest
    )


def _document(service: Service, store: ProfileStore, prof: Any, viewer: ViewerTier, ref: str):
    try:
        return served_document_bytes(service, store, prof, viewer, prof.slug)
    except (ProfileNotFoundError, KeyError) as e:
        raise profile_missing(ref) from e


def get_document(service: Service, caller: Caller, ref: str) -> tuple[bytes, Any, ViewerTier]:
    """``(profile.jsonld bytes, profile, viewer tier)``: the served document (see ``served_document_bytes``)."""
    store, prof, viewer = service.read(caller, ref)
    return _document(service, store, prof, viewer, ref), prof, viewer


def get_artifact(
    service: Service, caller: Caller, ref: str, artifact: str
) -> tuple[bytes, Optional[str], Any, ViewerTier, Optional[str]]:
    """One manifest artifact: ``(bytes, media type, profile, viewer tier, effective tier)``.

    ``profile.jsonld`` is the served document (effective tier ``None``). The
    hard floors (``.cache/``, ``.keys/``) are ``Forbidden`` for everyone.
    """
    store, prof, viewer = service.read(caller, ref)
    resolved = prof.slug
    if artifact == PROFILE_DOCUMENT:
        return _document(service, store, prof, viewer, resolved), None, prof, viewer, None
    effective = effective_tiers(prof.metadata)
    unknown = NotFound(f"artifact {artifact!r} is not a manifest artifact of {resolved!r}")
    part = next((p for p in prof.manifest() if p.content_url == artifact), None)
    if artifact not in effective or part is None:
        raise unknown
    if _is_hard_floor(artifact):
        raise Forbidden("build-local derived state is not a servable artifact")
    if not tier_allows(viewer, effective[artifact]):
        raise unknown
    try:
        data = store.artifact_bytes(resolved, part.content_url)
    except (ProfileNotFoundError, KeyError) as e:
        raise NotFound(
            f"artifact {artifact!r} is listed in the manifest of {resolved!r} "
            "but its content was not uploaded to this registry"
        ) from e
    return data, part.encoding_format, prof, viewer, effective[artifact]


def list_papers(
    service: Service,
    caller: Caller,
    ref: str,
    *,
    q: Optional[str] = None,
    year_min: Optional[int] = None,
    missing_ids: bool = False,
    has_text: Optional[bool] = None,
    page_size: Optional[int] = None,
    page_token: Optional[str] = None,
    ids: Optional[str] = None,
):
    """The works list as rich rows, token-paged (a :class:`PaperPage`).

    Without ``q``, newest first with a keyset ``page_token``. With ``q``,
    ranked by hybrid search and returned as one top-N page: no
    ``next_page_token`` and no ``total``; a ``page_token`` sent with ``q`` is
    ``Invalid``. ``ids`` (a comma list, at most 20) reads those rows only, in
    that order. A token made under other filters is
    ``Invalid(code="page_token_mismatch")``.
    """
    store, prof, viewer = service.read(caller, ref)
    if not _works_visible(prof, viewer):
        raise profile_missing(ref)
    sizes = SizeIndex(prof, viewer)
    papers = [p for p in prof.papers if p.paper_id]
    default, cap = PAPERS_LIMIT
    size = clamp(page_size, default, cap)
    clamped = clamp_note(
        page_size if page_size is not None else default, size, "walk pages with page_token"
    )

    if ids is not None:
        wanted = split_ids(ids)
        taken = wanted[:BATCH_IDS_CAP]
        by_id = {p.paper_id: p for p in papers}
        rows = [paper_row(prof, sizes, by_id[pid]) for pid in taken if pid in by_id]
        note = None
        if len(wanted) > BATCH_IDS_CAP:
            note = f"Only the first {BATCH_IDS_CAP} ids were read."
        return PaperPage(
            results=rows,
            pagination=Pagination(page_size=len(taken), total=len(rows)),
            filters_applied={"ids": taken},
            note=note,
        )

    filters = {"q": q, "year_min": year_min, "missing_ids": missing_ids, "has_text": has_text}
    applied = {k: v for k, v in filters.items() if v not in (None, False, "")}
    if year_min is not None:
        papers = [p for p in papers if isinstance(p.year, int) and p.year >= year_min]
    if missing_ids:
        papers = [p for p in papers if not p.doi and not p.openalex_id]
    if has_text is not None:
        papers = [p for p in papers if sizes.text(p.paper_id).available == has_text]

    if not q:
        papers.sort(key=lambda p: (-_year_key(p), p.paper_id))
        full_total = len(papers)
        if page_token:
            key = decode_token(page_token, filters).get("k")
            if not (isinstance(key, list) and len(key) == 2):
                decode_token("", filters)  # raises the page_token_mismatch Invalid
            after = (-int(key[0]), str(key[1]))
            papers = [p for p in papers if (-_year_key(p), p.paper_id) > after]
        page = papers[:size]
        more = len(papers) > size
        next_token = (
            encode_token({"k": [_year_key(page[-1]), page[-1].paper_id]}, filters)
            if more and page
            else None
        )
        return PaperPage(
            results=[paper_row(prof, sizes, p) for p in page],
            pagination=Pagination(page_size=size, total=full_total, next_page_token=next_token),
            filters_applied=applied,
            note=clamped,
        )

    if page_token:
        raise Invalid(
            "a ranked (q) list is one top-N page; it takes no page_token",
            code="invalid_argument",
            hint=f"narrow with year_min/has_text or raise page_size (max {cap})",
        )
    from ._semantic import hybrid_rank_papers

    candidates = []
    for p in papers:
        text, _ = summary_text(prof, sizes, p)
        candidates.append(
            {
                "paper_id": p.paper_id,
                "title": p.title,
                "journal": p.journal,
                "summary": text,
                "abstract": p.abstract,
            }
        )
    ranked, mode, note = hybrid_rank_papers(store, prof, viewer, q, candidates)
    by_id = {p.paper_id: p for p in papers}
    rows = []
    for pid, score, matched_by in ranked[:size]:
        row = paper_row(prof, sizes, by_id[pid])
        row.score = round(score, 6)
        row.matched_by = list(matched_by)
        rows.append(row)
    notes = [n for n in (note, clamped) if n]
    if len(ranked) > size:
        notes.append(
            f"Top {size} of {len(ranked)} matches; narrow with year_min/has_text "
            f"or raise page_size (max {cap})."
        )
    return PaperPage(
        results=rows,
        pagination=Pagination(page_size=size),
        filters_applied=applied,
        search_mode_used=mode,
        note=" ".join(notes) or None,
    )


def get_paper(service: Service, caller: Caller, ref: str, paper_id: str, *, view: View = "record"):
    """One paper: fields, inline summary, sizes, version (a :class:`PaperRecordView`).

    Gated like the works list.
    """
    store, prof, viewer = service.read(caller, ref)
    if not _works_visible(prof, viewer):
        raise profile_missing(ref)
    record = _find_paper(prof, paper_id, ref)
    sizes = SizeIndex(prof, viewer)
    sections = None
    if sizes.text(paper_id).available:
        try:
            body = _text_of(store, prof.slug, fulltext_path(paper_id))
        except NotFound:
            body = None
        if body is not None:
            sections = [s.name for s in sections_of(body)]
    return paper_record_view(prof, sizes, record, view=view, sections=sections)


def read_paper_text(
    service: Service,
    caller: Caller,
    ref: str,
    paper_id: str,
    *,
    section: Optional[str] = None,
    offset: int = 0,
    max_chars: Optional[int] = None,
):
    """A paper's full text, bounded (a :class:`TextPage`).

    Gated on the text artifact's own tier. An unknown ``section`` is
    ``Invalid(code="unknown_section")`` with the valid names.
    """
    store, prof, viewer = service.read(caller, ref)
    url = fulltext_path(paper_id)
    effective = effective_tiers(prof.metadata)
    if url is None or url not in effective or not tier_allows(viewer, effective[url]):
        raise NotFound(f"no full text {paper_id!r} for profile {ref!r}")
    body = _text_of(store, prof.slug, url)
    try:
        return page_text(body, section=section, offset=offset, max_chars=max_chars)
    except ValueError as e:
        raise _unknown_section(e.args[1] if len(e.args) > 1 else []) from e


def read_profile_text(
    service: Service,
    caller: Caller,
    ref: str,
    *,
    section: Optional[str] = None,
    offset: int = 0,
    max_chars: Optional[int] = None,
):
    """The profile's narrative, bounded: ``soul`` and ``expertise`` (a :class:`TextPage`).

    With no section, both parts this caller may read, joined as ``# Soul`` and
    ``# Expertise`` sections; with one, that artifact's stored text alone. The
    page carries ``content_hash``, so an edit needs no second read.
    """
    store, prof, viewer = service.read(caller, ref)
    explain = explain_tiers(prof.metadata)
    md = prof.metadata
    bodies = {
        name: (prof.soul if name == "soul" else prof.expertise)
        for name, url, role in _NARRATIVE
        if artifact_visible(explain, md, url, role, viewer)
    }
    names = [name for name, _url, _role in _NARRATIVE]
    if section is not None and section.lower() not in names:
        raise _unknown_section(names)
    if section is not None:
        section = section.lower()
        if section not in bodies:
            raise NotFound(f"no {section} text for profile {ref!r}")
        page = page_text(bodies[section] or "", section=None, offset=offset, max_chars=max_chars)
        page.section = section
        page.sections = [TextSection(name=section, offset=0, chars=len(bodies[section] or ""))]
    else:
        if not bodies:
            raise NotFound(f"no narrative for profile {ref!r}")
        joined, spans = "", []
        for name in names:
            if name not in bodies:
                continue
            head = f"# {name.capitalize()}\n\n"
            if joined:
                joined += "\n\n"
            spans.append(
                TextSection(
                    name=name, offset=len(joined) + len(head), chars=len(bodies[name] or "")
                )
            )
            joined += head + (bodies[name] or "")
        page = page_text(joined, section=None, offset=offset, max_chars=max_chars)
        page.sections = spans
    page.content_hash = _content_hash(store, prof.slug)
    return page


def find_paper_passages(
    service: Service,
    caller: Caller,
    ref: str,
    paper_id: str,
    query: str,
    k: Optional[int] = None,
):
    """The passages of one paper that best answer ``query`` (a :class:`PassageList`).

    Gated like the works list.
    """
    store, prof, viewer = service.read(caller, ref)
    if not _works_visible(prof, viewer):
        raise profile_missing(ref)
    record = next((p for p in prof.papers if p.paper_id == paper_id), None)
    if record is None:
        raise NotFound(f"no paper {paper_id!r} in profile {ref!r}")
    return paper_passages(store, prof, viewer, record, query, k)


def find_profile_passages(
    service: Service, caller: Caller, ref: str, query: str, k: Optional[int] = None
):
    """The passages of one profile that answer ``query`` (a :class:`PassageList`).

    Only sources this caller may read are searched.
    """
    store, prof, viewer = service.read(caller, ref)
    return profile_passages(store, prof, viewer, query, k)


# ---------------------------------------------------------------------------
# Edits
#
# Every edit loads the stored profile (never a caller's view of it), runs the
# host's edit gate, checks the caller's version token, runs the host's
# write-scope check for each action, writes in one write unit, records the
# edit through ``hooks.record_edit``, and drops the caches.
# ---------------------------------------------------------------------------


def _load_for_edit(service: Service, caller: Caller, ref: str, *, read_ok: bool = False):
    """The stored profile, once the edit gate (``require_edit``) has admitted this caller.

    With no host gate the credential is checked before the lookup, so a caller
    who may not edit gets the same ``Unauthenticated`` whether or not ``ref``
    exists: a 404 for one and a 401 for the other would disclose a held-back
    profile.
    """
    if service.hooks.edit_gate is None and not (caller.is_operator or service.open_mode):
        raise Unauthenticated("invalid or missing bearer token")
    try:
        prof = service.lookup(service.store, ref, caller)
    except (ProfileNotFoundError, KeyError) as e:
        raise profile_missing(ref) from e
    require_edit(service, caller, prof, read_ok=read_ok, ref=ref)
    return prof


def require_edit(
    service: Service,
    caller: Caller,
    prof: Any,
    *,
    read_ok: bool = False,
    ref: Optional[str] = None,
) -> None:
    """May this caller edit ``prof`` (or, with ``read_ok``, read its owner tooling)?

    ``hooks.edit_gate(caller, prof, read_ok=..., ref=...)`` when a host
    installed one; it raises ``Unauthenticated``, ``Forbidden`` or
    ``NotFound``. ``ref`` is the caller's own input, so a refusal (a gate's
    ``NotFound`` included) never names the resolved slug. Without a gate, the
    operator credential edits (and anyone in open mode); everyone else is
    ``Unauthenticated``.
    """
    gate = service.hooks.edit_gate
    if gate is not None:
        ref = ref if ref is not None else prof.slug
        try:
            gate(caller, prof, read_ok=read_ok, ref=ref)
        except NotFound as e:
            raise profile_missing(ref) from e
        return
    if caller.is_operator or service.open_mode:
        return
    raise Unauthenticated("invalid or missing bearer token")


def _write_scope(service: Service, caller: Caller, prof: Any, action: str, detail: dict) -> None:
    hook = service.hooks.write_scope
    if hook is not None:
        hook(caller, prof, action, detail)


def _record(
    service: Service, caller: Caller, prof: Any, action: str, fields: list, content_hash
) -> None:
    hook = service.hooks.record_edit
    if hook is not None:
        hook(caller, prof, action, list(fields), content_hash)


def _check_base_hash(store: ProfileStore, ref: str, base_hash: Optional[str]) -> None:
    """Refuse an edit composed against a version other than the current one.

    Opt-in: a caller that sends no ``base_hash`` gets last-writer-wins. The
    digest spans the document and the SOUL together, so metadata and soul
    writes conflict with each other rather than each keeping a private clock.
    """
    if base_hash is None:
        return
    current = _content_hash(store, ref)
    if current is None or current == base_hash:
        return
    raise Conflict(
        "this profile changed since you loaded it; reload it and re-apply your edit",
        current=current,
        kind="profile",
    )


def _check_base_version(record: PaperRecord, base_version: Optional[str]) -> None:
    """Refuse a work edit composed against another version of that work. Opt-in."""
    if base_version is None:
        return
    current = paper_version(record)
    if current == base_version:
        return
    raise Conflict(
        "this paper changed since you loaded it; reload it and re-apply your edit",
        current=current,
        kind="paper",
    )


def _work(prof, paper_id: str) -> PaperRecord:
    for record in prof.papers:
        if record.paper_id == paper_id:
            return record
    raise NotFound(f"no work with paper_id {paper_id!r} in this profile")


def _work_edit_error(e: EditError):
    """``NotFound`` when the corpus has no such ``paper_id``, else ``Invalid``."""
    if isinstance(e, WorkNotFoundError):
        return NotFound(str(e))
    return Invalid(str(e))


def edit_metadata(
    service: Service,
    caller: Caller,
    ref: str,
    patch: dict,
    *,
    base_hash: Optional[str] = None,
) -> EditResult:
    """Patch owner-editable metadata, the two narratives included.

    Only the fields in ``patch`` change. ``soul`` replaces ``SOUL.md`` and
    ``expertise_narrative`` replaces ``expertise.md`` in the same write unit, so
    the edit is atomic and ``content_hash`` moves once. Each narrative is its
    own write action (``soul``, ``expertise_narrative``) for the write-scope
    hook. A stale ``base_hash`` is ``Conflict(kind="profile")``; a patch that
    would produce an invalid document is ``Invalid`` and changes nothing.
    """
    store = service.store
    prof = _load_for_edit(service, caller, ref)
    patch = dict(patch)
    # Neither is a metadata field: ``slug`` is the address and renaming is not
    # an edit; ``base_hash`` is the concurrency token.
    patch.pop("slug", None)
    patch.pop("base_hash", None)
    # The narratives are files, not document fields: (action, text) each.
    narratives = [(key, patch.pop(key)) for key in _NARRATIVES if key in patch]
    _check_base_hash(store, prof.slug, base_hash)
    actions: list[tuple[str, list[str]]] = []
    if patch or not narratives:
        actions.append(("metadata", sorted(patch)))
    actions.extend((key, []) for key, _ in narratives)
    for action, fields in actions:
        _write_scope(
            service, caller, prof, action, {"fields": fields} if action == "metadata" else {}
        )
    try:
        # One write unit when more than one half changes, so the edit is atomic
        # and the hooks run once. The unit is named for a narrative, the half a
        # hook that cares about embedded or overridable text must not miss.
        unit = _NARRATIVES[narratives[0][0]] if narratives else None
        with prof.write_unit(unit) if unit and len(actions) > 1 else nullcontext():
            if patch:
                prof.edit.patch_metadata(patch)
            for key, text in narratives:
                setter = prof.edit.set_soul if key == "soul" else prof.edit.set_expertise_narrative
                setter(text if text is not None else "")
    except EditError as e:
        raise Invalid(str(e)) from e
    resolved = prof.slug
    new_hash = _content_hash(store, resolved)
    for action, fields in actions:
        _record(service, caller, prof, action, fields, new_hash)
    service.invalidate(resolved)
    return EditResult(
        slug=resolved,
        rid=getattr(prof, "rid", None),
        updated=sorted([*patch.keys(), *(key for key, _ in narratives)]),
        content_hash=new_hash,
    )


#: The narrative keys of a metadata patch, each with the write-unit kind it
#: saves under (the kind an embedding refresh watches).
_NARRATIVES: dict[str, str] = {"soul": "soul", "expertise_narrative": "expertise"}


def edit_work(
    service: Service,
    caller: Caller,
    ref: str,
    paper_id: str,
    patch: dict,
    *,
    base_version: Optional[str] = None,
) -> EditResult:
    """Patch owner-editable fields of one work. A stale ``base_version`` is a ``Conflict``."""
    store = service.store
    prof = _load_for_edit(service, caller, ref)
    patch = dict(patch)
    patch.pop("base_version", None)
    _check_base_version(_work(prof, paper_id), base_version)
    fields = sorted(patch)
    _write_scope(service, caller, prof, "works", {"paper_id": paper_id, "fields": fields})
    try:
        updated = prof.edit.patch_work(paper_id, patch)
    except EditError as e:
        raise _work_edit_error(e) from e
    resolved = prof.slug
    new_hash = _content_hash(store, resolved)
    _record(service, caller, prof, "works", fields, new_hash)
    service.invalidate(resolved)
    return EditResult(
        slug=resolved,
        rid=getattr(prof, "rid", None),
        updated=fields,
        content_hash=new_hash,
        version=paper_version(updated),
    )


def add_work(service: Service, caller: Caller, ref: str, record: dict) -> EditResult:
    """Add one new work. Never overwrites: an existing ``paper_id`` is ``Conflict(kind="exists")``.

    ``EditManager.add_work`` keeps its replace-or-append semantics for the
    CLI; the never-overwrite rule is this function's.
    """
    store = service.store
    prof = _load_for_edit(service, caller, ref)
    paper_id = str(record.get("paper_id") or "").strip() if isinstance(record, dict) else ""
    if not paper_id:
        raise Invalid("a work record needs a paper_id")
    if any(r.paper_id == paper_id for r in prof.papers):
        raise Conflict("paper_id already exists; use PATCH", kind="exists")
    _write_scope(service, caller, prof, "works", {"paper_id": paper_id, "fields": ["*"]})
    try:
        added = prof.edit.add_work({**record, "paper_id": paper_id})
    except EditError as e:
        raise _work_edit_error(e) from e
    resolved = prof.slug
    new_hash = _content_hash(store, resolved)
    _record(service, caller, prof, "works", ["*"], new_hash)
    service.invalidate(resolved)
    return EditResult(
        slug=resolved,
        rid=getattr(prof, "rid", None),
        updated=[paper_id],
        content_hash=new_hash,
        version=paper_version(added),
    )


def remove_work(
    service: Service,
    caller: Caller,
    ref: str,
    paper_id: str,
    *,
    base_version: Optional[str] = None,
) -> EditResult:
    """Remove one work. A stale ``base_version`` is a ``Conflict`` and the work stays."""
    store = service.store
    prof = _load_for_edit(service, caller, ref)
    _check_base_version(_work(prof, paper_id), base_version)
    _write_scope(service, caller, prof, "works", {"paper_id": paper_id, "fields": []})
    try:
        prof.edit.remove_work(paper_id)
    except EditError as e:
        raise _work_edit_error(e) from e
    resolved = prof.slug
    new_hash = _content_hash(store, resolved)
    _record(service, caller, prof, "works", [], new_hash)
    service.invalidate(resolved)
    return EditResult(
        slug=resolved,
        rid=getattr(prof, "rid", None),
        updated=[paper_id],
        content_hash=new_hash,
    )


# ---------------------------------------------------------------------------
# Interest seed papers and not-interested papers
#
# Papers that define a person's interests, and papers they marked off-topic:
# never works they wrote. Each list is its own part (``seed_papers``,
# ``not_interested_papers``), ``private`` by role default. A work is on at most
# one of them, so an add to either can take an entry off the other.
# ---------------------------------------------------------------------------

#: Where the seed list lives, and the manifest role whose tier governs it.
SEED_PAPERS_ROLE = "seed_papers"

#: The same for the not-interested list.
NOT_INTERESTED_PAPERS_ROLE = "not_interested_papers"


def _listed_paper_fields(rec: SeedPaperRecord | NotInterestedPaperRecord) -> dict:
    return {
        "title": rec.name,
        "year": rec.year,
        "journal": rec.journal,
        "doi": rec.doi,
        "openalex_id": rec.openalex_id,
        "abstract": rec.abstract,
        "topics": list(rec.topics),
        "added_via": rec.added_via,
        "added_at": rec.added_at.isoformat() if rec.added_at else None,
    }


def seed_paper_row(seed: SeedPaperRecord) -> dict:
    """One seed as a flat JSON dict, ``seed_id`` included."""
    return {"seed_id": seed.seed_id, **_listed_paper_fields(seed)}


def not_interested_paper_row(entry: NotInterestedPaperRecord) -> dict:
    """One not-interested paper as a flat JSON dict, ``entry_id`` included."""
    return {"entry_id": entry.entry_id, **_listed_paper_fields(entry)}


def _listed_records(
    model: type[SeedPaperRecord] | type[NotInterestedPaperRecord],
    records: list[dict],
    *,
    added_via: str,
    what: str,
) -> list:
    """Request records as ``model`` instances, stamped ``added_via``; ``Invalid`` names a bad one."""
    from pydantic import ValidationError

    parsed = []
    for i, raw in enumerate(records or []):
        if not isinstance(raw, dict):
            raise Invalid(f"{what} record {i} is not an object")
        try:
            parsed.append(model.model_validate({**raw, "added_via": added_via}))
        except (ValidationError, ValueError) as e:
            raise Invalid(f"{what} record {i} is invalid: {e}") from e
    return parsed


def list_seed_papers(service: Service, caller: Caller, ref: str) -> list[dict]:
    """This profile's interest seed papers, for a caller who may read that part.

    Projected through the caller's viewer tier against the effective tier of
    ``sources/seed_papers.jsonld`` (``private`` unless the owner re-tiered it).
    A caller below it gets the profile's ``NotFound``, indistinguishable from
    a profile they may not see, as for the works list.
    """
    prof, viewer = service.load_visible(caller, ref)
    explain = explain_tiers(prof.metadata)
    if not artifact_visible(explain, prof.metadata, SEED_PAPERS_URL, SEED_PAPERS_ROLE, viewer):
        raise profile_missing(ref)
    return [seed_paper_row(s) for s in prof.seed_papers]


def add_seed_papers(
    service: Service,
    caller: Caller,
    ref: str,
    records: list[dict],
    *,
    added_via: str,
) -> SeedAddResult:
    """Add already-resolved seed records (no network calls here).

    Each record needs a title and an OpenAlex id or DOI. A work that is
    already a seed, or already one of the person's authored works, is skipped
    and reported; adds past ``SEED_PAPERS_MAX`` are refused and counted. A work
    on the not-interested list leaves it (``was_not_interested``).
    Gated like every edit, with the ``seed_papers`` write scope.
    """
    store = service.store
    prof = _load_for_edit(service, caller, ref)
    parsed = _listed_records(SeedPaperRecord, records, added_via=added_via, what="seed")
    _write_scope(service, caller, prof, SEED_PAPERS_ROLE, {"count": len(parsed)})
    changes = prof.add_seed_papers(parsed)
    added = [s.seed_id for s in changes.added]
    resolved = prof.slug
    new_hash = _content_hash(store, resolved)
    if added:
        _record(service, caller, prof, SEED_PAPERS_ROLE, added, new_hash)
        service.invalidate(resolved)
    return SeedAddResult(
        slug=resolved,
        rid=getattr(prof, "rid", None),
        added=added,
        already_seed=[s.seed_id for s, why in changes.skipped if why == "already_seed"],
        already_authored=[s.seed_id for s, why in changes.skipped if why == "already_authored"],
        over_cap=sum(1 for _s, why in changes.skipped if why == "over_cap"),
        was_not_interested=changes.moved,
        content_hash=new_hash,
    )


def remove_seed_paper(service: Service, caller: Caller, ref: str, seed_id: str) -> EditResult:
    """Remove one seed by ``seed_id``. ``NotFound`` when the list has no such seed."""
    store = service.store
    prof = _load_for_edit(service, caller, ref)
    if not any(s.seed_id == seed_id for s in prof.seed_papers):
        raise NotFound(f"no seed paper {seed_id!r} in this profile")
    _write_scope(service, caller, prof, SEED_PAPERS_ROLE, {"seed_id": seed_id})
    prof.remove_seed_paper(seed_id)
    resolved = prof.slug
    new_hash = _content_hash(store, resolved)
    _record(service, caller, prof, SEED_PAPERS_ROLE, [seed_id], new_hash)
    service.invalidate(resolved)
    return EditResult(
        slug=resolved,
        rid=getattr(prof, "rid", None),
        updated=[seed_id],
        content_hash=new_hash,
    )


def list_not_interested_papers(service: Service, caller: Caller, ref: str) -> list[dict]:
    """The papers this person marked off-topic, for a caller who may read that part.

    Gated exactly like :func:`list_seed_papers`, on the effective tier of
    ``sources/not_interested_papers.jsonld``.
    """
    prof, viewer = service.load_visible(caller, ref)
    explain = explain_tiers(prof.metadata)
    if not artifact_visible(
        explain, prof.metadata, NOT_INTERESTED_PAPERS_URL, NOT_INTERESTED_PAPERS_ROLE, viewer
    ):
        raise profile_missing(ref)
    return [not_interested_paper_row(e) for e in prof.not_interested_papers]


def add_not_interested_papers(
    service: Service,
    caller: Caller,
    ref: str,
    records: list[dict],
    *,
    added_via: str,
) -> NotInterestedAddResult:
    """Add already-resolved not-interested records (no network calls here).

    Each record needs a title and an OpenAlex id or DOI. A work already on the
    list, or already one of the person's authored works, is skipped and
    reported. A work on the seed list leaves it (``was_seed``). The list never
    refuses: past ``NOT_INTERESTED_PAPERS_MAX`` its oldest entries go
    (``evicted``). Gated like every edit, with the ``not_interested_papers``
    write scope.
    """
    store = service.store
    prof = _load_for_edit(service, caller, ref)
    parsed = _listed_records(
        NotInterestedPaperRecord, records, added_via=added_via, what="not-interested"
    )
    _write_scope(service, caller, prof, NOT_INTERESTED_PAPERS_ROLE, {"count": len(parsed)})
    changes = prof.add_not_interested_papers(parsed)
    added = [e.entry_id for e in changes.added]
    resolved = prof.slug
    new_hash = _content_hash(store, resolved)
    if added or changes.moved or changes.evicted:
        _record(service, caller, prof, NOT_INTERESTED_PAPERS_ROLE, added, new_hash)
        service.invalidate(resolved)
    return NotInterestedAddResult(
        slug=resolved,
        rid=getattr(prof, "rid", None),
        added=added,
        already_listed=[e.entry_id for e, why in changes.skipped if why == "already_listed"],
        already_authored=[e.entry_id for e, why in changes.skipped if why == "already_authored"],
        was_seed=changes.moved,
        evicted=changes.evicted,
        content_hash=new_hash,
    )


def remove_not_interested_paper(
    service: Service, caller: Caller, ref: str, entry_id: str
) -> EditResult:
    """Remove one not-interested paper by ``entry_id``. ``NotFound`` when it is not listed."""
    store = service.store
    prof = _load_for_edit(service, caller, ref)
    if not any(e.entry_id == entry_id for e in prof.not_interested_papers):
        raise NotFound(f"no not-interested paper {entry_id!r} in this profile")
    _write_scope(service, caller, prof, NOT_INTERESTED_PAPERS_ROLE, {"entry_id": entry_id})
    prof.remove_not_interested_paper(entry_id)
    resolved = prof.slug
    new_hash = _content_hash(store, resolved)
    _record(service, caller, prof, NOT_INTERESTED_PAPERS_ROLE, [entry_id], new_hash)
    service.invalidate(resolved)
    return EditResult(
        slug=resolved,
        rid=getattr(prof, "rid", None),
        updated=[entry_id],
        content_hash=new_hash,
    )


# ---------------------------------------------------------------------------
# Private documents
#
# Summaries of the person's own unpublished work. Their own part
# (``private_documents``), ``private`` by role default. An error, a log line or
# an audit row names a document by its ``doc_id`` only, never by its title.
# ---------------------------------------------------------------------------

#: Where the private documents live, and the manifest role whose tier governs them.
PRIVATE_DOCUMENTS_ROLE = "private_documents"


def private_document_row(doc: PrivateDocumentRecord, *, with_text: bool = False) -> dict:
    """One private document as a flat JSON dict; ``with_text`` adds its ``summary``."""
    row = {
        "doc_id": doc.doc_id,
        "title": doc.name,
        "kind": doc.kind,
        "added_via": doc.added_via,
        "added_at": doc.added_at.isoformat() if doc.added_at else None,
    }
    return {**row, "summary": doc.abstract} if with_text else row


def _readable_private_documents(
    service: Service, caller: Caller, ref: str
) -> list[PrivateDocumentRecord]:
    prof, viewer = service.load_visible(caller, ref)
    explain = explain_tiers(prof.metadata)
    if not artifact_visible(
        explain, prof.metadata, PRIVATE_DOCUMENTS_URL, PRIVATE_DOCUMENTS_ROLE, viewer
    ):
        raise profile_missing(ref)
    return prof.private_documents


def list_private_documents(service: Service, caller: Caller, ref: str) -> list[dict]:
    """This profile's private documents, without their text.

    Gated exactly like :func:`list_seed_papers`, on the effective tier of
    ``sources/private_documents.jsonld``.
    """
    return [private_document_row(d) for d in _readable_private_documents(service, caller, ref)]


def get_private_document(service: Service, caller: Caller, ref: str, doc_id: str) -> dict:
    """One private document with its ``summary``, gated like :func:`list_private_documents`."""
    for doc in _readable_private_documents(service, caller, ref):
        if doc.doc_id == doc_id:
            return private_document_row(doc, with_text=True)
    raise NotFound(f"no private document {doc_id!r} in this profile")


def _private_document_problem(error: dict, text: str) -> str:
    """One validation error as a sentence about the field the caller filled in."""
    field = str((error.get("loc") or ("",))[0])
    if field in ("name", "title"):
        return f"title: give one, at most {PRIVATE_DOCUMENT_TITLE_MAX} characters"
    if field == "abstract" and error.get("type") == "value_error":
        return f"summary: {error['msg'].removeprefix('Value error, ')}"
    if field == "abstract":
        return (
            f"summary: write {PRIVATE_DOCUMENT_TEXT_MIN} to {PRIVATE_DOCUMENT_TEXT_MAX} "
            f"characters (this one has {len(text.strip())})"
        )
    return f"{field}: {error.get('msg')}"


def add_private_document(
    service: Service,
    caller: Caller,
    ref: str,
    *,
    title: str,
    text: str,
    kind: PrivateDocumentKind = "other",
    added_via: PrivateDocumentAddedVia,
) -> PrivateDocAddResult:
    """Add one private document, held as the summary ``text``. The server picks its id.

    A bad title or summary is ``Invalid``, with a sentence per field and never
    the text itself; a full list is a ``Conflict``. Gated like every edit, with
    the ``private_documents`` write scope.
    """
    from pydantic import ValidationError

    store = service.store
    prof = _load_for_edit(service, caller, ref)
    try:
        rec = PrivateDocumentRecord(
            doc_id=new_private_doc_id(), name=title, abstract=text, kind=kind, added_via=added_via
        )
    except ValidationError as e:
        problems = [
            _private_document_problem(err, text if isinstance(text, str) else "")
            for err in e.errors(include_input=False, include_url=False)
        ]
        raise Invalid("; ".join(problems)) from e
    _write_scope(service, caller, prof, PRIVATE_DOCUMENTS_ROLE, {"count": 1})
    added, _reason = prof.add_private_document(rec)
    if not added:
        full = f"the list is full ({PRIVATE_DOCUMENTS_MAX} documents)"
        raise Conflict(full, detail=full)
    resolved = prof.slug
    new_hash = _content_hash(store, resolved)
    _record(service, caller, prof, PRIVATE_DOCUMENTS_ROLE, [rec.doc_id], new_hash)
    service.invalidate(resolved)
    return PrivateDocAddResult(
        slug=resolved, rid=getattr(prof, "rid", None), doc_id=rec.doc_id, content_hash=new_hash
    )


def remove_private_document(service: Service, caller: Caller, ref: str, doc_id: str) -> EditResult:
    """Remove one private document by ``doc_id``. ``NotFound`` when there is none."""
    store = service.store
    prof = _load_for_edit(service, caller, ref)
    if not any(d.doc_id == doc_id for d in prof.private_documents):
        raise NotFound(f"no private document {doc_id!r} in this profile")
    _write_scope(service, caller, prof, PRIVATE_DOCUMENTS_ROLE, {"doc_id": doc_id})
    prof.remove_private_document(doc_id)
    resolved = prof.slug
    new_hash = _content_hash(store, resolved)
    _record(service, caller, prof, PRIVATE_DOCUMENTS_ROLE, [doc_id], new_hash)
    service.invalidate(resolved)
    return EditResult(
        slug=resolved,
        rid=getattr(prof, "rid", None),
        updated=[doc_id],
        content_hash=new_hash,
    )


def set_visibility(
    service: Service,
    caller: Caller,
    ref: str,
    *,
    profile_visibility=None,
    artifacts: Optional[list[dict]] = None,
    sections: Optional[list[dict]] = None,
    base_hash: Optional[str] = None,
) -> EditResult:
    """Set the profile-level default tier and/or per-artifact and per-section tiers."""
    store = service.store
    prof = _load_for_edit(service, caller, ref)
    artifacts = list(artifacts or [])
    sections = list(sections or [])
    _check_base_hash(store, prof.slug, base_hash)
    _write_scope(
        service,
        caller,
        prof,
        "visibility",
        {
            "slug": ref,
            "profile_visibility": profile_visibility,
            "artifacts": artifacts,
            "sections": sections,
        },
    )
    try:
        _doc, changed = prof.edit.set_visibility(
            profile_visibility=profile_visibility,
            artifacts=artifacts or None,
            sections=sections or None,
        )
    except EditError as e:
        raise Invalid(str(e)) from e
    resolved = prof.slug
    new_hash = _content_hash(store, resolved)
    _record(service, caller, prof, "visibility", [], new_hash)
    service.invalidate(resolved)
    updated = []
    if profile_visibility is not None:
        updated.append("visibility")
    if artifacts:
        updated.append("artifacts")
    if sections:
        updated.append("sections")
    return EditResult(
        slug=resolved,
        rid=getattr(prof, "rid", None),
        updated=updated,
        artifacts_changed=changed,
        content_hash=new_hash,
    )


def get_visibility(service: Service, caller: Caller, ref: str) -> VisibilityReport:
    """What is published, to whom, and why: the read side of :func:`set_visibility`.

    Owner tooling: the edit gate with ``read_ok`` (a caller who may read the
    profile whole is admitted too). Every row is a projection of
    ``privacy.explain_tiers`` and ``privacy.tier_allows``.
    """
    prof = _load_for_edit(service, caller, ref, read_ok=True)
    resolved = prof.slug
    explain = explain_tiers(prof.metadata)
    floor = service.floor(caller, prof, ref)

    viewers: dict[str, ViewerTier] = {"anonymous": "public", "lab": "limited", "you": "private"}
    counts = dict.fromkeys(viewers, 0)
    artifacts: list[ArtifactTier] = []
    for entry in explain.values():
        floored = _is_hard_floor(entry.content_url)
        visible_to = []
        for label, tier in viewers.items():
            if not floored and tier_allows(tier, entry.effective):
                visible_to.append(label)
                counts[label] += 1
        artifacts.append(
            ArtifactTier(
                content_url=entry.content_url,
                role=entry.role,
                name=entry.name,
                paper_id=entry.paper_id,
                declared=entry.declared,
                effective=entry.effective,
                raised_by=list(entry.raised_by),
                visible_to=visible_to,
            )
        )
    artifacts.sort(key=lambda a: a.content_url)

    # One row per inline section, in SECTION_FIELDS order, with the declared
    # and the governing tier. ``soul`` governs no inline field: it reaches
    # personality/SOUL.md through the manifest, so its ``declared`` folds in
    # the soul artifact's own declared tier.
    section_effective = section_tiers(prof.metadata)
    declared_map = {x.section: x.visibility for x in prof.metadata.section_visibility}
    soul_declared = [e.declared for e in explain.values() if e.role == "soul"]
    sections: list[SectionTierReport] = []
    for section in SECTION_FIELDS:
        declared = declared_map.get(section, "public")
        if section == "soul":
            declared = most_restrictive(declared, *soul_declared)
        effective = section_effective[section]
        sections.append(
            SectionTierReport(
                section=section,
                declared=declared,
                effective=effective,
                visible_to=[
                    label for label, tier in viewers.items() if tier_allows(tier, effective)
                ],
            )
        )

    return VisibilityReport(
        slug=resolved,
        rid=getattr(prof, "rid", None),
        profile_visibility=prof.metadata.visibility,
        profile_floor=floor.tier,
        profile_floor_reason=floor.reason if floor.tier else None,
        artifacts=artifacts,
        sections=sections,
        counts=counts,
    )


__all__ = [
    "NOT_INTERESTED_PAPERS_ROLE",
    "PRIVATE_DOCUMENTS_ROLE",
    "Service",
    "etag_for",
    "add_not_interested_papers",
    "add_private_document",
    "add_seed_papers",
    "add_work",
    "edit_metadata",
    "edit_work",
    "find_paper_passages",
    "find_profile_passages",
    "get_artifact",
    "get_document",
    "get_paper",
    "get_profile",
    "get_summaries",
    "get_visibility",
    "list_files",
    "list_not_interested_papers",
    "list_papers",
    "list_private_documents",
    "list_profiles",
    "list_seed_papers",
    "not_interested_paper_row",
    "private_document_row",
    "profile_missing",
    "read_paper_text",
    "read_profile_text",
    "remove_not_interested_paper",
    "remove_private_document",
    "remove_seed_paper",
    "remove_work",
    "require_edit",
    "seed_paper_row",
    "set_visibility",
    "split_ids",
    "works_visible",
]
