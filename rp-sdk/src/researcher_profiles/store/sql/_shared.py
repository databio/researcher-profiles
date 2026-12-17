"""Artifact addresses and row queries shared by both halves of the SQL backend.

The package leaf: imports nothing from its siblings, to avoid a cycle.
"""

from typing import Any, Optional

from pydantic import ValidationError
from sqlalchemy import bindparam, delete, insert
from sqlalchemy import inspect as sa_inspect
from sqlmodel import Session, select

from ...schema import GRANTS_URL, PAPERS_URL, SUMMARY_SUFFIX
from ...schema.jsonld import canonical_dumps
from ...schema.manifest import is_text_artifact
from ..db import ArtifactRow, BuildStateRow, GrantRow, PaperRow

#: Manifest addresses whose bytes are regenerated from the relational tables
#: rather than stored as an artifact body. Their rows carry ``rendered=True``,
#: a NULL body, and the collection ``envelope``.
RENDERED_URLS = (PAPERS_URL, GRANTS_URL)

#: Manifest roles naming a paper summary.
SUMMARY_ROLES = frozenset({"paper_summary"})


def _summary_id(part_or_url: Any) -> Optional[str]:
    """The summary id a manifest entry names, or ``None``.

    Prefers the entry's declared ``paperId`` and falls back to the filename,
    because the published corpus contains entries carrying only one of the two.
    """
    paper_id = getattr(part_or_url, "paper_id", None)
    if paper_id:
        return str(paper_id)
    url = getattr(part_or_url, "content_url", part_or_url)
    if isinstance(url, str) and url.endswith(SUMMARY_SUFFIX):
        return url.rsplit("/", 1)[-1][: -len(SUMMARY_SUFFIX)]
    return None


def _is_text(encoding_format: Optional[str], content_url: str) -> bool:
    """Which body column an artifact lands in."""
    return is_text_artifact(encoding_format, content_url)


def _is_memory_sqlite(url: str) -> bool:
    """Whether ``url`` names an in-memory SQLite database."""
    tail = url.split("://", 1)[-1]
    return tail in ("", "/", ":memory:", "/:memory:") or "mode=memory" in url


# Prebuilt statements for reads every write unit runs. Building a SELECT and
# its cache key takes about 40 us, longer than the database takes to answer it.
_ARTIFACT_ROWS = (
    select(ArtifactRow)
    .where(ArtifactRow.profile_id == bindparam("profile_id"))
    .order_by(ArtifactRow.manifest_slot, ArtifactRow.ordinal, ArtifactRow.content_url)
)
_PAPER_IDS = select(PaperRow.paper_id).where(PaperRow.profile_id == bindparam("profile_id"))
#: The stored records in order: a collection is read for its records alone, and
#: never needs its rows as objects.
_PAPER_RECORDS = (
    select(PaperRow.record)
    .where(PaperRow.profile_id == bindparam("profile_id"))
    .order_by(PaperRow.ordinal)
)
_GRANT_RECORDS = (
    select(GrantRow.record)
    .where(GrantRow.profile_id == bindparam("profile_id"))
    .order_by(GrantRow.ordinal)
)
_ARTIFACT_ADDRESSES = select(ArtifactRow.content_url, ArtifactRow.role, ArtifactRow.paper_id).where(
    ArtifactRow.profile_id == bindparam("profile_id")
)


def artifact_rows(s: Session, profile_id: int) -> list[ArtifactRow]:
    """Every ``rp_artifacts`` row of one profile, in manifest order."""
    return list(s.exec(_ARTIFACT_ROWS, params={"profile_id": profile_id}).all())


def insert_rows(s: Session, rows: list[Any]) -> None:
    """INSERT child ``rows`` in one statement per model, not one per row.

    For rows whose generated keys nothing reads back. A flush has to fetch
    each new key, and on SQLite it does that one INSERT at a time. Each row
    sends what a flush would: every column attribute it holds, less a key
    still ``None`` (the database generates it).
    """
    batches: dict[type, list[dict[str, Any]]] = {}
    for row in rows:
        mapper = sa_inspect(type(row))
        held = row.__dict__
        values = {
            attr.key: held[attr.key]
            for attr in mapper.column_attrs
            if attr.key in held
            and not (held[attr.key] is None and any(c.primary_key for c in attr.columns))
        }
        batches.setdefault(type(row), []).append(values)
    for model, values in batches.items():
        s.execute(insert(model), values)


def delete_rows(s: Session, model: Any, profile_id: int) -> None:
    """DELETE every ``model`` row of one profile in one statement."""
    s.execute(delete(model).where(model.profile_id == profile_id))


def render_collection(s: Session, profile_id: int, art: ArtifactRow) -> Optional[str]:
    """Re-render ``papers.jsonld`` / ``grants.jsonld`` from the tables."""
    envelope = dict(art.envelope or {})
    if art.content_url == PAPERS_URL:
        records = list(s.exec(_PAPER_RECORDS, params={"profile_id": profile_id}).all())
    elif art.content_url == GRANTS_URL:
        records = list(s.exec(_GRANT_RECORDS, params={"profile_id": profile_id}).all())
    else:  # pragma: no cover - only two collections are rendered
        return None
    envelope["hasPart"] = records
    return canonical_dumps(envelope)


def list_columns_for(s: Session, profile_id: int, document: Any) -> dict[str, Any]:
    """The list columns (``db.LIST_COLUMNS``) of one profile, as its rows stand on ``s``.

    ``document`` is the profile document (a mapping or a validated
    ``ProfileDocument``). The numbers are ``payloads.profile_counts`` and
    ``payloads.list_facts``, computed from rows: one narrow read of the paper
    ids, one of the artifact addresses (no body), and the build-state row.
    Called inside every write unit (``SqlArtifactStorage.refresh_derived``)
    and by every whole-profile write (``SqlProfileStore._write_profile_rows``),
    so the columns never lag the rows; ``SqlProfileStore.rebuild_list_columns``
    reruns it for every profile.
    """
    from ...build_state import BuildState
    from ...profile.payloads import list_facts
    from ...schema import ProfileDocument

    paper_ids = list(s.exec(_PAPER_IDS, params={"profile_id": profile_id}))
    # The rule ``SqlArtifactStorage.load_summaries`` keys summaries by.
    summary_ids = {
        sid
        for row in s.exec(_ARTIFACT_ADDRESSES, params={"profile_id": profile_id})
        if (row.role in SUMMARY_ROLES or row.content_url.endswith(SUMMARY_SUFFIX))
        and (sid := _summary_id(row))
    }
    state_row = s.get(BuildStateRow, profile_id)
    state = None
    if state_row is not None and state_row.state:
        try:
            state = BuildState.model_validate(state_row.state)
        except ValidationError:
            state = None  # an unreadable sidecar counts as none, as on load
    try:
        doc = (
            document
            if isinstance(document, ProfileDocument)
            else ProfileDocument.model_validate(document or {})
        )
        facts = list_facts(doc)
    except (ValidationError, ValueError):
        # No readable document yet (a create before its first save): nothing
        # clinical, and every tier missing, which a listing reads as private.
        facts = {"has_therapeutic_areas": False, "has_site_capabilities": False, "list_tiers": {}}
    return {
        "paper_count": len(paper_ids),
        "summary_count": sum(1 for pid in paper_ids if pid and pid in summary_ids),
        "fulltext_count": 0
        if state is None
        else sum(1 for pid in paper_ids if state.status_of(pid) == "downloaded"),
        "contaminated_count": 0
        if state is None
        else sum(1 for pid in paper_ids if state.is_contaminated(pid)),
        **facts,
    }
