"""The store contract (:class:`ProfileStore`, :class:`VectorStore`) and the
value and error types that cross it."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, Protocol, runtime_checkable

from ..errors import ProfileError, ProfileWriteError
from ..profile import ResearcherProfile
from ..profile.folder import ProfileFolder
from ..profile.write_unit import WriteHook
from ..schema import ProfilePath

if TYPE_CHECKING:  # pragma: no cover
    import numpy as np

    from ..analytics.centroids import CentroidManager
    from ..analytics.indexes import IndexFleetManager
    from ..analytics.match import MatchManager
    from ..embeddings.protocol import VectorIndex
    from ..schema import GrantRecord, PaperRecord, ProfileDocument


class ProfileNotFoundError(ProfileError, KeyError):
    """No profile in the store answers to a given ref (a slug, a rid, or a record key).

    Both a ``ProfileError`` and a ``KeyError``, so callers can catch it either
    way.
    """

    def __str__(self) -> str:
        # ``KeyError.__str__`` reprs its argument, so a message would arrive
        # wrapped in quotes. These carry a sentence, not a key.
        return str(self.args[0]) if self.args else ""


class RetiredRidError(ProfileWriteError):
    """A write targets a rid a merge retired, or a slug a rename or merge retired.

    A retired rid or slug keeps resolving to its successor through an alias,
    so reusing it would silently hijack (or resurrect) that identity. A store
    that keeps aliases refuses such a write with this error. It is a
    ``ProfileWriteError`` so routes map it to 409. ``successor_rid`` is who
    the record the alias now leads to is about.
    """

    def __init__(
        self,
        ref: str,
        successor_rid: str,
        *,
        rid: Optional[str] = None,
        slug: Optional[str] = None,
        message: Optional[str] = None,
    ):
        self.rid = rid
        self.slug = slug
        self.successor_rid = successor_rid
        self.message = message or (
            f"{ref!r} was retired by a merge into {successor_rid!r}; "
            "a retired rid or slug cannot be reused"
        )
        super().__init__(ref, self.message)

    def __str__(self) -> str:
        return self.message


class UploadError(ValueError):
    """A staged profile directory is malformed, unsafe, or does not load.

    Defined here, not in ``api.upload``, so backends need not import the HTTP
    layer to raise it.
    """


def load_staged(folder: ProfileFolder) -> ResearcherProfile:
    """A staged folder as a profile; an :class:`UploadError` when it does not load.

    Reads the document and the lists nothing else in a commit reads (interest
    papers, not-interested papers, private documents): a bad one would go live
    and then fail every later read or edit of it.
    """
    try:
        staged = ResearcherProfile.from_files(folder.root)
        for part in ("metadata", "seed_papers", "not_interested_papers", "private_documents"):
            getattr(staged, part)
    except (OSError, ValueError, ProfileError) as e:
        raise UploadError(f"staged profile failed to load: {e}") from e
    return staged


class DuplicateIdentityError(ValueError):
    """Two profiles in one directory store claim the same ``rid``.

    Only the filesystem backend raises it: a directory corpus holds one record
    per person. A SQL store refuses the second record at write time instead,
    and a site's ``by-rid.json`` cannot hold two entries under one key.
    """


@dataclass(frozen=True)
class ProfileRef:
    """One record about a person, as :meth:`ProfileStore.profiles_about` lists it."""

    #: The store's record key, opaque to callers, or ``None`` on a backend
    #: that has none (a directory).
    profile_id: int | None
    #: Who the record is about.
    rid: str
    #: Its display handle; ``store.get(slug)`` loads it.
    slug: str

    @property
    def ref(self) -> "int | str":
        """What to pass to ``store.get``: the record key when there is one."""
        return self.profile_id if self.profile_id is not None else self.slug


@dataclass(frozen=True)
class ListRow:
    """One profile as a listing reads it: never its document or its child rows.

    Identity and display fields, plus the list columns a store keeps correct
    on every write: corpus counts, the two document facts behind ``clinical``
    and the effective tiers a summary projects through (``list_tiers``; see
    :func:`researcher_profiles.profile.payloads.list_facts`). The fields are
    the column list: a SQL store selects exactly these ``rp_profiles``
    columns, so a field added here is a column every backend must provide.
    """

    #: The store's record key, or ``None`` on a backend that has none.
    profile_id: int | None
    rid: str
    slug: str
    name: str
    level: str
    affiliation: str | None
    field: str | None
    #: The profile-level default tier the document declares.
    visibility: str
    content_hash: str
    date_modified: str | None
    paper_count: int
    summary_count: int
    fulltext_count: int
    contaminated_count: int
    has_therapeutic_areas: bool
    has_site_capabilities: bool
    #: ``{background, clinical, site_capabilities, trials}`` -> effective
    #: tier. A missing tier reads as ``private``; ``trials`` is ``None`` when
    #: the profile has no ``trials`` part.
    list_tiers: Mapping[str, str | None]
    #: A SQL store's ``rp_profiles.content_token``; a directory store's hash
    #: of ``content_hash`` and each manifest file's size and modification time.
    content_token: str = ""

    @property
    def key(self) -> "int | str":
        """What a host's ``list_access`` answer is keyed by: the record key, else the slug."""
        return self.profile_id if self.profile_id is not None else self.slug

    @classmethod
    def from_profile(cls, prof: Any, *, gate_only: bool = False) -> "ListRow":
        """The row a loaded profile amounts to.

        ``gate_only`` reads only what the profile gate and a host's
        ``list_access`` read (identity and ``visibility``; everything else is
        empty), so gating many already loaded profiles reads no child rows
        and accepts any object that answers for its own ``visibility``. Such
        a row is for ``Service.visible_many``, never for a summary.
        """
        from ..profile.payloads import list_facts, profile_counts

        md = prof.metadata
        if gate_only:
            return cls(
                profile_id=getattr(prof, "profile_id", None),
                rid=getattr(md, "rid", None) or "",
                slug=prof.slug,
                name=getattr(md, "name", None) or "",
                level="",
                affiliation=None,
                field=None,
                visibility=str(md.visibility),
                content_hash="",
                date_modified=None,
                **dict.fromkeys(COUNT_FIELDS, 0),
                has_therapeutic_areas=False,
                has_site_capabilities=False,
                list_tiers={},
            )
        content_hash = prof.content_hash()
        return cls(
            profile_id=getattr(prof, "profile_id", None),
            rid=md.rid,
            slug=prof.slug,
            name=md.name,
            level=str(md.level),
            affiliation=md.affiliation,
            field=md.field,
            visibility=str(md.visibility),
            content_hash=content_hash,
            date_modified=md.date_modified,
            **profile_counts(prof),
            **list_facts(md),
            content_token=_content_token(prof, content_hash) or "",
        )


