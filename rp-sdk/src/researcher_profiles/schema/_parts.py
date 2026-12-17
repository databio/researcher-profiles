"""Nested value objects of ``profile.jsonld``: the nodes a
:class:`ProfileDocument` carries but that are not documents in their own right,
plus :class:`ArtifactRef`, the manifest entry.

Training and CareerEntry come from scholarcore.
"""

from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import Field, model_validator

from ._common import ACCESS_RIGHTS_KEY, Visibility, _Base, role_default_visibility
from ._path import ProfilePath
from .jsonld import JsonLdModel


class ResearchOutput(JsonLdModel):
    """The base type for every research output a researcher produces.

    An entry in the ``researchOutputs`` list (``rp:researchOutput``): software,
    a dataset, a protocol, a reagent, or another non-paper output. Papers live
    in ``sources/papers.jsonld``; :class:`~.PaperRecord` specializes this class.

    A research output is a citable thing, so it may carry an optional ``@id``
    and ``@type``.

    ``type`` is free text, not a closed enum. The recommended vocabulary is
    ``software``, ``dataset``, ``protocol``, ``reagent``, ``model``, ``grant``,
    ``abstract``, ``presentation``, ``patent``, ``standard`` (see
    ``docs/rp-spec/index.md``); a publisher may use any other value.
    """

    type: str
    name: str
    description: str | None = None
    url: str | None = None


class Anchor(_Base):
    """Disambiguation evidence (``rp:anchor``).

    ``sources`` and ``created_at`` are part of the evidence, not bookkeeping:
    the anchor's claim is "these public records were consulted and found
    consistent", which is unverifiable without knowing which records and when.
    """

    disambiguation_evidence: str | None = None
    confidence: str | None = None
    #: The URLs consulted when anchoring (ORCID person/employments, OpenAlex).
    sources: list[str] = []
    #: ISO-8601 timestamp of when the anchoring was performed.
    created_at: str | None = None


class PaperStats(_Base):
    """Author position statistics (``rp:paperStats``)."""

    first: int = 0
    last: int = 0
    middle: int = 0
    unknown: int = 0
    corresponding: int = 0
    total: int = 0
    year_min: int = 0
    year_max: int = 0


CurrentRank = Literal[
    "assistant_professor",
    "associate_professor",
    "professor",
    "research_faculty",
    "staff_scientist",
    "postdoc",
    "graduate_student",
    "undergraduate",
    "clinician",
    "industry",
    "other",
]
"""A person's current rank or position (``CareerStage.current_rank``)."""


