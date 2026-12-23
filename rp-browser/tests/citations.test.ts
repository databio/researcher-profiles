// @vitest-environment jsdom
/**
 * The profile's writing cites papers by citekey; a reader gets author and
 * year, linked to the paper in the list. A paper's summary file opens under
 * its row without the build's bookkeeping.
 */
import { describe, it, expect } from "vitest";
import { citeLookup, linkCitations, readableSummary } from "@rp/ui-lib";
import type { PaperEntry } from "@rp/ui-lib/types";

const PAPERS: PaperEntry[] = [
  { title: "Atacformer", paper_id: "leroy2025atacformer", first_author: "LeRoy", year: 2025, total_authors: 6 },
  { title: "Beetles", paper_id: "sheffield2008comparative", first_author: "Sheffield", year: 2008, total_authors: 1 },
];

describe("citations", () => {
  const cite = citeLookup(PAPERS);

  it("links a citekey in the list as author, et al. when there are more, and year", () => {
    expect(linkCitations("A model [leroy2025atacformer].", cite)).toBe(
      "A model ([LeRoy et al. 2025](#paper-leroy2025atacformer)).",
    );
    expect(linkCitations("Early [sheffield2008comparative; leroy2025atacformer]", cite)).toBe(
      "Early ([Sheffield 2008](#paper-sheffield2008comparative); [LeRoy et al. 2025](#paper-leroy2025atacformer))",
    );
  });

  it("drops the parentheses where the sentence names the paper", () => {
    expect(linkCitations("Visible in [leroy2025atacformer], the lab", cite)).toBe(
      "Visible in [LeRoy et al. 2025](#paper-leroy2025atacformer), the lab",
    );
  });

  it("names a key not in the list from the key itself, unlinked", () => {
    expect(linkCitations("Shown before [xue2023opportunities].", cite)).toBe("Shown before (Xue 2023).");
  });

  it("leaves Markdown links and code alone", () => {
    expect(linkCitations("[leroy2025atacformer](https://x.org)", cite)).toBe("[leroy2025atacformer](https://x.org)");
    expect(linkCitations("```\n[leroy2025atacformer]\n```", cite)).toBe("```\n[leroy2025atacformer]\n```");
  });
});

describe("readableSummary", () => {
  it("drops the front matter, title, id and citation lines, and the first Summary heading", () => {
    const md = [
      "---",
      'paper_id: "x"',
      "---",
      "# A paper",
      "**Paper ID:** x",
      "**Citation:** [@x]",
      "",
      "## Summary",
      "It finds things.",
      "",
      "## Key contributions",
      "- One",
    ].join("\n");
    expect(readableSummary(md)).toBe("It finds things.\n\n## Key contributions\n- One");
  });
});
