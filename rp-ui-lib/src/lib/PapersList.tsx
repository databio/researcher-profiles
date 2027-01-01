import { useMemo, useState } from "react";
import type { PaperEntry } from "../types";
import {
  PaperLinks,
  PaperSummary,
  PaperTitle,
  bylineOf,
  citedOf,
  paperIdOf,
  takeawayOf,
  usePaperSummary,
  type FullTextHref,
  type LoadSummary,
} from "./PaperRow";
import styles from "./viewer.module.css";

type SortMode = "year" | "cited" | "title";
type SortDir = "asc" | "desc";

/** Each column's first direction: newest year, most cited, titles A to Z. */
const FIRST_DIR: Record<SortMode, SortDir> = { year: "desc", cited: "desc", title: "asc" };

/**
 * The paper corpus as a compact table: year, the paper (title linked to the
 * paper, who wrote it and where, the paper in one sentence), how often it is
 * cited (when the papers carry counts), and its links. A column header sorts
 * by that column; clicking it again reverses the order. A summary opens in a
 * row under its paper, fetched lazily via `loadSummary`; `fullTextHref` links
 * the profile's own full text. Each row carries an anchor, so the profile's
 * writing can link to it.
 *
 * A long list is a table, never a stack of cards. Pass `heading={false}` or
 * `title={null}` when the host gives the list a heading of its own.
 */
export function PapersList({
  papers,
  loadSummary,
  fullTextHref,
  heading = true,
  title = "Papers",
}: {
  papers: PaperEntry[];
  loadSummary?: LoadSummary;
  fullTextHref?: FullTextHref;
  /** Off where the surrounding page or dialog already names the list. */
  heading?: boolean;
  /** The heading's words; `null` is the same as `heading={false}`. */
  title?: string | null;
}) {
  const [sort, setSort] = useState<{ mode: SortMode; dir: SortDir }>({ mode: "year", dir: "desc" });
  const hasCites = papers.some((p) => citedOf(p) !== null);

  const sorted = useMemo(() => {
    const flip = sort.dir === "asc" ? 1 : -1;
    const byTitle = (a: PaperEntry, b: PaperEntry) => (a.title || "").localeCompare(b.title || "");
    // Papers missing the sorted value sit at the end either way.
    const by = (key: (p: PaperEntry) => number | null | undefined) => (a: PaperEntry, b: PaperEntry) => {
      const x = key(a);
      const y = key(b);
      if (x == null || y == null) return (x == null ? 1 : 0) - (y == null ? 1 : 0) || byTitle(a, b);
      return flip * (x - y) || byTitle(a, b);
    };
    const out = [...papers];
    if (sort.mode === "title") out.sort((a, b) => flip * byTitle(a, b));
    else if (sort.mode === "cited") out.sort(by(citedOf));
    else out.sort(by((p) => p.year));
    return out;
  }, [papers, sort]);

  // Clicking the sorted column flips it; another column starts at its usual direction.
  const sortBy = (mode: SortMode) =>
    setSort((cur) =>
      cur.mode === mode ? { mode, dir: cur.dir === "asc" ? "desc" : "asc" } : { mode, dir: FIRST_DIR[mode] },
    );

  const showHeading = heading !== false && title !== null;
  // Under a host's own heading the list is a plain block, not a section.
  const Wrap = showHeading ? "section" : "div";
  const label = title ?? "Papers";

  if (!papers.length) {
    return (
      <Wrap className={styles.section}>
        {showHeading && <h2 className={styles.sectionTitle}>{label}</h2>}
        <p className={styles.empty}>No papers in this profile.</p>
      </Wrap>
    );
  }

  const header = (mode: SortMode, text: string, className?: string) => {
    const active = sort.mode === mode;
    return (
      <th
        scope="col"
        className={className}
        aria-sort={active ? (sort.dir === "asc" ? "ascending" : "descending") : undefined}
      >
        <button type="button" className={styles.sortBtn} onClick={() => sortBy(mode)}>
          {text}
          {active && <span aria-hidden="true">{sort.dir === "asc" ? " ↑" : " ↓"}</span>}
        </button>
      </th>
    );
  };

  return (
    <Wrap className={styles.section}>
      {showHeading && (
        <h2 className={styles.sectionTitle}>
          {label} ({papers.length})
        </h2>
      )}
      <div className={styles.paperTableWrap}>
        <table className={styles.paperTable}>
          <thead>
            <tr>
              {header("year", "Year", styles.paperYearCol)}
              {header("title", "Paper")}
              {hasCites && header("cited", "Cited", styles.paperCitedCol)}
              <th scope="col" className={styles.paperLinksCol}>
                <span className={styles.srOnly}>Links</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {sorted.map((p, i) => (
              <PaperTableRow
                key={p.paper_id ?? `p-${i}`}
                paper={p}
                loadSummary={loadSummary}
                fullTextHref={fullTextHref}
                showCited={hasCites}
              />
            ))}
          </tbody>
        </table>
      </div>
    </Wrap>
  );
}

function PaperTableRow({
  paper,
  loadSummary,
  fullTextHref,
  showCited,
}: {
  paper: PaperEntry;
  loadSummary?: LoadSummary;
  fullTextHref?: FullTextHref;
  showCited: boolean;
}) {
  const state = usePaperSummary(paper, loadSummary);
  const byline = bylineOf(paper);
  const takeaway = takeawayOf(paper);
  const cited = citedOf(paper);
  const open = state.expanded && Boolean(state.summary || state.error);
  return (
    <>
      <tr id={paperIdOf(paper)} className={open ? styles.paperOpen : undefined}>
        <td className={styles.paperYearCol}>{paper.year ?? ""}</td>
        <td>
          <span className={styles.paperTitle}>
            <PaperTitle paper={paper} fullTextHref={fullTextHref} />
          </span>
          {byline && <span className={styles.paperMeta}>{byline}</span>}
          {takeaway && <span className={styles.paperTakeaway}>{takeaway}</span>}
        </td>
        {showCited && <td className={styles.paperCitedCol}>{cited !== null ? cited.toLocaleString() : ""}</td>}
        <td className={styles.paperLinksCol}>
          <PaperLinks paper={paper} fullTextHref={fullTextHref} state={state} />
        </td>
      </tr>
      {open && (
        <tr className={styles.paperSummaryRow}>
          <td />
          <td colSpan={showCited ? 3 : 2}>
            <PaperSummary state={state} />
          </td>
        </tr>
      )}
    </>
  );
}
