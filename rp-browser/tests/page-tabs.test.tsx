// @vitest-environment jsdom
/**
 * A page's tabs (PageTabs): links, the open one marked as the current page,
 * a count where something waits, and on a phone a select of the same pages
 * that goes to the one picked.
 */
import { describe, it, expect, afterEach } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { createMemoryRouter, RouterProvider } from "react-router";
import { PageTabs } from "../src/ui/PageTabs";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const TABS = [
  { id: "view", label: "View", to: "/p" },
  { id: "suggestions", label: "Suggestions", to: "/p/suggestions", count: 2 },
  { id: "history", label: "History", to: "/p/history" },
];

let root: Root | null = null;
let container: HTMLElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  root = null;
  container?.remove();
  container = null;
});

function render() {
  const router = createMemoryRouter(
    [{ path: "*", element: <PageTabs tabs={TABS} active="view" label="Profile pages" /> }],
    { initialEntries: ["/p"] },
  );
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => root?.render(<RouterProvider router={router} />));
  return { el: container, router };
}

describe("PageTabs", () => {
  it("links each page, marks the open one and counts what waits", () => {
    const { el } = render();
    const nav = el.querySelector('nav[aria-label="Profile pages"]') as HTMLElement;
    const links = [...nav.querySelectorAll("ul a")];
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["/p", "/p/suggestions", "/p/history"]);
    expect(links[0].getAttribute("aria-current")).toBe("page");
    expect(links[1].getAttribute("aria-current")).toBeNull();
    expect(links[1].querySelector(".page-tabs__count")?.textContent).toBe("2");
  });

  it("goes to the page picked from the phone's select", () => {
    const { el, router } = render();
    const select = el.querySelector("select") as HTMLSelectElement;
    expect(select.getAttribute("aria-label")).toBe("Profile pages");
    act(() => {
      select.value = "history";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(router.state.location.pathname).toBe("/p/history");
  });
});
