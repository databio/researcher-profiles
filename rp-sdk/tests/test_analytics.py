"""Cross-profile ranking off a store, and the score calibration under it.

``store.match`` / ``store.centroids`` / ``store.indexes`` answer questions
across every profile in a store; ``calibration`` is what makes a raw
``match.rank`` score comparable between peers. They live together because a
calibration bug only ever shows up as a bad ranking.

Identity resolution (``resolve_slug`` / ``profiles_about`` / ``path_for`` /
``write_lookup_index`` and duplicate-rid detection) is the store's own job and
is tested in ``test_store.py``.
"""

import json
import logging
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from researcher_profiles.analytics.centroids import CentroidManager
from researcher_profiles.embeddings.cache import SearchHit
from researcher_profiles.generative import calibration as cal
from researcher_profiles.store import FilesystemProfileStore, ProfileNotFoundError
from researcher_profiles.utils.paths import cache_dir

from .factories import tei_answer, write_papers, write_profile

# --------------------------------------------------------------------------
# The roster the analytics compute over
# --------------------------------------------------------------------------


@pytest.fixture
def registry_root(fixture_profiles_root):
    """A profiles root containing the two synthetic fixture profiles."""
    return fixture_profiles_root("jane-doe", "john-smith")


def test_the_roster_holds_every_profile_slug_sorted(registry_root):
    assert FilesystemProfileStore(registry_root)._rostered().slugs == ["jane-doe", "john-smith"]


def test_the_roster_skips_non_profile_and_dot_dirs(registry_root):
    # A dir without profile.jsonld and a dotdir must both be ignored.
    (registry_root / "not-a-profile").mkdir()
    (registry_root / ".hidden").mkdir()
    (registry_root / ".hidden" / "profile.jsonld").write_text("{}")
    roster = FilesystemProfileStore(registry_root)._rostered()
    assert set(roster.slugs) == {"jane-doe", "john-smith"}


def test_the_roster_keeps_unindexed_profiles(registry_root):
    """An unindexed profile stays rostered with a zero row, so it can never rank."""
    store = FilesystemProfileStore(registry_root)
    assert not any(store.has_vector_index(s) for s in store.list_slugs())
    assert len(store._rostered()) == 2


# --------------------------------------------------------------------------
# Lite profiles: abstracts, not summaries
# --------------------------------------------------------------------------


def _write_lite_profile(root: Path, slug: str = "lite-researcher") -> Path:
    """A lite profile bundle: papers.jsonld with abstracts, no summaries/persona."""
    p = root / slug
    (p / "sources").mkdir(parents=True)
    write_profile(p, name="Lite Researcher", rid="0000-0001-2345-6789", level="lite")
    write_papers(
        p,
        [
            {
                "paper_id": "paper2020a",
                "title": "A method paper",
                "abstract": "We develop a new ATAC-seq peak caller with better recall.",
            },
            {
                "paper_id": "paper2021b",
                "title": "Another paper",
                "abstract": "A single-cell chromatin accessibility atlas of the cortex.",
            },
        ],
    )
    return p


def _write_index(profile_dir: Path, rows: list[tuple[str, str]]) -> None:
    """Write a minimal embeddings.sqlite holding (source_type, source_id) chunks."""
    cache = cache_dir(profile_dir)
    cache.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(cache / "embeddings.sqlite"))
    try:
        conn.execute("CREATE TABLE chunks (source_type TEXT, source_id TEXT, text TEXT)")
        conn.executemany(
            "INSERT INTO chunks (source_type, source_id, text) VALUES (?, ?, 'x')",
            rows,
        )
        conn.execute("CREATE TABLE index_meta (key TEXT, value TEXT)")
        conn.execute("INSERT INTO index_meta (key, value) VALUES ('backend_name', 'fake:tiny')")
        conn.commit()
    finally:
        conn.close()


# A lite index yields paper_abstract hits, never paper_summary.
_ABSTRACT_HITS = [
    SearchHit(
        text="We develop a new ATAC-seq peak caller with better recall.",
        source_type="paper_abstract",
        source_id="paper2020a",
        chunk_index=0,
        section=None,
        cosine=0.64,
        score=0.82,
    ),
    SearchHit(
        text="A single-cell chromatin accessibility atlas of the cortex.",
        source_type="paper_abstract",
        source_id="paper2021b",
        chunk_index=0,
        section=None,
        cosine=0.42,
        score=0.71,
    ),
]

