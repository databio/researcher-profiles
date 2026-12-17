"""Pydantic models for researcher-profiles on-disk artifacts.

The published record is JSON-LD:

- ``profile.jsonld``        -> :class:`ProfileDocument` (a ``schema:Person`` node)
- ``sources/papers.jsonld`` -> :class:`PapersDocument` of :class:`PaperRecord`
- ``sources/grants.jsonld`` -> :class:`GrantsDocument` of :class:`GrantRecord`

Build bookkeeping is not part of that record; it lives in
``.build/<slug>/meta/build_state.json`` (see :mod:`researcher_profiles.build_state`).

The format gate is ``conformsTo`` (a resolvable IRI). A document without it
fails to load, naming the one format it could have been.

**JSON-LD shape lives in the serializers, not in the attribute types.**
``p.affiliation`` is a ``str``; ``paper.year`` is an ``int``; ``paper.journal``
is a ``str``. Serialization turns those into an ``Organization`` node, an
``xsd:gYear`` string, and a ``Periodical`` node respectively, and validation
turns them back. Python callers never touch a node object they did not ask for.

How the schema package is laid out
==================================

Import every name from ``researcher_profiles.schema``; the modules below
are private and may move. ``_common`` is the leaf (the format hint, the depth
and privacy tiers, the provenance labels, the tolerant ``_Base``) and
``_identity`` wraps scholarcore's rid grammar with RP-specific hints. The
models sit on top of those two: ``_parts`` (the nested nodes of the profile and
the :class:`ArtifactRef` manifest entry), ``_proof`` (the verification envelope),
``_document`` (:class:`ProfileDocument` and its field groups) and ``_sources``
(the ``sources/`` sidecars: papers, grants, summary frontmatter). ``_career``
holds the pure current-rank helpers over :class:`CareerStage`.
"""

from scholarcore import CareerEntry, Training
from scholarcore.identity import LOCAL_RID_RE, is_local, is_rid, orcid_of

from ._career import (
    CURRENT_RANKS,
    FACULTY_RANKS,
    TRAINEE_RANKS,
    CurrentRank,
    current_rank_is_self_reported,
    current_rank_of,
    is_trainee,
    merge_career_stage,
    self_reported_stage,
)
from ._common import _VISIBILITY_ORDER as _VISIBILITY_ORDER
from ._common import (
    ACCESS_RIGHTS_IRI,
    ACCESS_RIGHTS_KEY,
    ALWAYS_PRIVATE_ROLES,
    FORMAT_HINT,
    KNOWN_PROVENANCE,
    RENAMED_TIERS,
    ROLE_DEFAULT_VISIBILITY,
    ProfileLevel,
    Provenance,
    Visibility,
    most_restrictive,
    role_default_visibility,
)
from ._document import ANCHOR_FIELDS, DERIVED_FIELDS, DOCUMENT_FIELDS, ProfileDocument
from ._identity import (
    SLUG_RE,
    mint_local_rid,
    normalize_doi,
    validate_ref,
    validate_rid,
)
from ._identity import _slugify as _slugify
from ._parts import (
    Anchor,
    ArtifactRef,
    CareerStage,
    ConceptReference,
    Identifier,
    InterestConcept,
    InterestEvidence,
    InterestMethod,
    PaperStats,
    ResearchInterest,
    ResearchOutput,
    SectionVisibility,
    SiteCapabilities,
    SiteInfrastructure,
    effective_interests,
    interests_from_text,
    merge_generated_interests,
    project_interests,
)
from ._path import (
    CITATIONS_URL,
    CLINICAL_EXPERTISE_URL,
    CV_URL,
    EXPERTISE_URL,
    FLAT_INDEX_URL,
    GRANTS_URL,
    NOT_INTERESTED_PAPERS_URL,
    PAPERS_URL,
    PRIVATE_DOCUMENTS_URL,
    PROFILE_DOCUMENT,
    PROFILE_PATH_PATTERN,
    PROFILE_PATH_RULE,
    SEED_PAPERS_URL,
    SOUL_URL,
    SQLITE_INDEX_URL,
    SUMMARY_SUFFIX,
    TRIALS_URL,
    ProfilePath,
    ProfilePathError,
    fulltext_path,
    summary_path,
)
from ._proof import (
    KNOWN_PROOF_KINDS,
    REGISTRY_ISSUED_PROOF_KINDS,
    Proof,
    strip_registry_issued_from_document,
    strip_registry_issued_proofs,
)
from ._sources import (
    NOT_INTERESTED_PAPERS_MAX,
    PRIVATE_DOCUMENT_TEXT_MAX,
    PRIVATE_DOCUMENT_TEXT_MIN,
    PRIVATE_DOCUMENT_TITLE_MAX,
    PRIVATE_DOCUMENTS_MAX,
    SEED_PAPERS_MAX,
    GrantRecord,
    GrantsDocument,
    MeshHeading,
    NotInterestedAddedVia,
    NotInterestedPaperRecord,
    NotInterestedPapersDocument,
    PaperRecord,
    PapersDocument,
    PrivateDocumentAddedVia,
    PrivateDocumentKind,
    PrivateDocumentRecord,
    PrivateDocumentsDocument,
    SeedAddedVia,
    SeedPaperRecord,
    SeedPapersDocument,
    SummaryFile,
    TrialRecord,
    TrialsDocument,
    TrialStats,
    listed_paper_id,
    new_private_doc_id,
)

