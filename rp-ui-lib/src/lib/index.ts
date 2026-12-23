/**
 * Presentational library for the researcher-profiles wire contract. This
 * directory plus `../types.ts` is what a host vendors, so keep it free of
 * host-specific code.
 */
export { ResearcherProfileViewer } from "./ResearcherProfileViewer";
export type { ResearcherProfileViewerProps } from "./ResearcherProfileViewer";
export { ProfileHeader, profileLinks } from "./ProfileHeader";
export { ProfileArticle, articleSections, shownWhenEmpty } from "./ProfileArticle";
export type { ArticleSection, HostSection, AboutRow, ProfileArticleProps, SectionHook } from "./ProfileArticle";
export { PROVENANCE_LABELS, licenseLabel } from "./provenance";
export { profileFields } from "./fields";
export type { ProfileFields } from "./fields";
export { MetadataPanel } from "./MetadataPanel";
export { MarkdownSection } from "./MarkdownSection";
export { PapersList } from "./PapersList";
export { PaperRow, readableSummary } from "./PaperRow";
export { citeLookup, linkCitations, paperAnchor } from "./citations";
export type { Cite, CiteLookup } from "./citations";
export type { FullTextHref, LoadSummary } from "./PaperRow";
export { Markdown } from "./Markdown";
export { markdownSubsections } from "./subsections";
export type { Subsection } from "./subsections";
export { worksGraphToPapers } from "./works";
export {
  INTEREST_BANDS,
  bandOf,
  conceptKey,
  conceptText,
  effectiveInterests,
  groupInterests,
  parseResearchInterests,
  sourceOf,
  vocabularyOf,
} from "./interests";
export type { InterestBand } from "./interests";
export type {
  ProfileDetail,
  ProfileMetadataPayload,
  ProfileSummary,
  ResearchInterest,
  InterestConcept,
  InterestEvidence,
  PaperEntry,
  PaperSummary,
  // The `PaperRow` type is not re-exported: the component above takes that name.
  ProfileRecord,
  ProfileParts,
  Size,
  Trimmed,
  Paged,
  Pagination,
  PaperPage,
  ProfileListEntry,
  ProfileListPage,
  PaperRecordView,
  SummaryBatch,
  FileList,
  TextPage,
  TextSection,
  PassageRequest,
  Passage,
  PassageList,
} from "../types";
