"""Turn a profile into the plain dicts that the HTTP API and the published site both serve.

The dicts match the wire models in ``models/api.py``. Both the API and the
static publisher go through these functions, so a profile looks the same over
HTTP and on the published site.
"""

from collections.abc import Sequence
from typing import Any

import pydantic

from ..build_state import BuildState
from ..privacy import (
    DerivationCycleError,
    ViewerTier,
    effective_tiers,
    project_document,
    section_tiers,
    tier_allows,
)
from ..schema import (
    _VISIBILITY_ORDER,
    ProfileDocument,
    Visibility,
    strip_registry_issued_proofs,
)
from . import ResearcherProfile


def profile_summary_dict(prof: ResearcherProfile, viewer: ViewerTier) -> dict[str, Any]:
    """Produce the dict matching ``ProfileSummary`` (GET /api/v1/profiles).

    ``viewer`` has no default: a summary carries inline document fields, so a
    forgotten tier would publish them at every tier.
    """
    md = project_document(prof.metadata, viewer)
    counts = profile_counts(prof)
    paper_count = counts["paper_count"]
    fulltext_pct = (100.0 * counts["fulltext_count"] / paper_count) if paper_count else 0.0

    return {
        "slug": prof.slug,
        "rid": getattr(prof, "rid", None),
        "name": md.name,
        "level": prof.level,
        "affiliation": md.affiliation,
        "field": md.field,
        "paper_count": paper_count,
        "summary_count": counts["summary_count"],
        "fulltext_pct": fulltext_pct,
        "contaminated_count": counts["contaminated_count"],
        # From the projected document, so a withheld Clinical section never
        # shows through as true.
        "clinical": bool(md.therapeutic_areas)
        or _has_site_capabilities(md.site_capabilities)
        or _has_trials_part(prof.metadata, viewer),
    }


def profile_counts(prof: ResearcherProfile) -> dict[str, int]:
    """A profile's corpus counts: ``paper_count``, ``summary_count``,
    ``fulltext_count`` and ``contaminated_count``.

    The definitions a summary and a store's list columns share
    (``store.sql.list_columns_for`` computes the same numbers from rows).
    """
    # A load failure propagates: a corrupt corpus must not look like a healthy
    # profile with zero papers.
    papers = prof.papers
    summaries = prof.summaries

    # "fulltext" counts downloaded papers, not ``full_text_link`` presence,
    # which would include links never fetched. Download status and
    # contamination are build state; without the sidecar both report 0.
    try:
        state = prof.build_state
    except (OSError, pydantic.ValidationError):
        state = None
    return {
        "paper_count": len(papers),
        "summary_count": sum(1 for p in papers if p.paper_id and p.paper_id in summaries),
        "fulltext_count": 0
        if state is None
        else sum(1 for p in papers if state.status_of(p.paper_id) == "downloaded"),
        "contaminated_count": 0
        if state is None
        else sum(1 for p in papers if state.is_contaminated(p.paper_id)),
    }


def list_facts(doc: ProfileDocument) -> dict[str, Any]:
    """What a listing needs of a document to project a summary without it.

    ``has_therapeutic_areas`` and ``has_site_capabilities`` (the two document
    facts behind ``clinical``), and ``list_tiers``: the effective tier of each
    thing a summary may withhold. ``background`` governs ``affiliation``;
    ``clinical`` and ``site_capabilities`` govern those two facts; ``trials``
    is the least restrictive ``trials`` part, or ``None`` when there is none
    (or the manifest has a derivation cycle). :func:`profile_summary_dict`
    reads the same facts off the projected document.
    """
    tiers = section_tiers(doc)
    return {
        "has_therapeutic_areas": bool(doc.therapeutic_areas),
        "has_site_capabilities": _has_site_capabilities(doc.site_capabilities),
        "list_tiers": {
            "background": tiers["background"],
            "clinical": tiers["clinical"],
            "site_capabilities": tiers["site_capabilities"],
            "trials": _trials_tier(doc),
        },
    }


def _has_site_capabilities(caps: Any) -> bool:
    """True when a ``site_capabilities`` block has something in it.

    Disease areas, patient populations, phase experience, or an enrollment
    capacity band.
    """
    if caps is None:
        return False
    infra = caps.infrastructure
    return bool(
        caps.disease_areas
        or caps.patient_populations
        or (infra is not None and infra.phase_experience)
        or caps.enrollment_capacity
    )


