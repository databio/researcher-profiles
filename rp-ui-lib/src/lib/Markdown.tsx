import { useMemo } from "react";
import { linkCitations, type CiteLookup } from "./citations";
import { markdownSubsections } from "./subsections";
import { marked } from "marked";
import DOMPurify from "dompurify";
import styles from "./viewer.module.css";

// Tighten DOMPurify: forbid dangerous tags and attributes, force safe links.
DOMPurify.addHook("afterSanitizeAttributes", (node: Element) => {
  if (node.tagName === "A" && node.getAttribute("href")) {
    const href = node.getAttribute("href") || "";
    if (href.startsWith("http://") || href.startsWith("https://")) {
      node.setAttribute("target", "_blank");
      node.setAttribute("rel", "noopener noreferrer");
    }
  }
});

const PURIFY_CONFIG = {
  FORBID_TAGS: ["script", "iframe", "object", "embed", "form", "style"],
  FORBID_ATTR: [
    "onerror", "onload", "onclick", "onmouseover", "onfocus", "onblur",
    "onsubmit", "onchange", "oninput", "onkeydown", "onkeyup", "onkeypress",
  ],
  ALLOWED_URI_REGEXP: /^(?:(?:https?|mailto|tel):|[^a-z]|[a-z+.\-]+(?:[^a-z+.\-:]|$))/i,
};

/**
 * Fit a document into a page that already has its heading: drop a leading
 * `# Title` line, and push every heading `offset` levels down (`##` becomes
 * `###`), leaving fenced code alone.
 */
function nest(source: string, dropTitle: boolean, offset: number): string {
  let out = dropTitle ? source.replace(/^\s*#\s[^\n]*\n+/, "") : source;
  if (offset > 0) {
    let fenced = false;
    out = out
      .split("\n")
      .map((line) => {
        if (/^\s*(```|~~~)/.test(line)) fenced = !fenced;
        const m = !fenced && line.match(/^(#{1,6})(\s.*)$/);
        return m ? "#".repeat(Math.min(6, m[1].length + offset)) + m[2] : line;
      })
      .join("\n");
  }
  return out;
}

/**
 * Render a markdown string to sanitized HTML, scoped by the CSS module `prose`
 * class. Inside a page section, `dropTitle` and `headingOffset` fit the
 * document under the section's own heading. `headingIds` names the
 * document's parts (its `##` headings) with ids under that prefix, the ones
 * `markdownSubsections` lists.
 */
export function Markdown({
  source,
  dropTitle = false,
  headingOffset = 0,
  cite,
  className,
  headingIds,
}: {
  source: string | null | undefined;
  dropTitle?: boolean;
  headingOffset?: number;
  /** Turns bracketed citekeys into linked author-year citations. */
  cite?: CiteLookup;
  /** Styles the host's own; the viewer's prose styles otherwise. */
  className?: string;
  /** Prefix for the ids of the document's parts, for a table of contents. */
  headingIds?: string;
}) {
  const html = useMemo(() => {
    if (!source) return "";
    const nested = nest(source, dropTitle, headingOffset);
    const text = cite ? linkCitations(nested, cite) : nested;
    const raw = marked.parse(text, { async: false }) as string;
    const clean = DOMPurify.sanitize(raw, PURIFY_CONFIG);
    if (!headingIds) return clean;
    // The parts' headings, in order; the ids are built from letters, digits and dashes.
    const parts = markdownSubsections(source, headingIds, dropTitle);
    const level = Math.min(6, 2 + headingOffset);
    let i = 0;
    return clean.replace(new RegExp(`<h${level}>`, "g"), (tag) =>
      i < parts.length ? `<h${level} id="${parts[i++].id}">` : tag,
    );
  }, [source, dropTitle, headingOffset, cite, headingIds]);

  if (!html) return null;
  return (
    <div
      className={className ?? styles.prose}
      // Sanitized above with DOMPurify.
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}
