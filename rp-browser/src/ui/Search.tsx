import { Link, useSearchParams } from "react-router";
import { useStore } from "../store";
import { buildPath } from "../router";
import { matchPeople } from "../model/people";
import { useShellSlots } from "../slots";

/**
 * One box. People match at once on name, affiliation or field (a plain
 * substring match). The text lives in ?q=, so a shared link lands here filled
 * in. With the box empty it lists no one: a host may show its own picks there
 * (`searchIdle`).
 */
export function Search() {
  const [searchParams, setSearchParams] = useSearchParams();
  const query = searchParams.get("q") ?? "";
  const { cards } = useStore();
  const slots = useShellSlots();
  const people = matchPeople(cards, query);
  const limit = 20;

  return (
    <div className="search">
      <h1 className="page-title">Search</h1>
      <div className="input-row mb-4">
        <input
          className="input input-row__field"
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
      </div>

      {!query.trim() && slots.searchIdle}

      {query.trim() && (
        <>
          <section className="search__section" aria-label="People">
            <h3 className="search__heading">
              People <span className="page-info">({people.length})</span>
            </h3>
            {people.length === 0 ? (
              <p className="page-info">No names, affiliations or fields match.</p>
            ) : (
              <ul className="result-list">
                {people.slice(0, limit).map((c) => (
                  <li key={c.base} className="result-list__item">
                    <Link className="result-list__link" to={buildPath({ page: "profile", url: c.base })}>
                      <span className="result-list__name">{c.name}</span>
                    </Link>
                    {(c.field || c.affiliation) && (
                      <span className="result-list__meta">
                        {[c.field, c.affiliation].filter(Boolean).join(" · ")}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {people.length > limit && (
              <p className="page-info">
                {people.length - limit} more; narrow the search to see them.
              </p>
            )}
          </section>
        </>
      )}
    </div>
  );
}
