import type { ReactNode } from "react";
import type { ProfileMetadataPayload } from "../types";
import { profileFields } from "./fields";
import styles from "./article.module.css";

type LinkKind = "orcid" | "scholar" | "email" | "web";

interface ProfileLink {
  label: string;
  href: string;
  kind: LinkKind;
  title?: string;
}

/** Names for the hosts people most often link, else the bare host. */
const HOST_NAMES: Record<string, string> = {
  "orcid.org": "ORCID",
  "scholar.google.com": "Google Scholar",
  "openalex.org": "OpenAlex",
  "github.com": "GitHub",
  "linkedin.com": "LinkedIn",
  "x.com": "X",
  "twitter.com": "X",
  "bsky.app": "Bluesky",
  "researchgate.net": "ResearchGate",
};

function hostLabel(href: string): string | null {
  try {
    const host = new URL(href).host.replace(/^www\./, "");
    return HOST_NAMES[host] ?? host;
  } catch {
    return null;
  }
}

/**
 * The profile's links, ORCID first, each once, then the email. The browser
 * reads the profile document itself, where OpenAlex rides in `identifier`
 * rather than `openalex_id`, so both are read.
 */
export function profileLinks(metadata: ProfileMetadataPayload): ProfileLink[] {
  const m = profileFields(metadata);
  const out: ProfileLink[] = [];
  const add = (label: string | null, href: string | null | undefined, kind: LinkKind, title?: string) => {
    if (!label || !href || out.some((l) => l.href === href || l.label === label)) return;
    out.push({ label, href, kind, title });
  };
  // `rid` is the identity on the wire, and it is an ORCID exactly when it
  // does not carry the `local:` prefix.
  const orcid = m.rid && !m.rid.startsWith("local:") ? m.rid : null;
  if (orcid) add("ORCID", orcid.startsWith("http") ? orcid : `https://orcid.org/${orcid}`, "orcid", orcid);
  for (const href of m.same_as ?? []) {
    if (hostLabel(href) === "Google Scholar") add("Google Scholar", href, "scholar");
  }
  add("Google Scholar", m.scholar_url, "scholar");
  const identifiers = Array.isArray(m.identifier) ? (m.identifier as Record<string, unknown>[]) : [];
  const openalex =
    m.openalex_id ??
    (identifiers.find((i) => i?.propertyID === "openalex")?.value as string | undefined);
  if (openalex) add("OpenAlex", openalex.startsWith("http") ? openalex : `https://openalex.org/${openalex}`, "web");
  for (const href of m.same_as ?? []) add(hostLabel(href), href, "web");
  const email = typeof m.email === "string" && m.email.includes("@") ? m.email : null;
  if (email) add("Email", `mailto:${email}`, "email", email);
  return out;
}

function LinkIcon({ kind }: { kind: LinkKind }) {
  const common = {
    className: styles.icon,
    viewBox: "0 0 24 24",
    "aria-hidden": true,
    focusable: false,
  } as const;
  switch (kind) {
    case "orcid":
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="11" fill="#a6ce39" />
          <text x="12" y="16" textAnchor="middle" fontSize="11" fontWeight="700" fill="#fff" fontFamily="sans-serif">
            iD
          </text>
        </svg>
      );
    case "scholar":
      return (
        <svg {...common} fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinejoin="round">
          <path d="M2 9.5 12 4l10 5.5L12 15 2 9.5Z" />
          <path d="M6 11.7V16c0 1.4 2.7 3 6 3s6-1.6 6-3v-4.3" />
        </svg>
      );
    case "email":
      return (
        <svg {...common} fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinejoin="round">
          <rect x="3" y="5" width="18" height="14" rx="2" />
          <path d="m3.5 6.5 8.5 6.5 8.5-6.5" />
        </svg>
      );
    default:
      return (
        <svg {...common} fill="none" stroke="currentColor" strokeWidth="1.75">
          <circle cx="12" cy="12" r="9" />
          <path d="M3 12h18M12 3c2.5 2.6 3.7 5.6 3.7 9s-1.2 6.4-3.7 9c-2.5-2.6-3.7-5.6-3.7-9S9.5 5.6 12 3Z" />
        </svg>
      );
  }
}

/**
 * Who the profile is about: the name, the current role and where, the
 * field, the host's badges, the profile's links, and under them the host's
 * actions.
 * Presentational only.
 */
export function ProfileHeader({
  metadata,
  actions,
  badges,
  edit,
}: {
  metadata: ProfileMetadataPayload;
  actions?: ReactNode;
  /** Under the role and field, above the links: the host's badges (the collections it is in). */
  badges?: ReactNode;
  /** At the right end of the name's line, for example an Edit button. */
  edit?: ReactNode;
}) {
  const { job_title: title, affiliation } = profileFields(metadata);
  const role = title && affiliation ? `${title} at ${affiliation}` : (title ?? affiliation ?? "");
  const links = profileLinks(metadata);
  return (
    <header className={styles.hero}>
      {edit ? (
        <div className={styles.head}>
          <h1 className={styles.name}>{metadata.name}</h1>
          <div className={styles.headAction}>{edit}</div>
        </div>
      ) : (
        <h1 className={styles.name}>{metadata.name}</h1>
      )}
      {role && <p className={styles.role}>{role}</p>}
      {metadata.field && <p className={styles.field}>{metadata.field}</p>}
      {badges && <div className={styles.badges}>{badges}</div>}
      {links.length > 0 && (
        <ul className={styles.links}>
          {links.map((l) => (
            <li key={l.href}>
              <a
                href={l.href}
                title={l.title}
                {...(l.kind === "email" ? {} : { target: "_blank", rel: "noreferrer" })}
              >
                <LinkIcon kind={l.kind} />
                {l.label}
              </a>
            </li>
          ))}
        </ul>
      )}
      {actions && <div className={styles.actions}>{actions}</div>}
    </header>
  );
}
