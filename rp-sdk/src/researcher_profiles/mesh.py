"""MeSH headings as an interest signal: count them over a person's papers, score works by them.

The MeSH counterpart of ``topic_prevalence`` / ``topic_score`` in
:mod:`researcher_profiles.openalex`. MeSH is much finer than OpenAlex topics,
but PubMed indexes a paper weeks to months after it appears, so most new works
have no headings yet. A work without headings is unknown and scores 0, never a
mismatch.

Pure: no HTTP. The pinned vocabulary loads on first use.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from typing import Any, NamedTuple

from . import vocab
from .openalex import _get
from .schema import InterestConcept, InterestEvidence, ResearchInterest, effective_interests

logger = logging.getLogger("researcher_profiles.mesh")

#: The generator prefix every MeSH-count entry carries; the pinned release
#: follows the ``@``. A rebuild replaces exactly the entries under this prefix.
MESH_GENERATOR = "pubmed-mesh"

# First guesses. The feed benchmark tunes the ones it can see.

#: What a minor heading counts, next to a major one (1.0).
MINOR_HEADING_WEIGHT = 0.3
#: How much an inferred entry's signal counts next to a declared weight.
INFERRED_MESH_FACTOR = 0.5
#: The part of a declared ancestor's weight that a descendant inherits.
MESH_ROLLUP_FACTOR = 0.5
#: Most inferred descriptors kept per person.
MESH_TOP_N = 20
#: Fewest papers that must carry a descriptor for it to be kept.
MESH_MIN_PAPERS = 2
#: Fewest papers with headings needed to infer anything. Keeps a stray
#: biomedical paper from giving a non-biomedical profile MeSH interests.
MESH_MIN_TAGGED = 3
#: Weakest :func:`mesh_signal` kept.
MESH_MIN_SIGNAL = 0.05


def mesh_signal(evidence: InterestEvidence | None) -> float:
    """How strongly a person's papers carry a descriptor, in ``[0, 1]``.

    The share of papers on which it is a major topic, plus the rest of its
    share at :data:`MINOR_HEADING_WEIGHT`. ``share`` alone would favor broad
    minor headings ("Mice", "Gene Expression Profiling").
    """
    if evidence is None or evidence.share is None:
        return 0.0
    major = evidence.major_share or 0.0
    return major + MINOR_HEADING_WEIGHT * (evidence.share - major)


def _headings(mesh: Iterable[Any] | None) -> dict[str, tuple[str, bool]]:
    """descriptor -> (name, major), each once; major when any repeat is."""
    out: dict[str, tuple[str, bool]] = {}
    for h in mesh or []:
        code = _get(h, "descriptor")
        name, major = out.get(code, ("", False))
        out[code] = (name or _get(h, "name") or "", major or bool(_get(h, "major")))
    return out


def mesh_prevalence(
    papers: Iterable[Any],
    *,
    top_n: int = MESH_TOP_N,
    min_papers: int = MESH_MIN_PAPERS,
    min_tagged: int = MESH_MIN_TAGGED,
    min_signal: float = MESH_MIN_SIGNAL,
    asserted_at: datetime | None = None,
) -> list[ResearchInterest]:
    """The MeSH descriptors a person's papers are mostly about, as inferred interests.

    Shares are over the papers that carry any heading, so a paper not indexed
    in MEDLINE neither helps nor hurts. Check tags ("Humans", "Adult") and
    places are skipped. Entries are ranked by :func:`mesh_signal` and, like
    ``topic_prevalence``'s, are ``method: inferred`` with **no weight**.

    A descriptor the pinned copy does not know (a newer MeSH year) is kept,
    with its heading's name and no ``version``, and logged.
    """
    tagged = [p for p in papers if _get(p, "mesh")]
    if len(tagged) < min_tagged:
        return []
    names: dict[str, str] = {}
    carrying: dict[str, list[str]] = {}
    major_papers: dict[str, int] = {}
    for i, p in enumerate(tagged):
        work = str(_get(p, "openalex_id") or _get(p, "paper_id") or i).rsplit("/", 1)[-1]
        for code, (name, major) in _headings(_get(p, "mesh")).items():
            if code in vocab.MESH_CHECK_TAGS or vocab.mesh_is_geographic(code):
                continue
            names[code] = names.get(code) or name
            carrying.setdefault(code, []).append(work)
            major_papers[code] = major_papers.get(code, 0) + major

    n = len(tagged)
    ranked: list[tuple[float, float, str, InterestEvidence]] = []
    for code, works in carrying.items():
        if len(works) < min_papers:
            continue
        share = round(len(works) / n, 4)
        evidence = InterestEvidence(
            papers=works, share=share, major_share=round(major_papers[code] / n, 4)
        )
        signal = mesh_signal(evidence)
        if signal >= min_signal:
            ranked.append((-signal, -share, code, evidence))
    ranked.sort(key=lambda r: r[:3])

    at = asserted_at or datetime.now(timezone.utc).replace(microsecond=0)
    return [
        ResearchInterest(
            concept=_concept(code, names[code]),
            method="inferred",
            generator=f"{MESH_GENERATOR}@{vocab.MESH_RELEASE}",
            assertedAt=at,
            evidence=evidence,
        )
        for _, _, code, evidence in ranked[:top_n]
    ]


def _concept(code: str, name: str) -> InterestConcept:
    concept = vocab.lookup(vocab.MESH_SYSTEM, code)
    if concept is not None:
        return concept
    logger.warning(
        "MeSH descriptor %s is not in the pinned copy (release %s); keeping it unversioned",
        code,
        vocab.MESH_RELEASE,
    )
    return InterestConcept.model_validate(
        {
            "@id": vocab.concept_iri(vocab.MESH_SYSTEM, code),
            "system": vocab.MESH_SYSTEM,
            "code": code,
            "display": name or code,
        }
    )


class _Contribution(NamedTuple):
    """What one of a work's headings adds to its score."""

    name: str
    value: float
    #: The declared ancestor the value was rolled up from.
    under: str | None = None
    #: The person declared -1 on this very descriptor.
    exclude: bool = False


