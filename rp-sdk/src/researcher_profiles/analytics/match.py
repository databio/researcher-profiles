"""Cross-profile ranking: query -> ordered profiles, with evidence.

The pipeline is centroid prefilter, per-profile chunk re-rank, calibration,
then optional MMR diversification.
"""

import json
import logging
import math
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import numpy as np
from pydantic import ValidationError

from ..embeddings._sqlite import IndexNotBuiltError
from ..embeddings.backends import MissingEmbeddingBackendError, same_space
from ..embeddings.chunking import PAPER_CHUNK_TYPES, RANK_ONLY_SOURCE_TYPES
from ..errors import CapabilityUnavailableError, ProfileError
from ..generative.calibration import ensure_calibration, normalize_score
from ..models.results import Match, MatchEvidence
from ..openalex import _TOPIC_ID_RE, topic_score
from ..privacy import ViewerTier, chunk_source_tiers, tier_allows
from ..profile import ResearcherProfile
from ..schema import ResearchInterest, effective_interests
from ..store._analytics import require_vector_store
from ..utils.clock import now_iso
from ..vocab import OPENALEX_SYSTEM

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..store.protocol import VectorStore
    from .roster import _Roster, _RosterCache

logger = logging.getLogger(__name__)


def _profile_topic_codes(prof: ResearcherProfile) -> set[str]:
    """The OpenAlex topics a profile works on, from its typed interests.

    Its inferred topics (counted from its papers) and any it weighs above 0;
    a topic it weighs at 0 or below is not one it offers. A profile whose
    document cannot be read offers none.
    """
    try:
        entries = prof.metadata.research_interests
    except (OSError, ProfileError, ValidationError):
        return set()
    return {
        e.concept.code
        for e in effective_interests(entries)
        if not e.concept.unmapped
        and e.concept.system == OPENALEX_SYSTEM
        and (e.weight is None or e.weight > 0)
    }


