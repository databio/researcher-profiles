/**
 * A profile as one page about a person, read top to bottom: who they are
 * (the header), an overview, their career, what they know and how they work,
 * what they want to work on, their papers, the people they work with, and
 * last the facts about the profile itself. Each section is an h2 and its
 * parts h3; a section the profile has nothing for is left out. The writing's
 * citekeys become author-year citations that link to the paper in the list.
 * Presentational only: the host fetches the data and may add actions,
 * sections and rows of its own.
 */
import { useMemo, type ReactNode } from "react";
import type { PaperEntry, ProfileDetail, ResearchInterest } from "../types";
import { citeLookup, type CiteLookup } from "./citations";
import { Markdown } from "./Markdown";
import { markdownSubsections, type Subsection } from "./subsections";
import { PapersList } from "./PapersList";
import type { FullTextHref, LoadSummary } from "./PaperRow";
import { ProfileHeader } from "./ProfileHeader";
import { conceptKey, conceptText, groupInterests, vocabularyOf, type InterestBand } from "./interests";
import { profileFields } from "./fields";
import { PROVENANCE_LABELS, licenseLabel } from "./provenance";
import styles from "./article.module.css";

/** One section of the article: its anchor id and heading. */
export interface ArticleSection {
  id: string;
  title: string;
  /** The parts its writing is divided into, for a table of contents. */
  subsections?: Subsection[];
}

/** A section a host adds, after the profile's own and before About this profile. */
export interface HostSection extends ArticleSection {
  body: ReactNode;
}

/**
 * A host's hold on one section (or `header`): what sits at the right end of
 * its heading, what replaces its body, what it shows while empty, and what
 * goes above and below the body. A section with an `empty` shows even when
 * the profile has nothing for it. The header takes `action` and `body` only.
 */
export interface SectionHook {
  /** At the right end of the heading, for example an Edit button. */
  action?: ReactNode;
  /** In place of the section's body, for example its editor. */
  body?: ReactNode;
  /** In place of the body while the profile has nothing for it. */
  empty?: ReactNode;
  /** Above the body, for example a status line. */
  before?: ReactNode;
  /** Below the body, for example a related form. */
  after?: ReactNode;
}

/** One row of the About this profile table. */
export interface AboutRow {
  label: string;
  value: ReactNode;
}

type Meta = ProfileDetail["metadata"] & Record<string, unknown>;
type Entry = Record<string, unknown>;

const strings = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === "string" && x.trim() !== "") : [];

const entries = (v: unknown): Entry[] =>
  Array.isArray(v) ? v.filter((x): x is Entry => !!x && typeof x === "object") : [];

const text = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v : null);

/** A name from a string or from an object that carries one. */
const nameOf = (v: unknown): string | null =>
  text(v) ?? (v && typeof v === "object" ? text((v as Entry).name) ?? text((v as Entry).label) : null);

