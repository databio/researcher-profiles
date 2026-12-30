// @vitest-environment jsdom
/**
 * The profile page as one article.
 *
 * What these pin:
 *  - each section the profile has something for renders, in order, under
 *    its own heading, the rest are left out, and the Contents links to each;
 *  - the Contents is headed, and lists under a section the parts its
 *    Markdown is divided into, each linking to its heading in the article;
 *  - similar researchers are a section of the article, not the sidebar;
 *  - a citekey in the writing reads as author and year;
 *  - inside the app layout the contents fill its sidebar, which is empty on
 *    other pages;
 *  - beside the name, "Use with your AI" opens its dialog, and the article
 *    has no format check;
 *  - the host's `profileBadges` sit in the header, after the role and before
 *    the links;
 *  - the files and embeddings are a page of their own, linked from About this
 *    profile, which fetches the embeddings and links the format check;
 *  - an old id (`soul`, `files`) scrolls to the section it became.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from "vitest";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { createMemoryRouter, RouterProvider } from "react-router";
import type { ProfileDetail } from "@rp/ui-lib/types";
import { useStore, type ProfileCard } from "../src/store";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const BASE = "https://profiles.example.org/api/v1/profiles/doe-jane/content/";

const DETAIL = {
  slug: "doe-jane",
  rid: null,
  expertise: "Works on **lipid rafts**.",
  soul: "# Jane Doe\n\nShe asks what a raft is for [doe2019rafts].",
  metadata: {
    // The browser reads profile.jsonld itself, so the document's own names.
    name: "Jane Doe",
    jobTitle: "Professor",
    affiliation: "Example University",
    sameAs: ["https://scholar.google.com/citations?user=x"],
    summary: "A cell biologist who studies membranes.",
    career: [{ role: "Professor", institution: "Example University", start_year: 2010 }],
    expertise: ["membranes"],
    collaborators: ["Ann Lee"],
    research_interests: [],
  },
} as unknown as ProfileDetail;

const getProfileEmbeddings = vi.fn(async () => null);

vi.mock("../src/model/manifest", async (importOriginal) => {
  const real = await importOriginal<typeof import("../src/model/manifest")>();
  return {
    ...real,
    loadManifest: vi.fn(async () => ({ manifest: { "@id": BASE } })),
    profileFiles: vi.fn(() => []),
  };
});

vi.mock("../src/model/dataLayer", async (importOriginal) => {
  const real = await importOriginal<typeof import("../src/model/dataLayer")>();
  return {
    ...real,
    getProfileDetail: vi.fn(async () => DETAIL),
    getProfilePapers: vi.fn(async () => []),
    getProfileEmbeddings: () => getProfileEmbeddings(),
  };
});

const { ProfilePage } = await import("../src/ui/ProfilePage");
const { ShellSlotsProvider } = await import("../src/slots");
const dataLayer = await import("../src/model/dataLayer");
const { ProfileData } = await import("../src/ui/ProfileData");
const { AppLayout } = await import("../src/AppLayout");

let root: Root | null = null;
let container: HTMLElement | null = null;

beforeEach(() => {
  useStore.setState({ sources: [], cards: [], failures: [], centroids: new Map() });
  getProfileEmbeddings.mockClear();
});

afterEach(() => {
  if (root) {
    act(() => root?.unmount());
    root = null;
  }
  container?.remove();
  container = null;
});

let router: ReturnType<typeof createMemoryRouter> | null = null;

async function render(page: ReactNode, inLayout = false, path = "/p"): Promise<HTMLElement> {
  router = createMemoryRouter(
    inLayout
      ? [
          {
            element: <AppLayout />,
            children: [
              { path: "p", element: page },
              { path: "*", element: <p>elsewhere</p> },
            ],
          },
        ]
      : [{ path: "*", element: page }],
    { initialEntries: [path] },
  );
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root?.render(<RouterProvider router={router!} />);
  });
  // Let the profile's fetches settle.
  await act(async () => {});
  return container;
}

/** The Contents: the nav its "Sections" heading names. */
const contentsOf = (el: HTMLElement) => el.querySelector(".side-nav__heading")?.closest("nav") ?? null;

