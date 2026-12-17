/**
 * Wire contract for the researcher-profiles HTTP API.
 *
 * GENERATED FILE: do not edit by hand.
 * Regenerate with `npm run gen:types` (source: src/researcher_profiles/api_models.py).
 */

/**
 * HTTP wire types for the researcher-profiles API (researcher_profiles.models.api). Generated; do not edit by hand.
 */
export interface ResearcherProfileWireContract {
  artifact_tier: ArtifactTier;
  artifact_visibility: ArtifactVisibility;
  file_list: FileList;
  pagination: Pagination;
  paper_entry: PaperEntry;
  paper_page: PaperPage;
  paper_record_view: PaperRecordView;
  paper_row: PaperRow;
  paper_summary: PaperSummary;
  passage: Passage;
  passage_list: PassageList;
  passage_request: PassageRequest;
  profile_detail: ProfileDetail;
  profile_list_entry: ProfileListEntry;
  profile_metadata: ProfileMetadataPayload;
  profile_parts: ProfileParts;
  profile_record: ProfileRecord;
  profile_summary: ProfileSummary;
  section_tier: SectionTier;
  section_tier_report: SectionTierReport;
  size: Size;
  summary_batch: SummaryBatch;
  text_page: TextPage;
  text_section: TextSection;
  trimmed: Trimmed;
  visibility_patch: VisibilityPatch;
  visibility_report: VisibilityReport;
  [k: string]: unknown;
}
/**
 * One artifact's tier, and why: the read side of the visibility API.
 *
 * Computed by ``privacy.explain_tiers``; ``visible_to`` comes from
 * ``privacy.tier_allows``.
 */
export interface ArtifactTier {
  content_url: string;
  declared: string;
  effective: string;
  name?: string | null;
  paper_id?: string | null;
  raised_by?: string[];
  role?: string | null;
  visible_to?: string[];
  [k: string]: unknown;
}
/**
 * One per-artifact visibility change. Supply exactly one selector
 * (``content_url``, ``paper_id``, or ``role``) plus the target ``visibility``.
 */
export interface ArtifactVisibility {
  content_url?: string | null;
  paper_id?: string | null;
  role?: string | null;
  visibility: string;
  [k: string]: unknown;
}
/**
 * ``GET /profiles/{slug}/files``: the manifest, labeled for this caller.
 */
export interface FileList {
  files?: {
    [k: string]: unknown;
  }[];
  withheld?: string[];
  [k: string]: unknown;
}
/**
 * Where one page sits. Page-based fields and ``next_page_token`` never mix.
 */
export interface Pagination {
  next_page_token?: string | null;
  page?: number | null;
  page_size: number;
  total?: number | null;
  total_pages?: number | null;
  [k: string]: unknown;
}
/**
 * One paper as the static publisher and ``rp-ui-lib`` list it.
 *
 * The HTTP read is :class:`PaperPage`.
 */
export interface PaperEntry {
  authors?: string[] | null;
  doi?: string | null;
  first_author?: string | null;
  full_text_link?: string | null;
  journal?: string | null;
  openalex_id?: string | null;
  paper_id?: string | null;
  pmid?: string | null;
  summary_available?: boolean;
  title: string;
  year?: number | null;
  [k: string]: unknown;
}
/**
 * ``GET /profiles/{slug}/papers``: one token-based page of paper rows.
 *
 * ``pagination.total`` counts matching rows before paging; it is absent for
 * a ranked (``q``) page, which is one top-N page with no next token.
 */
export interface PaperPage {
  filters_applied?: {
    [k: string]: unknown;
  };
  note?: string | null;
  pagination: Pagination;
  results: PaperRow[];
  search_mode_used?: ("hybrid" | "keyword") | null;
  [k: string]: unknown;
}
/**
 * One row of ``GET /profiles/{slug}/papers``: enough to choose the next read.
 */
