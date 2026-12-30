import { useEffect, useId, useState, useCallback, useMemo, useRef, type ReactNode } from "react";
import { ProfileArticle, articleSections, shownWhenEmpty, type HostSection } from "@rp/ui-lib";
import type { ProfileDetail, PaperEntry } from "@rp/ui-lib/types";
import { clearManifestCache, documentUrl, fulltextUrl, loadManifest, type ResolvedProfile } from "../model/manifest";
import { getProfileDetail, getProfilePapers, getPaperSummary } from "../model/dataLayer";
import { useStore } from "../store";
import { cosine } from "../vec/ops";
import { Loading } from "./Loading";
import { Contents } from "./Contents";
import { Copyable } from "./Copyable";
import { useShellSlots, type ProfileEditContext, type ProfileEditing, type ProfileTabContext } from "../slots";
import { CopyButton, talkToProfilePrompt } from "./Skills";
import { createPortal } from "react-dom";
import { Link, useSearchParams } from "react-router";
import { buildPath, resolveProfileRef } from "../router";

/** Ids that old links still carry (the page's tabs, then its earlier sections), and where each lands now. */
const OLD_IDS: Record<string, string> = {
  summary: "overview",
  background: "experience",
  soul: "identity",
  papers: "publications",
  contact: "overview",
  files: "about",
  embeddings: "about",
};

interface ProfilePageProps {
  url?: string;
  /**
   * A section to scroll to once the profile loads: a section id, or an id an
   * old link carries. The URL's hash, when there is one, wins.
   */
  section?: string;
  /** Shown above the article. */
  lead?: ReactNode;
}

/** No host editing: the read-only shell. */
const noEditing = (_ctx: ProfileEditContext): ProfileEditing | null => null;

/**
 * A profile as one article (`ProfileArticle`), read top to bottom. The page's
 * sidebar holds its contents (`Contents`) and nothing else: the sections and,
 * under each, the parts its writing is divided into, marking the one in view.
 * The sidebar's column is there from the first render, so the page keeps its
 * width while the profile loads.
 * Similar researchers is a section of the article, before About this profile.
 * The profile's files and embeddings are a page of their own, linked from
 * About this profile.
 */
