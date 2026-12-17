import { useState } from "react";
import type { PaperEntry } from "../types";
import { Markdown } from "./Markdown";
import styles from "./viewer.module.css";

export type LoadSummary = (paperId: string) => Promise<string>;

/**
 * Resolve a paper's internal full-text artifact (the profile's own copy) to a
 * URL, or null when the profile has none for that paper.
 */
export type FullTextHref = (paperId: string) => string | null;

/**
 * A paper's summary, fetched once on first open via `loadSummary`.
 * `canExpand` is false when there is no summary to fetch.
 */
export function usePaperSummary(paper: PaperEntry, loadSummary?: LoadSummary) {
  const [expanded, setExpanded] = useState(false);
  const [summary, setSummary] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canExpand = Boolean(
    paper.summary_available && paper.paper_id && loadSummary,
  );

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

/** "Summary · Full text · Publisher", each only when its target exists. */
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
  const internalFullText =
    paper.paper_id && fullTextHref ? fullTextHref(paper.paper_id) : null;
  return (
    <div className={className ?? styles.paperActions}>
      {canExpand && (
        <button
          className={styles.linkBtn}
          onClick={toggle}
          disabled={loading}
          aria-expanded={expanded}
        >
          {loading ? "Loading…" : expanded ? "Hide summary" : "Summary"}
        </button>
      )}
      {internalFullText && (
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
      {paper.full_text_link && (
        <a
          className={styles.link}
          href={paper.full_text_link}
          target="_blank"
          rel="noreferrer"
          title={paper.full_text_link}
        >
          Publisher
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
      {error ? <span className={styles.empty}>{error}</span> : <Markdown source={summary} />}
    </div>
  );
}

/**
 * One paper on its own, as a card: used where a single paper is shown (a
 * change in the history). A list of papers is a table (`PapersList`).
 */
export function PaperRow({
  paper,
  loadSummary,
  fullTextHref,
}: {
  paper: PaperEntry;
  loadSummary?: LoadSummary;
  fullTextHref?: FullTextHref;
}) {
  const state = usePaperSummary(paper, loadSummary);
  const metaLine = [paper.first_author, paper.journal, paper.year]
    .filter((x) => x !== null && x !== undefined && x !== "")
    .join(" · ");

  return (
    <div className={styles.paperRow}>
      <div className={styles.paperHead}>
        <div>
          <p className={styles.paperTitle}>{paper.title}</p>
          {metaLine && <p className={styles.paperMeta}>{metaLine}</p>}
        </div>
        <PaperLinks paper={paper} fullTextHref={fullTextHref} state={state} />
      </div>
      <PaperSummary state={state} />
    </div>
  );
}
