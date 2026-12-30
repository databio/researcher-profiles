import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useStore, type ProfileCard } from "../store";
import { buildPath, navigate } from "../router";
import { matchPeople } from "../model/people";
import { documentUrl } from "../model/manifest";
import { Copyable } from "./Copyable";

/** The columns a header click sorts by. */
type SortKey = "name" | "affiliation" | "field" | "level" | "paperCount";

/**
 * Browse's Search tab: every loaded profile as one table, and one box above it
 * that narrows the rows by name, affiliation or field (a plain substring
 * match). The text lives in ?q=, so a shared link lands here filled in. A
 * header click sorts by that column; a second click reverses it.
 */
export function Search() {
  const [searchParams, setSearchParams] = useSearchParams();
  const query = searchParams.get("q") ?? "";
  const { cards } = useStore();
  const [sortKey, setSortKey] = useState<SortKey>("name");
  const [sortAsc, setSortAsc] = useState(true);

  const rows = useMemo(
    () =>
      [...matchPeople(cards, query)].sort((a, b) => {
        const cmp = String(a[sortKey] ?? "").localeCompare(String(b[sortKey] ?? ""), undefined, {
          numeric: true,
        });
        return sortAsc ? cmp : -cmp;
      }),
    [cards, query, sortKey, sortAsc],
  );

  const sortBy = (key: SortKey) => {
    if (key === sortKey) setSortAsc(!sortAsc);
    else {
      setSortKey(key);
      setSortAsc(true);
    }
  };
  const header = (key: SortKey, label: string) => (
    <th aria-sort={sortKey === key ? (sortAsc ? "ascending" : "descending") : undefined}>
      <button type="button" className="data-table__sort" onClick={() => sortBy(key)}>
        {label}
        {sortKey === key ? (sortAsc ? " ▲" : " ▼") : ""}
      </button>
    </th>
  );

  return (
    <div>
      <div className="toolbar">
        <input
          className="input toolbar__filter"
          type="search"
          placeholder="Search people..."
          aria-label="Search people by name, affiliation or field"
          value={query}
          onChange={(e) => {
            const q = e.target.value;
            setSearchParams(q ? { q } : {}, { replace: true });
          }}
          autoFocus
        />
        <span className="toolbar__count">
          {rows.length} of {cards.length}
        </span>
      </div>
      {rows.length === 0 ? (
        <p className="page-info">No names, affiliations or fields match.</p>
      ) : (
        <div className="data-table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                {header("name", "Name")}
                {header("affiliation", "Affiliation")}
                {header("field", "Field")}
                {header("level", "Level")}
                {header("paperCount", "Papers")}
                <th>Origin</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((c) => (
                <Row key={c.base} card={c} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** One profile's row. The name is a link; a click anywhere else on the row opens it too. */
function Row({ card: c }: { card: ProfileCard }) {
  return (
    <tr
      className="data-table__row--clickable"
      onClick={() => navigate({ page: "profile", url: c.base })}
    >
      <td className="font-medium">
        <Link to={buildPath({ page: "profile", url: c.base })} onClick={(e) => e.stopPropagation()}>
          {c.name}
        </Link>
      </td>
      <td>{c.affiliation || "-"}</td>
      <td>{c.field || "-"}</td>
      <td>{c.level}</td>
      <td>{c.paperCount}</td>
      <td className="text-muted text-sm" onClick={(e) => e.stopPropagation()}>
        <Copyable value={documentUrl(c.base)} title="Copy profile URL">
          {new URL(c.base).hostname}
        </Copyable>
      </td>
    </tr>
  );
}
