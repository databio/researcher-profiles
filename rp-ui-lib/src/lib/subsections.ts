/**
 * The parts a Markdown document is divided into: its `##` headings, once a
 * leading `# Title` is dropped, outside fenced code. Each gets an id under a
 * prefix (`expertise-methods`), the same one `Markdown` puts on the heading,
 * so a table of contents can link to it.
 */

export interface Subsection {
  id: string;
  title: string;
}

const slug = (s: string) =>
  s
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");

/** A heading as a reader sees it: no link, emphasis or code marks, no closing #s. */
const plain = (s: string) =>
  s
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/[*_`~]/g, "")
    .replace(/\s+#+\s*$/, "")
    .trim();

export function markdownSubsections(
  source: string | null | undefined,
  prefix: string,
  dropTitle = true,
): Subsection[] {
  if (!source) return [];
  const body = dropTitle ? source.replace(/^\s*#\s[^\n]*\n+/, "") : source;
  const seen = new Map<string, number>();
  const out: Subsection[] = [];
  let fenced = false;
  for (const line of body.split("\n")) {
    if (/^\s*(```|~~~)/.test(line)) {
      fenced = !fenced;
      continue;
    }
    const m = !fenced && line.match(/^##\s+(.+?)\s*$/);
    if (!m) continue;
    const title = plain(m[1]);
    if (!title) continue;
    const base = `${prefix}-${slug(title) || "part"}`;
    const n = (seen.get(base) ?? 0) + 1;
    seen.set(base, n);
    out.push({ id: n === 1 ? base : `${base}-${n}`, title });
  }
  return out;
}