class MatchManager:
    """``store.match``: ranking, diversification, topics, clustering."""

    def __init__(self, store: "VectorStore", rostered: "_RosterCache") -> None:
        self._store = store
        self._rostered = rostered

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"MatchManager(store={self._store.location!r})"

    @property
    def topics_cache_path(self) -> Optional[Path]:
        """``<root>/.cache/topics.json`` (a view of :meth:`topics`), or ``None`` without a root."""
        from ..utils.paths import store_cache_dir

        d = store_cache_dir(self._store.root)
        return None if d is None else d / "topics.json"

    def invalidate(self) -> None:
        """Unlink the topics view."""
        tp = self.topics_cache_path
        if tp is not None and tp.exists():
            try:
                tp.unlink()
            except OSError:
                logger.debug("could not unlink topics cache at %s", tp, exc_info=True)

    # ------------------------------------------------------------------
    # Ranking
    # ------------------------------------------------------------------

    def rank(
        self,
        text: str,
        k: int = 5,
        *,
        prefilter: int = 10,
        normalize: bool = True,
        require_topics: list[str] | None = None,
        diversify: bool = True,
        lambda_: float = 0.5,
        topk_chunks: int = 5,
        interests: "Sequence[ResearchInterest] | None" = None,
        topic_alpha: float = 0.2,
        viewers: Callable[[Sequence[ResearcherProfile]], Mapping[str, ViewerTier]] | None = None,
        allowed: Callable[[Sequence[ResearcherProfile]], Collection[str]] | None = None,
        rids: Collection[str] | None = None,
    ) -> list[Match]:
        """Rank every profile in the store against a free-text query.

        ``require_topics`` keeps only profiles claiming one of them: a topic
        label (the cached topic index), or an OpenAlex topic id (``T10222``)
        the profile's typed research interests carry.

        ``interests`` are the query side's typed interests (a query profile's
        ``research_interests``). After the chunk re-rank, each candidate's
        OpenAlex topics are scored against them with
        :func:`~researcher_profiles.openalex.topic_score`, and ``topic_alpha``
        times that is added to its score. A candidate on a topic the query
        declared -1 is dropped. An inferred or imported weight counts at
        ``INFERRED_WEIGHT_FACTOR`` and never drops a candidate. The shared
        topics are reported in ``evidence.matched_topics``.

        ``viewers`` maps the candidate profiles to the tier the caller may see
        of each (``{slug: tier}``), asked once per ranking with every
        candidate, so a host answers for all of them at once. When given,
        chunks above a profile's tier take no part in its score or evidence:
        the chunk half of the score, ``top_papers`` and ``top_chunks`` are
        computed as if those chunks were not indexed. A candidate missing from
        the answer is scored as the public sees it. ``None`` (in-process use)
        scores every chunk.

        ``allowed`` answers which of the candidate profiles the caller may be
        told about (their slugs), asked once per ranking with every candidate.
        The rest are dropped BEFORE the ``prefilter`` and ``k`` cuts, so those
        cuts apply to what the caller can see: a caller who sees a few profiles
        of a large store still gets a full ranking of them. ``None`` keeps
        every profile.

        ``rids`` keeps only profiles about those people (every record about a
        rid, on a store that holds several), before the same cuts. ``None``
        keeps every profile; an empty collection keeps none.
        """
        # Fail loudly up front, not with an empty ranking that reads like "nobody matched".
        require_vector_store(self._store)
        rostered = self._rostered()
        if not rostered.profiles:
            return []
        candidate_slugs = set(rostered.slugs)
        if rids is not None:
            wanted = set(rids)
            candidate_slugs = {
                p.slug for p in rostered.profiles if getattr(p, "rid", None) in wanted
            }
        if require_topics:
            candidate_slugs &= self._topic_allowed_slugs(require_topics)
        if allowed is not None and candidate_slugs:
            candidate_slugs &= set(allowed([rostered.by_slug[s] for s in sorted(candidate_slugs)]))
        if not candidate_slugs:
            return []

        vectors = self._store.centroids
        # Embedding the query is an outside call: hold no pooled connection meanwhile.
        release = getattr(self._store, "release_connection", None)
        if callable(release):
            release()
        qvec = vectors.embed_query(text)
        roster, matrix = vectors.snapshot()
        sims = matrix @ qvec  # cosine to all, (n,)
        slugs = roster.slugs

        # Per-call memo: topic labels repeat heavily across profiles.
        label_vecs: dict[str, "np.ndarray"] = {}

        survivors = self._survivors(sims, roster, candidate_slugs, prefilter=prefilter, k=k)
        candidates = [roster.by_slug[slugs[i]] for i in survivors]
        tiers = viewers(candidates) if viewers is not None else None
        matches = [
            self._match_for(
                prof,
                text,
                qvec,
                float(sims[i]),
                label_vecs=label_vecs,
                topk_chunks=topk_chunks,
                normalize=normalize,
                tier=None if tiers is None else tiers.get(prof.slug, "public"),
            )
            for i, prof in zip(survivors, candidates)
        ]
        if interests:
            matches = self._apply_topic_scores(matches, interests, topic_alpha)

        matches.sort(key=lambda m: -m.score)
        if diversify and len(matches) > k:
            matches = self.diversify(matches, k=k, lambda_=lambda_)
        return matches[:k]

    def _topic_allowed_slugs(self, require_topics: list[str]) -> set[str]:
        """The slugs claiming at least one of ``require_topics``.

        An OpenAlex topic id matches the profiles whose typed interests carry
        that topic (and do not weigh it at 0 or below); anything else is a
        label looked up in the cached topic index.
        """
        ids = {m.group(1).upper() for t in require_topics if (m := _TOPIC_ID_RE.match(t.strip()))}
        labels = [t for t in require_topics if not _TOPIC_ID_RE.match(t.strip())]
        allowed: set[str] = set()
        if ids:
            for prof in self._rostered().profiles:
                if ids & _profile_topic_codes(prof):
                    allowed.add(prof.slug)
        if labels:
            idx = self.topics()
            for t in labels:
                for p in idx.get(t.lower(), []):
                    allowed.add(p.slug)
        return allowed

    @staticmethod
    def _apply_topic_scores(
        matches: list[Match], interests: "Sequence[ResearchInterest]", alpha: float
    ) -> list[Match]:
        """Add ``alpha * topic_score`` to each match; drop hard-excluded ones."""
        wanted = {
            e.concept.code
            for e in effective_interests(interests)
            if not e.concept.unmapped
            and e.concept.system == OPENALEX_SYSTEM
            and (e.weight is None or e.weight > 0)
        }
        kept: list[Match] = []
        for m in matches:
            codes = _profile_topic_codes(m.profile)
            ts = topic_score(codes, interests)
            if ts is None:
                continue
            m.score += alpha * ts
            m.evidence.matched_topics = sorted(codes & wanted)
            kept.append(m)
        return kept

    def _survivors(
        self,
        sims,
        roster: "_Roster",
        candidate_slugs: set[str],
        *,
        prefilter: int,
        k: int,
    ) -> list[int]:
        """Matrix row indices that pass the filter, best-scoring first, capped."""
        survivor_idx = [i for i, s in enumerate(roster.slugs) if s in candidate_slugs]
        survivor_idx.sort(key=lambda i: -float(sims[i]))
        return survivor_idx[: max(prefilter, k)]

    def _overlapping_topics(
        self,
        prof: ResearcherProfile,
        qvec,
        label_vecs: dict[str, "np.ndarray"],
        *,
        threshold: float = 0.5,
    ) -> list[str]:
        """The profile's cached topic labels close enough to the query to be evidence.

        ``label_vecs`` is the caller's per-query memo of label -> unit vector.
        """
        try:
            topics = prof.topics.get(method="cached")
            overlap = []
            for t in topics:
                if not t.label:
                    continue
                vec = label_vecs.get(t.label)
                if vec is None:
                    vec = self._store.centroids.embed_query(t.label)
                    label_vecs[t.label] = vec
                if float(vec @ qvec) >= threshold:
                    overlap.append(t.label)
            return overlap
        except (
            IndexNotBuiltError,
            OSError,
            json.JSONDecodeError,
            MissingEmbeddingBackendError,
            CapabilityUnavailableError,
        ):
            # A remote profile has no ``.cache/topics.json``; overlap is only
            # supporting evidence.
            return []

    def _match_for(
        self,
        prof: ResearcherProfile,
        text: str,
        qvec,
        centroid_score: float,
        *,
        label_vecs: dict[str, "np.ndarray"],
        topk_chunks: int,
        normalize: bool,
        tier: ViewerTier | None = None,
    ) -> Match:
        """Score one surviving profile and gather the evidence behind that score.

        ``tier`` is the caller's tier for it; ``None`` scores every chunk.
        """
        try:
            hits = self._visible_top_hits(prof, text, qvec, topk_chunks, tier)
        except (IndexNotBuiltError, MissingEmbeddingBackendError):
            # No vectors: no chunk evidence, centroid score only.
            hits = []
        mean_chunk_score = float(np.mean([h.score for h in hits])) if hits else 0.0
        raw = 0.5 * centroid_score + 0.5 * mean_chunk_score

        top_papers = []
        seen = set()
        for h in hits:
            if h.source_type in PAPER_CHUNK_TYPES and h.source_id not in seen:
                seen.add(h.source_id)
                top_papers.append(h.source_id)

        evidence = MatchEvidence(
            top_chunks=hits,
            top_papers=top_papers,
            overlapping_topics=self._overlapping_topics(prof, qvec, label_vecs),
            centroid_score=centroid_score,
        )
        score = self._normalized_score(prof, raw) if normalize else raw
        return Match(profile=prof, score=score, evidence=evidence)

    def _visible_top_hits(
        self,
        prof: ResearcherProfile,
        text: str,
        qvec,
        k: int,
        tier: ViewerTier | None,
    ) -> list:
        """The top ``k`` chunk hits the viewer may see, best first.

        Fetches wider until ``k`` visible hits are found or the index runs
        out, so hidden chunks never displace visible ones from the top ``k``.
        Rank-only chunks (interest seeds, private documents) are never evidence.

        ``qvec`` is the query vector :meth:`rank` already embedded. An index
        that searches by vector (the SQL and HTTP stores) reuses it when it is
        in the same space and size, so a ``/match`` embeds its query once
        instead of once per candidate; any other index embeds ``text`` itself.
        """
        index = self._store.vector_index(prof.slug)
        encoder = getattr(self._store.centroids.backend, "name", None)
        by_vector = (
            hasattr(index, "search_vector")
            and same_space(encoder, index.backend_spec)
            and int(qvec.shape[0]) == int(index.dim)
        )
        md = getattr(prof, "metadata", None)
        fetch = max(k, 1)
        while True:
            hits = list(
                index.search_vector(qvec, k=fetch) if by_vector else index.search(text, k=fetch)
            )
            visible = [h for h in hits if h.source_type not in RANK_ONLY_SOURCE_TYPES]
            if tier is not None:
                tiers = chunk_source_tiers(md, {(h.source_type, h.source_id) for h in visible})
                visible = [
                    h for h in visible if tier_allows(tier, tiers[(h.source_type, h.source_id)])
                ]
            if len(visible) >= k or len(hits) < fetch:
                return visible[:k]
            fetch *= 4

    def _normalized_score(self, prof: ResearcherProfile, raw: float) -> float:
        """``raw`` mapped through the profile's calibration, or ``raw`` if that fails."""
        try:
            return normalize_score(raw, ensure_calibration(prof))
        except Exception:
            # Fail soft (a broken calibration must not 500 /match) but loudly:
            # a raw score ranked against normalized peers is a corrupt ordering.
            logger.warning(
                "calibration failed for %s; falling back to an UNCALIBRATED "
                "raw score (this profile is not comparable to normalized peers)",
                prof.slug,
                exc_info=True,
            )
            return raw

    # ------------------------------------------------------------------
    # Diversification
    # ------------------------------------------------------------------

    def diversify(
        self,
        matches: list[Match],
        k: int = 5,
        lambda_: float = 0.5,
    ) -> list[Match]:
        """Re-order by maximal marginal relevance: relevant but not redundant."""
        if not matches:
            return []
        # Lazy; see tests/test_guardrails.py::test_match_path_does_not_pull_sklearn.
        from ..embeddings.rank import mmr_indices

        roster, centroids = self._store.centroids.snapshot()
        slug_to_idx = {s: i for i, s in enumerate(roster.slugs)}
        vectors = [
            centroids[slug_to_idx[m.profile.slug]] if m.profile.slug in slug_to_idx else None
            for m in matches
        ]
        chosen = mmr_indices([m.score for m in matches], vectors, k=k, lambda_=lambda_)
        return [matches[i] for i in chosen]

    # ------------------------------------------------------------------
    # Topics
    # ------------------------------------------------------------------

    def topics(self) -> dict[str, list[ResearcherProfile]]:
        """Topic label -> the profiles claiming it. Also written to disk."""
        cache_path = self.topics_cache_path
        out: dict[str, list[ResearcherProfile]] = {}
        for p in self._rostered().profiles:
            try:
                topics = p.topics.get(method="cached")
            except (
                IndexNotBuiltError,
                OSError,
                json.JSONDecodeError,
                CapabilityUnavailableError,
            ):
                topics = []
            for t in topics:
                key = (t.label or "").lower().strip()
                if not key:
                    continue
                out.setdefault(key, []).append(p)
        if cache_path is None:
            return out
        try:
            payload = {
                "version": 1,
                "computed_at": now_iso(),
                "merge_threshold": 0.85,
                "index": {k: [p.slug for p in v] for k, v in out.items()},
            }
            cache_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError:
            pass
        return out

    # ------------------------------------------------------------------
    # Cluster
    # ------------------------------------------------------------------

    def cluster(self, k: int | None = None) -> dict[str, list[ResearcherProfile]]:
        """Group profiles by centroid; each group is named for its exemplar."""
        if not self._rostered().profiles:
            return {}
        roster, centroids = self._store.centroids.snapshot()
        profiles = roster.profiles
        if not profiles:
            return {}
        if k is None:
            k = max(2, int(math.sqrt(len(profiles))))
        k = max(1, min(k, len(profiles)))
        # Lazy: scikit-learn is a heavy optional extra.
        try:
            from sklearn.cluster import KMeans
        except ImportError as e:
            raise RuntimeError(
                "clustering requires scikit-learn; requires the 'topics' extra, "
                "see the install instructions in the README"
            ) from e
        if len(centroids) == 0:
            return {}
        km = KMeans(n_clusters=k, n_init=10, random_state=0)
        labels = km.fit_predict(centroids)
        groups: dict[int, list[int]] = {}
        for i, lbl in enumerate(labels):
            groups.setdefault(int(lbl), []).append(i)
        out: dict[str, list[ResearcherProfile]] = {}
        cluster_centers = km.cluster_centers_
        for lbl, members in groups.items():
            center = cluster_centers[lbl]
            center_n = max(float(np.linalg.norm(center)), 1e-12)
            center_unit = center / center_n
            sims = [float(centroids[i] @ center_unit) for i in members]
            best_local = int(np.argmax(sims))
            name = f"like-{profiles[members[best_local]].slug}"
            out[name] = [profiles[i] for i in members]
        return out


__all__ = ["MatchManager"]
