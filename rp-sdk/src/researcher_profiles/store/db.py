"""The SQL profile store: SQLModel tables a whole profile lives in.

:class:`researcher_profiles.store.sql.SqlArtifactStorage` reads and writes
these tables through ``ArtifactStorage``. They cover the whole record plus
(outside the published set) build state.

The tables:

- :class:`ProfileRow`        -> ``rp_profiles``        (PK: ``profile_id``)
- :class:`PaperRow`          -> ``rp_papers``          (one row per work)
- :class:`GrantRow`          -> ``rp_grants``          (one row per award)
- :class:`ExpertiseTopicRow` -> ``rp_expertise_topics``(one row per label)
- :class:`ArtifactRow`       -> ``rp_artifacts``       (one row per file)
- :class:`ChunkVectorRow`    -> ``rp_chunk_vectors``   (one row per chunk vector)
- :class:`ProfileVectorRow`  -> ``rp_profile_vectors`` (one row per profile vector)
- :class:`BuildStateRow`     -> ``rp_build_state``     (not published; droppable)
- :class:`RidAliasRow`       -> ``rp_rid_aliases``     (retired rid -> its successor rid)
- :class:`SlugAliasRow`      -> ``rp_slug_aliases``    (retired slug -> a live record)

Identity: ``profile_id``, ``rid`` and ``slug``
----------------------------------------------

Three names, three jobs:

- ``profile_id`` is the record key: an integer the store assigns. Every child
  row joins on it. It never changes, through a rename, a rid change or a
  replace.
- ``rid`` (a canonical ORCID or a ``local:`` id) is the subject: who the
  profile is about. By default a store holds one record per person
  (``SqlProfileStore(one_profile_per_rid=True)``); a host that keeps several
  records about one person turns that off and says which one a bare rid
  means. The column is indexed, not unique, so both work on one schema.
- ``slug`` is the unique display handle a URL says. Renaming touches zero child
  rows, and the old slug keeps resolving through ``rp_slug_aliases``.

Document of record + derived projections
----------------------------------------

``rp_profiles.document`` holds the whole ``profile.jsonld`` payload and is
the source of truth. Every other column is derived, rebuilt on every write by
:meth:`ProfileRow.from_document` alone, and never read back into the model.
The same holds for ``rp_papers.record`` / ``rp_grants.record``.

The exception is :data:`LIST_COLUMNS`: what a listing shows of a profile
without reading its document or its child rows (counts, two document facts,
the tiers that govern them). They depend on the child rows too, so
``store.sql.list_columns_for`` recomputes them inside every write unit, beside
``content_hash``.

The document is not shredded into columns because the format promises unknown
terms round-trip untouched (``docs/rp-spec/index.md``). The projections exist
for querying.

``content_hash`` is store-maintained derived state over the document and the
SOUL text; see :func:`content_hash_for`.

JSON storage
------------

Portable :data:`sqlmodel.JSON` columns (never Postgres ``JSONB``) so the same
tables load on SQLite and Postgres.

Requires the ``sql`` extra. Nothing on the core path imports this module at
module scope.
"""

import hashlib
import inspect
import json
import secrets
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Iterator, Optional

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import validates
from sqlmodel import JSON, Column, Field, SQLModel

from ..schema import PROFILE_PATH_PATTERN, ProfilePath
from ..schema.jsonld import canonical_dumps

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.engine import Engine
    from sqlmodel import Session

    from ..schema import ArtifactRef, GrantRecord, PaperRecord, ProfileDocument

__all__ = [
    "DEFAULT_MANIFEST_SLOT",
    "IDENTITY_COLUMNS",
    "LIST_COLUMNS",
    "ArtifactRow",
    "BuildStateRow",
    "ChunkVectorRow",
    "ExpertiseTopicRow",
    "GrantRow",
    "PaperRow",
    "ProfileRow",
    "ProfileVectorRow",
    "RidAliasRow",
    "SlugAliasRow",
    "content_hash_for",
    "create_all",
    "get_engine",
    "get_session",
    "reset_engine",
]


def _new_list() -> list:
    """``default_factory`` for a list column.

    Not ``list``: sqlmodel fills a table row's defaults in Python, and pydantic
    reads the factory's signature for each one. ``list``'s takes about 40
    microseconds to read; this function's is preset.
    """
    return []


