/**
 * Host-application extension points. Host additions arrive only through this
 * context, so the public bundle never carries host-specific code. Every slot
 * is empty by default, which is the standalone app.
 */
import { createContext, useContext, type ComponentType, type ReactNode } from "react";
import type { AboutRow, SectionHook } from "@rp/ui-lib";
import { setHostProfilePath } from "./router";

/** One entry in the left rail. */
export interface RailItem {
  /** Where it goes: a route, or an outside URL with `external`. */
  to: string;
  label: string;
  /** Drawn beside the label, and alone when the rail is collapsed (a lucide icon). */
  icon: ComponentType<{ "aria-hidden"?: boolean | "true" | "false" }>;
  /** Plain predicate on the path, no hooks: whether this entry is the current page.
   * Default: the path is `to` or below it. */
  match?: (pathname: string) => boolean;
  /** Shown after the label (a count). */
  badge?: ReactNode;
  /** Opens in a new tab instead of routing. */
  external?: boolean;
}

/** A run of rail entries; groups run on as one list, with no heading or gap. */
export interface RailGroup {
  id: string;
  items: RailItem[];
}

/** Context handed to a host-supplied profile section or action. */
export interface ProfileTabContext {
  /** The profile document URL the page is showing. */
  url: string;
  /** The profile's slug, once the document has loaded. */
  slug: string | null;
  /** The profile's rid, once the document has loaded. */
  rid: string | null;
  /** Whether that URL is served from this origin. */
  sameOrigin: boolean;
}

/** The profile page's context for a host that edits it: reload redraws the profile after a save. */
export interface ProfileEditContext extends ProfileTabContext {
  reload: () => void;
}

/** A host's hold on the profile's sections while it shows them (Edit buttons, editors). */
export interface ProfileEditing {
  sectionHook: (id: string) => SectionHook | null;
  /** Rows the host adds at the end of About this profile. */
  aboutRows?: AboutRow[];
}

export interface ProfileTabSlot {
  id: string;
  label: string;
  /** Plain predicate, no hooks: whether to offer this tab for this profile. */
  enabled: (ctx: ProfileTabContext) => boolean;
  render: (ctx: ProfileTabContext) => ReactNode;
}

export interface HomeAction {
  label: string;
  href: string;
  primary?: boolean;
}

/** A host's branding for the top of the landing page. */
export interface HomeHero {
  /**
   * Drawn large above the headline, in place of the app-name eyebrow. Leave it
   * out when the rail's brand is enough.
   */
  mark?: ReactNode;
  /** Inline content for the paragraph under the headline; replaces the default. */
  lede?: ReactNode;
  /** Shown below the calls to action, inside the hero. */
  extra?: ReactNode;
}

/**
 * Chrome a host can add when it embeds this SPA, installed with
 * <ShellSlotsProvider> inside mountApp's `wrap`.
 */
export interface ShellSlots {
  /** Replaces the built-in logo and app name at the top of the rail. */
  brand: ReactNode;
  /** Extra entries under About at the bottom of the rail; use RailLink or
   * RailButton from AppLayout so they collapse with it. */
  navExtras: ReactNode;
  /**
   * Replaces the rail's built-in groups (Browse; Tools: Validate, Skills);
   * their routes stay either way.
   */
  railGroups: RailGroup[] | null;
  /**
   * Older form of `railGroups`: free content in place of the built-in groups,
   * used only when `railGroups` is unset.
   */
  nav: ReactNode | null;
  /** The account corner (identity, sign in, sign out), in the rail's footer. */
  headerRight: ReactNode;
  /** Show the Browse sources sidebar (the source URLs). */
  showSources: boolean;
  /** Replaces the built-in first-run screen in Browse's tabs (`Welcome`). */
  emptyScreen: ReactNode;
  /** Browse's Topics tab. Without it Browse has no Topics tab. */
  topics: ReactNode;
  /** A logo and lede for the landing page's hero. */
  homeHero: HomeHero | null;
  /** Replaces the landing page's calls to action. */
  homeActions: HomeAction[] | null;
  /** Where the landing page sends a visitor instead (replacing history), or null to show it. */
  homeRedirect: string | null;
  /** A paragraph on the About page describing how this deployment is served. */
  aboutNote: ReactNode;
  /**
   * Show the landing page (hero, calls to action, features) at /about in place
   * of the generic About, for a host whose landing page is its own about page.
   * The landing page's `homeRedirect` does not apply there.
   */
  aboutIsLanding: boolean;
  /** Extra sections at the end of the profile page; the name keeps the older "tabs". */
  profileTabs: ProfileTabSlot[];
  /** Controls a host renders in the profile header (for example a Follow button). */
  profileActions: ((ctx: ProfileTabContext) => ReactNode) | null;
  /** Badges a host renders in the profile header, above the links (for example its collections). */
  profileBadges: ((ctx: ProfileTabContext) => ReactNode) | null;
  /**
   * A React hook the profile page calls on every render, giving the host a
   * hold on each section and on the header. Null for a read-only shell.
   */
  useProfileEditing: ((ctx: ProfileEditContext) => ProfileEditing | null) | null;
  /** Extra content at the end of the profile page's "Use with your AI" panel. */
  aiExtra: ((ctx: ProfileTabContext) => ReactNode) | null;
  /**
   * The host's own address for a profile, given the profile's URL, or null to
   * keep /p?u=. Search, Similar researchers and the
   * Files page's back link all use it.
   */
  profilePath: ((url: string) => string | null) | null;
}

const EMPTY: ShellSlots = {
  brand: null,
  navExtras: null,
  railGroups: null,
  nav: null,
  headerRight: null,
  showSources: true,
  emptyScreen: null,
  topics: null,
  homeHero: null,
  homeActions: null,
  homeRedirect: null,
  aboutNote: null,
  aboutIsLanding: false,
  profileTabs: [],
  profileActions: null,
  profileBadges: null,
  useProfileEditing: null,
  aiExtra: null,
  profilePath: null,
};

const Ctx = createContext<ShellSlots>(EMPTY);

export function ShellSlotsProvider({
  value,
  children,
}: {
  value: Partial<ShellSlots>;
  children: ReactNode;
}) {
  const slots = { ...EMPTY, ...value };
  // Set during render, not in an effect, so the children's first links already
  // use the host's address. The assignment is idempotent.
  setHostProfilePath(slots.profilePath);
  return <Ctx.Provider value={slots}>{children}</Ctx.Provider>;
}

export function useShellSlots(): ShellSlots {
  return useContext(Ctx);
}
