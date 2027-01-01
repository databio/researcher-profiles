/**
 * The profile's writing cites papers by citekey, in brackets:
 * `[sheffield2008comparative]`, `[a2020x; b2021y]`. A reader gets them as
 * author and year, "(Sheffield 2008)", each linked to the paper in the
 * profile's list when it is there.
 */
import type { PaperEntry } from "../types";

export interface Cite {
  label: string;
  href: string | null;
}

export type CiteLookup = (key: string) => Cite;

const KEY = String.raw`@?[A-Za-z][A-Za-z'-]*\d{4}[\w-]*`;
// A bracketed run of keys that isn't a Markdown link's text.
const GROUP = new RegExp(String.raw`\[(${KEY}(?:\s*[;,]\s*${KEY})*)\](?![(\[:])`, "g");

/** The anchor a paper row carries, for links into the list. */
export function paperAnchor(paperId: string): string {
  return `paper-${paperId}`;
}

/** "sheffield2008comparative" as "Sheffield 2008", when no paper says better. */
function labelFromKey(key: string): string {
  const m = key.match(/^([A-Za-z'-]+?)(\d{4})/);
  if (!m) return key;
  return `${m[1][0].toUpperCase()}${m[1].slice(1)} ${m[2]}`;
}

/** A lookup over the profile's papers: author, "et al." when there are more, year. */
export function citeLookup(papers: PaperEntry[]): CiteLookup {
  const byId = new Map(papers.filter((p) => p.paper_id).map((p) => [p.paper_id as string, p]));
  return (raw) => {
    const key = raw.replace(/^@/, "");
    const p = byId.get(key);
    if (!p) return { label: labelFromKey(key), href: null };
    const total = typeof p.total_authors === "number" ? p.total_authors : null;
    const who = p.first_author ? `${p.first_author}${total && total > 1 ? " et al." : ""}` : null;
    const label = who && p.year ? `${who} ${p.year}` : labelFromKey(key);
    return { label, href: `#${paperAnchor(key)}` };
  };
}

// A citation read as a noun ("Visible in [x], the lab…") takes no parentheses.
const NARRATIVE = /\b(in|and|by|from|of|see)\s$/i;

/**
 * Rewrite bracketed citekeys in Markdown as linked author-year citations:
 * "(Sheffield 2008)" at the end of a claim, "Sheffield 2008" where the
 * sentence names the paper.
 */
export function linkCitations(source: string, lookup: CiteLookup): string {
  let fenced = false;
  return source
    .split("\n")
    .map((line) => {
      if (/^\s*(```|~~~)/.test(line)) fenced = !fenced;
      if (fenced) return line;
      return line.replace(GROUP, (_all, keys: string, at: number, whole: string) => {
        const parts = keys.split(/\s*[;,]\s*/).map((k) => {
          const c = lookup(k);
          return c.href ? `[${c.label}](${c.href})` : c.label;
        });
        const joined = parts.join("; ");
        return NARRATIVE.test(whole.slice(Math.max(0, at - 6), at)) ? joined : `(${joined})`;
      });
    })
    .join("\n");
}