def _new_dict() -> dict:
    """``default_factory`` for a dict column (see :func:`_new_list`)."""
    return {}


_new_list.__signature__ = _new_dict.__signature__ = inspect.Signature()  # type: ignore[attr-defined]


#: The manifest list an artifact belongs to when nothing says otherwise.
#: ``subjectOf`` carries the persona documents, ``hasPart`` everything else.
DEFAULT_MANIFEST_SLOT = "hasPart"


def _persistable_document(document: dict, slug: str) -> dict:
    """``document`` fit to store: registry-issued proofs dropped.

    The SQL backend's one strip point; every row write goes through
    :meth:`ProfileRow.from_document`. A document with none comes back as is.
    """
    from ..schema import strip_registry_issued_from_document

    return strip_registry_issued_from_document(document, where=slug)


def content_hash_for(document: dict, soul: str) -> str:
    """``"sha256:<hex>"`` over a profile's canonical content.

    Spans two artifacts, NUL-separated: the canonical profile document bytes
    and the SOUL text. The one definition, so every backend agrees.
    """
    h = hashlib.sha256()
    h.update(canonical_dumps(document or {}).encode("utf-8"))
    h.update(b"\x00")
    h.update((soul or "").encode("utf-8"))
    return f"sha256:{h.hexdigest()}"


def new_content_token() -> str:
    """A fresh random ``ProfileRow.content_token``."""
    return secrets.token_hex(8)


#: The ``rp_profiles`` columns a content write never touches: the record key,
#: the subject and the handle. :meth:`ProfileRow.take_content` copies every
#: other column except :data:`LIST_COLUMNS`.
IDENTITY_COLUMNS = ("profile_id", "rid", "slug")

#: The ``rp_profiles`` columns a listing reads instead of the document and the
#: child rows. Written only by ``store.sql.list_columns_for``, inside every
#: write unit; never by :meth:`ProfileRow.from_document`, which cannot see the
#: child rows they count.
LIST_COLUMNS = (
    "paper_count",
    "summary_count",
    "fulltext_count",
    "contaminated_count",
    "has_therapeutic_areas",
    "has_site_capabilities",
    "list_tiers",
)


