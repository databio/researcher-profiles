import { useEffect, useState, useCallback, useMemo } from "react";
import {
  ProfileHeader,
  MetadataPanel,
  MarkdownSection,
  PapersList,
  effectiveInterests,
} from "@rp/ui-lib";
import type { ProfileDetail, PaperEntry } from "@rp/ui-lib/types";
import {
  documentUrl,
  fulltextUrl,
  loadManifest,
  profileFiles,
  type ResolvedProfile,
} from "../model/manifest";
import {
  getProfileDetail,
  getProfilePapers,
  getPaperSummary,
  getProfileEmbeddings,
  type ProfileEmbeddings,
} from "../model/dataLayer";
import { useStore } from "../store";
import { cosine } from "../vec/ops";
import { EmbeddingsPanel } from "./EmbeddingsPanel";
import { FilesPanel } from "./FilesPanel";
import { InterestsPanel } from "./InterestsPanel";
import { Copyable } from "./Copyable";
import { useShellSlots, type ProfileTabContext } from "../slots";
import { CopyButton, talkToProfilePrompt } from "./Skills";
import { Link, useSearchParams } from "react-router";
import { navigate, buildPath, resolveProfileRef } from "../router";

/**
 * The built-in tabs, plus whatever a host application adds through the
 * `profileTabs` shell slot, hence the open string half of the union.
 */
type TabId =
  | "overview"
  | "expertise"
  | "interests"
  | "soul"
  | "papers"
  | "embeddings"
  | "files"
  | (string & {});

interface ProfilePageProps {
  url?: string;
  /** Controlled active sub-tab. When set (with onTabChange), the URL owns the tab. */
  activeTab?: TabId;
  /** Called when the user selects a tab. Its presence makes the component controlled. */
  onTabChange?: (id: TabId) => void;
}

