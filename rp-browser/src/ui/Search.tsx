import { useState, useCallback } from "react";
import { useStore } from "../store";
import { getGroups, getCentroidsForGroup, type ComparisonGroup } from "../model/groups";
import { resolveTier, type TierInfo } from "../model/strategy";
import { ensureProbe } from "../vec/probe";
import { ensureModel, embedQuery, type ModelLoadProgress } from "../vec/localModel";
import { rankAgainst, mmrDiversify, type ScoredItem } from "../vec/ops";
import { Link, useSearchParams } from "react-router";
import { buildPath, navigate } from "../router";
import { matchPeople } from "../model/people";

interface GroupResult {
  group: ComparisonGroup;
  tier: TierInfo;
  items: ScoredItem[];
  order: string[];
}

/**
 * One box. People match at once on name, affiliation or field (the plain
 * substring match, no model).
 * "By research interest" ranks people by what they work on: it embeds the
 * query with a small local model (loaded on first use) against each
 * profile's research centroid. The text lives in ?q=, so a shared link lands
 * here filled in.
 */
export function Search() {
  const [searchParams, setSearchParams] = useSearchParams();
  const query = searchParams.get("q") ?? "";
  const { cards } = useStore();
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

      <InterestSearch query={query} />
    </div>
  );
}

/** People ranked by what they work on, against the query; run on request. */
function InterestSearch({ query }: { query: string }) {
  const [results, setResults] = useState<GroupResult[]>([]);
  const [searching, setSearching] = useState(false);
  const [modelProgress, setModelProgress] = useState<ModelLoadProgress | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [useMmr, setUseMmr] = useState(false);
  const [searched, setSearched] = useState<string | null>(null);
  const { cards } = useStore();

  const k = 20;

  const handleSearch = useCallback(async () => {
    const q = query.trim();
    if (!q) return;

    setSearching(true);
    setError(null);
    setResults([]);
    setSearched(q);

    try {
      const groups = getGroups();
      const groupResults: GroupResult[] = [];

      setModelProgress({ status: "loading", progress: 0 });
      await ensureModel((p: ModelLoadProgress) => setModelProgress(p));
      setModelProgress(null);

      for (const group of groups) {
        if (group.backendSpec === "st:all-MiniLM-L6-v2" && group.probe) {
          await ensureProbe(group.backendSpec, group.probe.text, group.probe.vector);
        }
      }

      const queryVec = await embedQuery(q);

      for (const group of groups) {
        const tier = resolveTier(group);

        if (!group.backendSpec || !group.hasCentroids) {
          groupResults.push({ group, tier, items: [], order: [] });
          continue;
        }

        if (tier.tier > 1) {
          groupResults.push({ group, tier, items: [], order: [] });
          continue;
        }

        const centroidData = getCentroidsForGroup(group.backendSpec);
        if (!centroidData) {
          groupResults.push({ group, tier, items: [], order: [] });
          continue;
        }

        let scored = rankAgainst(queryVec, centroidData.vectors, centroidData.dim, k * 2);

        if (useMmr && scored.length > 1) {
          scored = mmrDiversify(scored, centroidData.vectors, centroidData.dim, k, 0.5);
        } else {
          scored = scored.slice(0, k);
        }

        groupResults.push({
          group,
          tier,
          items: scored,
          order: centroidData.order,
        });
      }

      setResults(groupResults);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSearching(false);
    }
  }, [query, useMmr]);

  const cardByBase = new Map(cards.map((c) => [c.base, c]));

  return (
    <section className="search__section" aria-label="By research interest">
      <h3 className="search__heading">By research interest</h3>
      <div className="flex items-center flex-wrap gap-3 mb-4">
        <button
          className="btn"
          onClick={handleSearch}
          disabled={searching || !query.trim()}
        >
          {searching ? "Searching..." : "Find people who work on this"}
        </button>
        <label className="search__toggle">
          <input
            type="checkbox"
            checked={useMmr}
            onChange={(e) => setUseMmr(e.target.checked)}
          />
          Diversify results (MMR)
        </label>
      </div>

      {modelProgress && modelProgress.status === "loading" && (
        <div className="progress">
          <div className="progress__label">
            Loading embedding model{modelProgress.file ? `: ${modelProgress.file}` : ""}...
          </div>
          {modelProgress.progress != null && (
            <div className="progress__bar">
              <div
                className="progress__fill"
                style={{ '--progress': `${Math.round(modelProgress.progress)}%` } as React.CSSProperties}
              />
            </div>
          )}
        </div>
      )}

      {error && <p className="text-danger text-sm">{error}</p>}

      {searched === null && (
        <p className="page-info">
          Free-text search embeds your query locally using a small language model
          and ranks profiles by cosine similarity against their research centroids.
          The model (~23 MB) loads on first use.
        </p>
      )}

      {searched !== null && !searching && results.length > 0 && (
        <div className="mt-4">
          {results.map((gr, gi) => (
            <GroupSection
              key={gr.group.backendSpec ?? `null-${gi}`}
              result={gr}
              cardByBase={cardByBase}
              showHeader={results.length > 1}
            />
          ))}
        </div>
      )}
    </section>
  );
}

function GroupSection({
  result,
  cardByBase,
  showHeader,
}: {
  result: GroupResult;
  cardByBase: Map<string, (typeof result.group.cards)[0]>;
  showHeader: boolean;
}) {
  const { group, tier, items, order } = result;

  return (
    <section className="mb-6">
      {showHeader && (
        <h3 className="search__group-header">
          {group.backendSpec ?? "No embeddings"}
        </h3>
      )}

      {tier.tier >= 2 && (
        <p className="search__tier-notice">{tier.reason}</p>
      )}

      {tier.tier === 1 && items.length === 0 && (
        <p className="page-info">No results found.</p>
      )}

      {items.length > 0 && (
        <ol className="result-list">
          {items.map((item) => {
            const base = order[item.index];
            const card = base ? cardByBase.get(base) : undefined;
            return (
              <li key={item.index} className="result-list__item">
                <button
                  className="result-list__link"
                  onClick={() => base && navigate({ page: "profile", url: base })}
                >
                  <span className="result-list__name">
                    {card?.name ?? base ?? `Profile #${item.index}`}
                  </span>
                  <span className="result-list__score">
                    {item.score.toFixed(3)}
                  </span>
                </button>
                {card && (card.affiliation || card.field) && (
                  <span className="result-list__meta">
                    {[card.field, card.affiliation].filter(Boolean).join(" · ")}
                  </span>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