__all__ = [
    "ACCESS_RIGHTS_IRI",
    "ACCESS_RIGHTS_KEY",
    "ALWAYS_PRIVATE_ROLES",
    "LOCAL_RID_RE",
    "SLUG_RE",
    "ANCHOR_FIELDS",
    "Anchor",
    "ArtifactRef",
    "CareerEntry",
    "CareerStage",
    "CURRENT_RANKS",
    "FACULTY_RANKS",
    "CurrentRank",
    "TRAINEE_RANKS",
    "current_rank_is_self_reported",
    "current_rank_of",
    "is_trainee",
    "merge_career_stage",
    "self_reported_stage",
    "ConceptReference",
    "DERIVED_FIELDS",
    "DOCUMENT_FIELDS",
    "GrantRecord",
    "GrantsDocument",
    "Identifier",
    "FORMAT_HINT",
    "KNOWN_PROOF_KINDS",
    "KNOWN_PROVENANCE",
    "MeshHeading",
    "NOT_INTERESTED_PAPERS_MAX",
    "NotInterestedAddedVia",
    "NotInterestedPaperRecord",
    "NotInterestedPapersDocument",
    "PaperRecord",
    "PaperStats",
    "PapersDocument",
    "CITATIONS_URL",
    "CLINICAL_EXPERTISE_URL",
    "CV_URL",
    "EXPERTISE_URL",
    "FLAT_INDEX_URL",
    "GRANTS_URL",
    "PAPERS_URL",
    "PROFILE_DOCUMENT",
    "PROFILE_PATH_PATTERN",
    "PROFILE_PATH_RULE",
    "NOT_INTERESTED_PAPERS_URL",
    "PRIVATE_DOCUMENTS_URL",
    "SEED_PAPERS_URL",
    "SOUL_URL",
    "SQLITE_INDEX_URL",
    "SUMMARY_SUFFIX",
    "TRIALS_URL",
    "fulltext_path",
    "summary_path",
    "PRIVATE_DOCUMENTS_MAX",
    "PRIVATE_DOCUMENT_TEXT_MAX",
    "PRIVATE_DOCUMENT_TEXT_MIN",
    "PRIVATE_DOCUMENT_TITLE_MAX",
    "PrivateDocumentAddedVia",
    "PrivateDocumentKind",
    "PrivateDocumentRecord",
    "PrivateDocumentsDocument",
    "ProfileDocument",
    "ProfileLevel",
    "ProfilePath",
    "ProfilePathError",
    "Proof",
    "REGISTRY_ISSUED_PROOF_KINDS",
    "Provenance",
    "RENAMED_TIERS",
    "ROLE_DEFAULT_VISIBILITY",
    "ResearchOutput",
    "SEED_PAPERS_MAX",
    "SeedAddedVia",
    "SeedPaperRecord",
    "SeedPapersDocument",
    "SectionVisibility",
    "SiteCapabilities",
    "SiteInfrastructure",
    "Visibility",
    "most_restrictive",
    "SummaryFile",
    "TrialRecord",
    "TrialsDocument",
    "TrialStats",
    "Training",
    "InterestConcept",
    "InterestEvidence",
    "InterestMethod",
    "ResearchInterest",
    "effective_interests",
    "interests_from_text",
    "merge_generated_interests",
    "project_interests",
    "is_local",
    "is_rid",
    "listed_paper_id",
    "mint_local_rid",
    "new_private_doc_id",
    "normalize_doi",
    "orcid_of",
    "role_default_visibility",
    "validate_ref",
    "validate_rid",
    "strip_registry_issued_from_document",
    "strip_registry_issued_proofs",
]
