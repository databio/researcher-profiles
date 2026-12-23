/**
 * The app shell and layout route element: a left rail (the brand with the
 * collapse button at its top right, grouped links, the host's extras and the
 * theme row, and the host's account corner), no bar over the content (on a phone, a lone button opens
 * the rail as a drawer), the Browse sources sidebar, and the routed page in
 * <main>. Styled with utility classes, BEM (components.css) and design tokens,
 * no inline styles.
 */
import { useEffect, useState, type ComponentType, type ReactNode } from "react";
import { Link, Outlet, useLocation } from "react-router";
import {
  LayoutGrid,
  Menu,
  Network,
  Search as SearchIcon,
  PanelLeftClose,
  PanelLeftOpen,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";
import { isBrowsePage, pageOf } from "./router";
import { SourcesPanel } from "./ui/SourcesPanel";
import { Logo } from "./ui/Logo";
import { Diagnostics } from "./ui/Diagnostics";
import { ThemeRow } from "./ui/ThemeRow";
import { SideNavContext } from "./ui/SideNav";
import { useShellSlots, type RailGroup, type RailItem } from "./slots";

/** The class for a nav link outside the rail. */
export function navClass(active: boolean): string {
  return active ? "nav-link nav-link--active" : "nav-link";
}

type IconType = ComponentType<{ "aria-hidden"?: boolean | "true" | "false" }>;

/**
 * One rail entry: an icon and a label, the label hidden (still read aloud)
 * when the rail is collapsed. Hosts use it for entries in the `nav`,
 * `navExtras` and `headerRight` slots so they collapse with the rail.
 */
export function RailLink({
  to,
  label,
  icon: Icon,
  active = false,
  badge,
  external = false,
}: {
  to: string;
  label: string;
  icon: IconType;
  active?: boolean;
  badge?: ReactNode;
  external?: boolean;
}) {
  const body = (
    <>
      <Icon aria-hidden="true" />
      <span className="rail-link__label">{label}</span>
      {badge}
    </>
  );
  const className = active ? "rail-link rail-link--active" : "rail-link";
  return external ? (
    <a href={to} className={className} title={label} target="_blank" rel="noreferrer">
      {body}
    </a>
  ) : (
    <Link
      to={to}
      className={className}
      title={label}
      aria-current={active ? "page" : undefined}
    >
      {body}
    </Link>
  );
}

/** A rail entry that does something instead of going somewhere. */
export function RailButton({
  label,
  icon: Icon,
  onClick,
}: {
  label: string;
  icon: IconType;
  onClick: () => void;
}) {
  return (
    <button type="button" className="rail-link" title={label} onClick={onClick}>
      <Icon aria-hidden="true" />
      <span className="rail-link__label">{label}</span>
    </button>
  );
}

/** The standalone browser's own groups; a host's `railGroups` replaces them. */
const DEFAULT_GROUPS: RailGroup[] = [
  {
    id: "explore",
    items: [
      { to: "/search", label: "Search", icon: SearchIcon },
    ],
  },
  {
    id: "tools",
    items: [
      { to: "/browse", label: "Inventory", icon: LayoutGrid },
      { to: "/clusters", label: "Clusters", icon: Network },
      { to: "/validate", label: "Validate", icon: ShieldCheck },
      { to: "/skills", label: "Skills", icon: Sparkles },
    ],
  },
];

function isActive(item: RailItem, pathname: string): boolean {
  if (item.match) return item.match(pathname);
  return pathname === item.to || pathname.startsWith(item.to + "/");
}

const COLLAPSED_KEY = "rp-rail-collapsed";

function storedCollapsed(): boolean {
  try {
    return localStorage.getItem(COLLAPSED_KEY) === "1";
  } catch {
    return false;
  }
}

export function AppLayout() {
  const location = useLocation();
  const page = pageOf(location.pathname);
  const slots = useShellSlots();
  const [collapsed, setCollapsed] = useState(storedCollapsed);
  const [drawer, setDrawer] = useState(false);
  // A page's own sidebar (`ui/SideNav.tsx`), filled through a portal.
  const [subnav, setSubnav] = useState<HTMLElement | null>(null);

  // The phone drawer closes whenever the route changes.
  useEffect(() => setDrawer(false), [location.pathname]);
  useEffect(() => {
    if (!drawer) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setDrawer(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [drawer]);

  const toggleCollapsed = () => {
    const next = !collapsed;
    setCollapsed(next);
    try {
      if (next) localStorage.setItem(COLLAPSED_KEY, "1");
      else localStorage.removeItem(COLLAPSED_KEY);
    } catch {
      // Storage refused: the choice lasts for this page only.
    }
  };

  const inBrowse = isBrowsePage(page);
  const groups = slots.railGroups ?? (slots.nav ? null : DEFAULT_GROUPS);
  const brand = slots.brand ?? (
    <>
      <Logo />
      <span className="app-brand__name">{__RP_APP_NAME__}</span>
    </>
  );

  return (
    <div
      className="app-shell"
      data-rail={collapsed ? "collapsed" : "open"}
      data-drawer={drawer ? "open" : "closed"}
    >
      <aside className="app-rail" aria-label="Main">
        <div className="app-rail__brand">
          <Link to="/" className="app-brand" title={__RP_APP_NAME__}>
            {brand}
          </Link>
          <button
            type="button"
            className="icon-btn app-rail__close"
            aria-label="Close the menu"
            onClick={() => setDrawer(false)}
          >
            <X aria-hidden="true" />
          </button>
          <button
            type="button"
            className="icon-btn app-rail__collapse"
            aria-label={collapsed ? "Expand the menu" : "Collapse the menu"}
            title={collapsed ? "Expand the menu" : "Collapse the menu"}
            onClick={toggleCollapsed}
          >
            {collapsed ? <PanelLeftOpen aria-hidden="true" /> : <PanelLeftClose aria-hidden="true" />}
          </button>
        </div>
        <nav className="app-rail__nav" aria-label="Pages">
          {groups
            ? groups.map((g) => (
                <div key={g.id} className="rail-group" data-group={g.id}>
                  {g.items.map((item) => (
                    <RailLink
                      key={item.to}
                      to={item.to}
                      label={item.label}
                      icon={item.icon}
                      badge={item.badge}
                      external={item.external}
                      active={!item.external && isActive(item, location.pathname)}
                    />
                  ))}
                </div>
              ))
            : <div className="rail-group">{slots.nav}</div>}
        </nav>
        <nav className="app-rail__bottom" aria-label="Help">
          {slots.navExtras}
          <ThemeRow />
        </nav>
        {slots.headerRight && <div className="app-rail__footer">{slots.headerRight}</div>}
      </aside>
      {drawer && <div className="app-rail__backdrop" onClick={() => setDrawer(false)} />}
      <div className="app-content">
        {/* No bar over the page: on a phone a lone button opens the rail. */}
        <button
          type="button"
          className="icon-btn app-menu-btn"
          aria-label="Open the menu"
          onClick={() => setDrawer(true)}
        >
          <Menu aria-hidden="true" />
        </button>
        <div className="app-body flex flex-1 min-h-0">
          {inBrowse && slots.showSources && (
            <aside className="app-sidebar p-4">
              <SourcesPanel />
            </aside>
          )}
          <main className="app-main flex-1">
            <SideNavContext.Provider value={{ present: true, el: subnav }}>
              <Diagnostics />
              <Outlet />
            </SideNavContext.Provider>
          </main>
          <aside className="app-subnav" ref={setSubnav} aria-label="This page" />
        </div>
      </div>
    </div>
  );
}
