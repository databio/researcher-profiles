"""MeSH as an interest signal: what a person's papers infer, and how a work scores."""

import pytest

from researcher_profiles import vocab
from researcher_profiles.mesh import (
    INFERRED_MESH_FACTOR,
    MESH_ROLLUP_FACTOR,
    MINOR_HEADING_WEIGHT,
    mesh_matches,
    mesh_prevalence,
    mesh_score,
    mesh_signal,
)
from researcher_profiles.openalex import work_mesh
from researcher_profiles.schema import MeshHeading, PaperRecord, ResearchInterest

NEOPLASMS = "D009369"
BY_SITE = "D009371"  # Neoplasms by Site, a child of Neoplasms
BREAST = "D001943"  # Breast Neoplasms, a child of Neoplasms by Site and Breast Diseases
BREAST_DISEASES = "D001941"
EPIGENOMICS = "D057890"
HUMANS = "D006801"
UNITED_STATES = "D014481"


def heading(code, major=True):
    return MeshHeading(descriptor=code, name=f"name {code}", major=major)


def interest(code, weight=None, *, method=None, share=None, major_share=None):
    return ResearchInterest.model_validate(
        {
            "concept": vocab.lookup(vocab.MESH_SYSTEM, code).model_dump(),
            "weight": weight,
            "method": method or ("declared" if weight is not None else "inferred"),
            "generator": "user" if weight is not None else "pubmed-mesh@2026",
            "assertedAt": "2026-12-08T12:00:00Z",
            "evidence": {"papers": ["W1"], "share": share, "major_share": major_share}
            if share
            else None,
        }
    )


def paper(wid, *mesh):
    return PaperRecord(title=wid, year=2024, openalex_id=wid, mesh=list(mesh))


class TestMeshScore:
    def test_a_work_without_headings_is_unknown_not_a_mismatch(self):
        assert mesh_score([], [interest(NEOPLASMS, -1), interest(BREAST, -0.5)]) == 0.0
        assert mesh_score([heading(BREAST)], []) == 0.0

    @pytest.mark.parametrize("major", [True, False])
    def test_only_a_declared_exact_minus_one_excludes(self, major):
        work = [heading(EPIGENOMICS), heading(BREAST, major)]
        assert mesh_score(work, [interest(BREAST, -1)]) is None

        h = 1.0 if major else MINOR_HEADING_WEIGHT
        above = mesh_score(work, [interest(NEOPLASMS, -1)])
        assert above == pytest.approx(-MESH_ROLLUP_FACTOR * h)
        # An inferred -1 is not the person saying "never".
        assert mesh_score(work, [interest(BREAST, -1, method="inferred")]) == 0.0

    def test_declared_and_inferred_headings_add_up_at_their_own_strength(self):
        interests = [
            interest(BREAST, 0.5),
            interest(EPIGENOMICS, share=0.5, major_share=0.2),
        ]
        signal = 0.2 + MINOR_HEADING_WEIGHT * 0.3
        assert mesh_signal(interests[1].evidence) == pytest.approx(signal)
        got = mesh_score([heading(BREAST, major=False), heading(EPIGENOMICS)], interests)
        assert got == pytest.approx(0.5 * MINOR_HEADING_WEIGHT + INFERRED_MESH_FACTOR * signal)

    def test_rollup_takes_the_nearest_ancestor(self):
        far_and_near = [interest(NEOPLASMS, 1), interest(BY_SITE, 0.4)]
        assert mesh_score([heading(BREAST)], far_and_near) == pytest.approx(
            MESH_ROLLUP_FACTOR * 0.4
        )
        # Two parents at the same distance: the lower weight counts.
        tie = [interest(BY_SITE, 1), interest(BREAST_DISEASES, -0.5)]
        assert mesh_score([heading(BREAST)], tie) == pytest.approx(-MESH_ROLLUP_FACTOR * 0.5)

    def test_rollup_ignores_inferred_ancestors(self):
        assert mesh_score([heading(BREAST)], [interest(NEOPLASMS, share=0.9)]) == 0.0

    @pytest.mark.parametrize(
        "exact", [interest(BREAST, 0), interest(BREAST)], ids=["declared-neutral", "inferred"]
    )
    def test_an_exact_entry_blocks_rollup(self, exact):
        assert mesh_score([heading(BREAST)], [interest(NEOPLASMS, 1), exact]) == 0.0

    def test_the_sum_is_clamped(self):
        both = [interest(BREAST, 1), interest(EPIGENOMICS, 1)]
        assert mesh_score([heading(BREAST), heading(EPIGENOMICS)], both) == 1.0

    def test_matches_name_what_raised_the_work_largest_first(self):
        interests = [
            interest(NEOPLASMS, 1),
            interest(EPIGENOMICS, 1),
            interest(BREAST_DISEASES, -0.5),
        ]
        work = [heading(BY_SITE), heading(EPIGENOMICS), heading(BREAST_DISEASES)]
        assert mesh_matches(work, interests) == [
            f"name {EPIGENOMICS}",
            f"name {BY_SITE} (under Neoplasms)",
        ]


class TestMeshPrevalence:
    def test_check_tags_and_places_never_become_interests(self):
        everywhere = (heading(HUMANS), heading(UNITED_STATES), heading(BREAST))
        got = mesh_prevalence([paper(f"W{i}", *everywhere) for i in range(4)])
        assert [e.concept.code for e in got] == [BREAST]

    def test_too_few_tagged_papers_infer_nothing(self):
        papers = [paper("W1", heading(BREAST)), paper("W2", heading(BREAST)), paper("W3")]
        assert mesh_prevalence(papers) == []

    def test_shares_are_over_tagged_papers_and_major_ranks_first(self):
        # Repeated qualifier rows: one heading, major because one row is.
        rows = [
            {"descriptor_ui": BREAST, "descriptor_name": "B", "is_major_topic": major}
            for major in (False, True, False)
        ]
        papers = [
            paper("W1", *work_mesh({"mesh": rows}), heading(EPIGENOMICS, False)),
            paper("W2", heading(BREAST, False), heading(EPIGENOMICS, False)),
            paper("W3", heading(EPIGENOMICS, False)),
            paper("W4", heading(NEOPLASMS)),  # on one paper only: below min_papers
            paper("W5"),  # no headings: neither helps nor hurts
        ]
        got = mesh_prevalence(papers)
        assert [
            (e.concept.code, e.evidence.share, e.evidence.major_share, e.evidence.papers)
            for e in got
        ] == [
            (BREAST, 0.5, 0.25, ["W1", "W2"]),
            (EPIGENOMICS, 0.75, 0.0, ["W1", "W2", "W3"]),
        ]
        assert all(e.weight is None and e.method == "inferred" for e in got)
        assert got[0].generator == f"pubmed-mesh@{vocab.MESH_RELEASE}"

    def test_a_descriptor_newer_than_the_pinned_copy_is_kept_unversioned(self, caplog):
        new = MeshHeading(descriptor="D999999999", name="New Heading", major=True)
        [entry] = mesh_prevalence([paper(f"W{i}", new) for i in range(3)])
        assert (entry.concept.display, entry.concept.version) == ("New Heading", None)
        assert "not in the pinned copy" in caplog.text
