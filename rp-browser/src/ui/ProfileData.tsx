/**
 * /p/data?u=<profile>: the files and embeddings behind a profile, the raw
 * data a developer or curator checks and a reader never needs. Linked from the
 * profile's About this profile table, so the article stays prose.
 */
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { loadManifest, profileFiles, type ProfileFile } from "../model/manifest";
import { getProfileEmbeddings, type ProfileEmbeddings } from "../model/dataLayer";
import { buildPath } from "../router";
import { EmbeddingsPanel } from "./EmbeddingsPanel";
import { FilesPanel } from "./FilesPanel";
import { Loading } from "./Loading";

export function ProfileData() {
  const [params] = useSearchParams();
  const url = params.get("u") ?? "";
  const [name, setName] = useState<string | null>(null);
  const [files, setFiles] = useState<ProfileFile[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [emb, setEmb] = useState<ProfileEmbeddings | null>(null);
  const [embLoading, setEmbLoading] = useState(true);
  const [embError, setEmbError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setFiles(null);
    setError(null);
    setEmb(null);
    setEmbLoading(true);
    setEmbError(null);
    if (!url) {
      setError("No profile named.");
      return;
    }
    (async () => {
      try {
        const resolved = await loadManifest(url);
        if (cancelled) return;
        setName(typeof resolved.manifest.name === "string" ? resolved.manifest.name : null);
        setFiles(profileFiles(resolved));
        try {
          const e = await getProfileEmbeddings(resolved);
          if (!cancelled) setEmb(e);
        } catch (e) {
          if (!cancelled) setEmbError(String(e));
        } finally {
          if (!cancelled) setEmbLoading(false);
        }
      } catch (e) {
        if (!cancelled) setError(String(e));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [url]);

  return (
    <div className="page">
      {url && (
        <Link className="back-link" to={buildPath({ page: "profile", url })}>
          {name ? `Back to ${name}` : "Back to the profile"}
        </Link>
      )}
      <h1 className="page-title">Files and embeddings</h1>
      {error && <p className="text-danger">{error}</p>}
      {!error && !files && <Loading />}
      {files && (
        <>
          <section className="section">
            <h2 className="section__title">Files</h2>
            <FilesPanel files={files} />
            <p className="profile-format-check">
              <span className="text-subtle text-sm">
                Check that these files follow the researcher profile format. It changes nothing.
              </span>
              <Link className="btn" to={buildPath({ page: "validate", url })}>
                Check the format
              </Link>
            </p>
          </section>
          <section className="section">
            <h2 className="section__title">Embeddings</h2>
            <EmbeddingsPanel loading={embLoading} error={embError} data={emb} />
          </section>
        </>
      )}
    </div>
  );
}