export interface PaperRow {
  doi?: string | null;
  first_author?: string | null;
  journal?: string | null;
  matched_by?: ("keyword" | "semantic")[] | null;
  openalex_id?: string | null;
  paper_id: string;
  score?: number | null;
  summary: Size;
  summary_short?: string | null;
  text: Size;
  title: string;
  version: string;
  year?: number | null;
  [k: string]: unknown;
}
/**
 * What this caller may fetch of one deeper part, and how big it is.
 *
 * ``available`` means *this* caller can fetch it through a route that exists,
 * not that the store holds it. ``bytes`` is the UTF-8 size of the stored
 * body; ``approx_tokens`` is ``bytes // 4``.
 */
export interface Size {
  approx_tokens?: number | null;
  available: boolean;
  bytes?: number | null;
  reason?: ("not_permitted" | "none" | "not_uploaded") | null;
  [k: string]: unknown;
}
/**
 * ``GET /profiles/{slug}/papers/{paper_id}``: one paper, sized for the caller.
 */
export interface PaperRecordView {
  fields: {
    [k: string]: unknown;
  };
  paper_id: string;
  parts: {
    [k: string]: Size;
  };
  sections?: string[] | null;
  summary?: string | null;
  summary_source?: ("generated" | "record") | null;
  title: string;
  version: string;
  view: "record" | "full";
  withheld?: string[];
  [k: string]: unknown;
}
/**
 * One summary, as the static publisher and ``rp-ui-lib`` carry it.
 */
export interface PaperSummary {
  paper_id: string;
  summary: string;
  [k: string]: unknown;
}
/**
 * One passage that answers a query, from a source this caller may read.
 */
export interface Passage {
  matched_by: ("keyword" | "semantic")[];
  offset?: number | null;
  score: number;
  section?: string | null;
  source: "full_text" | "summary" | "abstract" | "soul" | "expertise" | "cv" | "web" | "grant";
  source_id?: string | null;
  text: string;
  [k: string]: unknown;
}
/**
 * ``POST .../passages``: the best passages, and what was searched.
 */
export interface PassageList {
  k_applied: number;
  note?: string | null;
  passages: Passage[];
  search_mode_used: "hybrid" | "keyword" | "hybrid+keyword_fulltext";
  searched?: string[];
  [k: string]: unknown;
}
/**
 * Body of ``POST .../passages``.
 */
export interface PassageRequest {
  k?: number | null;
  query: string;
  [k: string]: unknown;
}
/**
 * The whole-profile display shape: metadata, both narratives, the manifest.
 *
 * The shape the static publisher writes and ``rp-ui-lib`` renders. The HTTP
 * read is :class:`ProfileRecord`.
 */
export interface ProfileDetail {
  content_hash?: string | null;
  expertise?: string | null;
  manifest?: {
    [k: string]: unknown;
  }[];
  metadata: ProfileMetadataPayload;
  rid?: string | null;
  slug: string;
  soul?: string | null;
  withheld?: string[];
  [k: string]: unknown;
}
/**
 * Wire shape of ``profile.jsonld``-derived metadata.
 *
 * Mirrors the on-disk :class:`~researcher_profiles.schema.ProfileDocument`
 * but allows extra keys and is not JSON-LD. For the published bytes, fetch
 * ``/profiles/{slug}/profile.jsonld``.
 */