def _contributions(
    work_mesh: Iterable[Any] | None, interests: Iterable[ResearchInterest]
) -> Iterator[_Contribution]:
    headings = _headings(work_mesh)
    if not headings:
        return
    by_code = {
        e.concept.code: e
        for e in effective_interests(interests)
        if not e.concept.unmapped and e.concept.system == vocab.MESH_SYSTEM
    }
    declared = {
        code: e for code, e in by_code.items() if e.method == "declared" and e.weight is not None
    }
    for code, (name, major) in headings.items():
        name = name or code
        h = 1.0 if major else MINOR_HEADING_WEIGHT
        if code in declared:
            weight = declared[code].weight
            yield _Contribution(name, weight * h, exclude=weight <= -1)
        elif code in by_code:
            # An exact entry of any kind blocks roll-up for its heading.
            signal = mesh_signal(by_code[code].evidence)
            yield _Contribution(name, INFERRED_MESH_FACTOR * signal * h)
        elif declared:
            ancestors = vocab.mesh_ancestors(code)
            above = [(ancestors[c], e.weight, c) for c, e in declared.items() if c in ancestors]
            if above:
                _, weight, nearest = min(above)
                under = declared[nearest].concept.text
                yield _Contribution(name, MESH_ROLLUP_FACTOR * weight * h, under=under)


def mesh_score(
    work_mesh: Iterable[Any] | None, interests: Iterable[ResearchInterest]
) -> float | None:
    """How a work's MeSH headings sit against a person's interests, in ``[-1, 1]``.

    Each heading adds at most one of these, at full strength when it is a major
    topic of the work and at :data:`MINOR_HEADING_WEIGHT` when it is not:

    - the weight the person declared on that descriptor. A declared -1 is a
      hard exclude, whether the heading is major or minor: the answer is
      ``None`` and the caller drops the work;
    - for any other entry on that descriptor, its :func:`mesh_signal` at
      :data:`INFERRED_MESH_FACTOR`;
    - with no entry on that descriptor, the weight declared on its nearest
      ancestor (the lower weight on a tie) at :data:`MESH_ROLLUP_FACTOR`.
      Indexers pick the most specific descriptor, so a declared broad one would
      otherwise match almost nothing. A rolled-up weight counts as inferred: a
      -1 above pushes the work down and never excludes it.

    So a declared 0 means "neutral here" even under a declared parent. The sum
    is clamped, to stay on the scale of one declared weight. A work with no
    headings, or a person with no MeSH entries, scores 0.
    """
    total = 0.0
    for c in _contributions(work_mesh, interests):
        if c.exclude:
            return None
        total += c.value
    return max(-1.0, min(1.0, total))


def mesh_matches(
    work_mesh: Iterable[Any] | None, interests: Iterable[ResearchInterest]
) -> list[str]:
    """The headings that raise a work under :func:`mesh_score`, largest first.

    Each is the heading's name, or ``"<name> (under <declared ancestor>)"``.
    """
    raising = [c for c in _contributions(work_mesh, interests) if c.value > 0]
    raising.sort(key=lambda c: -c.value)
    return [f"{c.name} (under {c.under})" if c.under else c.name for c in raising]


__all__ = [
    "INFERRED_MESH_FACTOR",
    "MESH_GENERATOR",
    "MESH_MIN_PAPERS",
    "MESH_MIN_SIGNAL",
    "MESH_MIN_TAGGED",
    "MESH_ROLLUP_FACTOR",
    "MESH_TOP_N",
    "MINOR_HEADING_WEIGHT",
    "mesh_matches",
    "mesh_prevalence",
    "mesh_score",
    "mesh_signal",
]
