/**
 * A page's own sidebar, right of the page: as tall as the window, sticky, and
 * scrolling on its own. AppLayout owns the element (`.app-subnav`) and keeps
 * it hidden while it is empty; a page fills it by wrapping what belongs there
 * in `<SideNav>`, which portals it across. Without the layout (a page mounted
 * on its own, or a test) the children render in place.
 */
import { createContext, useContext, type ReactNode } from "react";
import { createPortal } from "react-dom";

interface SideNavTarget {
  /** Whether a layout owns a sidebar at all. */
  present: boolean;
  /** The sidebar element, once the layout has mounted it. */
  el: HTMLElement | null;
}

export const SideNavContext = createContext<SideNavTarget>({ present: false, el: null });

export function SideNav({ children }: { children: ReactNode }) {
  const { present, el } = useContext(SideNavContext);
  if (el) return createPortal(children, el);
  // The layout's sidebar mounts in the same commit; wait a render for it
  // rather than flash the children in the page.
  if (present) return null;
  return <div>{children}</div>;
}
