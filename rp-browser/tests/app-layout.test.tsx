// @vitest-environment jsdom
/**
 * The app shell and the slots that shape it.
 *
 * What these pin:
 *  - the standalone browser's rail groups (Browse; Tools: Validate, Skills),
 *    and a host's `railGroups` (or the older `nav`) replacing exactly those;
 *    About and `navExtras` stay at the bottom either way;
 *  - the rail collapses (remembered, from the brand row) and opens as a phone drawer;
 *  - Browse is the tab row, then its title, then the open tab: Search
 *    (/browse?q=, a table of everyone, narrowed by name, affiliation or
 *    field), and Topics only when the host gives `topics` (Search alone has
 *    no tab row); with nothing loaded the tabs and title stay;
 *  - Search reads its filter from ?q= and writes it back;
 *  - `showSources: false` hides the sources sidebar;
 *  - `homeRedirect` sends the landing page elsewhere;
 *  - `profileActions` stays out of Search's rows.
 */
import { describe, it, expect, afterEach, beforeEach } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { createMemoryRouter, RouterProvider } from "react-router";
import { AppLayout } from "../src/AppLayout";
import { Home } from "../src/ui/Home";
import { About } from "../src/ui/About";
import { Browse } from "../src/ui/Browse";
import { ShellSlotsProvider, type ShellSlots } from "../src/slots";
import { useStore, type ProfileCard } from "../src/store";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const SOURCE = "https://profiles.example.org/api/v1/collection.json";

function card(slug: string, name: string, over: Partial<ProfileCard> = {}): ProfileCard {
  return {
    slug, rid: null, name, level: "full", affiliation: null, field: null,
    paperCount: 0, summaryCount: 0, fulltextPct: 0,
    base: `https://profiles.example.org/api/v1/profiles/${slug}/content/`,
    sourceUrl: SOURCE, backendSpec: null, ...over,
  };
}

let root: Root | null = null;
let container: HTMLElement | null = null;
let router: ReturnType<typeof createMemoryRouter> | null = null;

beforeEach(() => {
  useStore.setState({ sources: [], cards: [], failures: [], centroids: new Map() });
});

afterEach(() => {
  if (root) {
    act(() => root?.unmount());
    root = null;
  }
  container?.remove();
  container = null;
  router = null;
});

async function render(slots: Partial<ShellSlots> = {}, path = "/"): Promise<HTMLElement> {
  router = createMemoryRouter(
    [
      {
        element: <AppLayout />,
        children: [
          { index: true, element: <Home /> },
          { path: "browse", element: <Browse tab="search" /> },
          { path: "browse/topics", element: <Browse tab="topics" /> },
          { path: "about", element: <About /> },
          { path: "*", element: <p>elsewhere</p> },
        ],
      },
    ],
    { initialEntries: [path] },
  );
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root?.render(
      <ShellSlotsProvider value={slots}>
        <RouterProvider router={router!} />
      </ShellSlotsProvider>,
    );
  });
  return container;
}

const texts = (el: Element | null) =>
  [...(el?.querySelectorAll("a") ?? [])].map((a) => a.textContent);

const location = () => router!.state.location.pathname + router!.state.location.search;