def _content_token(prof: Any, content_hash: str) -> str | None:
    """A directory profile's content version: ``content_hash`` plus each manifest
    file's size and modification time. ``None`` for a profile with no directory."""
    import hashlib

    root = getattr(prof.storage, "directory", None)
    if root is None:
        return None
    folder = ProfileFolder(root)
    h = hashlib.sha256(content_hash.encode("utf-8"))
    for part in sorted(prof.manifest(), key=lambda p: p.content_url):
        st = folder.stat(part.content_url)
        stamp = "-" if st is None else f"{st.st_size}:{st.st_mtime_ns}"
        h.update(f"\0{part.content_url}\0{stamp}".encode())
    return h.hexdigest()[:20]


#: The count fields of :class:`ListRow`.
COUNT_FIELDS = ("paper_count", "summary_count", "fulltext_count", "contaminated_count")

#: Every :class:`ListRow` field, in order: the columns a listing selects.
LIST_ROW_FIELDS: tuple[str, ...] = tuple(f.name for f in fields(ListRow))


@dataclass
class IngestResult:
    """Outcome of committing one staged profile folder into a store."""

    slug: str
    rid: str | None
    name: str
    level: str
    #: Whether the store holds search vectors for the profile afterwards.
    indexed: bool
    #: Live files carried over rather than deleted, by class
    #: (``{"fulltext": 53, "index": 3}``); see ``upload.WITHHELD_CLASSES``.
    #: Filled in by ``ingest_archive``, not by ``commit_folder``.
    kept: dict[str, int] = field(default_factory=dict)
    #: Files the archive carried that the server does not store, by reason:
    #: ``fulltext`` without ``accept_fulltext``, ``local_cache`` for anything
    #: under ``.cache/``. Filled in by ``ingest_archive``.
    dropped: dict[str, int] = field(default_factory=dict)
    #: Manifest entries the server added back for kept files the incoming
    #: manifest did not list. Filled in by ``ingest_archive``; see
    #: ``upload._splice_kept_into_manifest``.
    spliced: int = 0
    #: ``{role: count}`` over the manifest held after the commit. Filled in by
    #: ``ingest_archive``.
    manifest_counts: dict[str, int] = field(default_factory=dict)
    #: Which ``upload.PushMode`` the ingest ran under, and so what happened to
    #: the live files the archive did not carry.
    mode: str = "replace"
    #: The store's record key for the record written, on a backend that has
    #: one (SQL). Opaque to callers.
    profile_id: int | None = None