# Two chunks of the same paper: the paper id must not be reported twice.
_DUPE_CHUNK_HITS = [
    SearchHit(
        text="chunk one",
        source_type="paper_abstract",
        source_id="paper2020a",
        chunk_index=0,
        section=None,
        cosine=0.8,
        score=0.9,
    ),
    SearchHit(
        text="chunk two",
        source_type="paper_abstract",
        source_id="paper2020a",
        chunk_index=1,
        section=None,
        cosine=0.6,
        score=0.8,
    ),
]

# The full/deep shape: a paper_summary hit alongside a non-paper chunk type.
_MIXED_HITS = [
    SearchHit(
        text="summary",
        source_type="paper_summary",
        source_id="paper2019z",
        chunk_index=0,
        section=None,
        cosine=0.8,
        score=0.9,
    ),
    SearchHit(
        text="soul",
        source_type="soul",
        source_id="SOUL",
        chunk_index=0,
        section=None,
        cosine=0.0,
        score=0.5,
    ),
]


class TestLitePapers:
    """Lite profiles index paper abstracts, not summaries. Pins three past bugs:

    1. ``match.rank`` built ``top_papers`` from ``paper_summary`` only.
    2. ``indexes.coverage`` counted ``n_papers`` from ``paper_summary`` only.
    3. A calibration failure was swallowed, ranking a raw score against normalized peers.
    """

    @pytest.fixture
    def lite_store(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FilesystemProfileStore:
        """A single-lite-profile store with embedding + search stubbed out."""
        root = tmp_path / "profiles"
        root.mkdir()
        _write_lite_profile(root)
        store = FilesystemProfileStore(root)

        # Stub the embedding surface: no model, no GPU, no network. ``snapshot``
        # is what ranking reads, because the roster and the matrix have to be
        # handed over together or a row could name the wrong profile.
        unit = np.array([1.0, 0.0], dtype=np.float32)
        _stub_matrix(monkeypatch, lambda: np.array([unit], dtype=np.float32))
        monkeypatch.setattr(CentroidManager, "embed_query", lambda self, text: unit)

        _stub_search(store, monkeypatch, _ABSTRACT_HITS)
        return store

    # ----------------------------------------------------------------------
    # Bug 1: match.rank built top_papers from paper_summary only
    # ----------------------------------------------------------------------

    @pytest.mark.parametrize(
        "hits, expected",
        [
            (_ABSTRACT_HITS, ["paper2020a", "paper2021b"]),
            (_DUPE_CHUNK_HITS, ["paper2020a"]),
            (_MIXED_HITS, ["paper2019z"]),
        ],
        ids=["lite-abstracts", "dedupes-chunks", "paper-summary-evidence"],
    )
    def test_rank_top_papers(
        self,
        lite_store: FilesystemProfileStore,
        monkeypatch: pytest.MonkeyPatch,
        hits: list[SearchHit],
        expected: list[str],
    ) -> None:
        """Match evidence collects every paper chunk type, once per paper."""
        _stub_search(lite_store, monkeypatch, hits)
        matches = lite_store.match.rank(
            "chromatin accessibility ATAC-seq", k=3, normalize=False, diversify=False
        )
        assert len(matches) == 1
        assert matches[0].evidence.top_papers == expected

    @pytest.mark.parametrize("source_type", ["seed_abstract", "private_document"])
    def test_a_rank_only_chunk_is_never_match_evidence(
        self, lite_store: FilesystemProfileStore, monkeypatch: pytest.MonkeyPatch, source_type: str
    ) -> None:
        """Seed and private document chunks shape the centroid only: never a top chunk or paper."""
        hidden = SearchHit(
            text="A paper the researcher follows.",
            source_type=source_type,
            source_id="W77",
            chunk_index=0,
            section=None,
            cosine=0.99,
            score=0.99,
        )
        _stub_search(lite_store, monkeypatch, [hidden, *_ABSTRACT_HITS])
        [match] = lite_store.match.rank("chromatin", k=3, normalize=False, diversify=False)
        assert source_type not in {h.source_type for h in match.evidence.top_chunks}
        assert match.evidence.top_papers == ["paper2020a", "paper2021b"]

    # ----------------------------------------------------------------------
    # The topic component: the query's typed interests against a candidate's
    # OpenAlex topics
    # ----------------------------------------------------------------------

    @staticmethod
    def _topic(code: str, weight: float | None, method: str = "declared") -> dict:
        entry = {
            "concept": {
                "@id": f"https://openalex.org/{code}",
                "system": "https://openalex.org/topics",
                "code": code,
                "display": code,
            },
            "method": method,
            "generator": "user" if method == "declared" else "openalex-topics@2026-09",
            "assertedAt": "2026-09-25T12:00:00Z",
        }
        if weight is not None:
            entry["weight"] = weight
        else:
            entry["evidence"] = {"papers": ["W1"], "share": 0.5}
        return entry

    def test_rank_topic_boost_hard_exclude_and_require_topic_ids(
        self, lite_store: FilesystemProfileStore
    ) -> None:
        from researcher_profiles.schema import ResearchInterest

        doc_path = lite_store.root / "lite-researcher" / "profile.jsonld"
        doc = json.loads(doc_path.read_text())
        doc["rp:researchInterests"] = [self._topic("T10222", None, method="inferred")]
        doc_path.write_text(json.dumps(doc))

        def rank(**kw):
            return lite_store.match.rank("chromatin", k=3, normalize=False, diversify=False, **kw)

        def query(weight):
            return [ResearchInterest.model_validate(self._topic("T10222", weight))]

        [plain] = rank()
        [boosted] = rank(interests=query(1), topic_alpha=0.2)
        assert boosted.score == pytest.approx(plain.score + 0.2)
        assert boosted.evidence.matched_topics == ["T10222"]
        assert rank(interests=query(-1)) == []
        assert [m.profile.slug for m in rank(require_topics=["T10222"])] == ["lite-researcher"]
        assert rank(require_topics=["T11289"]) == []

    # ----------------------------------------------------------------------
    # Bug 2: indexes.coverage counted n_papers from paper_summary only
    # ----------------------------------------------------------------------

    @pytest.mark.parametrize(
        "slug, rows, n_chunks, n_papers",
        [
            (
                "lite-researcher",
                [
                    ("paper_abstract", "paper2020a"),
                    ("paper_abstract", "paper2021b"),
                    ("paper_abstract", "paper2021b"),  # second chunk, same paper
                ],
                3,
                2,
            ),
            (
                "mixed-researcher",
                [
                    ("paper_summary", "paperA"),
                    ("paper_abstract", "paperA"),  # same paper, both forms
                    ("paper_abstract", "paperB"),
                    ("soul", "SOUL"),  # not a paper
                ],
                4,
                2,
            ),
        ],
        ids=["lite-abstracts-only", "mixed-chunk-types"],
    )
    def test_coverage_paper_counts(
        self,
        tmp_path: Path,
        slug: str,
        rows: list[tuple[str, str]],
        n_chunks: int,
        n_papers: int,
    ) -> None:
        """Summaries and abstracts both count, once per source_id; non-paper chunks never count."""
        root = tmp_path / "profiles"
        root.mkdir()
        prof_dir = _write_lite_profile(root, slug=slug)
        _write_index(prof_dir, rows)

        store = FilesystemProfileStore(root)
        (report,) = store.indexes.coverage()
        assert report["has_index"] is True
        assert report["n_chunks"] == n_chunks
        assert report["n_papers"] == n_papers
        # The typed form a caller can use without re-parsing the dicts.
        stats = store.indexes.stats()
        assert stats[slug].n_chunks == n_chunks
        assert stats[slug].n_papers == n_papers
        assert stats[slug].backend_name == "fake:tiny"

    # ----------------------------------------------------------------------
    # Bug 3: calibration failure was swallowed silently
    # ----------------------------------------------------------------------

    def test_calibration_failure_warns_and_falls_back_to_the_raw_score(
        self,
        lite_store: FilesystemProfileStore,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        def _boom(prof):
            raise RuntimeError("calibration exploded on an abstract-only index")

        monkeypatch.setattr("researcher_profiles.analytics.match.ensure_calibration", _boom)

        raw = lite_store.match.rank("chromatin", k=3, normalize=False, diversify=False)
        with caplog.at_level(logging.WARNING, logger="researcher_profiles.analytics.match"):
            fallback = lite_store.match.rank("chromatin", k=3, normalize=True, diversify=False)

        messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("UNCALIBRATED" in m and "lite-researcher" in m for m in messages)
        assert len(fallback) == 1
        assert fallback[0].score == pytest.approx(raw[0].score)

    def test_successful_calibration_emits_no_warning(
        self,
        lite_store: FilesystemProfileStore,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The calibration warning fires only on failure, not on every normalized rank."""
        monkeypatch.setattr(
            "researcher_profiles.analytics.match.ensure_calibration", lambda prof: object()
        )
        monkeypatch.setattr(
            "researcher_profiles.analytics.match.normalize_score", lambda raw, cal: 0.5
        )

        with caplog.at_level(logging.WARNING, logger="researcher_profiles.analytics.match"):
            matches = lite_store.match.rank("chromatin", k=3, normalize=True, diversify=False)

        assert matches[0].score == pytest.approx(0.5)
        assert not [r for r in caplog.records if "UNCALIBRATED" in r.getMessage()]


class TestRankFilters:
    """``rank(allowed=..., rids=...)`` filter BEFORE the prefilter and ``k`` cuts.

    Filtering after them (what ``/match`` used to do) left a caller who sees a
    few profiles of a large store with a thin or empty ranking.
    """

    #: Slug-sorted, best centroid first: the matrix rows below follow this order.
    PEOPLE = [
        ("a-best", "0000-0001-2345-6789", 0.9),
        ("b-good", "0000-0002-1825-0097", 0.8),
        ("c-weak", "0000-0004-1415-9266", 0.3),
        ("d-weakest", "0000-0003-1415-9269", 0.2),
    ]

    @pytest.fixture
    def store(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FilesystemProfileStore:
        root = tmp_path / "profiles"
        for slug, rid, _sim in self.PEOPLE:
            write_profile(root / slug, name=slug, rid=rid)
        store = FilesystemProfileStore(root)
        rows = [[sim, float(np.sqrt(1 - sim * sim))] for _s, _r, sim in self.PEOPLE]
        _stub_matrix(monkeypatch, lambda: np.array(rows, dtype=np.float32))
        unit = np.array([1.0, 0.0], dtype=np.float32)
        monkeypatch.setattr(CentroidManager, "embed_query", lambda self, text: unit)
        _stub_search(store, monkeypatch, _ABSTRACT_HITS)
        _stub_topics(monkeypatch)
        return store

    def _rank(self, store, **kw) -> list[str]:
        matches = store.match.rank("q", k=2, prefilter=2, normalize=False, diversify=False, **kw)
        return [m.profile.slug for m in matches]

    def test_a_caller_who_sees_only_the_weakest_still_gets_k(self, store):
        asked: list[list[str]] = []

        def allowed(profs):
            asked.append([p.slug for p in profs])
            return {"c-weak", "d-weakest"}

        assert self._rank(store) == ["a-best", "b-good"]
        assert self._rank(store, allowed=allowed) == ["c-weak", "d-weakest"]
        assert asked == [[slug for slug, _r, _s in self.PEOPLE]]  # asked once, for all

    def test_rids_restrict_the_candidates_before_the_cut(self, store):
        rids = [self.PEOPLE[1][1], self.PEOPLE[3][1]]
        assert self._rank(store, rids=rids) == ["b-good", "d-weakest"]
        assert self._rank(store, rids=rids, allowed=lambda profs: {"d-weakest"}) == ["d-weakest"]
        assert self._rank(store, rids=[]) == []


# --------------------------------------------------------------------------
# Construction purity and the centroid cache
# --------------------------------------------------------------------------


def _write_indexed_profile(root: Path, slug: str, rid: str) -> Path:
    """A profile with a minimal hand-built ``embeddings.sqlite``."""
    prof_dir = root / slug
    prof_dir.mkdir(parents=True)
    write_profile(prof_dir, name=slug.replace("-", " ").title(), rid=rid)
    _write_index(prof_dir, [("paper_summary", f"{slug}-paper")])
    return prof_dir


_RIDS = [
    "0000-0001-2345-6789",
    "0000-0002-1825-0097",
    "0000-0004-1415-9266",
]


class _StubVectorIndex:
    """A ``VectorIndex`` whose ``search`` returns fixed hits. No model, no GPU."""

    backend_spec = "fake:tiny"

    def __init__(self, hits):
        self._hits = hits

    def search(self, query: str, k: int = 5):  # noqa: ARG002 - fixed hits
        return self._hits

    def centroid(self):  # pragma: no cover - the matrix is stubbed separately
        raise AssertionError("the centroid matrix should be stubbed, not computed")


def _stub_search(store, monkeypatch: pytest.MonkeyPatch, hits) -> None:
    """Make every profile's chunk search return ``hits``, through the store."""
    monkeypatch.setattr(store, "vector_index", lambda ref: _StubVectorIndex(hits))


def _stub_matrix(monkeypatch: pytest.MonkeyPatch, make_matrix) -> None:
    """Stub ``snapshot`` (not ``matrix``): ranking reads roster and matrix as one pair."""
    monkeypatch.setattr(
        CentroidManager,
        "snapshot",
        lambda self: (self._rostered(), make_matrix()),
    )


def _stub_topics(monkeypatch: pytest.MonkeyPatch) -> None:
    """No topic evidence. These fixtures' hand-built indexes hold no vectors."""
    from researcher_profiles.analytics.match import MatchManager

    monkeypatch.setattr(
        MatchManager, "_overlapping_topics", lambda self, prof, qvec, label_vecs, **kw: []
    )


def _stub_centroids(store, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Stub the store's centroids with cheap unit vectors; return the list of slugs asked."""
    asked: list[str] = []

    def _centroid(ref: str):
        # Re-derived per call, not captured at stub time: a profile created
        # after the stub is installed still has to get a row.
        asked.append(ref)
        v = np.zeros(4, dtype=np.float32)
        v[store.list_slugs().index(ref) % 4] = 1.0
        return v

    monkeypatch.setattr(store, "centroid", _centroid)
    return asked


@pytest.fixture
def two_indexed_root(tmp_path: Path) -> Path:
    """Profiles ``one`` and ``two``, each with a hand-built index."""
    root = tmp_path / "profiles"
    root.mkdir()
    _write_indexed_profile(root, "one", _RIDS[0])
    _write_indexed_profile(root, "two", _RIDS[1])
    return root


class TestConstructionIsPure:
    """Building a store, or a roster over it, reads; it never writes ``.cache/index.json``."""

    def test_loading_writes_no_lookup_index(self, tmp_path: Path):
        root = tmp_path / "profiles"
        root.mkdir()
        _write_indexed_profile(root, "one", _RIDS[0])
        store = FilesystemProfileStore(root)
        assert store.list_slugs() == ["one"]
        assert len(store._rostered()) == 1
        assert not (root / ".cache" / "index.json").exists()
        path = store.write_lookup_index()
        assert path.is_file()
        assert json.loads(path.read_text())["by_rid"] == {_RIDS[0]: "one"}

    def test_backend_spec_comes_from_the_indexes(self, tmp_path: Path):
        root = tmp_path / "profiles"
        root.mkdir()
        _write_indexed_profile(root, "one", _RIDS[0])
        assert FilesystemProfileStore(root).backend_spec == "fake:tiny"

    def test_backend_spec_is_none_without_an_index(self, registry_root):
        assert FilesystemProfileStore(registry_root).backend_spec is None


class TestCentroidCache:
    """``store.centroids`` memoizes in process and caches on disk, and notices staleness."""

    def test_cold_computes_and_writes_the_npz(self, two_indexed_root: Path, monkeypatch):
        store = FilesystemProfileStore(two_indexed_root)
        asked = _stub_centroids(store, monkeypatch)
        assert not store.centroids.cache_path.exists()
        mat = store.centroids.matrix
        assert mat.shape == (2, 4)
        assert asked == ["one", "two"]
        assert store.centroids.cache_path.is_file()

    def test_warm_in_process_rereads_nothing(self, two_indexed_root: Path, monkeypatch):
        store = FilesystemProfileStore(two_indexed_root)
        _stub_centroids(store, monkeypatch)
        first = store.centroids.matrix

        def _boom(*a, **kw):
            raise AssertionError("the in-process memo was bypassed")

        monkeypatch.setattr(np, "load", _boom)
        assert store.centroids.matrix is first

    def test_warm_cross_process_reads_the_npz(self, two_indexed_root: Path, monkeypatch):
        store = FilesystemProfileStore(two_indexed_root)
        _stub_centroids(store, monkeypatch)
        expected = store.centroids.matrix

        fresh = FilesystemProfileStore(two_indexed_root)
        monkeypatch.setattr(
            fresh,
            "centroid",
            lambda ref: (_ for _ in ()).throw(
                AssertionError("recomputed instead of reading the cache")
            ),
        )
        assert np.allclose(fresh.centroids.matrix, expected)

    def test_an_index_newer_than_the_cache_forces_a_recompute(
        self, two_indexed_root: Path, monkeypatch
    ):
        store = FilesystemProfileStore(two_indexed_root)
        _stub_centroids(store, monkeypatch)
        _ = store.centroids.matrix
        newer = store.centroids.cache_path.stat().st_mtime + 60
        db = cache_dir(two_indexed_root / "one") / "embeddings.sqlite"
        import os

        os.utime(db, (newer, newer))

        fresh = FilesystemProfileStore(two_indexed_root)
        asked = _stub_centroids(fresh, monkeypatch)
        _ = fresh.centroids.matrix
        assert asked == ["one", "two"]

    def test_a_new_profile_forces_a_recompute(self, two_indexed_root: Path, monkeypatch):
        store = FilesystemProfileStore(two_indexed_root)
        _stub_centroids(store, monkeypatch)
        _ = store.centroids.matrix

        _write_indexed_profile(two_indexed_root, "three", _RIDS[2])
        fresh = FilesystemProfileStore(two_indexed_root)
        asked = _stub_centroids(fresh, monkeypatch)
        assert fresh.centroids.matrix.shape == (3, 4)
        assert asked == ["one", "three", "two"]

    def test_a_profile_with_no_index_makes_the_cache_stale(
        self, two_indexed_root: Path, monkeypatch
    ):
        store = FilesystemProfileStore(two_indexed_root)
        _stub_centroids(store, monkeypatch)
        _ = store.centroids.matrix
        (cache_dir(two_indexed_root / "one") / "embeddings.sqlite").unlink()

        fresh = FilesystemProfileStore(two_indexed_root)
        asked = _stub_centroids(fresh, monkeypatch)
        _ = fresh.centroids.matrix
        assert asked == ["one", "two"]

    def test_an_unbuilt_index_gets_a_zero_row_not_a_crash(
        self, two_indexed_root: Path, monkeypatch
    ):
        from researcher_profiles.embeddings import IndexNotBuiltError

        store = FilesystemProfileStore(two_indexed_root)
        _stub_centroids(store, monkeypatch)
        original = store.centroid

        def _one_boom(ref: str):
            if ref == "one":
                raise IndexNotBuiltError("no vectors")
            return original(ref)

        monkeypatch.setattr(store, "centroid", _one_boom)
        roster, mat = store.centroids.snapshot()
        assert mat.shape == (2, 4)
        assert not mat[roster.slugs.index("one")].any()
        assert mat[roster.slugs.index("two")].any()

    def test_invalidate_drops_the_memo_and_the_file(self, two_indexed_root: Path, monkeypatch):
        store = FilesystemProfileStore(two_indexed_root)
        asked = _stub_centroids(store, monkeypatch)
        _ = store.centroids.matrix
        assert len(asked) == 2

        store.centroids.invalidate()
        assert not store.centroids.cache_path.exists()
        _ = store.centroids.matrix
        assert len(asked) == 4


class TestWritesInvalidateTheSnapshot:
    """A write reaches the analytics with no manual invalidation, via the store's generation."""

    def test_a_create_through_the_store_widens_the_matrix(
        self, two_indexed_root: Path, monkeypatch
    ):
        from researcher_profiles.schema import ProfileDocument

        store = FilesystemProfileStore(two_indexed_root)
        _stub_centroids(store, monkeypatch)
        assert store.centroids.matrix.shape == (2, 4)
        assert store.get("one").rid == _RIDS[0]

        store.create(
            ProfileDocument(name="Three", rid=_RIDS[2], provenance="self_published"),
            slug="three",
        )

        # No invalidate() call anywhere: the generation moved, so the roster
        # and the matrix rebuilt themselves.
        assert store.centroids.matrix.shape == (3, 4)
        assert store._rostered().slugs == ["one", "three", "two"]
        assert store.get("three").rid == _RIDS[2]

    def test_a_delete_through_the_store_narrows_the_matrix(
        self, two_indexed_root: Path, monkeypatch
    ):
        store = FilesystemProfileStore(two_indexed_root)
        _stub_centroids(store, monkeypatch)
        assert store.centroids.matrix.shape == (2, 4)

        store.delete("one")

        assert store.centroids.matrix.shape == (1, 4)
        assert store._rostered().slugs == ["two"]
        with pytest.raises(ProfileNotFoundError):
            store.get("one")

    def test_a_write_through_a_handed_out_profile_moves_the_generation(
        self, two_indexed_root: Path
    ):
        """No store method is called here, so only the post-commit hook can see it."""
        store = FilesystemProfileStore(two_indexed_root)
        before = store.generation
        roster = store._rostered()

        store.get("one").save_soul("# rewritten with no store method anywhere\n")

        assert store.generation > before
        assert store._rostered() is not roster

    def test_ranking_reflects_a_write_with_no_invalidation(
        self, two_indexed_root: Path, monkeypatch, fake_backend
    ):
        store = FilesystemProfileStore(two_indexed_root)
        _stub_centroids(store, monkeypatch)
        _stub_search(store, monkeypatch, _ABSTRACT_HITS)
        _stub_topics(monkeypatch)
        unit = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        monkeypatch.setattr(CentroidManager, "embed_query", lambda self, text: unit)

        before = {m.profile.slug for m in store.match.rank("x", k=5, diversify=False)}
        assert before == {"one", "two"}

        store.delete("two")

        after = {m.profile.slug for m in store.match.rank("x", k=5, diversify=False)}
        assert after == {"one"}


class TestSqlStoreInvalidation:
    """The same contract on a store that mutates rows rather than directories."""

    def test_a_create_and_a_delete_are_both_seen(self, empty_sql_store):
        from researcher_profiles.schema import ProfileDocument

        store = empty_sql_store
        assert store._rostered().slugs == []
        gen = store.generation

        store.create(
            ProfileDocument(name="One", rid=_RIDS[0], provenance="self_published"), slug="one"
        )
        assert store.generation > gen
        assert store._rostered().slugs == ["one"]
        assert store.get("one").rid == _RIDS[0]

        store.delete("one")
        assert store._rostered().slugs == []

    def test_a_write_through_a_handed_out_profile_moves_the_generation(self, empty_sql_store):
        from researcher_profiles.schema import ProfileDocument

        store = empty_sql_store
        store.create(
            ProfileDocument(name="One", rid=_RIDS[0], provenance="self_published"), slug="one"
        )
        before = store.generation
        store.get("one").save_soul("# edited\n")
        assert store.generation > before


# --------------------------------------------------------------------------
# /match with a remote (tei:) query encoder over fastembed vectors
# --------------------------------------------------------------------------

_FASTEMBED_LABEL = "fastembed:all-MiniLM-L6-v2"
_TEI_QUERY = "chromatin accessibility and region set enrichment"


def _fastembed_indexed(root: Path, *, ingest_into=None) -> list[str]:
    """Two profiles indexed under the fastembed label with 384-d vectors; their slugs.

    ``ingest_into`` (a SQL store) also gets each one ``put``, which shreds the
    index into vector rows. Built with every backend lookup patched, so no
    ``tei:`` request is made.
    """
    from researcher_profiles import ResearcherProfile
    from researcher_profiles.embeddings.cache import SqliteEmbeddingIndex

    from .factories import FakeBackend, build_profile_dir, patch_embedding_backends

    encoder = FakeBackend(name=_FASTEMBED_LABEL, dim=384)
    slugs = {"ada-lovelace": "0000-0001-2345-6789", "grace-hopper": "0000-0002-1825-0097"}
    with pytest.MonkeyPatch.context() as mp:
        patch_embedding_backends(mp, encoder)
        for slug, rid in slugs.items():
            d = build_profile_dir(root / slug, name=slug.replace("-", " ").title(), rid=rid)
            SqliteEmbeddingIndex(d).build_index(backend=encoder)
            if ingest_into is not None:
                ingest_into.put(ResearcherProfile.from_files(d))
    return list(slugs)


class TestMatchWithTeiEncoder:
    """``tei:`` over ``fastembed:`` vectors on the SQL store: one embed per ``/match``,
    labels unchanged by a re-index, and an outage is a 503."""

    @pytest.fixture
    def tei_store(self, tmp_path, monkeypatch, tei_server, empty_sql_store):
        from .factories import use_tei_env

        slugs = _fastembed_indexed(tmp_path / "profiles", ingest_into=empty_sql_store)
        use_tei_env(monkeypatch)
        return empty_sql_store, slugs

    @staticmethod
    def _labels(store) -> set[str]:
        from sqlmodel import select

        from researcher_profiles.store.db import ChunkVectorRow, ProfileVectorRow

        with store.session() as s:
            rows = [*s.exec(select(ChunkVectorRow)), *s.exec(select(ProfileVectorRow))]
        return {r.backend_spec for r in rows}

    def _match(self, client):
        # Not include_chunks: on the SQL store that 500s (FlatHit has no text),
        # a separate, older bug. The chunk evidence is checked in Python.
        return client.post("/api/v1/match", json={"query": _TEI_QUERY})

    def test_match_embeds_the_query_once(self, tei_store, tei_server, make_api_client):
        store, _slugs = tei_store
        r = self._match(make_api_client(store))
        assert r.status_code == 200, r.text
        assert len(r.json()["matches"]) == 2
        assert tei_server.routes() == ["info", "embed"]
        assert tei_server.requests[-1].inputs == [_TEI_QUERY]

        ranked = store.match.rank(_TEI_QUERY, k=2, normalize=False, diversify=False)
        assert ranked[0].evidence.top_chunks, "the chunk re-rank did not run"
        assert tei_server.routes() == ["info", "embed", "embed"]

    def test_a_tei_reindex_keeps_the_fastembed_label(self, tei_store, tei_server, make_api_client):
        store, slugs = tei_store
        assert self._labels(store) == {_FASTEMBED_LABEL}
        assert store.refresh_vectors(slugs[0]) is True
        assert self._labels(store) == {_FASTEMBED_LABEL}
        assert store.backend_spec == _FASTEMBED_LABEL
        batches = [len(r.inputs) for r in tei_server.requests if r.route == "embed"]
        assert batches and max(batches) <= 64

        client = make_api_client(store)
        r = self._match(client)
        assert r.status_code == 200, r.text
        assert {m["slug"] for m in r.json()["matches"]} == set(slugs)
        for slug in slugs:
            r = client.post(f"/api/v1/profiles/{slug}/search", json={"query": _TEI_QUERY})
            assert r.status_code == 200, r.text
            assert r.json()["hits"]

    @pytest.mark.parametrize(
        "answer", [tei_answer(503), "ConnectError"], ids=["503", "connect-error"]
    )
    def test_an_outage_is_a_503_not_a_500(self, tei_store, tei_server, make_api_client, answer):
        import httpx

        from researcher_profiles.api._semantic import NOTE_NO_ENCODER

        store, slugs = tei_store
        failure = getattr(httpx, answer) if isinstance(answer, str) else answer
        tei_server.info_answer = tei_server.embed_default = failure
        before = self._labels(store), store.vector_index(slugs[0]).vectors.copy()

        client = make_api_client(store)
        r = self._match(client)
        assert r.status_code == 503, r.text
        assert r.json()["detail"] == "matching unavailable: the query encoder is not available"
        r = client.post(f"/api/v1/profiles/{slugs[0]}/search", json={"query": _TEI_QUERY})
        assert (r.status_code, r.json()["detail"]) == (503, NOTE_NO_ENCODER)

        assert store.refresh_vectors(slugs[0]) is False
        after = self._labels(store), store.vector_index(slugs[0]).vectors
        assert after[0] == before[0] and np.array_equal(after[1], before[1])


# --------------------------------------------------------------------------
# Score calibration
# --------------------------------------------------------------------------


class _FakeProfile:
    """The minimum a calibration read needs: somewhere to keep its cache."""

    def __init__(self, path):
        self.directory = path

    def require_directory(self, what):
        return self.directory


class TestCalibration:
    """Tests for the calibration module's pure (non-embedding) functions."""

    @pytest.mark.parametrize(
        "raw, stats, expected",
        [
            (float("nan"), {"mean": 0.0, "std": 1.0}, 0.0),
            (None, {"mean": 0.0, "std": 1.0}, 0.0),
            (1.0, {"mean": float("nan"), "std": 1.0}, 0.5),
        ],
        ids=[
            "nan_raw_scores_zero",
            "none_raw_scores_zero",
            "nan_stats_returns_half",
        ],
    )
    def test_normalize_score_degenerate_inputs(self, raw, stats, expected):
        assert cal.normalize_score(raw, stats) == expected  # type: ignore[arg-type]

    def test_normalize_score_is_bounded_monotonic_and_centered(self):
        c = {"mean": 0.0, "std": 0.1}
        raws = (-5.0, -0.2, -0.1, 0.0, 0.1, 0.2, 5.0)
        scores = [cal.normalize_score(raw, c) for raw in raws]
        assert all(0.0 <= s <= 1.0 for s in scores)
        assert scores == sorted(scores)
        by_raw = dict(zip(raws, scores))
        assert by_raw[-0.2] < by_raw[0.0] < by_raw[0.2]
        assert by_raw[0.0] == pytest.approx(0.5, abs=1e-9)

    @pytest.mark.parametrize(
        "version_offset, mean",
        [(None, None), (0, 0.1), (1, None)],
        ids=["missing", "roundtrip", "wrong-version"],
    )
    def test_load_calibration(self, tmp_path, version_offset, mean):
        if version_offset is not None:
            meta = cache_dir(tmp_path)
            meta.mkdir()
            payload = {
                "mean": 0.1,
                "std": 0.05,
                "scorer_version": cal.SCORER_VERSION + version_offset,
            }
            (meta / "calibration.json").write_text(json.dumps(payload), encoding="utf-8")
        loaded = cal.load_calibration(_FakeProfile(tmp_path))
        assert (loaded and loaded["mean"]) == mean

    def test_an_encoder_outage_writes_no_calibration(self, tmp_path, monkeypatch, tei_server):
        """Zeros scored during an outage would be cached until the scorer version changes."""
        from researcher_profiles import ResearcherProfile
        from researcher_profiles.embeddings import EmbeddingBackendUnavailableError

        from .factories import use_tei_env

        slug = _fastembed_indexed(tmp_path)[0]
        use_tei_env(monkeypatch)
        tei_server.info_answer = tei_answer(503)
        prof = ResearcherProfile.from_files(tmp_path / slug)
        with pytest.raises(EmbeddingBackendUnavailableError):
            cal.compute_calibration(prof)
        assert not (cache_dir(tmp_path / slug) / "calibration.json").exists()