describe("rail", () => {
  it("shows Browse, then the tools, when standalone", async () => {
    const el = await render({}, "/browse");
    const nav = el.querySelector('nav[aria-label="Pages"]');
    expect(texts(nav)).toEqual(["Browse", "Validate", "Skills"]);
    // No section headings.
    expect(nav?.querySelector(".rail-group__label")).toBeNull();
    expect(nav?.querySelector(".rail-link--active")?.textContent).toBe("Browse");
    // No About link; the theme row is the bottom's only entry.
    expect(texts(el.querySelector('nav[aria-label="Help"]'))).toEqual([]);
  });

  it("puts a host's groups in place of the built-in ones, lit by their match", async () => {
    const Dot = () => <svg />;
    const el = await render(
      {
        railGroups: [
          { id: "a", items: [{ to: "/mine", label: "Mine", icon: Dot }] },
          { id: "b", items: [{ to: "/browse", label: "All", icon: Dot, match: (p) => p === "/browse" }] },
        ],
        navExtras: <a className="rail-link" href="/docs">Docs</a>,
      },
      "/browse",
    );
    const nav = el.querySelector('nav[aria-label="Pages"]');
    expect(texts(nav)).toEqual(["Mine", "All"]);
    expect(nav?.querySelector(".rail-link--active")?.textContent).toBe("All");
    expect(texts(el.querySelector('nav[aria-label="Help"]'))).toEqual(["Docs"]);
  });

  it("still takes the older nav slot when there are no groups", async () => {
    const el = await render({ nav: <a className="rail-link" href="/mine">Mine</a> });
    expect(texts(el.querySelector('nav[aria-label="Pages"]'))).toEqual(["Mine"]);
  });

  it("collapses to icons and remembers it", async () => {
    localStorage.removeItem("rp-rail-collapsed");
    const el = await render();
    const shell = el.querySelector(".app-shell")!;
    expect(shell.getAttribute("data-rail")).toBe("open");
    await act(async () => (el.querySelector(".app-rail__collapse") as HTMLButtonElement).click());
    expect(shell.getAttribute("data-rail")).toBe("collapsed");
    expect(localStorage.getItem("rp-rail-collapsed")).toBe("1");
    // The collapse button sits in the brand row.
    expect(el.querySelector(".app-rail__brand .app-rail__collapse")).not.toBeNull();

    localStorage.removeItem("rp-rail-collapsed");
  });

  it("opens as a drawer from the menu button and closes on navigation", async () => {
    const el = await render({}, "/about");
    const shell = el.querySelector(".app-shell")!;
    await act(async () => (el.querySelector(".app-menu-btn") as HTMLButtonElement).click());
    expect(shell.getAttribute("data-drawer")).toBe("open");
    await act(async () => {
      await router!.navigate("/browse");
    });
    expect(shell.getAttribute("data-drawer")).toBe("closed");
  });
});

describe("theme row", () => {
  it("sits last at the bottom of the rail, below the host's extras, and cycles the theme", async () => {
    localStorage.removeItem("rp-theme");
    const el = await render({ navExtras: <span className="extra">Send feedback</span> });
    const bottom = el.querySelector('nav[aria-label="Help"]')!;
    const last = bottom.lastElementChild as HTMLButtonElement;
    expect(last.previousElementSibling?.className).toBe("extra");
    // jsdom has no system dark, so auto reads as light.
    expect(last.textContent).toBe("Light theme (auto)");
    await act(async () => last.click());
    expect(last.textContent).toBe("Light theme");
    expect(document.documentElement.dataset.theme).toBe("light");
    await act(async () => last.click());
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(last.textContent).toBe("Dark theme");
    expect(localStorage.getItem("rp-theme")).toBe("dark");
    localStorage.removeItem("rp-theme");
  });
});

describe("page chrome", () => {
  it("puts no bar over the page and no rules in the rail", async () => {
    useStore.setState({ cards: [card("ann", "Ann Lee")] });
    const el = await render({}, "/about");
    expect(el.querySelector("header")).toBeNull();
    expect(el.querySelector(".app-rail hr")).toBeNull();
    expect(el.querySelectorAll(".app-main .app-brand")).toHaveLength(0);
  });
});

