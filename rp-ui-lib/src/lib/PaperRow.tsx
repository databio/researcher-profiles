import { useState } from "react";
import type { PaperEntry } from "../types";
import { paperAnchor } from "./citations";
import { Markdown } from "./Markdown";
import styles from "./viewer.module.css";

export type LoadSummary = (paperId: string) => Promise<string>;

/**
 * Resolve a paper's internal full-text artifact (the profile's own copy) to a
 * URL, or null when the profile has none for that paper.
 */
export type FullTextHref = (paperId: string) => string | null;

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** A venue as a reader names it: no "unknown", no publisher in parentheses. */
function venueOf(journal: string | null | undefined): string | null {
  const v = (journal ?? "").replace(/\s*\([^)]*\)\s*$/, "").trim();
  return v && !/^unknown$/i.test(v) ? v : null;
}

const plain = (s: string) => s.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();

/** The one-line summary, unless it only says the title again. */
export function takeawayOf(paper: PaperEntry): string | null {
  const t = typeof paper.takeaway === "string" ? paper.takeaway.trim() : "";
  if (!t || /^reports on:/i.test(t)) return null;
  return plain(t).includes(plain(paper.title)) ? null : t;
}

/** How often the paper is cited, when the profile says. */
export const citedOf = (paper: PaperEntry): number | null => num(paper.cited_by_count);

/** Who wrote it and where: "Sheffield et al., Nature". The year is the caller's. */
export function bylineOf(paper: PaperEntry): string {
  const total = num(paper.total_authors);
  const authors = paper.first_author ? `${paper.first_author}${total && total > 1 ? " et al." : ""}` : null;
  return [authors, venueOf(paper.journal)].filter((x) => x !== null && x !== "").join(", ");
}

/** Where the paper's title links: the publisher, else the DOI, else the profile's own full text. */
export function titleHrefOf(paper: PaperEntry, fullTextHref?: FullTextHref): string | null {
  const internal = paper.paper_id && fullTextHref ? fullTextHref(paper.paper_id) : null;
  const doi = paper.doi ? `https://doi.org/${paper.doi.replace(/^https?:\/\/(dx\.)?doi\.org\//, "")}` : null;
  return paper.full_text_link || doi || internal;
}

/** The anchor the profile's writing links a citation to, when the paper has an id. */
export const paperIdOf = (paper: PaperEntry): string | undefined =>
  paper.paper_id ? paperAnchor(paper.paper_id) : undefined;

/**
 * A summary file as a reader wants it under its paper: without the build's
 * front matter, the paper's title again, its id and citekey lines, or a
 * "Summary" heading over the first part.
 */
export function readableSummary(md: string): string {
  return md
    .replace(/^\uFEFF?---\r?\n[\s\S]*?\r?\n---\r?\n/, "")
    .replace(/^\s*#\s[^\n]*\n/, "")
    .replace(/^\*\*(Paper ID|Citation):\*\*[^\n]*\n?/gm, "")
    .replace(/^\s*##\s+Summary\s*\n/, "")
    .trim();
}

/**
 * A paper's summary, fetched once on first open via `loadSummary`.
 * `canExpand` is false when there is no summary to fetch.
 */
export function usePaperSummary(paper: PaperEntry, loadSummary?: LoadSummary) {
  const [expanded, setExpanded] = useState(false);
  const [summary, setSummary] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canExpand = Boolean(paper.summary_available && paper.paper_id && loadSummary);

  async function toggle() {
    if (expanded) {
      setExpanded(false);
      return;
    }
    setExpanded(true);
    if (summary === null && !loading && paper.paper_id && loadSummary) {
      setLoading(true);
      setError(null);
      try {
        setSummary(await loadSummary(paper.paper_id));
      } catch (e) {
        setError(e instanceof Error ? e.message : "Failed to load summary");
      } finally {
        setLoading(false);
      }
    }
  }

  return { expanded, summary, loading, error, canExpand, toggle };
}

/**
 * "Summary · Full text", each only when its target exists. The title already
 * links to the publisher, so there is no Publisher link, and Full text shows
 * only when the title links somewhere else.
 */
export function PaperLinks({
  paper,
  fullTextHref,
  state,
  className,
}: {
  paper: PaperEntry;
  fullTextHref?: FullTextHref;
  state: ReturnType<typeof usePaperSummary>;
  className?: string;
}) {
  const { canExpand, toggle, loading, expanded } = state;
  const internalFullText = paper.paper_id && fullTextHref ? fullTextHref(paper.paper_id) : null;
  const showFullText = internalFullText && titleHrefOf(paper, fullTextHref) !== internalFullText;
  if (!canExpand && !showFullText) return null;
  return (
    <div className={className ?? styles.paperActions}>
      {canExpand && (
        <button className={styles.linkBtn} onClick={toggle} disabled={loading} aria-expanded={expanded}>
          {loading ? "Loading…" : expanded ? "Hide summary" : "Summary"}
        </button>
      )}
      {showFullText && (
        <a
          className={styles.link}
          href={internalFullText}
          target="_blank"
          rel="noreferrer"
          title="The profile's copy of the full text"
        >
          Full text
        </a>
      )}
    </div>
  );
}

/** A paper's summary once opened, or why it could not be loaded. */
export function PaperSummary({ state }: { state: ReturnType<typeof usePaperSummary> }) {
  const { expanded, summary, error } = state;
  if (!expanded || !(summary || error)) return null;
  return (
    <div className={styles.paperSummary}>
      {error ? (
        <span className={styles.empty}>{error}</span>
      ) : (
        <Markdown source={readableSummary(summary ?? "")} headingOffset={2} />
      )}
    </div>
  );
}

/** A paper's title, linked where `titleHrefOf` says. */
export function PaperTitle({ paper, fullTextHref }: { paper: PaperEntry; fullTextHref?: FullTextHref }) {
  const href = titleHrefOf(paper, fullTextHref);
  return href ? (
    <a href={href} target="_blank" rel="noreferrer">
      {paper.title}
    </a>
  ) : (
    <>{paper.title}</>
  );
}

/**
 * One paper on its own, as a card: used where a single paper is shown (a
 * change in the history). A list of papers is a table (`PapersList`). The
 * card gives the title, linked to the paper; who wrote it, where, and when
 * (`showYear`); the paper in one sentence; how often it is cited; and its
 * summary and the profile's full text, each only when it exists.
 */
export function PaperRow({
  paper,
  loadSummary,
  fullTextHref,
  showYear = true,
}: {
  paper: PaperEntry;
  loadSummary?: LoadSummary;
  fullTextHref?: FullTextHref;
  showYear?: boolean;
}) {
  const state = usePaperSummary(paper, loadSummary);
  const byline = [bylineOf(paper), showYear ? paper.year : null]
    .filter((x) => x !== null && x !== undefined && x !== "")
    .join(", ");
  const takeaway = takeawayOf(paper);
  const cited = citedOf(paper);

  return (
    <div className={styles.paperRow} id={paperIdOf(paper)}>
      <p className={styles.paperTitle}>
        <PaperTitle paper={paper} fullTextHref={fullTextHref} />
      </p>
      {byline && <p className={styles.paperMeta}>{byline}</p>}
      {takeaway && <p className={styles.paperTakeaway}>{takeaway}</p>}
      <div className={styles.paperFoot}>
        {cited ? <span>Cited by {cited.toLocaleString()}</span> : null}
        <PaperLinks paper={paper} fullTextHref={fullTextHref} state={state} />
      </div>
      <PaperSummary state={state} />
    </div>
  );
}