class ProfileRow(SQLModel, table=True):
    """A whole profile document. Primary key: ``profile_id``.

    ``document`` is the record; every other column except
    :data:`IDENTITY_COLUMNS` and :data:`LIST_COLUMNS` is a projection written
    only by :meth:`from_document`.
    """

    __tablename__ = "rp_profiles"

    #: The record key, assigned by the store. Every child row joins on it.
    profile_id: Optional[int] = Field(default=None, primary_key=True)
    #: The subject: a canonical ORCID or a ``local:`` id. Indexed, not unique
    #: (see the module docstring).
    rid: str = Field(index=True)
    #: Display handle. Unique within this store, never an identity claim.
    slug: str = Field(index=True, unique=True)

    # the record

    #: The whole ``profile.jsonld`` payload. The source of truth.
    document: dict = Field(default_factory=_new_dict, sa_column=Column(JSON))
    #: See :func:`content_hash_for`.
    content_hash: str = Field(default="", index=True)
    #: Changes on every write; the content half of a profile's etag.
    content_token: str = Field(
        default_factory=new_content_token, sa_column_kwargs={"server_default": ""}
    )

    # derived projections (rebuilt from ``document`` on every write)

    name: str = ""
    conforms_to: Optional[str] = None
    level: str = Field(default="full", index=True)
    #: Derived from ``rid`` (NULL when the rid is local). A convenience for
    #: ORCID joins; join on ``rid``.
    orcid: Optional[str] = Field(default=None, index=True)
    #: Who asserted this profile and on what basis. Non-null, as on disk.
    provenance: str = Field(default="", index=True)
    #: Reuse terms for the published record (an IRI), when declared.
    license: Optional[str] = None
    url: Optional[str] = None
    affiliation: Optional[str] = None
    affiliation_id: Optional[str] = None
    job_title: Optional[str] = None
    email: Optional[str] = None
    scholar_url: Optional[str] = None
    openalex_id: Optional[str] = None
    field: Optional[str] = None
    summary: Optional[str] = None
    #: Profile-level default privacy tier.
    visibility: str = Field(default="public", index=True)
    #: The published vintage. Nullable and never defaulted: most profiles carry
    #: no ``dateModified``, and inventing one would be a false claim.
    date_modified: Optional[str] = Field(default=None, index=True)
    has_citation_graph: Optional[bool] = None
    has_embedding_index: Optional[bool] = None
    expertise_cites_paper_ids: Optional[bool] = None

    # List/object-valued projections, as portable JSON blobs.
    subfields: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    interests: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    not_interests: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    #: The typed ``rp:researchInterests`` entries, as stored (every entry, not
    #: just the effective ones), so interests are searchable by concept code.
    research_interests: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    methodological_commitments: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    recurring_positions: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    intellectual_lineage: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    critiques: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    collaborators: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    research_outputs: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    same_as: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    identifier: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    training: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    career: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    proof: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    anchor: Optional[dict] = Field(default=None, sa_column=Column(JSON))
    paper_stats: Optional[dict] = Field(default=None, sa_column=Column(JSON))

    # career-stage projections
    #
    # Flat eligibility filters (NIH ESI, K99, CAREER); the ``CareerStage`` node
    # in ``document`` remains the record.

    career_stage_as_of: Optional[str] = Field(default=None, index=True)
    terminal_degree_year: Optional[int] = Field(default=None, index=True)
    terminal_degree_type: Optional[str] = None
    clinical_training_end_year: Optional[int] = None
    first_independent_appointment_year: Optional[int] = Field(default=None, index=True)
    current_rank: Optional[str] = Field(default=None, index=True)
    tenure_status: Optional[str] = None
    independence: Optional[str] = None
    first_r01_equivalent_year: Optional[int] = Field(default=None, index=True)

    # list columns (:data:`LIST_COLUMNS`)
    #
    # Defined exactly as ``profile.payloads.profile_summary_dict`` computes
    # them, so a listing built from them equals one built from the profile.

    # Each carries a server default, so a table built from this model matches
    # one whose columns came from ``ALTER TABLE ... NOT NULL DEFAULT``: a row
    # inserted without them reads 0 or false.

    #: Works in ``rp_papers``.
    paper_count: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    #: Works whose ``paper_id`` has a stored summary.
    summary_count: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    #: Works the build state records as downloaded.
    fulltext_count: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    #: Works the build state flags as contaminated.
    contaminated_count: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    #: The document declares therapeutic areas.
    has_therapeutic_areas: bool = Field(default=False, sa_column_kwargs={"server_default": false()})
    #: The document's ``site_capabilities`` block has something in it.
    has_site_capabilities: bool = Field(default=False, sa_column_kwargs={"server_default": false()})
    #: The effective tiers a listing projects through: ``background`` (it
    #: governs ``affiliation``), ``clinical``, ``site_capabilities``, and
    #: ``trials`` (the least restrictive ``trials`` part, ``None`` when there
    #: is none). A missing tier reads as ``private``.
    list_tiers: dict = Field(default_factory=_new_dict, sa_column=Column(JSON))

    @classmethod
    def from_document(
        cls,
        meta: "ProfileDocument",
        *,
        slug: str,
        document: Optional[dict] = None,
        soul: str = "",
    ) -> "ProfileRow":
        """The one writer of ``document`` and every projection derived from it.

        Sets no identity column (:data:`IDENTITY_COLUMNS`): the caller supplies
        ``profile_id``, ``rid`` and ``slug``, or copies the result
        onto a live row with :meth:`take_content`. ``slug`` only names the
        profile in an error. ``meta`` supplies the projections; ``document`` is the
        exact serialized payload to store, defaulting to ``meta``'s canonical
        dump. Pass it explicitly when ingesting a profile whose stored bytes
        must survive verbatim. A nested node's un-pruned ``null`` is content,
        and re-dumping the model would rewrite it.

        Registry-issued proofs (``REGISTRY_ISSUED_PROOF_KINDS``) are dropped
        here, so no SQL write path can store one; ``content_hash`` covers the
        stripped payload.
        """
        return cls(**cls.content_from_document(meta, slug=slug, document=document, soul=soul))

    @staticmethod
    def content_from_document(
        meta: "ProfileDocument",
        *,
        slug: str,
        document: Optional[dict] = None,
        soul: Optional[str] = "",
    ) -> dict[str, Any]:
        """The columns :meth:`from_document` sets, as a dict (same arguments).

        ``soul=None`` leaves ``content_hash`` out, for a caller that sets it
        later in the same write (``SqlArtifactStorage.refresh_derived``).
        """
        payload = _persistable_document(
            document
            if document is not None
            else json.loads(canonical_dumps(meta.model_dump(mode="json"))),
            slug,
        )
        out = dict(
            document=payload,
            **_scalar_projection(meta),
            **_json_projection(meta),
            **_career_stage_projection(meta),
        )
        if soul is not None:
            out["content_hash"] = content_hash_for(payload, soul)
        return out

    def take_content(self, fresh: "ProfileRow") -> None:
        """Copy every column of ``fresh`` onto this row except
        :data:`IDENTITY_COLUMNS` and :data:`LIST_COLUMNS`."""
        for name in type(self).model_fields:
            if name not in IDENTITY_COLUMNS and name not in LIST_COLUMNS:
                setattr(self, name, getattr(fresh, name))

    def take_values(self, values: dict[str, Any]) -> None:
        """:meth:`take_content` from :meth:`content_from_document`'s dict.

        Builds no throwaway row. A column the dict lacks gets its default, as
        a new row would: a fresh ``content_token``.
        """
        for name, info in type(self).model_fields.items():
            if name in IDENTITY_COLUMNS or name in LIST_COLUMNS:
                continue
            if name in values:
                setattr(self, name, values[name])
            else:
                setattr(self, name, info.get_default(call_default_factory=True))