/** The same words once, whatever their case, keeping the first spelling. */
function unique(items: string[]): string[] {
  const seen = new Set<string>();
  return items.filter((s) => {
    const k = s.trim().toLowerCase();
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
}

/** "2010 – 2015", "2010 – present", a bare year, or null. */
function span(start: unknown, end: unknown, held: boolean): string | null {
  const a = typeof start === "number" ? start : null;
  const b = typeof end === "number" ? end : null;
  if (a && b) return a === b ? String(b) : `${a} – ${b}`;
  if (a) return held ? `${a} – present` : String(a);
  if (b) return String(b);
  return null;
}

function clinicalOf(m: Meta) {
  return {
    areas: entries(m.therapeutic_areas).map(nameOf).filter((n): n is string => !!n),
    regulatory: strings(m.regulatory_experience),
    site: Object.entries((m.site_capabilities as Entry | null) ?? {}).filter(
      ([, v]) => v !== null && v !== "" && !(Array.isArray(v) && !v.length),
    ),
  };
}

const peopleOf = (m: Meta): string[] =>
  unique((Array.isArray(m.collaborators) ? m.collaborators : []).map(nameOf).filter((n): n is string => !!n));

/** Interest bands as a reader would say them. Neutral says nothing to a reader. */
const BAND_TITLE: Record<InterestBand, string | null> = {
  core: "Main interests",
  interested: "Also interested in",
  neutral: null,
  lower: "Less interested in",
  never: "Not interested in",
  unrated: "Suggested from papers",
};

function interestGroups(m: Meta) {
  return groupInterests(m.research_interests ?? []).filter((g) => BAND_TITLE[g.band]);
}

/** Whether the profile has anything for a section of its own. */
function has(id: string, detail: ProfileDetail, papers: PaperEntry[]): boolean {
  const m = profileFields(detail.metadata) as Meta;
  switch (id) {
    case "overview":
      return !!text(m.summary) || strings(m.subfields).length > 0;
    case "experience":
      return entries(m.career).length > 0 || entries(m.training).length > 0;
    case "expertise":
      return !!detail.expertise?.trim() || strings(m.expertise).length > 0;
    case "identity":
      return !!detail.soul?.trim();
    case "interests":
      return (
        interestGroups(m).length > 0 ||
        strings(m.interests).length > 0 ||
        strings(m.not_interests).length > 0 ||
        !!detail.withheld?.includes("research_interests")
      );
    case "publications":
      return papers.length > 0 || entries(m.research_outputs).length > 0;
    case "collaborators":
      return peopleOf(m).length > 0;
    case "clinical": {
      const c = clinicalOf(m);
      return c.areas.length > 0 || c.regulatory.length > 0 || c.site.length > 0;
    }
    default:
      return true;
  }
}

const OWN_SECTIONS: ArticleSection[] = [
  { id: "overview", title: "Overview" },
  { id: "experience", title: "Experience" },
  { id: "expertise", title: "Expertise" },
  { id: "identity", title: "Research identity" },
  { id: "interests", title: "Interests" },
  { id: "publications", title: "Publications" },
  { id: "collaborators", title: "Collaborators" },
  { id: "clinical", title: "Clinical" },
];

/** The profile's own section ids, in page order. */
const OWN_SECTION_IDS: string[] = OWN_SECTIONS.map((s) => s.id);

/** The own sections a host shows even while empty: those it gives an empty state or a body. */
export function shownWhenEmpty(sectionHook?: (id: string) => SectionHook | null): string[] {
  if (!sectionHook) return [];
  return OWN_SECTION_IDS.filter((id) => {
    const h = sectionHook(id);
    return !!h && (h.empty != null || h.body != null);
  });
}

/**
 * The article's sections in page order, for a table of contents: the
 * profile's own that have something in them (or that `alsoEmpty` names),
 * then the host's, then About this profile.
 */
export function articleSections(
  detail: ProfileDetail,
  host: ArticleSection[] = [],
  papers: PaperEntry[] = [],
  alsoEmpty: string[] = [],
): ArticleSection[] {
  const parts: Record<string, Subsection[]> = {
    expertise: markdownSubsections(detail.expertise, "expertise"),
    identity: markdownSubsections(detail.soul, "identity"),
  };
  return [
    ...OWN_SECTIONS.filter((s) => alsoEmpty.includes(s.id) || has(s.id, detail, papers)).map((s) =>
      parts[s.id]?.length ? { ...s, subsections: parts[s.id] } : s,
    ),
    ...host.map(({ id, title }) => ({ id, title })),
    { id: "about", title: "About this profile" },
  ];
}

function List({ items }: { items: ReactNode[] }) {
  return (
    <ul className={styles.list}>
      {items.map((item, i) => (
        <li key={i}>{item}</li>
      ))}
    </ul>
  );
}

function Tags({ items }: { items: ReactNode[] }) {
  return (
    <ul className={styles.tags}>
      {items.map((item, i) => (
        <li key={i}>{item}</li>
      ))}
    </ul>
  );
}

function InterestTag({ e }: { e: ResearchInterest }) {
  const label = conceptText(e.concept);
  const id = e.concept["@id"];
  return vocabularyOf(e.concept) && id ? (
    <a className={styles.tag} href={id} target="_blank" rel="noreferrer">
      {label}
    </a>
  ) : (
    <span className={styles.tag}>{label}</span>
  );
}

/** A career or training entry on the timeline. */
function Timeline({ items }: { items: { title: string; where: string | null; when: string | null; now: boolean }[] }) {
  return (
    <ol className={styles.timeline}>
      {items.map((it, i) => (
        <li key={i} className={it.now ? `${styles.event} ${styles.eventNow}` : styles.event}>
          <div className={styles.eventHead}>
            <p className={styles.eventTitle}>{it.title}</p>
            {it.when && <p className={styles.eventWhen}>{it.when}</p>}
          </div>
          {it.where && <p className={styles.eventWhere}>{it.where}</p>}
        </li>
      ))}
    </ol>
  );
}

const year = (v: unknown): number => (typeof v === "number" ? v : -1);

export interface ProfileArticleProps {
  detail: ProfileDetail;
  papers?: PaperEntry[];
  loadSummary?: LoadSummary;
  fullTextHref?: FullTextHref;
  /** Beside the name: the host's actions (follow, share). */
  actions?: ReactNode;
  /** Above the profile's links: the host's badges (the collections it is in). */
  badges?: ReactNode;
  /** Sections a host adds before About this profile. */
  hostSections?: HostSection[];
  /** Rows a host adds to About this profile. */
  aboutRows?: AboutRow[];
  /** Under the About this profile table. */
  footer?: ReactNode;
  /** The host's hold on each section by id, and on the header as `header`. */
  sectionHook?: (id: string) => SectionHook | null;
}

export function ProfileArticle({
  detail,
  papers = [],
  loadSummary,
  fullTextHref,
  actions,
  badges,
  hostSections = [],
  aboutRows = [],
  footer,
  sectionHook,
}: ProfileArticleProps) {
  const m = profileFields(detail.metadata) as Meta;
  const hooks = new Map<string, SectionHook>();
  for (const id of ["header", ...OWN_SECTION_IDS]) {
    const h = sectionHook?.(id);
    if (h) hooks.set(id, h);
  }
  const alsoEmpty = shownWhenEmpty(sectionHook);
  const sections = articleSections(detail, hostSections, papers, alsoEmpty);
  const cite: CiteLookup = useMemo(() => citeLookup(papers), [papers]);

  function body(id: string): ReactNode {
    switch (id) {
      case "overview": {
        const summary = text(m.summary);
        const areas = unique(strings(m.subfields));
        return (
          <>
            {summary && <p className={styles.lead}>{summary}</p>}
            {areas.length > 0 && <Tags items={areas.map((a) => <span className={styles.tag}>{a}</span>)} />}
          </>
        );
      }
      case "experience": {
        const career = [...entries(m.career)].sort(
          (a, b) => year(b.end_year ?? 9999) - year(a.end_year ?? 9999) || year(b.start_year) - year(a.start_year),
        );
        const training = [...entries(m.training)].sort((a, b) => year(b.year_end) - year(a.year_end));
        return (
          <>
            {career.length > 0 && (
              <Timeline
                items={career.map((c) => ({
                  title: text(c.role) ?? text(c.institution) ?? "Position",
                  where: text(c.role) ? text(c.institution) : null,
                  when: span(c.start_year, c.end_year, true),
                  now: c.start_year != null && c.end_year == null,
                }))}
              />
            )}
            {training.length > 0 && (
              <>
                {career.length > 0 && <h3 className={styles.h3}>Education</h3>}
                <Timeline
                  items={training.map((t) => {
                    const advisor = text(t.advisor);
                    const field = text(t.field);
                    const degree = text(t.degree);
                    return {
                      title: [degree, field].filter(Boolean).join(", ") || text(t.institution) || "Training",
                      where:
                        [degree || field ? text(t.institution) : null, advisor && `with ${advisor}`]
                          .filter(Boolean)
                          .join(", ") || null,
                      when: span(t.year_start, t.year_end, false),
                      now: false,
                    };
                  })}
                />
              </>
            )}
          </>
        );
      }
      case "expertise": {
        const narrative = detail.expertise?.trim();
        const topics = unique(strings(m.expertise));
        return (
          <>
            {topics.length > 0 && <List items={topics} />}
            {narrative && (
              <div>
                <Markdown source={narrative} dropTitle headingOffset={1} cite={cite} className={styles.prose} headingIds="expertise" />
              </div>
            )}
          </>
        );
      }
      case "identity":
        return (
          <Markdown source={detail.soul} dropTitle headingOffset={1} cite={cite} className={styles.prose} headingIds="identity" />
        );
      case "interests": {
        const groups = interestGroups(m);
        // The typed interests carry the plain lists' concepts too; those show
        // only on a profile that has no typed ones.
        const plain = groups.length ? [] : unique(strings(m.interests));
        const notOf = groups.length ? [] : unique(strings(m.not_interests));
        if (!groups.length && !plain.length && !notOf.length) {
          return <p className={styles.empty}>Interests are private on this profile.</p>;
        }
        return (
          <>
            {plain.length > 0 && <Tags items={plain.map((s) => <span className={styles.tag}>{s}</span>)} />}
            {groups.map((g) => (
              <div key={g.band}>
                {(groups.length > 1 || g.band === "unrated") && <h3 className={styles.h3}>{BAND_TITLE[g.band]}</h3>}
                <Tags items={g.entries.map((e) => <InterestTag key={conceptKey(e.concept)} e={e} />)} />
              </div>
            ))}
            {notOf.length > 0 && (
              <>
                <h3 className={styles.h3}>Not interested in</h3>
                <Tags items={notOf.map((s) => <span className={styles.tag}>{s}</span>)} />
              </>
            )}
          </>
        );
      }
      case "publications": {
        const outputs = entries(m.research_outputs);
        return (
          <>
            {papers.length > 0 && (
              <PapersList papers={papers} loadSummary={loadSummary} fullTextHref={fullTextHref} title={null} />
            )}
            {outputs.length > 0 && (
              <>
                <h3 className={styles.h3}>Software and data</h3>
                <List
                  items={outputs.map((o) => {
                    const name = nameOf(o) ?? "Untitled";
                    const url = text(o.url);
                    return (
                      <>
                        {url ? (
                          <a href={url} target="_blank" rel="noreferrer">
                            {name}
                          </a>
                        ) : (
                          name
                        )}
                        {text(o.type) && <span className={styles.muted}>, {String(o.type)}</span>}
                      </>
                    );
                  })}
                />
              </>
            )}
          </>
        );
      }
      case "collaborators":
        return (
          <ul className={styles.people}>
            {peopleOf(m).map((name) => (
              <li key={name}>
                {name}
              </li>
            ))}
          </ul>
        );
      case "clinical": {
        const { areas, regulatory, site } = clinicalOf(m);
        return (
          <>
            {areas.length > 0 && (
              <>
                <h3 className={styles.h3}>Therapeutic areas</h3>
                <Tags items={areas.map((a) => <span className={styles.tag}>{a}</span>)} />
              </>
            )}
            {regulatory.length > 0 && (
              <>
                <h3 className={styles.h3}>Regulatory experience</h3>
                <List items={regulatory} />
              </>
            )}
            {site.length > 0 && (
              <>
                <h3 className={styles.h3}>Site capabilities</h3>
                <Facts
                  rows={site.map(([k, v]) => ({
                    label: k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()),
                    value: Array.isArray(v)
                      ? v.map(String).join(", ")
                      : typeof v === "boolean"
                        ? v
                          ? "Yes"
                          : "No"
                        : String(v),
                  }))}
                />
              </>
            )}
          </>
        );
      }
      case "about": {
        const rows: AboutRow[] = [];
        const provenance = text(m.provenance);
        if (provenance) rows.push({ label: "Source", value: PROVENANCE_LABELS[provenance] ?? provenance });
        const license = text(m.license);
        if (license)
          rows.push({
            label: "License",
            value: license.startsWith("http") ? (
              <a href={license} target="_blank" rel="noreferrer">
                {licenseLabel(license)}
              </a>
            ) : (
              license
            ),
          });
        const updated = text(m.date_modified);
        if (updated) {
          const d = new Date(updated);
          rows.push({
            label: "Updated",
            value: Number.isNaN(d.getTime())
              ? updated
              : d.toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" }),
          });
        }
        rows.push(...aboutRows);
        return (
          <>
            {rows.length > 0 && <Facts rows={rows} />}
            {footer && <div className={styles.footer}>{footer}</div>}
          </>
        );
      }
      default:
        return hostSections.find((s) => s.id === id)?.body ?? null;
    }
  }

  // A header body replaces the whole header, name line included, so its
  // action moves beside the body.
  function header() {
    const hook = hooks.get("header");
    if (!hook?.body)
      return <ProfileHeader metadata={detail.metadata} actions={actions} badges={badges} edit={hook?.action} />;
    if (!hook.action) return hook.body;
    return (
      <div className={styles.headerBody}>
        <div className={styles.headerBodyMain}>{hook.body}</div>
        <div className={styles.headAction}>{hook.action}</div>
      </div>
    );
  }

  return (
    <article className={styles.article}>
      {header()}
      {sections.map((s) => {
        const hook = hooks.get(s.id);
        const title = (
          <h2 className={styles.h2}>
            {s.title}
            {s.id === "publications" && papers.length > 0 && <span className={styles.count}>{papers.length}</span>}
          </h2>
        );
        return (
          <section key={s.id} id={s.id} className={styles.section}>
            {hook?.action ? (
              <div className={styles.head}>
                {title}
                <div className={styles.headAction}>{hook.action}</div>
              </div>
            ) : (
              title
            )}
            {hook?.before}
            {hook?.body ?? (has(s.id, detail, papers) ? body(s.id) : hook?.empty)}
            {hook?.after}
          </section>
        );
      })}
    </article>
  );
}

/** Label and value rows: the one place the article shows facts as a table. */
function Facts({ rows }: { rows: AboutRow[] }) {
  return (
    <table className={styles.facts}>
      <tbody>
        {rows.map((r) => (
          <tr key={r.label}>
            <th scope="row">{r.label}</th>
            <td>{r.value}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
