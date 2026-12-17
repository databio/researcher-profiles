"""The servable form of a profile's embeddings: the private sqlite index projected to portable files for one audience.

``.cache/embeddings.sqlite`` is a build-local index at tier ``private``; it
never leaves the machine. The servable form lives in the profile as public
artifacts (see ``docs/rp-spec/embeddings.md``)::

    embeddings/
      index.json               # one-model index: dims, count, sha256, row manifest
      <backend>.bin            # raw little-endian float32, row-major, headerless
      <backend>.chunks.json    # one metadata entry per row, blob order, no text

The exporter drops every row whose effective tier exceeds the audience's.
Embeddings are partially invertible, so a row built from a ``private`` source
(a grant, a CV, a scraped web page) must not appear in a public ``.bin``
(spec section 6).
"""

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from ..build_state import BuildState
from ..privacy import ViewerTier, chunk_source_tiers, tier_allows
from ..profile.folder import ProfileFolder
from ..schema import FLAT_INDEX_URL, ProfileDocument, ProfilePath
from ..schema.jsonld import canonical_dumps
from ..schema.manifest import flat_index_paths
from ..utils.clock import now_iso
from ..utils.const import EMBEDDING_PROBE_TEXT
from ..utils.paths import cache_dir

if TYPE_CHECKING:  # pragma: no cover
    from .backends import EmbeddingBackend
from ._sqlite import connect_vec, ensure_schema, read_index_meta, serialize_vec, write_index_meta
from .backends import encoder_for, same_space
from .chunking import RANK_ONLY_SOURCE_TYPES
from .profile_vec import blend_centroid

logger = logging.getLogger(__name__)

# Little-endian float32: the one and only on-wire element type (spec section 4).
_F32_LE = np.dtype("<f4")


# ---------------------------------------------------------------------------
# Result / hit dataclasses
# ---------------------------------------------------------------------------


@dataclass
class FlatExportResult:
    """Outcome of :func:`write_flat_export`, for logging and tests."""

    count: int
    dim: int
    backend_spec: str
    sha256: str
    dropped: int
    index_path: Path
    blob_path: Path
    chunks_path: Path
    #: L2-normalized mean of the rows written, computed as
    #: :meth:`FlatEmbeddingIndex.centroid` would from these files: the
    #: profile's vector at this export's tier, never one that saw a dropped row.
    centroid: np.ndarray
    #: The ``probe`` written into ``index.json``.
    probe: dict[str, Any]


@dataclass
class FlatHit:
    """One search result from :class:`FlatEmbeddingIndex`.

    Carries no text: a consumer resolves display text by fetching the source
    document named by ``(source_type, source_id)`` through the profile manifest
    (spec section 5).
    """

    source_type: str
    source_id: str
    chunk_index: int
    section: str | None
    cosine: float
    score: float


# ---------------------------------------------------------------------------
# Backend filename sanitization
# ---------------------------------------------------------------------------


def slugify_backend(backend_spec: str) -> str:
    """A filesystem/URL-safe slug of a backend name.

    A raw model name like ``st:all-MiniLM-L6-v2`` contains a colon, so it cannot
    be a filename directly. Lowercase and map ``:`` and ``/`` to ``-``. The real
    filename is always recorded in ``index.json``'s ``file`` field; consumers
    resolve by that field, never by reconstructing this slug (spec section 5).
    """
    slug = backend_spec.lower()
    for ch in (":", "/", "\\", " "):
        slug = slug.replace(ch, "-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-")


# ---------------------------------------------------------------------------
# sqlite reading + privacy filtering
# ---------------------------------------------------------------------------


def _load_profile_document(profile_dir: Path) -> ProfileDocument | None:
    """Parse ``profile.jsonld`` for tier resolution; ``None`` if unavailable.

    With ``None`` the profile default is treated as ``public`` and only the
    role defaults filter.
    """
    path = profile_dir / "profile.jsonld"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return ProfileDocument.model_validate(data)
    except (OSError, ValueError):
        return None