export interface ProfileMetadataPayload {
  affiliation?: string | null;
  career?: {
    [k: string]: unknown;
  }[];
  expertise?: string[];
  field?: string | null;
  interests?: string[];
  job_title?: string | null;
  level?: string;
  license?: string | null;
  methodological_commitments?: string[];
  name: string;
  not_interests?: string[];
  openalex_id?: string | null;
  provenance?: string | null;
  regulatory_experience?: string[];
  research_interests?: ResearchInterest[];
  rid?: string | null;
  same_as?: string[];
  scholar_url?: string | null;
  section_visibility?: {
    [k: string]: unknown;
  }[];
  site_capabilities?: {
    [k: string]: unknown;
  } | null;
  subfields?: string[];
  summary?: string | null;
  therapeutic_areas?: {
    [k: string]: unknown;
  }[];
  training?: {
    [k: string]: unknown;
  }[];
  url?: string | null;
  visibility?: string;
  [k: string]: unknown;
}
/**
 * One weighted person-to-concept link (``rp:ResearchInterest``).
 *
 * Modeled on the Weighted Interest Ontology pattern (person ->
 * ``wi:WeightedInterest`` -> topic, with ``wi:weight``). ``weight`` is signed
 * in ``[-1, 1]``: +1 a core interest, 0 declared neutral, -1 a hard exclude
 * when the entry is ``declared``, and any other negative value means rank
 * lower. A missing weight means *unknown*, never 0, which is why an inferred
 * entry built from paper counts carries its share in ``evidence`` and leaves
 * ``weight`` unset. An inferred entry built from what the person judged
 * (votes on papers) may carry one.
 *
 * Several entries may cover one concept; :func:`effective_interests` picks
 * the one that counts.
 */
export interface ResearchInterest {
  "@context"?: string | null;
  "@id"?: string | null;
  "@type"?: string | null;
  assertedAt: string;
  concept: InterestConcept;
  evidence?: InterestEvidence | null;
  generator: string;
  method: "declared" | "inferred" | "imported";
  weight?: number | null;
  [k: string]: unknown;
}
/**
 * The concept a :class:`ResearchInterest` points at.
 *
 * Two forms, never mixed. A **coded** concept names a term in a controlled
 * vocabulary: ``system`` (the vocabulary URI), ``code``, ``display`` (the
 * label snapshot a human reads), an optional pinned ``version``, and the
 * term's own IRI as ``@id``. A **text-only** concept is a ``label`` with
 * ``unmapped: true`` and no ``@id``, ``system`` or ``code``: an interest no
 * vocabulary covers, kept rather than forced onto a wrong term.
 *
 * The field names follow FHIR ``Coding`` (``system``, ``code``,
 * ``display``, ``version``), so a Coding view is a rename, not a mapping.
 */
export interface InterestConcept {
  "@context"?: string | null;
  "@id"?: string | null;
  "@type"?: string | null;
  code?: string | null;
  display?: string | null;
  label?: string | null;
  system?: string | null;
  unmapped?: boolean;
  version?: string | null;
  [k: string]: unknown;
}
/**
 * Why an inferred interest was proposed: raw counts live here, not in weight.
 */
export interface InterestEvidence {
  "@context"?: string | null;
  "@id"?: string | null;
  "@type"?: string | null;
  major_share?: number | null;
  papers?: string[];
  share?: number | null;
  [k: string]: unknown;
}
/**
 * One row of ``GET /profiles`` (a :class:`Paged` page of these).
 *
 * ``url`` is the profile's content base URL.
 */
export interface ProfileListEntry {
  affiliation?: string | null;
  clinical?: boolean;
  contaminated_count?: number;
  content_hash?: string | null;
  etag?: string | null;
  field?: string | null;
  fulltext_pct?: number;
  level?: string;
  name: string;
  paper_count?: number;
  profile_id?: number | null;
  rid?: string | null;
  slug: string;
  summary_count?: number;
  url: string;
  [k: string]: unknown;
}
/**
 * Sizes of a profile's deeper parts, for this caller.
 */
export interface ProfileParts {
  expertise: Size;
  files_withheld?: {
    [k: string]: number;
  };
  papers: Size;
  soul: Size;
  [k: string]: unknown;
}
/**
 * ``GET /profiles/{slug}``: one profile, sized for the caller.
 *
 * ``view="record"`` (the default) is the trimmed record: the fields an agent
 * or a list view commonly needs, long lists cut to their top entries with a
 * total, no JSON-LD plumbing, no file manifest, no narrative bodies. It stays
 * under 8 KB. ``view="full"`` carries every metadata field untrimmed, plus
 * the ``soul`` and ``expertise`` bodies, for an edit form.
 */
