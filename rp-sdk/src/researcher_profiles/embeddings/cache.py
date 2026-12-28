"""Per-profile sqlite-vec embedding store.

The DB lives at ``<profile>/.cache/embeddings.sqlite``. An incompatible DB is
dropped and recreated by ``build_index(force=True)``.
"""

import hashlib
import json
import logging
import os
import sqlite3
import struct
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

from ..utils.clock import now_iso
from ..utils.const import DEFAULT_BACKEND_SPEC, EMBEDDING_PROBE_TEXT, INDEX_SCHEMA_VERSION
from ..utils.paths import cache_dir
from ._sqlite import (
    IndexNotBuiltError,
    connect_vec,
    deserialize_vec,
    ensure_schema,
    read_index_meta,
    serialize_vec,
    write_index_meta,
)
from .backends import EmbeddingBackend, encoder_for, get_backend, same_space, stored_name_of
from .chunking import (
    PAPER_CHUNK_TYPES,
    RANK_ONLY_SOURCE_TYPES,
    Chunk,
    enumerate_source_chunks,
)

logger = logging.getLogger(__name__)

_BATCH = 64

#: One chunk awaiting embedding: ``(chunk, text_hash, existing_id_to_replace)``.
#: A ``None`` id means the chunk is new rather than changed.
_PendingChunk = tuple[Chunk, str, int | None]


class IndexBackendMismatchError(RuntimeError):
    """Raised when the existing index was built with a different backend.

    Pass ``force=True`` to drop and recreate.
    """