@runtime_checkable
class ProfileStore(Protocol):
    """A set of profiles, whatever they are stored in.

    Every method that takes a ``ref`` takes a **slug** (a retired slug
    included where the backend keeps aliases) or a **rid** (a retired rid
    follows its alias), and, on a backend that has record keys (SQL), the
    integer key (``#<id>`` as a string). Resolution is the store's job, not
    the caller's. A rid names the one record about that person. A store that
    holds several records about one person
    (``SqlProfileStore(one_profile_per_rid=False)``) does not resolve a bare
    rid: :meth:`profiles_about` lists the records, and the host says which
    one a rid means.
    """

    # identity of the store itself

    @property
    def location(self) -> str:
        """A human-readable locator for this store. Display only.

        A directory path, a database URL. Never parse it or join to it.
        """
        ...

    @property
    def root(self) -> Optional[Path]:
        """The filesystem root when this store is a directory, else ``None``.

        The one filesystem admission. This is the whole sanctioned set of
        readers that branch on ``root``, and nothing else may:

        * ``<root>/.cache/graph.sqlite`` (the co-authorship graph), which has no
          interface yet. Read in ``api.deps``, which turns a ``None`` root into
          a 503 for graph-shaped features, or materializes a temp directory.
        * The optional write-through memos ``<root>/.cache/centroids.npz`` and
          ``<root>/.cache/topics.json``, which a store without a directory simply
          does without (``analytics.centroids``, ``analytics.match``, and
          ``analytics.roster``, which re-exposes the value as ``_Roster.root``
          for those two).
        * Staging and archiving paths that want to ``os.rename`` on the store's
          own filesystem (``api.upload``, ``api.routers.push``); each already
          has a scratch-space fallback for ``None``.
        * Invalidating those same store-wide caches after a write
          (``api.service.Service.invalidate``). They sit outside ``ArtifactStorage``, so
          nothing else can drop them; a ``None`` root means there are none.

        ``tests/test_guardrails.py`` holds the allowlist to match, so a new
        reader fails the suite until it is added here too.
        """
        ...

    # enumeration and lookup

    def list_slugs(self) -> list[str]:
        """Every profile's display handle, sorted."""
        ...

    def resolve_slug(self, ref: "str | int") -> str:
        """Map a ref to the live slug. Raises :class:`ProfileNotFoundError`."""
        ...

    def profiles_about(self, rid: str) -> list[ProfileRef]:
        """Every record about the person ``rid``, oldest first.

        A retired rid resolves through :meth:`successor_rid` first. A directory
        store returns zero or one entry (it refuses two directories with one
        rid, :class:`DuplicateIdentityError`); a published site returns what its
        listing says.
        """
        ...

    def write_lookup_index(self) -> Optional[Path]:
        """Persist ``rid <-> slug`` so shell callers resolve without importing.

        Nothing writes it implicitly. Returns ``None`` on a store with no
        directory; such a store answers through :meth:`profiles_about` instead.
        """
        ...

    def exists(self, ref: "str | int") -> bool:
        """Whether ``ref`` names a profile in this store."""
        ...

    def get(self, ref: "str | int") -> ResearcherProfile:
        """Load a profile. Raises :class:`ProfileNotFoundError`.

        The returned profile carries every hook registered through
        :meth:`add_pre_commit_hook`, so any write through it fires them.
        """
        ...

    def get_many(self, profile_ids: "Iterable[int]") -> dict[int, ResearcherProfile]:
        """The profiles among the record keys ``profile_ids``, keyed by key.

        Missing ids are absent. A backend may read them all at once (SQL does);
        the shared default calls :meth:`get` once per id.
        """
        ...

    def list_rows(
        self,
        *,
        rids: "Optional[Iterable[str]]" = None,
        profile_ids: "Optional[Iterable[int]]" = None,
    ) -> list[ListRow]:
        """Every profile as a :class:`ListRow`, ordered by slug.

        ``rids`` keeps the records about any of those people (a retired rid
        follows its successor, as :meth:`profiles_about` does); ``profile_ids``
        keeps those record keys. Both AND together. The SQL backend answers
        with one ``SELECT`` that never reads a document; the shared default
        loads each profile, which is fine for a directory corpus.
        """
        ...

    def row_for(self, ref: "str | int") -> ListRow:
        """The slim row of the record ``ref`` names (a slug, a rid, a retired
        alias, a record key or ``#<id>``), never its document. Raises
        :class:`ProfileNotFoundError`."""
        ...

    def rids_with_email(self, email: str) -> list[str]:
        """rids of every profile whose top-level document ``email`` equals ``email``.

        Ignoring case and outer whitespace, sorted. Reads stored documents only:
        never a host's overlay or lens of someone else's profile. A backend that
        cannot enumerate documents (HTTP) raises ``NotImplementedError``.
        """
        ...

    def successor_rid(self, rid: str) -> Optional[str]:
        """The live rid a retired rid now resolves to, or ``None``.

        ``None`` for a rid nothing retired, and on every backend that cannot
        merge. ``get``, ``exists``, ``resolve_slug`` and :meth:`profiles_about`
        already follow it; this says whether they had to.
        """
        ...

    def alias_slugs(self) -> set[str]:
        """Slugs of retired profiles. They stay reserved: allocate around them."""
        ...

    # mutation

    def merge_into(
        self,
        retired_ref: "str | int",
        folder: ProfileFolder,
        *,
        survivor_ref: "str | int | None",
        survivor_rid: str,
        survivor_slug: str,
        build_index: bool = True,
    ) -> IngestResult:
        """Retire one record into another in ONE write unit.

        ``survivor_ref`` names the live record that receives the staged
        content; the retired record is deleted. ``None`` is a **convert**: the
        retired record itself survives, under ``survivor_rid``. Either way the
        staged folder's rid must be ``survivor_rid``. When the rid changes,
        every other record about the retired rid moves to ``survivor_rid`` and
        an alias keeps the retired rid resolving (:meth:`successor_rid`); a
        retired slug keeps resolving to the survivor. Pre-commit hooks see
        ``ctx.kind == "merge"``, ``ctx.profile_id`` (the survivor),
        ``ctx.retired_profile_id`` (``None`` for a convert), ``ctx.retired_rid``
        (``None`` when the rid did not change) and ``ctx.retired_slug``, so a
        host can re-key its own rows in the same transaction. Only SQL
        implements it; the others raise ``NotImplementedError``. Raises
        :class:`RetiredRidError` when ``survivor_rid`` is itself retired.
        """
        ...

    def create(self, document: "ProfileDocument", *, slug: str) -> ResearcherProfile:
        """Create a new profile from a validated document. Returns it.

        Runs in one write unit of kind ``"create"``, so a pre-commit hook can
        write a host's own rows about the new record (an ownership row, an
        audit row) in the same transaction, with no orphan window.

        Raises ``ProfileWriteError`` if ``slug`` is taken, or if the rid
        already has a record on a store that holds one record per person, and
        :class:`RetiredRidError` for a retired rid or slug.
        """
        ...

    def create_bundle(
        self,
        document: "ProfileDocument",
        *,
        slug: str,
        expertise: Optional[str] = None,
        soul: Optional[str] = None,
        artifacts: Optional[dict[str, str]] = None,
        papers: Optional[list["PaperRecord"]] = None,
        grants: Optional[list["GrantRecord"]] = None,
    ) -> ResearcherProfile:
        """Create a profile and all of its authored artifacts in one write unit.

        The document, persona documents, every artifact, the publication list
        and grants, the hook-written host rows and the derived digest land
        together, so no half-built profile is ever readable.

        ``artifacts`` maps a manifest ``contentUrl`` to its text body; each key
        must appear in the document's ``hasPart`` or ``subjectOf``. ``papers``
        and ``grants`` are saved as :meth:`ResearcherProfile.save_papers` and
        :meth:`ResearcherProfile.save_grants` would.

        Whether the unit is genuinely atomic is the backend's to say
        (``WriteContext.atomic``): SQL commits or rolls back, the filesystem
        cleans up after itself instead.

        Raises as :meth:`create` does.
        """
        ...

    def put_document(self, slug: str, document: "ProfileDocument") -> "ResearcherProfile":
        """Create-or-replace a profile's canonical profile.jsonld.

        Runs in one write unit (kind ``"create"`` if new, ``"edit"`` if it
        exists), so hooks fire and ``dateModified`` is stamped. Derived
        artifacts (``sources/``, ``.cache/``) are left untouched: this writes
        the document, not the bundle. A replace refuses a document with another
        rid. Where slugs have aliases (SQL), a former slug replaces the record it
        leads to when that record is about the document's rid.

        Returns the profile. Raises :class:`RetiredRidError` for a retired rid
        or slug.
        """
        ...

    def delete(self, ref: "str | int") -> str:
        """Remove a profile and everything belonging to it. Returns its rid."""
        ...

    def commit_folder(
        self, slug: str, folder: ProfileFolder, *, build_index: bool = False
    ) -> IngestResult:
        """Make a fully-staged profile folder live in this store.

        ``folder`` is a complete profile (``profile.jsonld`` at its root): the
        interchange format, not the storage format. The profile is the files
        the folder holds; a manifest entry with no file has no content. "Live"
        is an atomic rename for the filesystem, a transaction for SQL. A replace (the
        slug is live) keeps the record and its record key, and refuses a
        staged rid that differs.
        Where slugs have aliases (SQL), a former slug is a replace of the
        record it leads to when that record is about the staged rid; the
        record keeps its live slug, which the result names.

        A ``.cache/embeddings.sqlite`` in the folder is deleted, never opened:
        a store opens only an index it built. ``build_index`` asks it to build
        one now from the files, private text included, best effort; it embeds
        only the text the flat form under ``embeddings/`` leaves out, or all of
        it when another encoder made that form. Without it, search runs over
        the flat form, which is public text only.

        Raises :class:`UploadError` if the staged folder does not load, and
        :class:`RetiredRidError` for a retired rid or slug.
        """
        ...

    def export_folder(self, ref: str, dest: Path) -> ProfileFolder:
        """Write a profile into the directory ``dest`` and return it as a folder.

        The inverse of :meth:`commit_folder`.
        """
        ...

    def refresh_vectors(self, ref: "str | int") -> bool:
        """Rebuild one profile's search vectors from its text, private text included.

        Best effort, and never raises: ``False`` when there is no embedding
        stack or the build fails, and then the old vectors keep serving. It
        embeds text, so it can take a minute for a large profile.
        """
        ...

    # bytes

    def document_bytes(self, ref: str) -> bytes:
        """The canonical ``profile.jsonld`` bytes, exactly as persisted.

        Served byte for byte, so the ``conformsTo`` claim holds for the file a
        crawler retrieves.
        """
        ...

    def artifact_bytes(self, ref: str, content_url: ProfilePath) -> bytes:
        """One manifest artifact's bytes, addressed by its ``contentUrl``.

        Raises :class:`ProfileNotFoundError` when the profile or the artifact is
        absent. Applies no privacy policy; the caller must.
        """
        ...

    def content_hash(self, ref: str) -> str:
        """``"sha256:<hex>"`` over the canonical document, the SOUL text and the
        expertise narrative.

        Refreshed inside the write unit before the pre-commit hooks run, so a
        hook sees post-write content. Identical across backends; see
        :func:`researcher_profiles.store.db.content_hash_for`.
        """
        ...

    # hooks

    def add_pre_commit_hook(self, hook: WriteHook) -> None:
        """Register a callable to run inside every write, before commit.

        Registered on the store, not an HTTP app, so writes that bypass the
        routes still fire it. On a SQL store an upload is a write too
        (``put``, ``commit_folder``, ``import_directory``): the hooks run
        after its rows are written, with kind ``import``. A filesystem store
        swaps an uploaded directory in without running hooks. Applies to
        profiles already handed out too, so order relative to a first
        :meth:`get` does not matter.
        """
        ...

    def add_post_commit_hook(self, hook: WriteHook) -> None:
        """Register a callable to run after a write commits successfully.

        Same reach as :meth:`add_pre_commit_hook`, but it cannot abort the
        write, which already landed. For fire-and-forget notifications.
        """
        ...

    def evict(self, ref: str) -> None:
        """Drop any cached view of ``ref`` so the next :meth:`get` reloads.

        A no-op on a store that does not cache. Cache invalidation only;
        dependent state belongs in a pre-commit hook.
        """
        ...


