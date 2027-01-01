// @vitest-environment jsdom
/**
 * The paper list as a table.
 *
 * What these pin:
 *  - a Cited column shows only when some paper carries a count, and sorting by
 *    it starts with the most cited, papers with no count last;
 *  - a title links to the publisher, else the DOI;
 *  - a row carries the anchor a citation in the writing links to;
 *  - the heading counts the papers, and `heading={false}` or `title={null}`
 *    leaves it to the host.
 */
import { describe, it, expect, afterEach } from "vitest";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import type { PaperEntry } from "@rp/ui-lib/types";
import { PapersList } from "@rp/ui-lib";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const PAPERS: PaperEntry[] = [
  { paper_id: "a", title: "Alpha", year: 2020, cited_by_count: 5, doi: "10.1/a" },
  { paper_id: "b", title: "Beta", year: 2022, cited_by_count: 40, full_text_link: "https://pub.example/b" },
  { paper_id: "c", title: "Gamma", year: 2021 },
];

let root: Root | null = null;
let host: HTMLDivElement | null = null;

function render(ui: ReactNode): HTMLElement {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  act(() => root!.render(ui));
  return host;
}

function cleanup() {
  act(() => root?.unmount());
  host?.remove();
  root = null;
  host = null;
}

afterEach(cleanup);

const titles = (el: HTMLElement) =>
  [...el.querySelectorAll("tbody tr")].map((tr) => tr.querySelector("td:nth-child(2) a, td:nth-child(2) span")?.textContent);

describe("PapersList", () => {
  it("sorts newest first, and by most cited from the Cited column", () => {
    const el = render(<PapersList papers={PAPERS} />);
    expect(titles(el)).toEqual(["Beta", "Gamma", "Alpha"]);
    const cited = [...el.querySelectorAll("th button")].find((b) => b.textContent?.startsWith("Cited"));
    act(() => (cited as HTMLButtonElement).click());
    expect(titles(el)).toEqual(["Beta", "Alpha", "Gamma"]);
    expect(el.querySelector("th[aria-sort]")?.textContent).toContain("Cited");
  });

  it("has no Cited column when no paper carries a count", () => {
    const el = render(<PapersList papers={[PAPERS[2]]} />);
    const heads = [...el.querySelectorAll("th")].map((th) => th.textContent);
    expect(heads.some((h) => h?.startsWith("Cited"))).toBe(false);
  });

  it("links a title to the publisher, else the DOI, and anchors each row", () => {
    const el = render(<PapersList papers={PAPERS} />);
    const link = (t: string) => [...el.querySelectorAll("tbody a")].find((a) => a.textContent === t);
    expect(link("Beta")?.getAttribute("href")).toBe("https://pub.example/b");
    expect(link("Alpha")?.getAttribute("href")).toBe("https://doi.org/10.1/a");
    expect(el.querySelector("tr#paper-a")).not.toBeNull();
  });

  it("counts the papers in its heading, unless the host names the list", () => {
    expect(render(<PapersList papers={PAPERS} />).querySelector("h2")?.textContent).toBe("Papers (3)");
    cleanup();
    expect(render(<PapersList papers={PAPERS} heading={false} />).querySelector("h2")).toBeNull();
    cleanup();
    expect(render(<PapersList papers={PAPERS} title={null} />).querySelector("h2")).toBeNull();
  });
});