describe("Browse", () => {
  const tabs = (el: HTMLElement) => texts(el.querySelector('nav[aria-label="Browse pages"]'));
  const open = (el: HTMLElement) =>
    el.querySelector('nav[aria-label="Browse pages"] [aria-current="page"]')?.textContent;

  it("puts the tabs, then the title, over Search, and Topics only with the host's topics", async () => {
    useStore.setState({ cards: [card("ann", "Ann Lee")] });
    let el = await render({}, "/browse");
    // Search alone: no tab row.
    expect(el.querySelector('nav[aria-label="Browse pages"]')).toBeNull();
    expect(el.querySelector(".page-title")?.textContent).toBe("Browse");
    expect(el.querySelector('input[type="search"]')).not.toBeNull();
    act(() => root?.unmount());
    root = null;
    el = await render({ topics: <p data-testid="map">Map</p> }, "/browse/topics");
    expect(tabs(el)).toEqual(["Search", "Topics"]);
    expect(open(el)).toBe("Topics");
    expect(el.querySelector(".page-tabs")?.nextElementSibling?.className).toBe("page-title");
    expect(el.querySelector('[data-testid="map"]')).not.toBeNull();
    expect(el.querySelector('input[type="search"]')).toBeNull();
  });

  it("opens Search at /browse/topics on a host with no topics", async () => {
    useStore.setState({ cards: [card("ann", "Ann Lee")] });
    const el = await render({}, "/browse/topics");
    expect(el.querySelector('input[type="search"]')).not.toBeNull();
  });

  it("keeps the tabs and title with nothing loaded, and shows the empty state in the tab", async () => {
    const el = await render(
      { emptyScreen: <p data-testid="empty">Nothing</p>, topics: <p>Map</p> },
      "/browse",
    );
    expect(tabs(el)).toEqual(["Search", "Topics"]);
    expect(el.querySelector(".page-title")?.textContent).toBe("Browse");
    expect(el.querySelector('[data-testid="empty"]')).not.toBeNull();
  });

  it("matches people by name from ?q=", async () => {
    useStore.setState({ cards: [card("ann", "Ann Lee"), card("bob", "Bob Ray")] });
    const el = await render({}, "/browse?q=ann%20lee");
    const people = [...el.querySelectorAll("tbody tr td:first-child")].map((n) => n.textContent);
    expect(people).toEqual(["Ann Lee"]);
  });

  it("lists everyone before you type, and never the host's topics", async () => {
    useStore.setState({ cards: [card("ann", "Ann Lee", { field: "Genomics" }), card("bob", "Bob Ray")] });
    const el = await render({ topics: <p data-testid="map">Map</p> }, "/browse");
    expect(el.querySelectorAll("tbody tr")).toHaveLength(2);
    expect(el.querySelector('[data-testid="map"]')).toBeNull();
  });
});

describe("Search", () => {
  beforeEach(() => {
    useStore.setState({
      cards: [card("ann", "Ann Lee", { field: "Genomics" }), card("bob", "Bob Ray")],
    });
  });

  it("reads its filter from ?q= and writes it back", async () => {
    const el = await render({}, "/browse?q=genom");
    const filter = el.querySelector(".toolbar__filter") as HTMLInputElement;
    expect(filter.value).toBe("genom");
    expect(el.querySelectorAll("tbody tr")).toHaveLength(1);
    await act(async () => {
      const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      set.call(filter, "");
      filter.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(location()).toBe("/browse");
    expect(el.querySelectorAll("tbody tr")).toHaveLength(2);
  });

  it("shows the sources sidebar unless the host hides it", async () => {
    expect((await render({}, "/browse")).querySelector(".app-sidebar")).not.toBeNull();
    act(() => root?.unmount());
    root = null;
    expect((await render({ showSources: false }, "/browse")).querySelector(".app-sidebar")).toBeNull();
  });

  it("keeps the host's profile actions out of its rows", async () => {
    const el = await render(
      { profileActions: (ctx) => <button type="button">Follow {ctx.slug}</button> },
      "/browse",
    );
    expect(el.querySelectorAll("tbody tr")).toHaveLength(2);
    expect(el.querySelector("tbody")?.textContent).not.toContain("Follow");
  });
});

describe("home", () => {
  it("shows the landing page by default", async () => {
    const el = await render();
    expect(el.querySelector(".home")).not.toBeNull();
  });

  it("goes to homeRedirect when the host sets one", async () => {
    const el = await render({ homeRedirect: "/me" });
    expect(location()).toBe("/me");
    expect(el.textContent).toContain("elsewhere");
  });

  it("shows the generic About at /about by default", async () => {
    const el = await render({}, "/about");
    expect(el.querySelector(".page-title")?.textContent).toBe("About");
    expect(el.querySelector(".home")).toBeNull();
  });

  it("shows the landing page at /about, without redirecting, when the host asks", async () => {
    const el = await render({ aboutIsLanding: true, homeRedirect: "/me" }, "/about");
    expect(location()).toBe("/about");
    expect(el.querySelector(".home")).not.toBeNull();
  });
});
