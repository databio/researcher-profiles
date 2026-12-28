"""The collection-wide embedding files: every profile's centroid stacked into one blob, the collection bundle, and the topics index."""

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from ..errors import ProfileError
from ..privacy import ViewerTier, effective_tiers, tier_allows
from ..profile import ResearcherProfile
from ..profile.folder import ProfileFolder
from ..schema import FLAT_INDEX_URL
from ..schema.jsonld import canonical_dumps

if TYPE_CHECKING:  # pragma: no cover
    from ._site import SiteResult

logger = logging.getLogger(__name__)

_Writer = Callable[[str, str | bytes], None]


def _collect_centroid(
    prof_dir: Path,
    prof: ResearcherProfile,
    entries: list[tuple[str, str, Any, dict | None]],
    result: "SiteResult",
    viewer: ViewerTier = "public",
) -> None:
    """Append ``(slug, backend_spec, centroid, probe)`` when the profile is Searchable.

    Searchable means ``embeddings/index.json`` ships and its effective tier
    reaches ``viewer``. The centroid comes from the on-disk flat files (the
    ``public`` export), so a chunk the audience may not read never moves it.
    Missing or unreadable flat files are skipped with a warning.
    """
    raw = ProfileFolder(prof_dir).read(FLAT_INDEX_URL)
    if raw is None:
        return
    tier = effective_tiers(prof.metadata).get(FLAT_INDEX_URL)
    if tier is None or not tier_allows(viewer, tier):
        return
    # Lazy: ``..embeddings`` pulls numpy, which only searchable profiles need.
    from ..embeddings import IndexNotBuiltError
    from ..embeddings.flat import FlatEmbeddingIndex

    try:
        flat = FlatEmbeddingIndex.load(prof_dir)
        vec = flat.centroid()
    except (OSError, ValueError, KeyError, IndexNotBuiltError) as e:
        result.warnings.append(f"collection centroid skipped for {prof.slug}: {e}")
        return
    probe = json.loads(raw).get("probe")
    entries.append((prof.slug, flat.backend_spec, vec, probe))


def centroid_index(
    backend_spec: str,
    file: str,
    rows: list[str],
    blob: bytes,
    dim: int,
    probe: dict | None = None,
) -> dict[str, Any]:
    """The ``index.json`` beside a stacked collection centroid blob (spec: embeddings section 3).

    One definition for the static site's ``collection/embeddings/`` and a
    server's ``GET /collection/embeddings/index.json``, so the two cannot
    drift. ``rows`` are the slugs in blob order; ``blob`` is the L2-normalized,
    little-endian float32 matrix.
    """
    import hashlib

    index: dict[str, Any] = {
        "backend_spec": backend_spec,
        "file": file,
        "dtype": "float32",
        "byte_order": "little",
        "dim": dim,
        "count": len(rows),
        "layout": "row_major",
        "normalized": True,
        "metric": "cosine",
        "row_key": "slug",
        "rows": list(rows),
        "sha256": hashlib.sha256(blob).hexdigest(),
    }
    if probe:
        index["probe"] = probe
    return index


def _write_collection_centroids(
    entries: list[tuple[str, str, Any, dict | None]],
    write: _Writer,
    result: "SiteResult",
) -> dict[str, Any] | None:
    """Write ``collection/embeddings/`` from collected per-profile centroids.

    All centroids in one blob must share a ``backend_spec`` (spec §8), so group
    by backend, keep the majority, and warn+skip the minority. Rows are the
    slugs in blob order; the matrix is L2-normalized (``normalized: true``).

    Returns metadata for the collection bundle, or None.
    """
    if not entries:
        return None
    from ..embeddings.flat import slugify_backend

    grouped = _majority_backend_centroids(entries, result)
    if grouped is None:
        return None
    majority, kept, probes = grouped
    blob, dim = _stack_centroids(kept, result)
    backend_file = f"{slugify_backend(majority)}.bin"
    collection_probe = _collection_probe(kept, probes, result)

    index = centroid_index(
        majority, backend_file, [slug for slug, _ in kept], blob, dim, collection_probe
    )

    write(f"collection/embeddings/{backend_file}", blob)
    write("collection/embeddings/index.json", canonical_dumps(index))

    return {
        "backend_spec": majority,
        "dim": dim,
        "count": len(kept),
        "backend_file": backend_file,
        "sha256": index["sha256"],
        "blob_bytes": len(blob),
    }


def _majority_backend_centroids(
    entries: list[tuple[str, str, Any, dict | None]],
    result: "SiteResult",
) -> tuple[str, list[tuple[str, Any]], list[dict | None]] | None:
    """Keep the centroids in the majority embedding space, sorted by slug.

    Labels in one space (:func:`same_space`: the same model under ``st:``,
    ``fastembed:`` or ``tei:``) count together, so a collection part way
    through relabelling keeps every profile. ``majority`` is the most common
    label in the largest space. Returns ``(majority, kept, probes)`` with
    ``kept`` as ``(slug, float32 vector)`` pairs and ``probes`` parallel to it,
    or None when nothing survives.
    """
    from collections import Counter

    import numpy as np

    from ..embeddings.backends import same_space

    counts = Counter(backend for _, backend, _, _probe in entries)

    def space_size(label: str) -> int:
        return sum(n for other, n in counts.items() if same_space(other, label))

    majority = max(counts, key=lambda label: (space_size(label), counts[label]))
    kept = []
    probes: list[dict | None] = []
    for slug, backend, vec, probe in entries:
        if not same_space(backend, majority):
            result.warnings.append(
                f"collection centroid: {slug} uses backend {backend!r}, not the "
                f"majority {majority!r}; skipped to avoid cross-model mixing"
            )
            continue
        kept.append((slug, np.asarray(vec, dtype=np.float32).reshape(-1)))
        probes.append(probe)
    if not kept:
        return None

    order = sorted(range(len(kept)), key=lambda i: kept[i][0])
    return majority, [kept[i] for i in order], [probes[i] for i in order]


