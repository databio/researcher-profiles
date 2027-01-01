import type { ProfileMetadataPayload } from "../types";
import { PROVENANCE_LABELS } from "./provenance";
import styles from "./viewer.module.css";

// The wire contract types `training` / `career` as untyped dicts (list[dict]).
// These loose shapes describe the keys the on-disk profile.jsonld conventionally
// uses; unknown keys are ignored by the renderer.
interface TrainingEntry {
  kind?: string;
  degree?: string;
  institution?: string;
  year_start?: number;
  year_end?: number;
  advisor?: string;
}
interface CareerEntry {
  role?: string;
  institution?: string;
  start_year?: number;
  end_year?: number;
}

/** "2016-2022", "2024-present", a bare year, or null when nothing is known. */
function spanLabel(start?: number | null, end?: number | null, held = false): string | null {
  if (start && end) return start === end ? String(end) : `${start}-${end}`;
  if (start) return held ? `${start}-present` : String(start);
  if (end) return String(end);
  return null;
}

/**
 * Training and career histories plus the expertise tag cloud. Presentational
 * only; renders nothing when all sections are empty. Pass `title={null}` when
 * the host gives the panel a heading of its own.
 */
export function MetadataPanel({
  metadata,
  title = "Background",
}: {
  metadata: ProfileMetadataPayload;
  title?: string | null;
}) {
  const training = (metadata.training ?? []) as TrainingEntry[];
  const career = (metadata.career ?? []) as CareerEntry[];
  const expertise = metadata.expertise ?? [];
  const provenance = metadata.provenance ?? null;
  const license = metadata.license ?? null;

  if (!training.length && !career.length && !expertise.length && !provenance)
    return null;

  return (
    <section className={styles.section}>
      {title !== null && <h2 className={styles.sectionTitle}>{title}</h2>}
      {(provenance || license) && (
        <div className={styles.headerMeta}>
          {provenance && (
            <span className={styles.badge} title={PROVENANCE_LABELS[provenance] ?? provenance}>
              {provenance.replace(/_/g, " ")}
            </span>
          )}
          {license && (
            <a
              className={styles.link}
              href={license}
              target="_blank"
              rel="noreferrer"
            >
              licence
            </a>
          )}
        </div>
      )}
      <div className={styles.metaGrid}>
        {training.length > 0 && (
          <div>
            <h3 className={styles.sectionTitle}>Training</h3>
            <ul className={styles.metaList}>
              {training.map((t, i) => (
                <li key={i} className={styles.metaItem}>
                  <span className={styles.metaPrimary}>
                    {[t.degree, t.institution].filter(Boolean).join(", ")}
                  </span>
                  <span className={styles.metaSecondary}>
                    {[spanLabel(t.year_start, t.year_end), t.advisor && `advisor: ${t.advisor}`]
                      .filter(Boolean)
                      .join(" · ")}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {career.length > 0 && (
          <div>
            <h3 className={styles.sectionTitle}>Career</h3>
            <ul className={styles.metaList}>
              {career.map((c, i) => (
                <li key={i} className={styles.metaItem}>
                  <span className={styles.metaPrimary}>
                    {[c.role, c.institution].filter(Boolean).join(", ")}
                  </span>
                  {spanLabel(c.start_year, c.end_year, true) && (
                    <span className={styles.metaSecondary}>
                      {spanLabel(c.start_year, c.end_year, true)}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
      {expertise.length > 0 && (
        <div>
          <h3 className={styles.sectionTitle}>Expertise</h3>
          <div className={styles.tags}>
            {expertise.map((e, i) => (
              <span key={i} className={styles.tag}>
                {e}
              </span>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
