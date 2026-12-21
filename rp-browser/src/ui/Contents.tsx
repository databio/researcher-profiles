/**
 * A page's contents, in its sidebar (`SideNav`): a "Contents" heading over
 * links to the page's sections, each with its parts nested under it, and the
 * one being read marked. A profile's View lists its article; a host's other
 * pages list their own headings (`useHeadingContents`).
 *
 * With nothing to list it still holds the sidebar's column, empty, so moving
 * between a page with contents and one without (or a page still loading) does
 * not change the page's width.
 */
import {
  useEffect,
  useId,
  useState,
  type MouseEvent,
  type RefObject,
} from "react";
import { SideNav } from "./SideNav";

export interface ContentsItem {
  id: string;
  title: string;
  /** The section's own parts, nested under it. */
  parts?: { id: string; title: string }[];
}

export function Contents({ items }: { items: ContentsItem[] }) {
  // Every place the contents links to, sections and their parts, in page order.
  const places = items.flatMap((s) => [s.id, ...(s.parts ?? []).map((p) => p.id)]);
  const current = useCurrentSection(places.join(","));
  const currentSection =
    items.find((s) => s.id === current || s.parts?.some((p) => p.id === current))?.id ?? null;
  const titleId = useId();

  const link = (id: string, title: string, on: boolean) => (
    <a
      href={`#${id}`}
      className={on ? "side-nav__link side-nav__link--active" : "side-nav__link"}
      aria-current={current === id ? "location" : undefined}
      onClick={(e) => goToSection(e, id)}
    >
      {title}
    </a>
  );

  return (
    <SideNav>
      {items.length > 0 ? (
        <nav aria-labelledby={titleId}>
          <h2 id={titleId} className="side-nav__heading">
            Contents
          </h2>
          <ul className="side-nav__list">
            {items.map((s) => (
              <li key={s.id}>
                {link(s.id, s.title, currentSection === s.id)}
                {s.parts && s.parts.length > 0 && (
                  <ul className="side-nav__list">
                    {s.parts.map((p) => (
                      <li key={p.id}>{link(p.id, p.title, current === p.id)}</li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ul>
        </nav>
      ) : (
        // Holds the column: the sidebar hides only while it is empty.
        <div aria-hidden="true" />
      )}
    </SideNav>
  );
}

/**
 * The sections of a page a host renders, read off its headings: each `h2`
 * inside `root` whose section has an id, or which has one itself. It follows
 * the page as it loads and changes.
 */
export function useHeadingContents(root: RefObject<HTMLElement | null>): ContentsItem[] {
  const [items, setItems] = useState<ContentsItem[]>([]);
  useEffect(() => {
    const el = root.current;
    if (!el) return;
    let last = "";
    const read = () => {
      const found: ContentsItem[] = [];
      for (const h of el.querySelectorAll("h2")) {
        // A dialog's title is not a section of the page.
        if (h.closest('[role="dialog"]')) continue;
        const id = h.closest("section[id]")?.id || h.id;
        const title = h.textContent?.trim() ?? "";
        if (id && title && !found.some((f) => f.id === id)) found.push({ id, title });
      }
      const key = JSON.stringify(found);
      if (key !== last) {
        last = key;
        setItems(found);
      }
    };
    read();
    const observer = new MutationObserver(read);
    observer.observe(el, { childList: true, subtree: true, characterData: true });
    return () => observer.disconnect();
  }, [root]);
  return items;
}

/** Scroll to a section and put it in the URL's hash without a new history entry. */
function goToSection(e: MouseEvent, id: string) {
  e.preventDefault();
  const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  document.getElementById(id)?.scrollIntoView?.({ behavior: reduce ? "auto" : "smooth", block: "start" });
  const { pathname, search } = window.location;
  window.history.replaceState(window.history.state, "", `${pathname}${search}#${id}`);
}

/**
 * The section being read: the last one whose top has passed a line a quarter
 * of the way down the window, or the last section once the page is scrolled
 * to the bottom.
 */
function useCurrentSection(sectionIds: string): string | null {
  const [current, setCurrent] = useState<string | null>(null);
  useEffect(() => {
    if (!sectionIds) {
      setCurrent(null);
      return;
    }
    const ids = sectionIds.split(",");
    let frame = 0;
    const update = () => {
      frame = 0;
      const line = window.innerHeight / 4;
      let at: string | null = null;
      for (const id of ids) {
        const el = document.getElementById(id);
        if (el && el.getBoundingClientRect().top <= line) at = id;
      }
      const root = document.documentElement;
      if (at && window.innerHeight + window.scrollY >= root.scrollHeight - 2) at = ids[ids.length - 1];
      setCurrent(at ?? ids[0]);
    };
    const onScroll = () => {
      if (!frame) frame = window.requestAnimationFrame(update);
    };
    update();
    document.addEventListener("scroll", onScroll, { passive: true, capture: true });
    window.addEventListener("resize", onScroll);
    return () => {
      if (frame) window.cancelAnimationFrame(frame);
      document.removeEventListener("scroll", onScroll, { capture: true });
      window.removeEventListener("resize", onScroll);
    };
  }, [sectionIds]);
  return current;
}