export interface ProfileRecord {
  content_hash?: string | null;
  etag?: string | null;
  expertise?: string | null;
  fields: {
    [k: string]: unknown;
  };
  parts: ProfileParts;
  rid?: string | null;
  slug: string;
  soul?: string | null;
  view: "record" | "full";
  withheld?: string[];
  [k: string]: unknown;
}
export interface ProfileSummary {
  affiliation?: string | null;
  clinical?: boolean;
  contaminated_count?: number;
  content_hash?: string | null;
  etag?: string | null;
  field?: string | null;
  fulltext_pct?: number;
  level?: string;
  name: string;
  paper_count?: number;
  profile_id?: number | null;
  rid?: string | null;
  slug: string;
  summary_count?: number;
  [k: string]: unknown;
}
/**
 * One inline section's declared tier.
 *
 * Set through the visibility patch, not the metadata patch, because only
 * that surface knows about host floors and the full-text lock.
 */
export interface SectionTier {
  section: string;
  visibility: string;
  [k: string]: unknown;
}
/**
 * One inline section's tiers, and who they let in.
 *
 * ``declared`` is what the owner set; ``effective`` is what governs after
 * the profile default folds in.
 */
export interface SectionTierReport {
  declared: string;
  effective: string;
  section: string;
  visible_to?: string[];
  [k: string]: unknown;
}
/**
 * ``GET /profiles/{slug}/summaries?ids=``: several summaries in one read.
 */
export interface SummaryBatch {
  limit_applied: number;
  not_processed?: string[];
  summaries?: {
    [k: string]: string;
  };
  unavailable?: {
    [k: string]: "not_permitted" | "none" | "not_uploaded";
  };
  [k: string]: unknown;
}
/**
 * One bounded page of a long text (``.../text``).
 */
export interface TextPage {
  content_hash?: string | null;
  has_more: boolean;
  next_offset?: number | null;
  offset: number;
  returned_chars: number;
  section?: string | null;
  sections?: TextSection[];
  text: string;
  total_chars: number;
  [k: string]: unknown;
}
/**
 * One heading's span in a text: what ``section=`` accepts.
 */
export interface TextSection {
  chars: number;
  name: string;
  offset: number;
  [k: string]: unknown;
}
/**
 * The first entries of a long list, and how many there are in all.
 */
export interface Trimmed {
  top?: unknown[];
  total?: number;
  [k: string]: unknown;
}
/**
 * Set the profile-level default tier, per-artifact tiers, section tiers.
 */
export interface VisibilityPatch {
  artifacts?: ArtifactVisibility[];
  base_hash?: string | null;
  profile_visibility?: string | null;
  sections?: SectionTier[];
  [k: string]: unknown;
}
/**
 * ``GET /profiles/{slug}/visibility``: what is published, and to whom.
 */
export interface VisibilityReport {
  artifacts?: ArtifactTier[];
  counts?: {
    [k: string]: number;
  };
  profile_floor?: string | null;
  profile_floor_reason?: string | null;
  profile_visibility: string;
  rid?: string | null;
  sections?: SectionTierReport[];
  slug: string;
  [k: string]: unknown;
}

/**
 * One page of a list endpoint: `{results, pagination, note}`.
 *
 * Page-based lists fill `pagination.page` and `total_pages`; token-based
 * lists fill `pagination.next_page_token` (`null` on the last page).
 */
export interface Paged<T> {
  results: T[];
  pagination: Pagination;
  note?: string | null;
  [k: string]: unknown;
}
/**
 * `GET /profiles`: one page-based page of profile rows.
 */
export type ProfileListPage = Paged<ProfileListEntry>;