class CareerStage(_Base):
    """Date-anchored career-stage and eligibility facts (``rp:careerStage``).

    Stores anchor facts, not verdicts. Eligibility (NIH ESI, K99, NSF CAREER,
    ...) depends on an application due date, so the profile records the dated
    facts an evaluator applies a rule to, never "is_esi: true". ``None`` and
    ``"unknown"`` are legal everywhere so an evaluator can say "can't
    determine" instead of guessing.

    ``source`` says who asserted the stage. A build infers it from CV, ORCID
    and grant evidence (``inferred``); the profile owner can state it
    (``self_reported``). A self-reported stage outranks any inferred one: a
    build, a merge or a lens may fill its empty facts but never replaces it
    (:func:`~researcher_profiles.schema.merge_career_stage`).

    Out of scope (use ``notes`` or ask the human): citizenship /
    visa status, postdoc research-months accounting, ESI extensions.
    """

    as_of: str = Field(
        description=(
            "ISO date on which these facts were assessed. not the profile "
            "build date. Every fact below is a claim as of this date."
        )
    )
    sources_checked: list[Literal["grants", "publications", "training", "employment"]] = Field(
        default=[],
        description=(
            "Source categories consulted when these facts were assessed, from "
            "'grants', 'publications', 'training', 'employment'. Disambiguates "
            "nulls: a null field whose category is listed here "
            "means the source was checked and nothing was found (established "
            "absence); a null field whose category is not listed means nobody "
            "looked. E.g. first_r01_equivalent_year null with 'grants' listed "
            "means no R01-equivalent award exists; null without 'grants' means "
            "grant records were never consulted."
        ),
    )
    terminal_degree_year: int | None = Field(
        default=None,
        description="Year the terminal degree was completed; null if unknown.",
    )
    terminal_degree_type: Literal["research", "clinical"] | None = Field(
        default=None,
        description=(
            "Whether the terminal degree is a research or clinical degree. NIH "
            "ESI runs from the later of terminal research degree and end of "
            "clinical training, so the distinction matters."
        ),
    )
    clinical_training_end_year: int | None = Field(
        default=None,
        description=(
            "Year residency/fellowship clinical training ended; null when the "
            "person had none or it is unknown."
        ),
    )
    first_independent_appointment_year: int | None = Field(
        default=None,
        description="Year of the first independent faculty/PI appointment.",
    )
    current_rank: CurrentRank | None = Field(
        default=None,
        description=(
            "The person's current rank or position. When source is 'inferred' "
            "a model guessed it from the evidence; null if unknown."
        ),
    )
    tenure_status: Literal["tenured", "untenured_tenure_track", "non_tenure_track", "unknown"] = (
        Field(
            description=(
                "Tenure status. Use 'unknown' unless the evidence states it. Do not "
                "infer it from rank, since assistant professors may be off the "
                "tenure track and research faculty usually are."
            )
        )
    )
    independence: Literal["independent", "mentored", "trainee", "unknown"] = Field(
        description=(
            "Whether the researcher currently runs an independent program, works "
            "under a mentor, or is still a trainee. Use 'unknown' when unclear."
        )
    )
    first_r01_equivalent_year: int | None = Field(
        default=None,
        description=(
            "First year as PD/PI of a substantial independent NIH award "
            "(R01, DP1, DP2, DP5, R37, RF1, RL1, U01, some R35). null means "
            "none found as of as_of (see sources_checked). K, R00, R03, R21, "
            "F and T awards and a one-year R56 do not count and must not be "
            "recorded here."
        ),
    )
    notes: str | None = Field(
        default=None,
        description=(
            "Free text for anything the fields cannot carry: eligibility "
            "extensions, career gaps, MPI nuances, or citizenship if the "
            "researcher volunteered it."
        ),
    )
    evidence: str = Field(
        description=(
            "One sentence naming the sources these facts came from, e.g. which "
            "ORCID employment records and training entries were used."
        )
    )
    confidence: Literal["high", "medium", "low"] = Field(
        description="Overall confidence in the facts recorded here."
    )
    source: Literal["self_reported", "inferred"] = Field(
        default="inferred",
        description=(
            "Who asserted this stage. 'self_reported' means the profile owner (or "
            "someone editing on their behalf) stated it, and a build must not "
            "replace it. Builders never write 'self_reported'."
        ),
    )


class Identifier(JsonLdModel):
    """A ``schema:PropertyValue`` identifier node.

    For identifiers other than the profile's ``@id``, such as OpenAlex or Scopus.
    """

    type_: str | None = Field(default="PropertyValue", alias="@type")
    property_id: str = Field(alias="propertyID")
    value: str


class ConceptReference(JsonLdModel):
    """One term in a controlled vocabulary (``rp:concept``).

    The ``system``/``code``/``version`` triple is what makes a concept
    comparable across profiles; ``label`` is only what a human reads. Used by
    ``therapeutic_areas``; research interests use :class:`InterestConcept`.
    """

    system: str
    code: str
    label: str
    version: str | None = None


class InterestConcept(JsonLdModel):
    """The concept a :class:`ResearchInterest` points at.

    Two forms, never mixed. A **coded** concept names a term in a controlled
    vocabulary: ``system`` (the vocabulary URI), ``code``, ``display`` (the
    label snapshot a human reads), an optional pinned ``version``, and the
    term's own IRI as ``@id``. A **text-only** concept is a ``label`` with
    ``unmapped: true`` and no ``@id``, ``system`` or ``code``: an interest no
    vocabulary covers, kept rather than forced onto a wrong term.

    The field names follow FHIR ``Coding`` (``system``, ``code``,
    ``display``, ``version``), so a Coding view is a rename, not a mapping.
    """

    system: str | None = None
    code: str | None = None
    display: str | None = None
    version: str | None = None
    label: str | None = None
    unmapped: bool = False

    @model_validator(mode="after")
    def _coded_or_text(self) -> "InterestConcept":
        coded = self.system is not None and self.code is not None
        if self.unmapped:
            if coded or self.system or self.code or self.id_ or not self.label:
                raise ValueError("text-only concept needs label and no @id/system/code")
        elif not coded or not self.display:
            raise ValueError("coded concept needs system, code and display")
        return self

    def _jsonld_node(self, data: dict[str, Any]) -> dict[str, Any]:
        # ``unmapped`` is written only when true.
        if not data.get("unmapped"):
            data.pop("unmapped", None)
        return data

    @property
    def text(self) -> str:
        """What a human reads: the label of a text-only concept, else ``display``."""
        return (self.label if self.unmapped else self.display) or ""

    @property
    def key(self) -> str:
        """Identity for precedence: ``system|code``, or the casefolded label."""
        if self.unmapped:
            return "text|" + (self.label or "").casefold()
        return f"{self.system}|{self.code}"


