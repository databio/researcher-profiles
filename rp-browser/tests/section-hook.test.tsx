// @vitest-environment jsdom
/**
 * The article's hold for a host, per section (`sectionHook`).
 *
 * What these pin:
 *  - without a hook the article is unchanged: no action row, empty sections
 *    left out;
 *  - an action sits at the right end of its section's heading row, after the
 *    heading;
 *  - a body replaces the section's own, and an empty state brings an empty
 *    section in, in page order, for the contents too;
 *  - what goes before and after sits around the body;
 *  - the header takes an action beside the name, or a body in its place with
 *    the action beside it.
 */
import { describe, it, expect, afterEach } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { ProfileArticle, articleSections, shownWhenEmpty, type SectionHook } from "@rp/ui-lib";
import type { ProfileDetail } from "@rp/ui-lib/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const DETAIL = {
  slug: "doe-jane",
  rid: "local:doe-jane-abc123",
  metadata: { name: "Jane Doe", summary: "Studies chromatin." },
} as unknown as ProfileDetail;

let root: Root | null = null;
let host: HTMLElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  host?.remove();
  root = null;
  host = null;
});

function render(sectionHook?: (id: string) => SectionHook | null): HTMLElement {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  act(() => root!.render(<ProfileArticle detail={DETAIL} sectionHook={sectionHook} />));
  return host;
}

const ids = (el: HTMLElement) => [...el.querySelectorAll("section")].map((s) => s.id);

describe("sectionHook", () => {
  it("leaves the article as it is without a hook", () => {
    const el = render();
    expect(ids(el)).toEqual(["overview", "about"]);
    expect(el.querySelector("section button")).toBeNull();
  });

  it("puts a section's action after its heading, on the heading's row", () => {
    const el = render((id) => (id === "overview" ? { action: <button type="button">Edit</button> } : null));
    const row = el.querySelector("#overview > div") as HTMLElement;
    expect(row.querySelector("h2")?.textContent).toBe("Overview");
    expect(row.lastElementChild?.textContent).toBe("Edit");
    expect(el.querySelector("#overview")?.textContent).toContain("Studies chromatin.");
  });

  it("swaps a section's body, and brings an empty section in with its empty state", () => {
    const hook = (id: string): SectionHook | null =>
      id === "overview" ? { body: <p>The editor</p> } : id === "experience" ? { empty: <p>No positions yet.</p> } : null;
    const el = render(hook);
    expect(ids(el)).toEqual(["overview", "experience", "about"]);
    expect(el.querySelector("#overview")?.textContent).toBe("OverviewThe editor");
    expect(el.querySelector("#experience")?.textContent).toBe("ExperienceNo positions yet.");
    expect(articleSections(DETAIL, [], [], shownWhenEmpty(hook)).map((s) => s.id)).toEqual([
      "overview",
      "experience",
      "about",
    ]);
  });

  it("puts before and after around the section's body", () => {
    const el = render((id) =>
      id === "overview" ? { before: <p>Before</p>, after: <p>After</p> } : null,
    );
    const section = el.querySelector("#overview") as HTMLElement;
    const texts = [...section.querySelectorAll("p")].map((p) => p.textContent);
    expect(texts[0]).toBe("Before");
    expect(texts[texts.length - 1]).toBe("After");
    expect(texts.length).toBeGreaterThan(2);
  });

  it("puts the header's action beside the name, or its body in the header's place", () => {
    let el = render((id) => (id === "header" ? { action: <button type="button">Edit</button> } : null));
    const name = el.querySelector("header h1") as HTMLElement;
    expect(name.textContent).toBe("Jane Doe");
    expect(name.parentElement?.lastElementChild?.textContent).toBe("Edit");
    act(() => root?.unmount());
    host?.remove();
    el = render((id) => (id === "header" ? { body: <div>Name editor</div> } : null));
    expect(el.querySelector("header")).toBeNull();
    expect(el.textContent).toContain("Name editor");
  });

  it("keeps the header's action beside its body", () => {
    const el = render((id) =>
      id === "header" ? { body: <div>Name editor</div>, action: <button type="button">Editing</button> } : null,
    );
    const button = el.querySelector("button") as HTMLElement;
    expect(button.textContent).toBe("Editing");
    expect(el.textContent).toContain("Name editor");
  });
});
