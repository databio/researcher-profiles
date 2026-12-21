import type { PaperEntry, ProfileDetail } from "../types";
import { ProfileArticle } from "./ProfileArticle";
import type { LoadSummary } from "./PaperRow";
import styles from "./viewer.module.css";

export interface ResearcherProfileViewerProps {
  /** Full profile detail (metadata + expertise/soul markdown). */
  detail: ProfileDetail;
  /** The paper corpus. Pass [] when unloaded/empty. */
  papers?: PaperEntry[];
  /** Lazy per-paper summary loader; omit to disable summary expansion. */
  loadSummary?: LoadSummary;
}

/**
 * Data-agnostic shell: the profile as the same article the browser shows. No
 * fetching, no auth: the host supplies fetched data and an optional
 * `loadSummary` callback. `expertise` and `soul` are null both when withheld
 * by privacy tier and when empty; a host that wants to say "withheld" reads
 * `detail.withheld`.
 */
export function ResearcherProfileViewer({
  detail,
  papers = [],
  loadSummary,
}: ResearcherProfileViewerProps) {
  return (
    <div className={styles.viewer}>
      <ProfileArticle detail={detail} papers={papers} loadSummary={loadSummary} />
    </div>
  );
}