def _has_trials_part(doc: ProfileDocument, viewer: ViewerTier) -> bool:
    """True when ``viewer`` may read a ``trials`` source of ``doc``."""
    tier = _trials_tier(doc)
    return tier is not None and tier_allows(viewer, tier)


def _trials_tier(doc: ProfileDocument) -> Visibility | None:
    """The least restrictive effective tier among ``doc``'s ``trials`` sources.

    ``None`` when there is none. Reads the manifest only (never the artifact
    bytes), through the same effective tiers every file read is checked
    against. A viewer may read some ``trials`` source exactly when it may read
    this tier.
    """
    entries = [p for p in doc.has_part if p.role == "trials"]
    if not entries:
        return None
    try:
        effective = effective_tiers(doc)
    except DerivationCycleError:
        # No effective tier exists for a cycle; withhold rather than guess.
        return None
    tiers = [effective[p.content_url] for p in entries if p.content_url in effective]
    return min(tiers, key=_VISIBILITY_ORDER.index) if tiers else None


def metadata_payload_dict(
    prof: ResearcherProfile, viewer: ViewerTier, *, proofs: Sequence[Any] = ()
) -> dict[str, Any]:
    """Project the on-disk JSON-LD document onto the (non-JSON-LD) wire shape.

    Dumps by field name, not alias; the JSON-LD bytes are at
    ``/profiles/{slug}/profile.jsonld``.

    ``viewer`` is required on purpose: a default would make a forgotten tier
    silently expose the whole document.

    ``proofs`` are the registry-issued proofs the serving registry attaches.
    Any registry-issued proof in the stored document is dropped first: only
    the registry computes those.
    """
    md = project_document(prof.metadata, viewer)
    data = md.model_dump(mode="json", by_alias=False)
    data["proof"] = strip_registry_issued_proofs(data.get("proof") or []) + [
        p.model_dump(mode="json", by_alias=False) for p in proofs
    ]
    data.pop("affiliation_id", None)
    data["license"] = data.pop("license_", None)
    data["expertise"] = list(md.expertise)
    data["scholar_url"] = md.scholar_url
    data["openalex_id"] = md.openalex_id
    # One shape for typed interests everywhere: the JSON-LD form the document
    # itself carries, so a viewer reading either source parses one type.
    data["research_interests"] = [
        e.model_dump(mode="json", by_alias=True) for e in md.research_interests
    ]
    return data


def profile_detail_dict(prof: ResearcherProfile, viewer: ViewerTier) -> dict[str, Any]:
    """Produce the dict matching ``ProfileDetail``: the static ``profile.json`` view."""
    return {
        "slug": prof.slug,
        "rid": getattr(prof, "rid", None),
        "metadata": metadata_payload_dict(prof, viewer),
        "expertise": prof.expertise,
        "soul": prof.soul,
        "manifest": [m.model_dump(mode="json") for m in prof.manifest()],
    }


def paper_entries_list(
    prof: ResearcherProfile,
    *,
    build_state: BuildState | None = None,
    exclude_contaminated: bool = False,
    exclude_untitled: bool = False,
) -> list[dict[str, Any]]:
    """Produce the list matching ``PaperEntry[]``: the static ``papers.json`` view.

    When ``exclude_contaminated`` is True, papers flagged in the build state
    are dropped (the publisher's egress policy).
    """
    summaries = prof.summaries
    state = build_state
    if state is None and exclude_contaminated:
        try:
            state = prof.build_state
        except (OSError, pydantic.ValidationError):
            state = None

    out: list[dict[str, Any]] = []
    for p in prof.papers:
        pid = p.paper_id
        if exclude_contaminated and state and state.is_contaminated(pid):
            continue
        title = p.title
        if exclude_untitled and not (title and title.strip()):
            continue
        out.append(
            {
                "paper_id": pid,
                "title": title,
                "year": p.year,
                "journal": p.journal,
                "first_author": p.first_author,
                "full_text_link": p.full_text_link,
                "summary_available": bool(pid and pid in summaries),
            }
        )
    return out