export function ProfilePage({ url: urlProp, section, lead }: ProfilePageProps = {}) {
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

  // A reload after the host saves a section: the same profile again, read
  // fresh, drawn in place without the loading state.
  const [reloads, setReloads] = useState(0);
  const reload = useCallback(() => {
    clearManifestCache();
    setReloads((n) => n + 1);
  }, []);
  // The slot is fixed for the shell's life, so this is the same hook (or none) on every render.
  const useEditing = slots.useProfileEditing ?? noEditing;
  const editing = useEditing({ ...tabCtx, reload });
  const shownUrl = useRef<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const again = url !== "" && shownUrl.current === url;
    if (!again) {
      setLoading(true);
      setError(null);
      setResolved(null);
    }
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
        // A reload that works clears what a failed one said.
        setError(null);
        shownUrl.current = url;
      } catch (e) {
        if (!cancelled) setError(String(e));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();

    return () => { cancelled = true; };
  }, [url, refError, reloads]);

  const loadSummary = useCallback(
    (paperId: string) =>
      loadManifest(url).then((m) => getPaperSummary(m, paperId)),
    [url],
  );

  const fullTextHref = useCallback(
    (paperId: string) => (resolved ? fulltextUrl(resolved.manifest, paperId) : null),
    [resolved],
  );

  const similarProfiles = useMemo(() => {
    const results: { name: string; base: string }[] = [];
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
        results.push({ name: card?.name ?? base, base });
      }
      break;
    }
    return results;
  }, [url, centroids, allCards]);

  const hostSections: HostSection[] = [
    ...extraTabs.map((t) => ({ id: t.id, title: t.label, body: t.render(tabCtx) })),
    ...(similarProfiles.length > 0
      ? [
          {
            id: "similar",
            title: "Similar researchers",
            body: (
              <ul className="similar-people">
                {similarProfiles.map((sp) => (
                  <li key={sp.base}>
                    <Link to={buildPath({ page: "profile", url: sp.base })}>{sp.name}</Link>
                  </li>
                ))}
              </ul>
            ),
          },
        ]
      : []),
  ];
  const sections = detail
    ? articleSections(detail, hostSections, papers, shownWhenEmpty(editing?.sectionHook))
    : [];
  // Scroll to the section the URL named on arrival, once per profile. A part
  // the host adds (editing) can arrive after the article, so a miss tries
  // again when the host's hold changes. The hash is read only on arrival: a
  // click in the contents changes it later, and has scrolled already.
  const arrival = useRef<{ key: string; id: string | null } | null>(null);
  const sectionHook = editing?.sectionHook;
  useEffect(() => {
    if (!detail || loading) return;
    const key = `${url}#${section ?? ""}`;
    if (arrival.current?.key !== key) {
      const asked = decodeURIComponent(window.location.hash.slice(1)) || section;
      arrival.current = { key, id: asked ? (OLD_IDS[asked] ?? asked) : null };
    }
    const { id } = arrival.current;
    const target = id && document.getElementById(id);
    if (!target) return;
    arrival.current.id = null;
    target.scrollIntoView?.({ block: "start" });
  }, [detail, loading, section, url, sectionHook]);

  const address = url ? documentUrl(url) : ref;

  return (
    <div>
      <Contents items={sections.map((s) => ({ id: s.id, title: s.title, parts: s.subsections }))} />
      {lead}
      {loading && <Loading>Loading profile...</Loading>}
      {error && <p className="text-danger">{error}</p>}
      {detail && !loading && (
        <ProfileArticle
          detail={detail}
          papers={papers}
          loadSummary={loadSummary}
          fullTextHref={fullTextHref}
          actions={
            <>
              {slots.profileActions?.(tabCtx)}
              <UseWithAiButton ctx={tabCtx} />
            </>
          }
          badges={slots.profileBadges?.(tabCtx)}
          hostSections={hostSections}
          sectionHook={editing?.sectionHook}
          aboutRows={[
            {
              label: "Data file",
              value: (
                <Copyable value={address} title="Copy the data file's address, for apps and AI tools">
                  {address}
                </Copyable>
              ),
            },
            {
              label: "Files",
              value: (
                <Link to={buildPath({ page: "profileData", url: url || ref })}>
                  The files and embeddings behind this profile
                </Link>
              ),
            },
            ...(editing?.aboutRows ?? []),
          ]}
        />
      )}
    </div>
  );
}

/**
 * "Use with your AI" under the profile's links: opens the prompt below in a
 * dialog. The native <dialog> moves focus in and back to the button on close,
 * closes on Escape, and makes the page behind it inert; a click on the
 * backdrop closes it too. The dialog sits at the end of the body, out of the
 * article, so the article's styles for its buttons and links stay off it.
 */
export function UseWithAiButton({ ctx }: { ctx: ProfileTabContext }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const close = () => ref.current?.close();
  return (
    <>
      <button
        type="button"
        className="btn"
        aria-haspopup="dialog"
        onClick={() => ref.current?.showModal()}
      >
        Use with your AI
      </button>
      {createPortal(
        <dialog
          ref={ref}
          className="help-dialog ai-dialog"
          aria-labelledby={titleId}
          onClick={(e) => {
            // The dialog box fills the element; a click outside it lands on the backdrop.
            if (e.target === ref.current) close();
          }}
        >
          <div className="help-dialog__body">
            <UseWithAi ctx={ctx} titleId={titleId} />
            <div className="help-dialog__footer">
              <button type="button" className="btn" onClick={close}>
                Close
              </button>
            </div>
          </div>
        </dialog>,
        document.body,
      )}
    </>
  );
}

/**
 * What the "Use with your AI" dialog holds: the Skills page's "Talk to a
 * profile" prompt, filled in with this profile and ready to paste into any AI
 * assistant, then whatever the host adds through the `aiExtra` slot.
 */
function UseWithAi({ ctx, titleId }: { ctx: ProfileTabContext; titleId: string }) {
  const slots = useShellSlots();
  const prompt = talkToProfilePrompt(ctx.url);
  return (
    <>
      <h3 id={titleId} className="help-dialog__title">
        Use with your AI
      </h3>
      <p>
        Paste this into Claude, ChatGPT or any AI assistant that can read web
        pages. It will answer your questions as this researcher, citing their
        papers.
      </p>
      <div className="skills-prompt-row">
        <pre className="skills-prompt-box">{prompt}</pre>
        <CopyButton text={prompt} />
      </div>
      {slots.aiExtra?.(ctx)}
    </>
  );
}