class InterestEvidence(JsonLdModel):
    """Why an inferred interest was proposed: raw counts live here, not in weight."""

    #: Work ids (OpenAlex ``W…`` or paper ids) that carry the concept.
    papers: list[str] = []
    #: Share of the profile's papers that carry the concept, in ``[0, 1]``.
    share: float | None = Field(default=None, ge=0, le=1)
    #: For a MeSH concept: the share of the papers on which it is a major
    #: topic. ``share`` stays the share that carry it at all.
    major_share: float | None = Field(default=None, ge=0, le=1)


#: Who said so. ``declared``: the person. ``inferred``: computed from papers or
#: from votes on papers, or written by a model. ``imported``: copied from
#: another record (e.g. ORCID).
InterestMethod = Literal["declared", "inferred", "imported"]


class ResearchInterest(JsonLdModel):
    """One weighted person-to-concept link (``rp:ResearchInterest``).

    Modeled on the Weighted Interest Ontology pattern (person ->
    ``wi:WeightedInterest`` -> topic, with ``wi:weight``). ``weight`` is signed
    in ``[-1, 1]``: +1 a core interest, 0 declared neutral, -1 a hard exclude
    when the entry is ``declared``, and any other negative value means rank
    lower. A missing weight means *unknown*, never 0, which is why an inferred
    entry built from paper counts carries its share in ``evidence`` and leaves
    ``weight`` unset. An inferred entry built from what the person judged
    (votes on papers) may carry one.

    Several entries may cover one concept; :func:`effective_interests` picks
    the one that counts.
    """

    type_: str | None = Field(default="ResearchInterest", alias="@type")
    concept: InterestConcept
    weight: float | None = Field(default=None, ge=-1, le=1)
    method: InterestMethod
    #: What produced the entry: ``user``, ``llm``, ``profile-wizard``,
    #: ``openalex-topics@2026-09``, ...
    generator: str = Field(min_length=1)
    asserted_at: datetime = Field(alias="assertedAt")
    evidence: InterestEvidence | None = None


def effective_interests(entries: Iterable[ResearchInterest]) -> list[ResearchInterest]:
    """The one entry per concept that counts, in first-appearance order.

    Precedence: a ``declared`` entry beats an ``inferred`` or ``imported``
    one; among equals the newest ``assertedAt`` wins.
    """
    best: dict[str, ResearchInterest] = {}
    for e in entries:
        k = e.concept.key
        cur = best.get(k)
        if cur is None or _rank(e) > _rank(cur):
            best[k] = e
    return list(best.values())


def _rank(e: ResearchInterest) -> tuple[int, datetime]:
    at = e.asserted_at
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return (1 if e.method == "declared" else 0, at)


#: The weight a free-text list entry gets when it becomes a typed entry:
#: "interested" / "less interested", the middle stops of the scale.
TEXT_INTEREST_WEIGHT = 0.5


def interests_from_text(
    interests: Iterable[str],
    not_interests: Iterable[str] = (),
    *,
    generator: str,
    method: InterestMethod,
    asserted_at: datetime | None = None,
) -> list[ResearchInterest]:
    """Text-only entries for two free-text lists (+0.5 and -0.5).

    Blank and repeated labels (case-insensitive) are dropped.
    """
    at = asserted_at or datetime.now(timezone.utc).replace(microsecond=0)
    out: list[ResearchInterest] = []
    seen: set[str] = set()
    for labels, weight in (
        (interests, TEXT_INTEREST_WEIGHT),
        (not_interests, -TEXT_INTEREST_WEIGHT),
    ):
        for raw in labels:
            label = (raw or "").strip()
            if not label or label.casefold() in seen:
                continue
            seen.add(label.casefold())
            out.append(
                ResearchInterest(
                    concept=InterestConcept(label=label, unmapped=True),
                    weight=weight,
                    method=method,
                    generator=generator,
                    assertedAt=at,
                )
            )
    return out