def _read_rows(db_path: Path) -> tuple[list[tuple], int, str]:
    """Return ``(rows, dim, backend_spec)`` from the sqlite index.

    Each row is ``(source_type, source_id, chunk_index, section, char_count,
    embedding_blob)`` in the stable blob order ``source_type, source_id,
    chunk_index``.

    A corrupt or non-database file (e.g. a placeholder) yields
    ``([], 0, "")`` rather than raising, so a render over a junk index
    produces no flat form instead of aborting.
    """
    try:
        conn = connect_vec(db_path)
    except sqlite3.Error:
        return [], 0, ""
    try:
        meta = read_index_meta(conn)
        backend_spec = meta.get("backend_name", "")
        dim = int(meta.get("embedding_dim", "0") or 0)
        rows = conn.execute(
            "SELECT c.source_type, c.source_id, c.chunk_index, c.section, "
            "c.char_count, v.embedding "
            "FROM chunks c JOIN chunk_vec v ON c.id = v.id "
            "ORDER BY c.source_type, c.source_id, c.chunk_index"
        ).fetchall()
    except sqlite3.Error:
        return [], 0, ""
    finally:
        conn.close()
    return rows, dim, backend_spec


def _servable_rows(
    rows: list[tuple],
    profile_document: ProfileDocument | None,
    build_state: BuildState,
    viewer: ViewerTier = "public",
) -> list[tuple]:
    """Filter sqlite rows to those ``viewer`` may receive, in blob order.

    Two independent gates: the row's effective tier, and contamination
    (contaminated papers' summary and abstract rows are never published,
    whatever their tier).
    """
    tiers = chunk_source_tiers(profile_document, [(r[0], r[1]) for r in rows])
    kept: list[tuple] = []
    for r in rows:
        if not tier_allows(viewer, tiers[(r[0], r[1])]):
            continue
        source_type, source_id = r[0], r[1]
        if source_type in ("paper_summary", "paper_abstract") and build_state.is_contaminated(
            source_id
        ):
            continue
        kept.append(r)
    return kept


def public_chunk_keys(
    profile_dir: str | Path, *, profile_document: ProfileDocument | None = None
) -> list[tuple[str, str, int]]:
    """The ``(source_type, source_id, chunk_index)`` of rows the export keeps.

    Empty when there is no sqlite index.
    """
    profile_dir = Path(profile_dir)
    db_path = cache_dir(profile_dir) / "embeddings.sqlite"
    if not db_path.is_file():
        return []
    rows, _dim, _backend = _read_rows(db_path)
    if profile_document is None:
        profile_document = _load_profile_document(profile_dir)
    kept = _servable_rows(rows, profile_document, BuildState.load(profile_dir))
    return [(r[0], r[1], r[2]) for r in kept]


# ---------------------------------------------------------------------------
# The exporter
# ---------------------------------------------------------------------------


def _remove_flat_files(embeddings_dir: Path) -> None:
    """Delete any prior flat form so an all-private profile stops advertising it."""
    if not embeddings_dir.is_dir():
        return
    for name in ("index.json",):
        (embeddings_dir / name).unlink(missing_ok=True)
    for f in embeddings_dir.glob("*.bin"):
        f.unlink(missing_ok=True)
    for f in embeddings_dir.glob("*.chunks.json"):
        f.unlink(missing_ok=True)