@dataclass
class IndexReport:
    added: int = 0
    updated: int = 0
    skipped: int = 0
    removed: int = 0
    backend_name: str = ""
    duration_s: float = 0.0
    #: Chunks enumerated for this build.
    total: int = 0
    #: True only when the build returned and the index holds exactly ``total`` rows.
    complete: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class IndexStats:
    """One profile's embedding-index facts, gathered in a single open."""

    exists: bool = False
    n_chunks: int = 0
    n_papers: int = 0
    backend_name: str = ""
    last_built_at: str | None = None
    mtime: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SearchHit:
    text: str
    source_type: str
    source_id: str
    chunk_index: int
    section: str | None
    cosine: float
    score: float
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _cosine_distance(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine distance in the same convention sqlite-vec uses (1 - cos_sim, range 0..2)."""
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    denom = (na**0.5) * (nb**0.5)
    if denom == 0.0:
        return 1.0
    return 1.0 - (dot / denom)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


#: The most neighbours sqlite-vec returns for one query.
_MAX_KNN = 4096

# Params: (blob, k).
_SEARCH_SELECT = (
    "SELECT c.id, c.source_type, c.source_id, c.chunk_index, c.section, "
    "c.text, c.meta, v.distance, v.embedding "
    "FROM chunk_vec v JOIN chunks c ON c.id = v.id "
    "WHERE v.embedding MATCH ? AND k = ? "
    "ORDER BY v.distance"
)


def _neighbours(conn: sqlite3.Connection, blob: bytes, k: int) -> list[tuple]:
    """The ``k`` rows nearest ``blob``, plus one for every rank-only row.

    vec0 cannot filter, so the caller skips the rank-only rows; asking for that
    many more means they cannot crowd out a hit.
    """
    marks = ", ".join("?" for _ in RANK_ONLY_SOURCE_TYPES)
    n_hidden = conn.execute(
        f"SELECT COUNT(*) FROM chunks WHERE source_type IN ({marks})",
        tuple(RANK_ONLY_SOURCE_TYPES),
    ).fetchone()[0]
    return conn.execute(_SEARCH_SELECT, (blob, min(k + n_hidden, _MAX_KNN))).fetchall()


def _rows_to_hits(rows, query_vec, k, *, skip=None) -> list["SearchHit"]:
    """Map ``_SEARCH_SELECT`` rows to ``SearchHit``s, recomputing NULL distances.

    A rank-only row is never a hit. ``skip(source_type, source_id,
    chunk_index)`` drops matching rows too, before they count toward ``k``.
    ``query_vec`` is used only when vec0 returns a NULL distance and the score
    must be recomputed in Python.
    """
    hits: list[SearchHit] = []
    for row in rows:
        _id, stype, sid, cidx, section, text, meta_str, distance, emb_blob = row
        if stype in RANK_ONLY_SOURCE_TYPES or (skip is not None and skip(stype, sid, cidx)):
            continue
        if distance is None:
            # vec0 occasionally returns NULL distance for valid rows.
            logger.debug(
                "vec0 returned NULL distance for chunk_id=%s; recomputing in Python.",
                _id,
            )
            try:
                distance = _cosine_distance(query_vec, deserialize_vec(emb_blob))
            except (ValueError, TypeError, struct.error):
                logger.warning(
                    "could not recompute a distance for chunk_id=%s; dropping the row",
                    _id,
                    exc_info=True,
                )
                continue
        cosine = 1.0 - float(distance)
        score = max(0.0, 0.5 * (1.0 + cosine))
        meta = {}
        if meta_str:
            try:
                meta = json.loads(meta_str)
            except json.JSONDecodeError:
                meta = {}
        hits.append(
            SearchHit(
                text=text,
                source_type=stype,
                source_id=sid,
                chunk_index=cidx,
                section=section,
                cosine=round(cosine, 4),
                score=round(score, 4),
                meta=meta,
            )
        )
        if len(hits) >= k:
            break
    return hits


class SqliteEmbeddingIndex:
    """sqlite-vec index for a single profile."""

    SCHEMA_VERSION = INDEX_SCHEMA_VERSION

    def __init__(
        self,
        profile_dir: str | os.PathLike,
        *,
        profile_document: Any = None,
        corpus_only: bool = False,
    ):
        self.profile_dir = Path(profile_dir).expanduser().resolve()
        #: Leave out summaries of papers not in sources/papers.jsonld (see
        #: :func:`~.chunking.enumerate_source_chunks`).
        self.corpus_only = corpus_only
        if not self.profile_dir.is_dir():
            raise FileNotFoundError(f"profile dir not found: {self.profile_dir}")
        # Serve-time derived index: profile-adjacent cache, not build state.
        self.index_dir = cache_dir(self.profile_dir)
        self.db_path = self.index_dir / "embeddings.sqlite"
        self._profile_document = profile_document
        self._cached_backend: EmbeddingBackend | None = None

    def _level(self) -> str:
        """The profile's depth tier, from the loaded document or ``profile.jsonld``."""
        level = getattr(self._profile_document, "level", None)
        if level:
            return str(level)
        path = self.profile_dir / "profile.jsonld"
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return "full"
            if isinstance(data, dict) and data.get("level"):
                return str(data["level"])
        return "full"

    # ------------------------------------------------------------------
    # Backend resolution
    # ------------------------------------------------------------------

    def _resolve_backend_spec(
        self, override: EmbeddingBackend | str | None
    ) -> tuple[str | None, EmbeddingBackend | None]:
        env_override = os.environ.get("RESEARCHER_PROFILES_EMBEDDING_BACKEND")
        if isinstance(override, str):
            return None, get_backend(override)
        if override is not None:
            return None, override
        if env_override:
            return None, get_backend(env_override)
        if self._profile_document is not None:
            spec = getattr(self._profile_document, "embedding_backend", None)
            if spec is None and hasattr(self._profile_document, "model_extra"):
                extra = self._profile_document.model_extra or {}
                spec = extra.get("embedding_backend")
            if spec:
                return None, get_backend(spec)
        return DEFAULT_BACKEND_SPEC, None

    # ------------------------------------------------------------------
    # Source enumeration
    # ------------------------------------------------------------------

    def _enumerate_chunks(self) -> list[Chunk]:
        """Every chunk this profile is indexed over.

        Uses the same enumeration as serve-time text recovery, so a row's
        ``(source_type, source_id, chunk_index)`` names the same text on both
        sides.
        """
        from ..build_state import BuildState
        from ..profile.storage import DirectoryArtifactStorage

        return enumerate_source_chunks(
            DirectoryArtifactStorage(self.profile_dir),
            level=self._level(),
            build_state=BuildState.load(self.profile_dir),
            corpus_only=self.corpus_only,
        )

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------

    def _prepare_db(self, be: EmbeddingBackend, *, force: bool) -> dict[str, str]:
        """Validate any existing index against ``be`` and return its meta.

        Must run before tables are created, so a mismatched dim never reaches
        ``ensure_schema``. Raises :class:`IndexBackendMismatchError` on a
        backend or dim mismatch unless ``force``, which unlinks the DB and
        returns an empty meta instead. A label in the same space
        (:func:`same_space`) with the same dim is not a mismatch.
        """
        existing_meta: dict[str, str] = {}
        if self.db_path.exists():
            conn = connect_vec(self.db_path, create_parents=True)
            try:
                existing_meta = read_index_meta(conn)
            finally:
                conn.close()
        if not existing_meta:
            return {}

        existing_backend = existing_meta.get("backend_name")
        existing_dim = existing_meta.get("embedding_dim")
        # A label in the same space (an old st: index under a fastembed: writer)
        # holds the same model's vectors: update it in place; the build then
        # writes the current label.
        label = stored_name_of(be)
        dim_mismatch = bool(existing_dim) and int(existing_dim) != int(be.dim)
        if existing_backend and existing_backend != label and not dim_mismatch:
            if same_space(label, existing_backend):
                logger.info(
                    "Index for %s is labelled %r, the same model as %r; updating it in place "
                    "under %r",
                    self.profile_dir.name,
                    existing_backend,
                    label,
                    label,
                )
                return existing_meta
        mismatch = (existing_backend and existing_backend != label) or dim_mismatch
        if not mismatch:
            return existing_meta
        if not force:
            raise IndexBackendMismatchError(
                f"Index was built with backend={existing_backend!r} "
                f"(dim={existing_dim}); requested backend={label!r} "
                f"(dim={be.dim}). Pass force=True to rebuild."
            )
        self.db_path.unlink()
        return {}

    def _ensure_probe_vector(self, conn: sqlite3.Connection, be: EmbeddingBackend) -> None:
        """Cache the probe vector in ``index_meta`` while the model is resident."""
        if read_index_meta(conn).get("probe_vector"):
            return
        probe_vec = be.embed([EMBEDDING_PROBE_TEXT])[0]
        write_index_meta(
            conn,
            {
                "probe_text": EMBEDDING_PROBE_TEXT,
                "probe_vector": json.dumps([float(v) for v in probe_vec]),
            },
        )

    def _diff_chunks(
        self, conn: sqlite3.Connection, chunks: list[Chunk]
    ) -> tuple[list[_PendingChunk], int]:
        """Return ``(pending chunks, count of unchanged chunks)``."""
        existing_rows: dict[tuple[str, str, int], tuple[int, str]] = {}
        for row in conn.execute(
            "SELECT id, source_type, source_id, chunk_index, text_hash FROM chunks"
        ):
            existing_rows[(row[1], row[2], row[3])] = (row[0], row[4])

        to_embed: list[_PendingChunk] = []
        skipped = 0
        for ch in chunks:
            key = (ch.source_type, ch.source_id, ch.chunk_index)
            h = _sha256(ch.embed_text)
            existing = existing_rows.get(key)
            if existing is None:
                to_embed.append((ch, h, None))
            elif existing[1] == h:
                skipped += 1
            else:
                to_embed.append((ch, h, existing[0]))
        return to_embed, skipped

    def _embed_and_write(
        self,
        conn: sqlite3.Connection,
        be: EmbeddingBackend,
        to_embed: list[_PendingChunk],
        report: IndexReport,
    ) -> None:
        """Embed the pending chunks in batches and write them, committing per batch."""
        now = now_iso()
        for i in range(0, len(to_embed), _BATCH):
            batch = to_embed[i : i + _BATCH]
            vecs = be.embed([c.embed_text for c, _, _ in batch])
            if len(vecs) != len(batch):
                raise RuntimeError(f"backend returned {len(vecs)} vectors for {len(batch)} inputs")
            for (ch, h, existing_id), vec in zip(batch, vecs):
                if existing_id is not None:
                    conn.execute("DELETE FROM chunks WHERE id = ?", (existing_id,))
                    conn.execute("DELETE FROM chunk_vec WHERE id = ?", (existing_id,))
                    report.updated += 1
                else:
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
                        h,
                        ch.section,
                        len(ch.text),
                        now,
                        json.dumps(ch.meta) if ch.meta else "",
                    ),
                )
                conn.execute(
                    "INSERT INTO chunk_vec (id, embedding) VALUES (?, ?)",
                    (cur.lastrowid, serialize_vec(vec)),
                )
            conn.commit()

    def _prune_stale(
        self, conn: sqlite3.Connection, chunks: list[Chunk], report: IndexReport
    ) -> None:
        """Drop rows whose source artifact is gone, and stale indices within kept sources."""
        present_sources = {(c.source_type, c.source_id) for c in chunks}
        db_sources = set()
        for row in conn.execute("SELECT DISTINCT source_type, source_id FROM chunks"):
            db_sources.add((row[0], row[1]))
        for st, sid in db_sources - present_sources:
            ids = [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM chunks WHERE source_type = ? AND source_id = ?",
                    (st, sid),
                )
            ]
            for cid in ids:
                conn.execute("DELETE FROM chunks WHERE id = ?", (cid,))
                conn.execute("DELETE FROM chunk_vec WHERE id = ?", (cid,))
            report.removed += 1
        for st, sid in present_sources:
            kept_indices = {
                c.chunk_index for c in chunks if (c.source_type, c.source_id) == (st, sid)
            }
            for row in conn.execute(
                "SELECT id, chunk_index FROM chunks WHERE source_type = ? AND source_id = ?",
                (st, sid),
            ).fetchall():
                if row[1] not in kept_indices:
                    conn.execute("DELETE FROM chunks WHERE id = ?", (row[0],))
                    conn.execute("DELETE FROM chunk_vec WHERE id = ?", (row[0],))
                    report.removed += 1
        conn.commit()

    def _seed_from_flat(self, be: EmbeddingBackend) -> None:
        """Start a first build from the flat form's vectors, when ``be`` made them."""
        from .flat import FlatEmbeddingIndex, rebuild_sqlite_from_flat

        try:
            flat = FlatEmbeddingIndex.load(self.profile_dir)
            if (flat.backend_spec, flat.dim) == (stored_name_of(be), be.dim):
                rebuild_sqlite_from_flat(self.profile_dir)
        # The flat form is whatever the profile came with; without a usable one
        # every chunk is embedded.
        except (OSError, ValueError, KeyError, TypeError) as e:
            logger.debug("no usable flat form in %s: %s", self.profile_dir, e)

    def build_index(
        self,
        *,
        force: bool = False,
        backend: EmbeddingBackend | str | None = None,
        reuse_flat: bool = False,
    ) -> IndexReport:
        if os.environ.get("RESEARCHER_PROFILES_DISABLE_INDEX") == "1":
            logger.info("RESEARCHER_PROFILES_DISABLE_INDEX=1; build_index no-op")
            return IndexReport(backend_name="disabled")

        start = time.monotonic()

        spec, instance = self._resolve_backend_spec(backend)
        be = instance if instance is not None else get_backend(spec)
        self._cached_backend = be

        chunks = self._enumerate_chunks()
        if not chunks and not self.db_path.exists():
            logger.info(
                "No chunks to index for %s and no existing DB; skipping",
                self.profile_dir.name,
            )
            return IndexReport(backend_name=stored_name_of(be))

        if reuse_flat and not self.db_path.exists():
            self._seed_from_flat(be)
        existing_meta = self._prepare_db(be, force=force)
        conn = connect_vec(self.db_path, create_parents=True)
        report = IndexReport(backend_name=stored_name_of(be))
        try:
            ensure_schema(conn, dim=be.dim)
            if force and existing_meta:
                conn.execute("DELETE FROM chunks")
                conn.execute("DELETE FROM chunk_vec")
                conn.commit()

            write_index_meta(
                conn,
                {
                    "schema_version": self.SCHEMA_VERSION,
                    "backend_name": stored_name_of(be),
                    "embedding_dim": str(be.dim),
                    "created_at": existing_meta.get("created_at", now_iso()),
                },
            )
            self._ensure_probe_vector(conn, be)

            to_embed, skipped = self._diff_chunks(conn, chunks)
            report.skipped = skipped
            self._embed_and_write(conn, be, to_embed, report)
            self._prune_stale(conn, chunks, report)
            report.total = len(chunks)
            n_rows = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            report.complete = n_rows == report.total

            write_index_meta(conn, {"last_built_at": now_iso()})
        finally:
            conn.close()

        report.duration_s = round(time.monotonic() - start, 3)
        logger.info(
            "Indexed profile %s: added=%d updated=%d skipped=%d removed=%d backend=%s "
            "encoder=%s duration=%.2fs",
            self.profile_dir.name,
            report.added,
            report.updated,
            report.skipped,
            report.removed,
            report.backend_name,
            be.name,
            report.duration_s,
        )
        return report

    # ------------------------------------------------------------------
    # Facts about the index file (no sqlite-vec required)
    # ------------------------------------------------------------------

    def exists(self) -> bool:
        """True when ``embeddings.sqlite`` is present."""
        return self.db_path.is_file()

    def mtime(self) -> float | None:
        """The index file's mtime, or ``None`` when it is absent."""
        try:
            return self.db_path.stat().st_mtime
        except OSError:
            return None

    def index_meta(self) -> dict[str, str]:
        """``index_meta`` as a dict; ``{}`` when there is no readable index."""
        return _read_meta(self.db_path)

    @property
    def backend_spec(self) -> str:
        """The embedding model this index was built with; ``""`` when unbuilt."""
        return self.index_meta().get("backend_name", "")

    def centroid(self):
        """The profile vector (:func:`~.profile_vec.blend_centroid`), npz-cached.

        Imported lazily: numpy is the ``vectors`` extra, and the file-facts
        methods must work without it.
        """
        from .profile_vec import index_centroid

        return index_centroid(self.db_path, self.index_dir / "profile_vec.npz")

    def counts(self) -> tuple[int, int]:
        """``(n_chunks, n_papers)``.

        Papers counts DISTINCT ``source_id`` over :data:`PAPER_CHUNK_TYPES`,
        so a lite profile's abstracts count as papers.
        """
        if not self.db_path.is_file():
            return (0, 0)
        try:
            conn = sqlite3.connect(str(self.db_path))
        except sqlite3.Error:
            return (0, 0)
        try:
            try:
                row = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()
                n_chunks = int(row[0]) if row else 0
            except sqlite3.Error:
                n_chunks = 0
            placeholders = ", ".join("?" for _ in PAPER_CHUNK_TYPES)
            try:
                row = conn.execute(
                    "SELECT COUNT(DISTINCT source_id) FROM chunks "
                    f"WHERE source_type IN ({placeholders})",
                    PAPER_CHUNK_TYPES,
                ).fetchone()
                n_papers = int(row[0]) if row else 0
            except sqlite3.Error:
                n_papers = 0
            return (n_chunks, n_papers)
        finally:
            conn.close()

    def stats(self) -> IndexStats:
        """``exists`` + :meth:`counts` + :meth:`index_meta` + :meth:`mtime`."""
        if not self.db_path.is_file():
            return IndexStats()
        n_chunks, n_papers = self.counts()
        meta = self.index_meta()
        return IndexStats(
            exists=True,
            n_chunks=n_chunks,
            n_papers=n_papers,
            backend_name=meta.get("backend_name", ""),
            last_built_at=meta.get("last_built_at"),
            mtime=self.mtime(),
        )

    def _open_for_search(self) -> tuple[sqlite3.Connection, EmbeddingBackend]:
        if not self.db_path.exists():
            raise IndexNotBuiltError(f"No index at {self.db_path}. Call build_index() first.")
        conn = connect_vec(self.db_path, create_parents=True)
        meta = read_index_meta(conn)
        if not meta.get("backend_name"):
            conn.close()
            raise IndexNotBuiltError(
                f"Index at {self.db_path} is missing backend metadata; rebuild it."
            )
        # Reuse the cached backend when it is in the index's space (models are heavy).
        if self._cached_backend is not None and same_space(
            self._cached_backend.name, meta.get("backend_name")
        ):
            be = self._cached_backend
        else:
            try:
                be = encoder_for(meta["backend_name"])
            # Re-raised; this only closes the connection.
            except Exception:
                logger.debug(
                    "backend %r could not be constructed for %s",
                    meta.get("backend_name"),
                    self.db_path,
                    exc_info=True,
                )
                conn.close()
                raise
            self._cached_backend = be
        # The stored dim wins over the backend table.
        try:
            be.dim = int(meta["embedding_dim"])
        except (KeyError, ValueError, TypeError):
            pass
        return conn, be

    def search(
        self,
        query: str,
        k: int = 5,
        filter: dict | None = None,
    ) -> list[SearchHit]:
        """The ``k`` chunks nearest ``query``; rank-only chunks are never among them."""
        if not query or not query.strip():
            return []
        conn, be = self._open_for_search()
        try:
            vec = be.embed([query])[0]
            blob = serialize_vec(vec)

            type_filter: list[str] | None = None
            if filter:
                raw = filter.get("source_type")
                if raw is not None:
                    if isinstance(raw, str):
                        type_filter = [raw]
                    else:
                        type_filter = list(raw)

            # vec0 cannot filter, so over-fetch and post-filter.
            fetch_k = k * 4 if type_filter else k
            rows = _neighbours(conn, blob, fetch_k)
            skip = None
            if type_filter:

                def skip(st, si, ci):  # noqa: ARG001 - fixed callback signature
                    return st not in type_filter

            return _rows_to_hits(rows, vec, k, skip=skip)
        finally:
            conn.close()

    def search_similar(
        self,
        source_type: str,
        source_id: str,
        chunk_index: int = 0,
        k: int = 5,
    ) -> list[SearchHit]:
        conn, _be = self._open_for_search()
        try:
            row = conn.execute(
                "SELECT v.embedding FROM chunk_vec v JOIN chunks c ON c.id = v.id "
                "WHERE c.source_type = ? AND c.source_id = ? AND c.chunk_index = ?",
                (source_type, source_id, chunk_index),
            ).fetchone()
            if not row:
                return []
            blob = row[0]
            query_vec = deserialize_vec(blob)
            rows = _neighbours(conn, blob, k + 1)
            return _rows_to_hits(
                rows,
                query_vec,
                k,
                skip=lambda st, si, ci: (st, si, ci) == (source_type, source_id, chunk_index),
            )
        finally:
            conn.close()


def index_backend_name(profile_dir: str | os.PathLike) -> str:
    """``index_meta.backend_name`` for a profile dir, or ``""``."""
    db = cache_dir(Path(profile_dir)) / "embeddings.sqlite"
    return _read_meta(db).get("backend_name", "")


def _read_meta(db_path: Path) -> dict[str, str]:
    """``index_meta`` as a dict; ``{}`` when there is no readable index.

    A plain connection: reading meta must never require sqlite-vec.
    """
    if not db_path.is_file():
        return {}
    try:
        conn = sqlite3.connect(str(db_path))
    except sqlite3.Error:
        return {}
    try:
        return read_index_meta(conn)
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