// No interests and no papers, so neither section shows.
const ORDER = ["overview", "experience", "expertise", "identity", "collaborators", "about"];

describe("ProfilePage", () => {
  it("clears a failed reload's error once a later reload works", async () => {
    let reload: (() => void) | null = null;
    const useProfileEditing = (ctx: { reload: () => void }) => {
      reload = ctx.reload;
      return null;
    };
    const el = await render(
      <ShellSlotsProvider value={{ useProfileEditing }}>
        <ProfilePage url={BASE} />
      </ShellSlotsProvider>,
    );
    expect(el.querySelector("article h1")?.textContent).toBe("Jane Doe");
    vi.mocked(dataLayer.getProfileDetail).mockRejectedValueOnce(new Error("offline"));
    await act(async () => reload?.());
    await act(async () => {});
    expect(el.querySelector(".text-danger")?.textContent).toContain("offline");
    await act(async () => reload?.());
    await act(async () => {});
    expect(el.querySelector(".text-danger")).toBeNull();
    expect(el.querySelector("article h1")?.textContent).toBe("Jane Doe");
  });

  it("renders the sections it has in order, with a contents link to each", async () => {
    const el = await render(<ProfilePage url={BASE} />);
    const ids = [...el.querySelectorAll("article > section")].map((s) => s.id);
    expect(ids).toEqual(ORDER);
    expect(el.querySelector("article h1")?.textContent).toBe("Jane Doe");
    expect(el.querySelector("article header")?.textContent).toContain("Professor at Example University");
    expect(el.querySelector('article header a[href^="https://scholar.google.com"]')?.textContent).toBe(
      "Google Scholar",
    );
    expect(el.querySelector("#overview")?.textContent).toContain("studies membranes");
    expect(el.querySelector("#experience")?.textContent).toContain("2010 – present");
    expect(el.querySelector("#expertise")?.textContent).toContain("lipid rafts");
    expect(el.querySelector("#identity")?.textContent).toContain("what a raft is for (Doe 2019).");
    expect(el.querySelector("#identity")?.textContent).not.toContain("Jane Doe");
    const contents = contentsOf(el);
    const hrefs = [...(contents?.querySelectorAll("a") ?? [])].map((a) => a.getAttribute("href"));
    expect(hrefs).toEqual(ORDER.map((id) => `#${id}`));
  });

  it("fills the layout's sidebar, and leaves it empty elsewhere", async () => {
    const el = await render(<ProfilePage url={BASE} />, true);
    const subnav = el.querySelector("aside.app-subnav");
    expect((subnav ? contentsOf(subnav as HTMLElement) : null)?.querySelectorAll("a").length).toBe(ORDER.length);
    expect(contentsOf(el.querySelector("main") as HTMLElement)).toBeNull();
    await act(async () => {
      await router?.navigate("/elsewhere");
    });
    expect(el.querySelector("aside.app-subnav")?.childElementCount).toBe(0);
  });

  it("heads the contents and lists the parts of a section's writing under it", async () => {
    const soul = DETAIL.soul;
    DETAIL.soul = "# Jane Doe\n\n## What draws the work\n\nRafts.\n\n## How it is done\n\nCarefully.";
    try {
      const el = await render(<ProfilePage url={BASE} />);
      const contents = contentsOf(el) as HTMLElement;
      expect(contents.querySelector("h2")?.textContent).toBe("Sections");
      const identity = contents.querySelector('a[href="#identity"]')?.closest("li");
      const parts = [...(identity?.querySelectorAll(":scope > ul a") ?? [])].map((a) => [
        a.textContent,
        a.getAttribute("href"),
      ]);
      expect(parts).toEqual([
        ["What draws the work", "#identity-what-draws-the-work"],
        ["How it is done", "#identity-how-it-is-done"],
      ]);
      expect(el.querySelector("#identity-what-draws-the-work")?.tagName).toBe("H3");
    } finally {
      DETAIL.soul = soul;
    }
  });

  it("puts similar researchers in the article, before About this profile", async () => {
    const OTHER = "https://profiles.example.org/api/v1/profiles/lee-ann/content/";
    useStore.setState({
      cards: [{ base: OTHER, name: "Ann Lee" } as ProfileCard],
      centroids: new Map([["spec", { dim: 2, order: [BASE, OTHER], vectors: new Float32Array([1, 0, 0.9, 0.1]) }]]),
    });
    const el = await render(<ProfilePage url={BASE} />, true);
    const ids = [...el.querySelectorAll("article > section")].map((s) => s.id);
    expect(ids.slice(-2)).toEqual(["similar", "about"]);
    expect(el.querySelector("#similar a")?.textContent).toBe("Ann Lee");
    expect(el.querySelector("aside.app-subnav")?.textContent).not.toContain("Ann Lee");
  });

  it("puts Use with your AI beside the name, and no format check on the article", async () => {
    const el = await render(<ProfilePage url={BASE} />);
    const header = el.querySelector("article header") as HTMLElement;
    const ai = [...header.querySelectorAll("button")].find((b) => b.textContent === "Use with your AI");
    expect(ai?.getAttribute("aria-haspopup")).toBe("dialog");
    expect(document.querySelector("dialog pre")?.textContent).toContain(BASE);
    expect(document.querySelectorAll("pre")).toHaveLength(1);
    expect(el.querySelector('a[href^="/validate"]')).toBeNull();
  });

  it("puts the host's badges in the header, after the role and before the links", async () => {
    const el = await render(
      <ShellSlotsProvider value={{ profileBadges: () => <span data-testid="badges">Collections: UVASOM</span> }}>
        <ProfilePage url={BASE} />
      </ShellSlotsProvider>,
    );
    const header = el.querySelector("article header") as HTMLElement;
    const badges = header.querySelector('[data-testid="badges"]')?.parentElement as HTMLElement;
    expect(badges.textContent).toBe("Collections: UVASOM");
    // After the role (or field) line, and before the links list.
    expect(badges.previousElementSibling?.tagName).toBe("P");
    const links = header.querySelector("ul");
    expect(links).not.toBeNull();
    expect(badges.compareDocumentPosition(links!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("links its files and embeddings from About this profile, a page that fetches them", async () => {
    const el = await render(<ProfilePage url={BASE} />);
    expect(getProfileEmbeddings).not.toHaveBeenCalled();
    const link = [...el.querySelectorAll("#about a")].find((a) =>
      a.getAttribute("href")?.startsWith("/p/data?u="),
    );
    expect(link?.getAttribute("href")).toBe(`/p/data?u=${encodeURIComponent(BASE)}`);
    act(() => root?.unmount());
    root = null;
    const data = await render(<ProfileData />, false, `/p/data?u=${encodeURIComponent(BASE)}`);
    expect(data.querySelector("h1")?.textContent).toBe("Files and embeddings");
    expect(getProfileEmbeddings).toHaveBeenCalledTimes(1);
    const check = [...data.querySelectorAll("a")].find((a) => a.textContent === "Check the format");
    expect(check?.getAttribute("href")).toBe(`/validate?u=${encodeURIComponent(BASE)}`);
  });

  it("scrolls an old tab id to the section it became", async () => {
    const scrolled: string[] = [];
    // jsdom has no scrollIntoView; give spyOn one to replace.
    Element.prototype.scrollIntoView ??= () => {};
    const spy = vi
      .spyOn(Element.prototype, "scrollIntoView")
      .mockImplementation(function (this: Element) {
        scrolled.push(this.id);
      });
    await render(<ProfilePage url={BASE} section="soul" />);
    expect(scrolled).toEqual(["identity"]);
    act(() => root?.unmount());
    root = null;
    scrolled.length = 0;
    await render(<ProfilePage url={BASE} section="files" />);
    expect(scrolled).toEqual(["about"]);
    spy.mockRestore();
  });
});
