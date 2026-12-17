import { useMemo, useState } from "react";
import type { PaperEntry } from "../types";
import {
  PaperLinks,
  PaperSummary,
  usePaperSummary,
  type FullTextHref,
  type LoadSummary,
} from "./PaperRow";
import styles from "./viewer.module.css";

type SortMode = "year" | "title";
type SortDir = "asc" | "desc";

/**
 * The paper corpus as a compact table: year, the paper (title, then first
 * author and venue), and its links. A column header sorts by that column;
 * clicking it again reverses the order. A summary opens in a row under its
 * paper, fetched lazily via `loadSummary`; `fullTextHref` links the profile's
 * own full text.
 *
 * A long list is a table, never a stack of cards.
 */
export function PapersList({
  papers,
  loadSummary,
  fullTextHref,
  heading = true,
}: {
  papers: PaperEntry[];
  loadSummary?: LoadSummary;
  fullTextHref?: FullTextHref;
  /** Off where the surrounding page or dialog already names the list. */
  heading?: boolean;
}) {
  const [sort, setSort] = useState<{ mode: SortMode; dir: SortDir }>({
    mode: "year",
    dir: "desc",
  });

  const sorted = useMemo(() => {
    const flip = sort.dir === "asc" ? 1 : -1;
    const byTitle = (a: PaperEntry, b: PaperEntry) =>
      (a.title || "").localeCompare(b.title || "");
    const out = [...papers];
    if (sort.mode === "title") {
      out.sort((a, b) => flip * byTitle(a, b));
    } else {
      // Papers with no year sit at the end either way.
      out.sort((a, b) => {
        if (a.year == null || b.year == null) {
          return (
            (a.year == null ? 1 : 0) - (b.year == null ? 1 : 0) || byTitle(a, b)
          );
        }
        return flip * (a.year - b.year) || byTitle(a, b);
      });
    }
    return out;
  }, [papers, sort]);

  // Clicking the sorted column flips it; another column starts at its usual
  // direction (newest year first, titles A to Z).
  const sortBy = (mode: SortMode) =>
    setSort((cur) =>
      cur.mode === mode
        ? { mode, dir: cur.dir === "asc" ? "desc" : "asc" }
        : { mode, dir: mode === "year" ? "desc" : "asc" },
    );

  if (!papers.length) {
    return (
      <section className={styles.section}>
        <h2 className={styles.sectionTitle}>Papers</h2>
        <p className={styles.empty}>No papers in this profile.</p>
      </section>
    );
  }

  const header = (mode: SortMode, label: string, className?: string) => {
    const active = sort.mode === mode;
    return (
      <th
        scope="col"
        className={className}
        aria-sort={
          active ? (sort.dir === "asc" ? "ascending" : "descending") : undefined
        }
      >
        <button
          type="button"
          className={styles.sortBtn}
          onClick={() => sortBy(mode)}
        >
          {label}
          {active && (
            <span aria-hidden="true">{sort.dir === "asc" ? " ↑" : " ↓"}</span>
          )}
        </button>
      </th>
    );
  };

  return (
    <section className={styles.section}>
      {heading && (
        <h2 className={styles.sectionTitle}>Papers ({papers.length})</h2>
      )}
      <div className={styles.paperTableWrap}>
        <table className={styles.paperTable}>
          <thead>
            <tr>
              {header("year", "Year", styles.paperYearCol)}
              {header("title", "Paper")}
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
              />
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function PaperTableRow({
  paper,
  loadSummary,
  fullTextHref,
}: {
  paper: PaperEntry;
  loadSummary?: LoadSummary;
  fullTextHref?: FullTextHref;
}) {
  const state = usePaperSummary(paper, loadSummary);
  const meta = [paper.first_author, paper.journal]
    .filter((x) => x !== null && x !== undefined && x !== "")
    .join(" · ");
  const open = state.expanded && Boolean(state.summary || state.error);
  return (
    <>
      <tr className={open ? styles.paperOpen : undefined}>
        <td className={styles.paperYearCol}>{paper.year ?? ""}</td>
        <td>
          <span className={styles.paperTitle}>{paper.title}</span>
          {meta && <span className={styles.paperMeta}>{meta}</span>}
        </td>
        <td className={styles.paperLinksCol}>
          <PaperLinks paper={paper} fullTextHref={fullTextHref} state={state} />
        </td>
      </tr>
      {open && (
        <tr className={styles.paperSummaryRow}>
          <td />
          <td colSpan={2}>
            <PaperSummary state={state} />
          </td>
        </tr>
      )}
    </>
  );
}
