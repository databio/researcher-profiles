// @vitest-environment jsdom
/**
 * A page's contents in its sidebar (Contents): a "Contents" heading over the
 * sections and their parts; with nothing to list, the sidebar still holds a
 * child, so its column stays; and a host page's contents read off its own
 * headings as they appear (useHeadingContents).
 */
import { describe, it, expect, afterEach } from "vitest";
import { act, useRef, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { Contents, useHeadingContents } from "../src/ui/Contents";
import { SideNavContext } from "../src/ui/SideNav";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLElement | null = null;
let sidebar: HTMLElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  root = null;
  container?.remove();
  sidebar?.remove();
  container = null;
  sidebar = null;
});

/** Render into a page with a layout's sidebar, as AppLayout provides one. */
function render(node: React.ReactNode) {
  container = document.createElement("div");
  sidebar = document.createElement("aside");
  document.body.append(container, sidebar);
  root = createRoot(container);
  act(() =>
    root?.render(
      <SideNavContext.Provider value={{ present: true, el: sidebar }}>{node}</SideNavContext.Provider>,
    ),
  );
  return { page: container, side: sidebar };
}

describe("Contents", () => {
  it("heads the list and nests each section's parts", () => {
    const { side } = render(
      <Contents
        items={[
          { id: "overview", title: "Overview" },
          { id: "identity", title: "Research identity", parts: [{ id: "identity-why", title: "Why" }] },
        ]}
      />,
    );
    expect(side.querySelector("h2")?.textContent).toBe("Contents");
    expect([...side.querySelectorAll("a")].map((a) => a.getAttribute("href"))).toEqual([
      "#overview",
      "#identity",
      "#identity-why",
    ]);
  });

  it("keeps the sidebar's column with nothing to list", () => {
    const { side } = render(<Contents items={[]} />);
    expect(side.childElementCount).toBe(1);
    expect(side.querySelector("nav")).toBeNull();
    expect(side.textContent).toBe("");
  });
});

function HostPage() {
  const body = useRef<HTMLDivElement>(null);
  const items = useHeadingContents(body);
  const [more, setMore] = useState(false);
  return (
    <>
      <Contents items={items} />
      <div ref={body}>
        <section id="who">
          <h2>Who has access</h2>
        </section>
        <h2 id="add-title">Add</h2>
        <h2>No id, so not listed</h2>
        <div role="dialog">
          <h2 id="dialog-title">A dialog, so not listed</h2>
        </div>
        {more && (
          <section id="managers">
            <h2 id="managers-title">Managers</h2>
          </section>
        )}
        <button type="button" onClick={() => setMore(true)}>
          more
        </button>
      </div>
    </>
  );
}

describe("useHeadingContents", () => {
  it("lists the page's headings that have an id, skipping dialogs, and follows the page as it changes", async () => {
    const { page, side } = render(<HostPage />);
    await act(async () => {});
    expect([...side.querySelectorAll("a")].map((a) => [a.textContent, a.getAttribute("href")])).toEqual([
      ["Who has access", "#who"],
      ["Add", "#add-title"],
    ]);
    await act(async () => page.querySelector("button")?.click());
    await act(async () => {});
    expect([...side.querySelectorAll("a")].map((a) => a.getAttribute("href"))).toEqual([
      "#who",
      "#add-title",
      "#managers",
    ]);
  });
});