def _scalar_projection(meta: "ProfileDocument") -> dict:
    """The one-value-per-column projections: the filterable scalars."""
    return dict(
        name=meta.name,
        conforms_to=meta.conforms_to,
        level=str(getattr(meta, "level", "full") or "full"),
        orcid=meta.orcid,
        provenance=str(meta.provenance),
        license=meta.license_,
        url=meta.url,
        affiliation=meta.affiliation,
        affiliation_id=meta.affiliation_id,
        job_title=meta.job_title,
        email=meta.email,
        scholar_url=meta.scholar_url,
        openalex_id=meta.openalex_id,
        field=meta.field,
        summary=meta.summary,
        visibility=str(meta.visibility),
        date_modified=meta.date_modified,
        has_citation_graph=meta.has_citation_graph,
        has_embedding_index=meta.has_embedding_index,
        expertise_cites_paper_ids=meta.expertise_cites_paper_ids,
    )


def _json_projection(meta: "ProfileDocument") -> dict:
    """The list- and object-valued projections, dumped to portable JSON."""
    return dict(
        subfields=list(meta.subfields),
        interests=list(meta.interests),
        not_interests=list(meta.not_interests),
        research_interests=[e.model_dump(mode="json") for e in meta.research_interests],
        methodological_commitments=list(meta.methodological_commitments),
        recurring_positions=list(meta.recurring_positions),
        intellectual_lineage=list(meta.intellectual_lineage),
        critiques=list(meta.critiques),
        collaborators=[dict(c) if isinstance(c, dict) else c for c in meta.collaborators],
        research_outputs=[o.model_dump(mode="json") for o in meta.research_outputs],
        same_as=list(meta.same_as),
        identifier=[i.model_dump(mode="json") for i in meta.identifier],
        training=[t.model_dump(mode="json") for t in meta.training],
        career=[c.model_dump(mode="json") for c in meta.career],
        proof=[p.model_dump(mode="json") for p in meta.proof],
        anchor=meta.anchor.model_dump(mode="json") if meta.anchor else None,
        paper_stats=meta.paper_stats.model_dump(mode="json") if meta.paper_stats else None,
    )


def _career_stage_projection(meta: "ProfileDocument") -> dict:
    """The flat eligibility filters lifted off the ``CareerStage`` node.

    Every column is ``None`` when the document carries no career stage.
    """
    stage = meta.career_stage
    return dict(
        career_stage_as_of=stage.as_of if stage else None,
        terminal_degree_year=stage.terminal_degree_year if stage else None,
        terminal_degree_type=stage.terminal_degree_type if stage else None,
        clinical_training_end_year=stage.clinical_training_end_year if stage else None,
        first_independent_appointment_year=(
            stage.first_independent_appointment_year if stage else None
        ),
        current_rank=stage.current_rank if stage else None,
        tenure_status=stage.tenure_status if stage else None,
        independence=stage.independence if stage else None,
        first_r01_equivalent_year=stage.first_r01_equivalent_year if stage else None,
    )