def _stack_centroids(kept: list[tuple[str, Any]], result: "SiteResult") -> tuple[bytes, int]:
    """Row-stack the kept vectors into one little-endian float32 blob.

    Returns ``(blob, dim)``; a vector whose dim disagrees with the first row
    is warned about and left as a zero row.
    """
    import numpy as np

    dim = int(kept[0][1].shape[0])
    mat = np.zeros((len(kept), dim), dtype=np.dtype("<f4"))
    for i, (_slug, v) in enumerate(kept):
        if v.shape[0] != dim:
            result.warnings.append(
                f"collection centroid: {_slug} has dim {v.shape[0]} != {dim}; skipped"
            )
            continue
        mat[i] = v
    return mat.tobytes(), dim


def _collection_probe(
    kept: list[tuple[str, Any]],
    probes: list[dict | None],
    result: "SiteResult",
) -> dict | None:
    """Resolve the collection-level probe: all kept profiles should agree."""
    import numpy as np

    collection_probe = None
    for p in probes:
        if p and isinstance(p, dict) and p.get("text") and p.get("vector"):
            collection_probe = p
            break
    if collection_probe:
        ref_vec = np.asarray(collection_probe["vector"], dtype=np.float32)
        for i, p in enumerate(probes):
            if not p or not p.get("vector"):
                continue
            pv = np.asarray(p["vector"], dtype=np.float32)
            if pv.shape != ref_vec.shape or not np.allclose(ref_vec, pv, atol=1e-6):
                result.warnings.append(
                    f"collection centroid: {kept[i][0]} probe disagrees with majority; skipped"
                )
    return collection_probe


def _write_collection_bundle(
    profile_summaries: list[dict[str, Any]],
    centroid_meta: dict[str, Any] | None,
    write: _Writer,
    result: "SiteResult",  # noqa: ARG001
    timestamp: str,
    base_url: str | None,
) -> None:
    """Write ``collection.jsonld``: the single document describing the collection."""
    cards = []
    for ps in profile_summaries:
        slug = ps["slug"]
        cards.append(
            {
                "slug": slug,
                "rid": ps.get("rid"),
                "name": ps["name"],
                "level": ps.get("level", "full"),
                "affiliation": ps.get("affiliation"),
                "field": ps.get("field"),
                "paper_count": ps.get("paper_count", 0),
                "summary_count": ps.get("summary_count", 0),
                "fulltext_pct": ps.get("fulltext_pct", 0.0),
                "base": f"profiles/{slug}/",
            }
        )

    artifacts: list[dict[str, Any]] = []
    if centroid_meta:
        artifacts.append(
            {
                "rel": "centroids",
                "href": f"collection/embeddings/{centroid_meta['backend_file']}",
                "media_type": "application/octet-stream",
                "bytes": centroid_meta["blob_bytes"],
                "sha256": centroid_meta["sha256"],
            }
        )
        artifacts.append(
            {
                "rel": "embedding_index",
                "href": "collection/embeddings/index.json",
                "media_type": "application/json",
            }
        )

    bundle = {
        "@context": "https://profiles.databio.org/context/v1.jsonld",
        "@id": base_url.rstrip("/") + "/collection.jsonld" if base_url else "collection.jsonld",
        "generated_at": timestamp,
        "generator": "rp-sdk",
        "backend_spec": centroid_meta["backend_spec"] if centroid_meta else None,
        "dim": centroid_meta["dim"] if centroid_meta else None,
        "count": len(cards),
        "cards": cards,
        "artifacts": artifacts,
    }
    write("collection.jsonld", canonical_dumps(bundle))


def _write_topics_index(
    dirs: dict[str, Path],
    write: _Writer,
    result: "SiteResult",  # noqa: ARG001
    timestamp: str,
) -> None:
    """Write ``collection/topics.json`` from per-profile topic labels."""
    from ..embeddings import IndexNotBuiltError

    index: dict[str, list[str]] = {}
    for slug, entry in dirs.items():
        try:
            prof = ResearcherProfile.from_files(entry)
            topics = prof.topics.get(method="cached")
        except (OSError, ProfileError, ValidationError, IndexNotBuiltError) as e:
            logger.debug("topics index skipped for %s: %s", slug, e)
            continue
        for t in topics:
            key = (t.label or "").lower().strip()
            if not key:
                continue
            base = f"profiles/{slug}/"
            index.setdefault(key, []).append(base)

    if not index:
        return

    doc = {
        "version": 1,
        "computed_at": timestamp,
        "index": index,
    }
    write("collection/topics.json", canonical_dumps(doc))