export function ProfilePage({ url: urlProp, activeTab, onTabChange }: ProfilePageProps = {}) {
  const [searchParams] = useSearchParams();
  const ref = urlProp ?? searchParams.get("u") ?? "";
  const { centroids, cards: allCards, sources } = useStore();
  // `u` may be a slug; it resolves once the sources holding it have loaded.
  const target = useMemo(() => resolveProfileRef(ref, allCards, sources), [ref, allCards, sources]);
  const url = target.kind === "url" ? target.url : "";
  const refError = target.kind === "error" ? target.message : null;
  const [detail, setDetail] = useState<ProfileDetail | null>(null);
  const [papers, setPapers] = useState<PaperEntry[]>([]);
  const [resolved, setResolved] = useState<ResolvedProfile | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const controlled = activeTab !== undefined && onTabChange !== undefined;
  const [internalActive, setInternalActive] = useState<TabId>("overview");
  const requestedTab = controlled ? activeTab! : internalActive;
  const setTab = useCallback(
    (id: TabId) => {
      onTabChange?.(id);
      if (!controlled) setInternalActive(id);
    },
    [onTabChange, controlled],
  );

  const [emb, setEmb] = useState<ProfileEmbeddings | null>(null);
  const [embLoading, setEmbLoading] = useState(false);
  const [embError, setEmbError] = useState<string | null>(null);
  const [embRequested, setEmbRequested] = useState(false);

  const sameOrigin = useMemo(() => {
    try {
      return new URL(url, window.location.href).origin === window.location.origin;
    } catch {
      return false;
    }
  }, [url]);

  const slots = useShellSlots();
  const tabCtx = { url, slug: detail?.slug ?? null, rid: detail?.rid ?? null, sameOrigin };
  const extraTabs = slots.profileTabs.filter((t) => t.enabled(tabCtx));

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    if (!controlled) setInternalActive("overview");
    setResolved(null);
    setEmb(null);
    setEmbError(null);
    setEmbRequested(false);
    if (!url) {
      // Still waiting on a source to resolve a slug, or nothing to resolve.
      setDetail(null);
      setError(refError);
      setLoading(refError === null);
      return;
    }

    (async () => {
      try {
        const manifest = await loadManifest(url);
        if (cancelled) return;
        const [d, p] = await Promise.all([
          getProfileDetail(manifest),
          getProfilePapers(manifest),
        ]);
        if (cancelled) return;
        setDetail(d);
        setPapers(p);
        setResolved(manifest);
      } catch (e) {
        if (!cancelled) setError(String(e));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();

    return () => { cancelled = true; };
  }, [url, refError]);

  const loadSummary = useCallback(
    (paperId: string) =>
      loadManifest(url).then((m) => getPaperSummary(m, paperId)),
    [url],
  );

  const fullTextHref = useCallback(
    (paperId: string) => (resolved ? fulltextUrl(resolved.manifest, paperId) : null),
    [resolved],
  );

  const interests = useMemo(() => detail?.metadata.research_interests ?? [], [detail]);
  const interestCount = useMemo(() => effectiveInterests(interests).length, [interests]);

  const tabs = useMemo(() => {
    if (!detail) return [] as { id: TabId; label: string }[];
    const t: { id: TabId; label: string }[] = [{ id: "overview", label: "Overview" }];
    // Content tabs always render, empty or not, so the structure stays legible.
    t.push({ id: "expertise", label: "Expertise" });
    t.push({ id: "interests", label: `Interests (${interestCount})` });
    t.push({ id: "soul", label: "Research Identity" });
    t.push({ id: "papers", label: `Publications (${papers.length})` });
    t.push({ id: "embeddings", label: "Embeddings" });
    t.push({ id: "files", label: "Files" });
    for (const e of extraTabs) t.push({ id: e.id, label: e.label });
    return t;
  }, [detail, papers.length, extraTabs, interestCount]);

  /**
   * The tab actually displayed. A linked extra tab can be absent, so fall back
   * to overview without rewriting the URL.
   */
  const resolvedActive = useMemo(
    () => (tabs.some((t) => t.id === requestedTab) ? requestedTab : "overview"),
    [tabs, requestedTab],
  );

  useEffect(() => {
    if (resolvedActive !== "embeddings" || embRequested) return;
    setEmbRequested(true);
    let cancelled = false;
    setEmbLoading(true);
    setEmbError(null);
    (async () => {
      try {
        const manifest = await loadManifest(url);
        const e = await getProfileEmbeddings(manifest);
        if (!cancelled) setEmb(e);
      } catch (e) {
        if (!cancelled) setEmbError(String(e));
      } finally {
        if (!cancelled) setEmbLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [resolvedActive, embRequested, url]);

  const files = useMemo(
    () => (resolved ? profileFiles(resolved) : []),
    [resolved],
  );

  const similarProfiles = useMemo(() => {
    const results: { name: string; base: string; score: number }[] = [];
    for (const [, data] of centroids) {
      const myIdx = data.order.indexOf(url);
      if (myIdx === -1) continue;
      const myVec = new Float32Array(data.vectors.buffer, myIdx * data.dim * 4, data.dim);
      const scored: { idx: number; score: number }[] = [];
      const count = data.order.length;
      for (let i = 0; i < count; i++) {
        if (i === myIdx) continue;
        const otherVec = new Float32Array(data.vectors.buffer, i * data.dim * 4, data.dim);
        scored.push({ idx: i, score: cosine(myVec, otherVec) });
      }
      scored.sort((a, b) => b.score - a.score);
      for (const s of scored.slice(0, 5)) {
        const base = data.order[s.idx];
        const card = allCards.find((c) => c.base === base);
        results.push({ name: card?.name ?? base, base, score: s.score });
      }
      break;
    }
    return results;
  }, [url, centroids, allCards]);

  return (
    <div>
      <div className="profile-chrome">
        <span className="profile-chrome__label">Data file, for apps and AI tools:</span>
        <span className="profile-chrome__origin">
          <Copyable value={url ? documentUrl(url) : ref} title="Copy the data file's address">
            {url ? documentUrl(url) : ref}
          </Copyable>
        </span>
      </div>
      {loading && <p>Loading profile...</p>}
      {error && <p className="text-danger">{error}</p>}
      {detail && !loading && (
        <div>
          <ProfileHeader metadata={detail.metadata} />
          {slots.profileActions?.(tabCtx)}
          <UseWithAi ctx={tabCtx} />

          <div className="tab-bar mt-5 mb-6" role="tablist">
            {tabs.map((t) => (
              <button
                key={t.id}
                role="tab"
                aria-selected={resolvedActive === t.id}
                className={`tab-bar__tab ${resolvedActive === t.id ? "tab-bar__tab--active" : ""}`}
                onClick={() => setTab(t.id)}
              >
                {t.label}
              </button>
            ))}
          </div>

          <div className="tab-bar__panel" role="tabpanel">
            {resolvedActive === "overview" && (
              <>
                <MetadataPanel metadata={detail.metadata} />
                {similarProfiles.length > 0 && (
                  <div className="profile-similar">
                    <h3 className="profile-similar__title">Similar Researchers</h3>
                    <ul className="list-plain">
                      {similarProfiles.map((sp) => (
                        <li key={sp.base} className="profile-similar__item">
                          <Link
                            to={buildPath({ page: "profile", url: sp.base })}
                            className="profile-similar__link"
                          >
                            {sp.name}
                          </Link>
                          <span className="profile-similar__score">
                            {sp.score.toFixed(3)}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </>
            )}
            {resolvedActive === "expertise" &&
              (detail.expertise?.trim() ? (
                <MarkdownSection title="Expertise narrative" body={detail.expertise} />
              ) : (
                <p className="text-muted">No expertise narrative yet.</p>
              ))}
            {resolvedActive === "interests" && (
              <InterestsPanel
                entries={interests}
                withheld={detail.withheld?.includes("research_interests")}
              />
            )}
            {resolvedActive === "soul" &&
              (detail.soul?.trim() ? (
                <MarkdownSection title="Narrative voice (SOUL)" body={detail.soul} />
              ) : (
                <p className="text-muted">No research identity (SOUL) written yet.</p>
              ))}
            {resolvedActive === "papers" && (
              <PapersList
                papers={papers}
                loadSummary={loadSummary}
                fullTextHref={fullTextHref}
              />
            )}
            {resolvedActive === "embeddings" && (
              <EmbeddingsPanel loading={embLoading} error={embError} data={emb} />
            )}
            {resolvedActive === "files" && (
              <>
                <FilesPanel files={files} />
                <p className="profile-format-check">
                  <span className="text-subtle text-sm">
                    Check that these files follow the researcher profile format. It changes nothing.
                  </span>
                  <button
                    className="btn btn--ghost"
                    onClick={() => navigate({ page: "validate", url: url || ref })}
                  >
                    Check the format
                  </button>
                </p>
              </>
            )}
            {extraTabs.find((t) => t.id === resolvedActive)?.render(tabCtx)}
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * A closed-by-default panel with the Skills page's "Talk to a profile" prompt,
 * filled in with this profile, ready to paste into any AI assistant. A host
 * adds to it through the `aiExtra` slot.
 */
export function UseWithAi({ ctx }: { ctx: ProfileTabContext }) {
  const slots = useShellSlots();
  const prompt = talkToProfilePrompt(ctx.url);
  return (
    <details className="ai-panel mt-4">
      <summary className="ai-panel__summary">Use with your AI</summary>
      <p className="text-subtle text-sm mb-2">
        Paste this into Claude, ChatGPT or any AI assistant that can read web
        pages. It will answer your questions as this researcher, citing their
        papers.
      </p>
      <div className="skills-prompt-row">
        <pre className="skills-prompt-box">{prompt}</pre>
        <CopyButton text={prompt} />
      </div>
      {slots.aiExtra?.(ctx)}
    </details>
  );
}