def merge_generated_interests(
    existing: Iterable[ResearchInterest | dict[str, Any]],
    generated: Iterable[ResearchInterest],
    *,
    generator_prefix: str,
) -> list[ResearchInterest]:
    """Replace one generator's entries, keeping every other entry.

    A rebuild regenerates only what it generates: entries whose ``generator``
    starts with ``generator_prefix`` (``llm``, ``openalex-topics``) are dropped
    and ``generated`` appended; everything else, and every declared entry
    whatever its generator, survives.
    """
    kept: list[ResearchInterest] = []
    for e in existing:
        entry = e if isinstance(e, ResearchInterest) else ResearchInterest.model_validate(e)
        if entry.method != "declared" and entry.generator.startswith(generator_prefix):
            continue
        kept.append(entry)
    return kept + list(generated)


def project_interests(entries: Iterable[ResearchInterest]) -> tuple[list[str], list[str]]:
    """``(interests, not_interests)``: labels of effective entries by weight sign.

    Positive weights are interests, negative weights not-interests; a missing
    weight (unknown) or 0 (declared neutral) goes in neither list.
    """
    pos: list[str] = []
    neg: list[str] = []
    for e in effective_interests(entries):
        if e.weight is None or e.weight == 0:
            continue
        (pos if e.weight > 0 else neg).append(e.concept.text)
    return pos, neg


class SectionVisibility(JsonLdModel):
    """A declared privacy tier for one inline section of the document.

    The tier for fields inside ``profile.jsonld``, as :class:`ArtifactRef`
    carries one for files. The section names are a closed set so that every
    section maps to the fields it governs; an unmapped section would protect
    nothing.
    """

    section: Literal[
        "summary",
        "expertise",
        "focus",
        "methods",
        "soul",
        "clinical",
        "site_capabilities",
        "regulatory_experience",
        "contact",
        "background",
    ]
    visibility: Visibility


class SiteInfrastructure(_Base):
    """What a trial site has to run a study with (``rp:siteCapabilities``).

    Every field is optional and ``None`` means unknown, never zero: a site
    whose coordinator count nobody recorded must not read as a site with no
    coordinators.
    """

    coordinators: int | None = Field(default=None, ge=0)
    irb_experience: bool | None = None
    phase_experience: list[str] = []


class SiteCapabilities(_Base):
    """A clinical site's capacity to host trials (``rp:siteCapabilities``).

    See the optional clinical extension in ``docs/rp-spec/index.md``.
    """

    patient_populations: list[str] = []
    disease_areas: list[str] = []
    infrastructure: SiteInfrastructure | None = None
    #: A coarse band, not a headcount. ``None`` is unknown and stays unknown.
    enrollment_capacity: Literal["low", "medium", "high"] | None = None


class ArtifactRef(JsonLdModel):
    """One manifest entry: a typed link to one artifact (file) inside the profile.

    ``contentUrl`` is always a relative path inside the profile, so a profile
    stays portable across servers, and a file has one spelling.
    """

    type_: str | None = Field(default="DigitalDocument", alias="@type")
    name: str | None = None
    encoding_format: str | None = Field(default=None, alias="encodingFormat")
    content_url: ProfilePath = Field(alias="contentUrl")
    role: str | None = None
    paper_id: str | None = Field(default=None, alias="paperId")
    #: Size and digest, so a consumer can budget or verify a fetch.
    bytes: int | None = None
    sha256: str | None = None
    #: For a generated artifact, a digest of the inputs it was made from. Kept
    #: only while ``sha256`` is unchanged, so a hand-edited file carries none.
    inputs_digest: str | None = Field(default=None, alias="inputsDigest")
    #: This artifact's declared privacy tier. Unset, it takes the role default
    #: (:func:`role_default_visibility`), which is a default, not a floor. The
    #: effective tier also folds in ``derived_from``; see
    #: :func:`researcher_profiles.privacy.effective_tiers`.
    visibility: Visibility = "public"
    #: Roles or paper_ids this artifact was derived from. Its effective tier is
    #: the most restrictive of its own and its sources'.
    derived_from: list[str] = Field(default=[], alias="derivedFrom")

    @model_validator(mode="before")
    @classmethod
    def _drop_access_rights(cls, data: Any) -> Any:
        # ``accessRights`` is derived at serve time, so a copy read back in is
        # dropped, never stored.
        if isinstance(data, dict) and ACCESS_RIGHTS_KEY in data:
            data = {k: v for k, v in data.items() if k != ACCESS_RIGHTS_KEY}
        return data

    @model_validator(mode="after")
    def _apply_role_tier(self) -> "ArtifactRef":
        if "visibility" not in self.model_fields_set:
            self.visibility = role_default_visibility(self.role)
        return self
