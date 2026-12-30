/**
 * Browse: finding people among the profiles you can see, in tabs laid out like
 * a host's Settings (the tab row, then the title, then the open tab). Each tab
 * is a page at its own address:
 *
 *   Search    /browse?q=...      a name, affiliation or field
 *   Topics    /browse/topics     the host's `topics` slot (Prosopia's topic map)
 *
 * A host with no `topics` slot gets no Topics tab, and with Search alone there
 * is no tab row. With no profiles loaded the tabs and title stay, and the tab
 * shows the empty state.
 */
import { AnalysisRoute } from "./AnalysisRoute";
import { PageTabs, type PageTab } from "./PageTabs";
import { Search } from "./Search";
import { buildPath } from "../router";
import { useShellSlots } from "../slots";

export type BrowseTab = "search" | "topics";

export function Browse({ tab }: { tab: BrowseTab }) {
  const slots = useShellSlots();
  const hasTopics = Boolean(slots.topics);
  const tabs: PageTab[] = [
    { id: "search", label: "Search", to: buildPath({ page: "search", query: "" }) },
    ...(hasTopics ? [{ id: "topics", label: "Topics", to: buildPath({ page: "topics" }) }] : []),
  ];
  // /browse/topics on a host without topics opens Search.
  const open: BrowseTab = tab === "topics" && !hasTopics ? "search" : tab;
  return (
    <div className="page">
      {tabs.length > 1 && <PageTabs tabs={tabs} active={open} label="Browse pages" />}
      <h1 className="page-title">Browse</h1>
      <AnalysisRoute>
        {open === "search" ? <Search /> : slots.topics}
      </AnalysisRoute>
    </div>
  );
}