def write_flat_export(
    profile_dir: str | Path,
    *,
    profile_document: ProfileDocument | None = None,
    backend: "EmbeddingBackend | None" = None,
    viewer: ViewerTier = "public",
    out_dir: str | Path | None = None,
) -> FlatExportResult | None:
    """Write the flat form for ``viewer`` from ``.cache/embeddings.sqlite``.

    ``out_dir`` defaults to the profile's own ``embeddings/``, which is always
    the ``public`` copy. Returns ``None`` when there is no sqlite index, no
    backend metadata, or no row survives filtering (then any stale flat form in
    ``out_dir`` is removed).
    """
    profile_dir = Path(profile_dir)
    db_path = cache_dir(profile_dir) / "embeddings.sqlite"
    embeddings_dir = Path(out_dir) if out_dir is not None else profile_dir / "embeddings"
    if not db_path.is_file():
        return None

    rows, dim, backend_spec = _read_rows(db_path)
    if not backend_spec or dim <= 0:
        return None

    try:
        conn = connect_vec(db_path)
        meta = read_index_meta(conn)
        conn.close()
    except sqlite3.Error:
        meta = {}
    probe_text = meta.get("probe_text")
    probe_vector_raw = meta.get("probe_vector")
    if probe_text and probe_vector_raw:
        probe_vector = json.loads(probe_vector_raw)
    elif backend is not None:
        probe_text = EMBEDDING_PROBE_TEXT
        probe_vector = [float(v) for v in backend.embed([probe_text])[0]]
        try:
            conn = connect_vec(db_path)
            write_index_meta(
                conn, {"probe_text": probe_text, "probe_vector": json.dumps(probe_vector)}
            )
            conn.close()
        except sqlite3.Error:
            # The probe is already computed and goes into index.json regardless;
            # failing to cache it back only costs the next export an embed call.
            logger.debug("could not cache the probe vector in %s", db_path, exc_info=True)
    else:
        raise RuntimeError(
            "embeddings/index.json cannot be written without a probe; "
            "rebuild the index (rp index --force) or pass backend="
        )

    if profile_document is None:
        profile_document = _load_profile_document(profile_dir)

    kept = _servable_rows(rows, profile_document, BuildState.load(profile_dir), viewer)
    dropped = len(rows) - len(kept)

    if not kept:
        _remove_flat_files(embeddings_dir)
        return None

    mat = np.zeros((len(kept), dim), dtype=_F32_LE)
    for i, r in enumerate(kept):
        vec = np.frombuffer(r[5], dtype=_F32_LE)
        if vec.shape[0] != dim:
            raise ValueError(f"row {i} vector has {vec.shape[0]} floats, expected dim={dim}")
        mat[i] = vec
    blob = mat.tobytes()
    assert len(blob) == len(kept) * dim * 4, (
        f"blob length {len(blob)} != count*dim*4 ({len(kept) * dim * 4})"
    )
    sha256 = hashlib.sha256(blob).hexdigest()

    slug = slugify_backend(backend_spec)
    blob_name = f"{slug}.bin"
    chunks_name = f"{slug}.chunks.json"

    index = {
        "backend_spec": backend_spec,
        "file": blob_name,
        "dtype": "float32",
        "byte_order": "little",
        "dim": dim,
        "count": len(kept),
        "layout": "row_major",
        "normalized": False,  # per-profile chunk vectors are stored as embedded
        "metric": "cosine",
        "row_key": "chunk_index",
        "rows": list(range(len(kept))),
        "sha256": sha256,
        "probe": {"text": probe_text, "vector": probe_vector},
    }
    chunks_meta: list[dict[str, Any]] = [
        {
            "source_type": r[0],
            "source_id": r[1],
            "chunk_index": r[2],
            "section": r[3],
            "char_count": r[4],
        }
        for r in kept
    ]

    embeddings_dir.mkdir(parents=True, exist_ok=True)
    # Overwrite any stale slug files first (a backend change renames the blob).
    _remove_flat_files(embeddings_dir)
    blob_path = embeddings_dir / blob_name
    chunks_path = embeddings_dir / chunks_name
    index_path = embeddings_dir / "index.json"
    blob_path.write_bytes(blob)
    chunks_path.write_text(canonical_dumps(chunks_meta), encoding="utf-8")
    index_path.write_text(canonical_dumps(index), encoding="utf-8")

    return FlatExportResult(
        count=len(kept),
        dim=dim,
        backend_spec=backend_spec,
        sha256=sha256,
        dropped=dropped,
        index_path=index_path,
        blob_path=blob_path,
        chunks_path=chunks_path,
        centroid=blend_centroid(mat, chunks_meta),
        probe=index["probe"],
    )


# ---------------------------------------------------------------------------
# Reader for external consumers (no sqlite)
# ---------------------------------------------------------------------------