@runtime_checkable
class VectorStore(ProfileStore, Protocol):
    """A store that can also hand out a profile's vectors.

    A capability, not part of :class:`ProfileStore`, for two reasons:

    1. Not every backend has vectors to give; such a backend should fail a
       capability check rather than raise on half its contract.
    2. The base contract must stay numpy-free (a guardrail asserts it), which
       is also why the array types are under ``TYPE_CHECKING``.

    Check for it with
    :func:`researcher_profiles.store._analytics.require_vector_store`, a
    ``hasattr`` sweep over the five vector methods, not ``isinstance``: an
    ``isinstance`` would evaluate the analytics accessors below.

    The accessors come from
    :class:`researcher_profiles.store._analytics._AnalyticsAccessors` and build
    their managers lazily to keep imports numpy-free.
    """

    @property
    def backend_spec(self) -> str | None:
        """The embedding model this store's vectors came out of, or ``None``.

        ``None`` when the store holds no vectors, or none of them records a
        backend.
        """
        ...

    def has_vector_index(self, ref: str) -> bool:
        """Whether ``ref`` has vectors this store can serve.

        Cheap by contract (it is called for every profile in the store): it
        must not fetch or parse a blob.
        """
        ...

    def vector_index(self, ref: str) -> "VectorIndex":
        """One profile's chunk-level index.

        Raises :class:`~researcher_profiles.embeddings.IndexNotBuiltError` when
        the profile has no vectors, and :class:`ProfileNotFoundError` when it
        does not exist.
        """
        ...

    def centroid(self, ref: str) -> "np.ndarray":
        """One profile's L2-normalized centroid vector.

        Separate from :meth:`vector_index` because a store may hold it without
        the chunks (a published site's ``collection/embeddings/<backend>.bin``).
        """
        ...

    def centroids_matrix(self) -> "tuple[list[str], np.ndarray] | None":
        """``(slugs, matrix)`` when the store holds a precomputed centroid matrix.

        ``None`` when it does not, and the caller stacks per-profile centroids
        instead. Rows are L2-normalized and parallel to ``slugs``; the slugs are
        the store's, which need not be every slug the caller knows about (a
        profile with no vectors has no row), so the caller aligns by name.
        """
        ...

    # analytics accessors

    @property
    def centroids(self) -> "CentroidManager":
        """``store.centroids``: the centroid matrix, its cache, the query backend."""
        ...

    @property
    def match(self) -> "MatchManager":
        """``store.match``: ranking, MMR diversification, topics, clustering."""
        ...

    @property
    def indexes(self) -> "IndexFleetManager":
        """``store.indexes``: building and reporting on every profile's index.

        Every method opens a profile's ``.cache/`` on disk, so on SQL or HTTP
        each raises :class:`~researcher_profiles.errors.CapabilityUnavailableError`.
        """
        ...
