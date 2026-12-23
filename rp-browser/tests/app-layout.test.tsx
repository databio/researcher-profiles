// @vitest-environment jsdom
/**
 * The app shell and the slots that shape it.
 *
 * What these pin:
 *  - the standalone browser's rail groups (Browse; Tools: Validate, Skills),
 *    and a host's `railGroups` (or the older `nav`) replacing exactly those;
 *    About and `navExtras` stay at the bottom either way;
 *  - the rail collapses (remembered, from the brand row) and opens as a phone drawer;
 *  - the top bar's search shows once profiles are loaded and opens /search?q=,
 *    which lists the people whose name matches;
 *  - Browse reads its filter from ?q= and writes it back;
 *  - `showSources: false` hides the Browse sidebar;
 *  - `homeRedirect` sends the landing page elsewhere;
 *  - `profileActions` renders on each Browse row.
 */
import { describe, it, expect, afterEach, beforeEach } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { createMemoryRouter, RouterProvider } from "react-router";
import { AppLayout } from "../src/AppLayout";
import { Home } from "../src/ui/Home";
import { About } from "../src/ui/About";
import { Inventory } from "../src/ui/Inventory";
import { Search } from "../src/ui/Search";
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
          { path: "browse", element: <Inventory /> },
          { path: "search", element: <Search /> },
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
  it("shows Search, then the tools, when standalone", async () => {
    const el = await render({}, "/browse");
    const nav = el.querySelector('nav[aria-label="Pages"]');
    expect(texts(nav)).toEqual(["Search", "Inventory", "Clusters", "Validate", "Skills"]);
    // No section headings.
    expect(nav?.querySelector(".rail-group__label")).toBeNull();
    expect(nav?.querySelector(".rail-link--active")?.textContent).toBe("Inventory");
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

describe("Search", () => {
  it("matches people by name from ?q=", async () => {
    useStore.setState({ cards: [card("ann", "Ann Lee"), card("bob", "Bob Ray")] });
    const el = await render({}, "/search?q=ann%20lee");
    const people = [...el.querySelectorAll('section[aria-label="People"] .result-list__name')].map(
      (n) => n.textContent,
    );
    expect(people).toEqual(["Ann Lee"]);
  });

  it("lists no one before you type, and shows the host's picks there instead", async () => {
    useStore.setState({ cards: [card("ann", "Ann Lee", { field: "Genomics" }), card("bob", "Bob Ray")] });
    let el = await render({}, "/search");
    expect(el.querySelector('section[aria-label="People"]')).toBeNull();
    expect(el.textContent).not.toContain("Ann Lee");
    act(() => root?.unmount());
    root = null;
    el = await render({ searchIdle: <p data-testid="picks">Picks</p> }, "/search");
    expect(el.querySelector('[data-testid="picks"]')).not.toBeNull();
    act(() => root?.unmount());
    root = null;
    el = await render({ searchIdle: <p data-testid="picks">Picks</p> }, "/search?q=genom");
    expect(el.querySelector('[data-testid="picks"]')).toBeNull();
    expect(el.querySelector('section[aria-label="People"]')?.textContent).toContain("Ann Lee");
  });
});

describe("Browse", () => {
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

  it("renders the host's profile actions on each row", async () => {
    const el = await render(
      { profileActions: (ctx) => <button type="button">Follow {ctx.slug}</button> },
      "/browse",
    );
    const buttons = [...el.querySelectorAll("tbody td:last-child button")].map((b) => b.textContent);
    expect(buttons).toEqual(["Follow ann", "Follow bob"]);
    await act(async () => (el.querySelector("tbody td:last-child button") as HTMLButtonElement).click());
    expect(location()).toBe("/browse");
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