class FlatEmbeddingIndex:
    """Read the flat form back into a searchable index: pure numpy, no sqlite.

    The blob is verified against the index (spec section 4).
    """

    def __init__(
        self,
        index: dict[str, Any],
        vectors: np.ndarray,
        chunks: list[dict[str, Any]],
        *,
        backend: "EmbeddingBackend | None" = None,
    ):
        self._index = index
        self._vectors = vectors
        self._chunks = chunks
        # Resolved from ``backend_spec`` on the first text query when None.
        self._backend = backend

    @classmethod
    def from_bytes(
        cls,
        index_json: bytes,
        blob: bytes,
        chunks_json: bytes,
        *,
        backend: "EmbeddingBackend | None" = None,
    ) -> "FlatEmbeddingIndex":
        """Build an index from the three published files' bytes.

        Raises ``ValueError`` when the blob's length or sha256 does not match
        the index. The check lives here so bytes fetched over HTTP get it too.
        """
        index = json.loads(index_json)
        name = flat_index_paths(index)[0].segments[-1]
        dim = int(index["dim"])
        count = int(index["count"])
        if dim <= 0 or count < 0:
            raise ValueError(f"{name}: dim {dim} and count {count} describe no vectors")

        expected = count * dim * 4
        if len(blob) != expected:
            raise ValueError(
                f"{name}: byte length {len(blob)} != count*dim*4 "
                f"({expected}); corrupt or truncated blob"
            )
        declared_sha = index.get("sha256")
        if declared_sha:
            actual_sha = hashlib.sha256(blob).hexdigest()
            if actual_sha != declared_sha:
                raise ValueError(
                    f"{name}: sha256 mismatch (index says {declared_sha}, "
                    f"blob is {actual_sha}); tampered or corrupt blob"
                )
        vectors = np.frombuffer(blob, dtype=_F32_LE).reshape(count, dim)
        chunks = json.loads(chunks_json)
        if not isinstance(chunks, list) or len(chunks) != count:
            raise ValueError(f"{name}: its chunks file does not describe {count} rows")
        if not all(isinstance(c, dict) for c in chunks):
            raise ValueError(f"{name}: its chunks file holds an entry that is not an object")
        return cls(index, vectors, chunks, backend=backend)

    @classmethod
    def load(
        cls,
        profile_dir: str | Path,
        *,
        backend: "EmbeddingBackend | None" = None,
    ) -> "FlatEmbeddingIndex":
        """Read the three files under a profile's ``embeddings/``. See :meth:`from_bytes`.

        Raises :class:`FileNotFoundError` when one is absent.
        """
        folder = ProfileFolder(profile_dir)

        def need(path: ProfilePath) -> bytes:
            data = folder.read(path)
            if data is None:
                raise FileNotFoundError(f"{profile_dir} holds no file {path}")
            return data

        index_json = need(FLAT_INDEX_URL)
        blob, chunks = flat_index_paths(json.loads(index_json))
        return cls.from_bytes(index_json, need(blob), need(chunks), backend=backend)

    # --- properties ------------------------------------------------------

    @property
    def backend_spec(self) -> str:
        return str(self._index["backend_spec"])

    @property
    def dim(self) -> int:
        return int(self._index["dim"])

    @property
    def count(self) -> int:
        return int(self._index["count"])

    @property
    def normalized(self) -> bool:
        return bool(self._index["normalized"])

    @property
    def metric(self) -> str:
        return str(self._index["metric"])

    @property
    def rows(self) -> list:
        return list(self._index["rows"])

    @property
    def vectors(self) -> np.ndarray:
        return self._vectors

    @property
    def chunks(self) -> list[dict[str, Any]]:
        return self._chunks

    # --- search ----------------------------------------------------------

    def search_vector(self, query_vec, k: int = 5) -> list[FlatHit]:
        """Cosine top-``k`` over the stored vectors, most similar first.

        Rows are normalized on the fly when ``normalized`` is false (spec
        section 4). A rank-only row (section 5) is never a hit.
        """
        q = np.asarray(query_vec, dtype=np.float32).reshape(-1)
        if q.shape[0] != self.dim:
            raise ValueError(f"query has {q.shape[0]} dims, index is {self.dim}-dim")
        if self._vectors.shape[0] == 0:
            return []
        mat = self._unit_rows()
        qn = float(np.linalg.norm(q))
        if qn:
            q = q / qn
        scores = mat @ q
        order = [
            i
            for i in map(int, np.argsort(-scores))
            if self._chunks[i]["source_type"] not in RANK_ONLY_SOURCE_TYPES
        ]
        hits: list[FlatHit] = []
        for i in order[: max(0, k)]:
            c = self._chunks[i]
            cosine = float(scores[i])
            hits.append(
                FlatHit(
                    source_type=c["source_type"],
                    source_id=c["source_id"],
                    chunk_index=c["chunk_index"],
                    section=c.get("section"),
                    cosine=round(cosine, 4),
                    score=round(max(0.0, 0.5 * (1.0 + cosine)), 4),
                )
            )
        return hits

    def _unit_rows(self) -> np.ndarray:
        """The stored matrix with unit-length rows."""
        mat = self._vectors.astype(np.float32)
        if self.normalized:
            return mat
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return mat / norms

    def search(self, query: str, k: int = 5) -> list[FlatHit]:
        """Embed ``query`` with the encoder this process uses for the index's space, then search."""
        return self.search_text(query, self.backend, k=k)

    @property
    def backend(self) -> "EmbeddingBackend":
        """The encoder for this index's space, constructed on demand (:func:`~.backends.encoder_for`).

        ``RESEARCHER_PROFILES_EMBEDDING_BACKEND`` wins when it is in the same
        space as ``backend_spec`` (a ``tei:`` encoder over ``fastembed:``
        vectors); otherwise the backend the stored label names.
        """
        if self._backend is None:
            self._backend = encoder_for(self.backend_spec)
        return self._backend

    def search_text(self, query: str, backend, k: int = 5) -> list[FlatHit]:
        """Embed ``query`` with an explicitly given ``backend`` then search.

        Refuses unless ``backend.name`` is in the same space as ``backend_spec``
        (:func:`~.backends.same_space`: equal, or the same weights under
        ``st:``, ``fastembed:`` or ``tei:``). Cosine similarity across
        embedding models is meaningless (spec section 7).
        """
        name = getattr(backend, "name", None)
        if not same_space(name, self.backend_spec):
            raise ValueError(
                f"backend {name!r} is not in the vector space of index backend_spec "
                f"{self.backend_spec!r}; refusing cross-model similarity"
            )
        if not query or not query.strip():
            return []
        vec = backend.embed([query])[0]
        return self.search_vector(vec, k=k)

    # --- the profile-level vector ----------------------------------------

    def centroid(self) -> np.ndarray:
        """The profile vector under :func:`~.profile_vec.blend_centroid`.

        Computed by the same rule as the sqlite index, but over the exported
        rows only, so it differs when private rows were dropped.
        """
        from ._sqlite import IndexNotBuiltError

        if self._vectors.shape[0] == 0:
            raise IndexNotBuiltError("flat index has no vectors")
        return blend_centroid(self._vectors, self._chunks)