class PaperRow(SQLModel, table=True):
    """One work from ``sources/papers.jsonld``.

    Keyed by position (``ordinal``), never by ``paper_id``: ``paper_id`` is a
    generated citekey and is not unique within a profile in the real corpus.

    ``record`` is the whole :class:`~researcher_profiles.schema.PaperRecord`;
    the other columns are a projection for querying (``abstract`` and
    ``summary`` are not projected). No build field appears here; build state
    lives in ``rp_build_state``.
    """

    __tablename__ = "rp_papers"
    __table_args__ = (UniqueConstraint("profile_id", "ordinal", name="uq_rp_papers_position"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    profile_id: int = Field(foreign_key="rp_profiles.profile_id", index=True)
    #: Position in the collection's ``hasPart``. Re-rendering ``papers.jsonld``
    #: from these rows reproduces the original array order.
    ordinal: int = Field(default=0, index=True)
    #: The whole ``PaperRecord``. The source of truth for this work.
    record: dict = Field(default_factory=_new_dict, sa_column=Column(JSON))

    paper_id: Optional[str] = Field(default=None, index=True)
    title: str = ""
    year: Optional[int] = Field(default=None, index=True)
    journal: Optional[str] = None
    doi: Optional[str] = Field(default=None, index=True)
    pmid: Optional[str] = None
    pmcid: Optional[str] = None
    openalex_id: Optional[str] = None
    first_author: Optional[str] = None
    last_author: Optional[str] = None
    author_position: Optional[str] = None
    author_index: Optional[int] = None
    total_authors: Optional[int] = None
    is_corresponding: Optional[bool] = None
    cited_by_count: Optional[int] = None
    type: Optional[str] = None
    venue: Optional[str] = None
    source: Optional[str] = None
    open_access: Optional[bool] = None
    is_oa: Optional[bool] = None
    oa_status: Optional[str] = None
    url: Optional[str] = None

    @classmethod
    def from_record(cls, profile_id: int, paper: "PaperRecord", *, ordinal: int) -> "PaperRow":
        """Build a row from a :class:`~researcher_profiles.schema.PaperRecord`."""
        return cls(
            profile_id=profile_id,
            ordinal=ordinal,
            record=paper.model_dump(mode="json"),
            paper_id=paper.paper_id,
            title=paper.title,
            year=paper.year,
            journal=paper.journal,
            doi=paper.doi,
            pmid=paper.pmid,
            pmcid=paper.pmcid,
            openalex_id=paper.openalex_id,
            first_author=paper.first_author,
            last_author=paper.last_author,
            author_position=paper.author_position,
            author_index=paper.author_index,
            total_authors=paper.total_authors,
            is_corresponding=paper.is_corresponding,
            cited_by_count=paper.cited_by_count,
            type=paper.type,
            venue=paper.venue,
            source=paper.source,
            open_access=paper.open_access,
            is_oa=paper.is_oa,
            oa_status=paper.oa_status,
            url=paper.url,
        )


class GrantRow(SQLModel, table=True):
    """One award from ``sources/grants.jsonld``.

    A table of its own for cross-profile grant queries. The projection column
    is ``grant_id`` because ``id`` is the autoincrement primary key.
    """

    __tablename__ = "rp_grants"
    __table_args__ = (
        UniqueConstraint("profile_id", "grant_id", name="uq_rp_grants_profile_grant"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    profile_id: int = Field(foreign_key="rp_profiles.profile_id", index=True)
    ordinal: int = Field(default=0, index=True)
    #: The whole ``GrantRecord``. The source of truth for this award.
    record: dict = Field(default_factory=_new_dict, sa_column=Column(JSON))

    #: ``GrantRecord.id``.
    grant_id: str = Field(index=True)
    title: str = ""
    funder: Optional[str] = Field(default=None, index=True)
    number: Optional[str] = None
    activity_code: Optional[str] = Field(default=None, index=True)
    role: Optional[str] = None
    status: Optional[str] = Field(default=None, index=True)
    start: Optional[str] = None
    end: Optional[str] = None
    source: Optional[str] = None
    url: Optional[str] = None

    @classmethod
    def from_record(cls, profile_id: int, grant: "GrantRecord", *, ordinal: int) -> "GrantRow":
        """Build a row from a :class:`~researcher_profiles.schema.GrantRecord`."""
        return cls(
            profile_id=profile_id,
            ordinal=ordinal,
            record=grant.model_dump(mode="json"),
            grant_id=grant.id,
            title=grant.title,
            funder=grant.funder,
            number=grant.number,
            activity_code=grant.activity_code,
            role=grant.role,
            status=grant.status,
            start=grant.start,
            end=grant.end,
            source=grant.source,
            url=grant.url,
        )


class ExpertiseTopicRow(SQLModel, table=True):
    """One expertise label belonging to a profile.

    ``ordinal`` preserves the declared order: the labels are a curated, ordered
    list in ``profile.jsonld``, not a set.
    """

    __tablename__ = "rp_expertise_topics"

    id: Optional[int] = Field(default=None, primary_key=True)
    profile_id: int = Field(foreign_key="rp_profiles.profile_id", index=True)
    ordinal: int = Field(default=0, index=True)
    topic: str


class ArtifactRow(SQLModel, table=True):
    """One file the profile contains. ``rp_artifacts`` is the manifest.

    Keyed ``(profile_id, content_url)``, the manifest's own address space.

    The columns mirror :class:`~researcher_profiles.schema.ArtifactRef` one for
    one, except ``ArtifactRef.bytes`` is ``size_bytes`` here (``bytes`` cannot
    be a column name); :meth:`from_part` / :meth:`to_part` apply the mapping.

    Bodies: ``text`` for markdown / JSON / JSON-LD / HTML, ``data`` for binary.
    Binary bodies are opt-in (``ProfileStore.put(..., include_binary=True)``).
    Nothing under ``.cache/`` has a body: its vectors are rows.

    ``rendered=True`` marks an artifact whose bytes are regenerated from the
    relational tables (``sources/papers.jsonld``, ``sources/grants.jsonld``);
    both bodies are NULL for those and ``envelope`` holds their collection node
    minus ``hasPart``, so a round-trip is byte-identical.
    """

    __tablename__ = "rp_artifacts"
    __table_args__ = (
        UniqueConstraint("profile_id", "content_url", name="uq_rp_artifacts_address"),
        # Postgres only: SQLite has no regular expressions.
        CheckConstraint(
            f"content_url ~ '{PROFILE_PATH_PATTERN}'", name="ck_rp_artifacts_content_url"
        ).ddl_if(dialect="postgresql"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    profile_id: int = Field(foreign_key="rp_profiles.profile_id", index=True)
    #: The relative path, exactly as ``ArtifactRef.contentUrl``. Comes back from
    #: the database as a plain ``str``: parse it before it names a file.
    content_url: str = Field(index=True)

    #: Which manifest list this entry belongs to: ``hasPart`` or ``subjectOf``.
    manifest_slot: str = Field(default=DEFAULT_MANIFEST_SLOT, index=True)
    ordinal: int = Field(default=0, index=True)

    # ArtifactRef mirror
    name: Optional[str] = None
    role: Optional[str] = Field(default=None, index=True)
    encoding_format: Optional[str] = None
    type_: Optional[str] = None
    paper_id: Optional[str] = Field(default=None, index=True)
    visibility: str = Field(default="public", index=True)
    derived_from: list = Field(default_factory=_new_list, sa_column=Column(JSON))
    sha256: Optional[str] = None
    #: ``ArtifactRef.bytes``; see the class docstring.
    size_bytes: Optional[int] = None

    # body
    text: Optional[str] = None
    data: Optional[bytes] = Field(default=None, sa_column=Column(LargeBinary))

    rendered: bool = Field(default=False, index=True)
    #: For a rendered collection: the node minus ``hasPart`` (``about``,
    #: ``dateModified``, ``@context``, ``conformsTo``, ...).
    envelope: Optional[dict] = Field(default=None, sa_column=Column(JSON))

    @validates("content_url")
    def _content_url_is_a_path(self, _key: str, value: str) -> str:
        return ProfilePath(value)

    @classmethod
    def from_part(
        cls,
        profile_id: int,
        part: "ArtifactRef",
        *,
        manifest_slot: str = DEFAULT_MANIFEST_SLOT,
        ordinal: int = 0,
        text: Optional[str] = None,
        data: Optional[bytes] = None,
        rendered: bool = False,
        envelope: Optional[dict] = None,
    ) -> "ArtifactRow":
        """Build a row from one manifest entry plus its body."""
        return cls(
            profile_id=profile_id,
            content_url=part.content_url,
            manifest_slot=manifest_slot,
            ordinal=ordinal,
            name=part.name,
            role=part.role,
            encoding_format=part.encoding_format,
            type_=part.type_,
            paper_id=part.paper_id,
            visibility=str(part.visibility),
            derived_from=list(part.derived_from or []),
            sha256=part.sha256,
            size_bytes=part.bytes,
            text=text,
            data=data,
            rendered=rendered,
            envelope=envelope,
        )

    def to_part(self) -> "ArtifactRef":
        """Rebuild the manifest entry this row records."""
        from ..schema import ArtifactRef

        return ArtifactRef(
            **{
                "@type": self.type_,
                "name": self.name,
                "encodingFormat": self.encoding_format,
                "contentUrl": self.content_url,
                "role": self.role,
                "paperId": self.paper_id,
                "bytes": self.size_bytes,
                "sha256": self.sha256,
                "visibility": self.visibility,
                "derivedFrom": list(self.derived_from or []),
            }
        )

    def apply_part(self, part: "ArtifactRef") -> None:
        """Copy a manifest entry's fields onto this row, in place.

        The document's manifest is then regenerated from the rows, so the two
        cannot disagree.
        """
        # Only the fields that differ: a row left untouched stays clean, so
        # the flush after has nothing to compare for it.
        for name, value in (
            ("name", part.name),
            ("role", part.role),
            ("encoding_format", part.encoding_format),
            ("type_", part.type_),
            ("paper_id", part.paper_id),
            ("visibility", str(part.visibility)),
            ("derived_from", list(part.derived_from or [])),
            ("sha256", part.sha256),
            ("size_bytes", part.bytes),
        ):
            if getattr(self, name) != value:
                setattr(self, name, value)


class ChunkVectorRow(SQLModel, table=True):
    """One chunk's embedding, as a queryable row. ``rp_chunk_vectors``.

    Shredded out of the per-profile ``.cache/embeddings.sqlite`` at ingest.

    ``vector`` is row-major little-endian float32 (the bytes
    :func:`researcher_profiles.embeddings._sqlite.serialize_vec` writes) in a
    portable ``LargeBinary`` column. Not sqlite-vec or pgvector, because the
    tables must load unchanged on SQLite and Postgres. Cosine runs in numpy via
    :class:`~researcher_profiles.embeddings.flat.FlatEmbeddingIndex`.

    Rows are the *public* subset, the same one
    :func:`~researcher_profiles.embeddings.flat.write_flat_export` publishes:
    embeddings are partially invertible, so a chunk built from a private
    source never reaches this table. ``text`` is not stored for the same reason.

    The key mirrors the sqlite index's own ``UNIQUE(source_type, source_id,
    chunk_index)``, scoped to the profile.
    """

    __tablename__ = "rp_chunk_vectors"
    __table_args__ = (
        UniqueConstraint(
            "profile_id",
            "source_type",
            "source_id",
            "chunk_index",
            name="uq_rp_chunk_vectors_address",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    profile_id: int = Field(foreign_key="rp_profiles.profile_id", index=True)

    #: Blob order: ``source_type, source_id, chunk_index``, assigned at insert
    #: so a read can restore the published row order without re-sorting.
    ordinal: int = Field(default=0, index=True)

    source_type: str = Field(index=True)
    source_id: str = Field(index=True)
    chunk_index: int = 0
    #: ``chunks.json`` mirror, so the flat form round-trips exactly.
    section: Optional[str] = None
    char_count: Optional[int] = None

    dim: int = 0
    backend_spec: str = Field(default="", index=True)
    #: Row-major little-endian float32, ``dim`` floats.
    vector: bytes = Field(sa_column=Column(LargeBinary))


class ProfileVectorRow(SQLModel, table=True):
    """One profile-level vector. ``rp_profile_vectors``.

    ``kind="centroid"``: the L2-normalized mean of the profile's chunk vectors,
    computed by :func:`researcher_profiles.embeddings.profile_vec._centroid_vec`
    so every backend reports the same number.

    Separate from :class:`ChunkVectorRow` so the whole roster's centroids are one
    ``SELECT`` of N rows. The relational form of
    ``collection/embeddings/<backend>.bin``.
    """

    __tablename__ = "rp_profile_vectors"

    profile_id: int = Field(primary_key=True, foreign_key="rp_profiles.profile_id")
    kind: str = Field(default="centroid", primary_key=True)

    dim: int = 0
    backend_spec: str = Field(default="", index=True)
    #: Little-endian float32, ``dim`` floats. Already L2-normalized.
    vector: bytes = Field(sa_column=Column(LargeBinary))


class BuildStateRow(SQLModel, table=True):
    """Build bookkeeping. Not part of the published record.

    The SQL analogue of ``.build/<slug>/``: ``DROP TABLE rp_build_state`` must
    be safe, and every profile must still load afterwards. Never in the
    manifest or an export bundle; :meth:`SqlProfileStore.export_folder`
    writes it only with ``with_build=True``. Stored whole because ``BuildState``
    makes no external schema promise.
    """

    __tablename__ = "rp_build_state"

    profile_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("rp_profiles.profile_id"), primary_key=True, autoincrement=False
        )
    )
    #: ``BuildState``'s own private counter. Build-local; never published.
    schema_version: int = 0
    state: dict = Field(default_factory=_new_dict, sa_column=Column(JSON))


class RidAliasRow(SQLModel, table=True):
    """A retired person identity that now resolves to its successor rid.

    A ``local:`` rid folded into an ORCID, say. Written only by
    :meth:`SqlProfileStore.merge_into`, in the transaction that moves every
    record about the retired rid onto the successor. Chains are one hop.

    No foreign key: the retired rid is gone by design, and a rid is a person,
    not a row.
    """

    __tablename__ = "rp_rid_aliases"

    old_rid: str = Field(primary_key=True)
    successor_rid: str = Field(index=True)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class SlugAliasRow(SQLModel, table=True):
    """A retired handle that still redirects to a live record.

    Written by :meth:`SqlProfileStore.rename` and
    :meth:`SqlProfileStore.merge_into`. ``store.get(old_slug)`` follows it, and
    a new profile cannot take it. Deleted with its record.
    """

    __tablename__ = "rp_slug_aliases"

    old_slug: str = Field(primary_key=True)
    profile_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("rp_profiles.profile_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


# ---------------------------------------------------------------------------
# Engine + session helpers
#
# Imports are deferred into the functions so importing the tables needs only
# sqlmodel.
# ---------------------------------------------------------------------------

_ENGINE: Optional["Engine"] = None
_ENGINE_URL: Optional[str] = None


def create_all(engine: "Engine") -> None:
    """Create every ``rp_*`` table on ``engine`` if not present.

    Fresh-instance convenience only. On a deployed Postgres, column evolution
    goes through numbered SQL migration files.
    """
    SQLModel.metadata.create_all(engine)


def get_engine(url: Optional[str] = None, *, echo: bool = False) -> "Engine":
    """Return (building once per URL) the process-wide SQLAlchemy engine.

    The URL resolves through :func:`~.config.resolve_database_url`. SQLite URLs
    get ``check_same_thread=False`` so one database is shared across a
    threadpool.
    """
    global _ENGINE, _ENGINE_URL
    from sqlmodel import create_engine

    from .config import resolve_database_url

    resolved = resolve_database_url(url)
    if _ENGINE is None or _ENGINE_URL != resolved:
        reset_engine()
        connect_args = {"check_same_thread": False} if resolved.startswith("sqlite") else {}
        _ENGINE = create_engine(resolved, echo=echo, connect_args=connect_args)
        _ENGINE_URL = resolved
    return _ENGINE


def reset_engine() -> None:
    """Drop the cached engine (tests reconfigure the database between cases)."""
    global _ENGINE, _ENGINE_URL
    if _ENGINE is not None:
        _ENGINE.dispose()
    _ENGINE = None
    _ENGINE_URL = None


def get_session() -> Iterator["Session"]:
    """Yield a :class:`~sqlmodel.Session` bound to the shared engine.

    A generator, usable as a FastAPI dependency.
    """
    from sqlmodel import Session

    with Session(get_engine()) as session:
        yield session