# ---------------------------------------------------------------------------
# Local sqlite rebuild (offline optimization)
# ---------------------------------------------------------------------------


def rebuild_sqlite_from_flat(profile_dir: str | Path, *, backend=None):
    """Rebuild ``.cache/embeddings.sqlite`` from the flat form without re-embedding.

    The flat form is lossy (no text, public rows only), so ``build_index``
    stays the authoritative rebuild. Text comes from re-chunking the on-disk
    sources; vectors come from the ``.bin`` by ``(source_type, source_id,
    chunk_index)``, when the row describes a chunk of the same section and
    length: a row left from before an edit is not reused. Rows missing from the
    flat form are re-embedded when ``backend`` is given, else skipped.
    """
    from .cache import IndexReport, SqliteEmbeddingIndex, _sha256

    profile_dir = Path(profile_dir)
    flat = FlatEmbeddingIndex.load(profile_dir)
    dim = flat.dim
    backend_name = flat.backend_spec

    idx = SqliteEmbeddingIndex(profile_dir)
    chunks = idx._enumerate_chunks()

    vec_by_key: dict[tuple, np.ndarray] = {}
    for i, c in enumerate(flat.chunks):
        key = (c["source_type"], c["source_id"], c["chunk_index"])
        vec_by_key[(*key, c.get("section"), c.get("char_count"))] = flat.vectors[i]

    if idx.db_path.exists():
        idx.db_path.unlink()

    conn = connect_vec(idx.db_path, create_parents=True)
    report = IndexReport(backend_name=backend_name)
    try:
        ensure_schema(conn, dim=dim)
        write_index_meta(
            conn,
            {
                "schema_version": SqliteEmbeddingIndex.SCHEMA_VERSION,
                "backend_name": backend_name,
                "embedding_dim": str(dim),
                "created_at": now_iso(),
            },
        )
        now = now_iso()
        for ch in chunks:
            key = (ch.source_type, ch.source_id, ch.chunk_index)
            vec = vec_by_key.get((*key, ch.section, len(ch.text)))
            if vec is None:
                if backend is None:
                    report.skipped += 1
                    continue
                vec = np.asarray(backend.embed([ch.embed_text])[0], dtype=np.float32)
            report.added += 1
            cur = conn.execute(
                """
                INSERT INTO chunks (
                    source_type, source_id, chunk_index, text, text_hash,
                    section, char_count, indexed_at, meta
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ch.source_type,
                    ch.source_id,
                    ch.chunk_index,
                    ch.text,
                    _sha256(ch.embed_text),
                    ch.section,
                    len(ch.text),
                    now,
                    "",
                ),
            )
            conn.execute(
                "INSERT INTO chunk_vec (id, embedding) VALUES (?, ?)",
                (cur.lastrowid, serialize_vec(np.asarray(vec, dtype=np.float32).tolist())),
            )
        conn.commit()
        write_index_meta(conn, {"last_built_at": now_iso()})
    finally:
        conn.close()
    return report


__all__ = [
    "FlatEmbeddingIndex",
    "FlatExportResult",
    "FlatHit",
    "public_chunk_keys",
    "rebuild_sqlite_from_flat",
    "slugify_backend",
    "write_flat_export",
]
