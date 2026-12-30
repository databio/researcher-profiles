/**
 * The first-run screen: what this is, a box to load a profile or profile list
 * by URL, and a sample to try. Browse shows it while nothing is loaded, unless
 * the host gives its own `emptyScreen`.
 */
import { useState } from "react";
import { Link } from "react-router";
import { useStore, persistSources } from "../store";
import { buildPath } from "../router";

const REPO_URL = "https://github.com/databio/researcher-profiles";
const EXAMPLE_URL =
  "https://profiles.example.org/api/v1/profiles/doe-jane/profile.jsonld";

export function Welcome() {
  const [url, setUrl] = useState("");

  function add(value: string) {
    const v = value.trim();
    if (!v) return;
    useStore.addSource(v);
    persistSources();
    setUrl("");
  }

  return (
    <div className="inv-hero">
      <h1 className="inv-hero__title">Researcher Profile Browser</h1>
      <p className="inv-hero__lede">
        Read <em>published researcher profiles</em> (a researcher&rsquo;s
        expertise, papers, and AI-generated summaries) straight from their public
        URL. Everything runs in your browser; there is no server and no account.
      </p>

      <div className="input-row">
        <input
          className="input input-row__field"
          type="url"
          placeholder="Paste a profile URL (…/profile.jsonld) or a profile-list URL"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && add(url)}
        />
        <button className="btn btn--primary" onClick={() => add(url)}>
          Load
        </button>
      </div>

      <p className="inv-hero__hint">
        Don&rsquo;t have one handy? Try the example:{" "}
        <button className="btn--link" onClick={() => add(EXAMPLE_URL)}>
          load a sample profile
        </button>
        .
      </p>

      <div className="inv-hero__links">
        <Link to={buildPath({ page: "about" })}>What is a researcher profile?</Link>
        <span className="inv-hero__dot">·</span>
        <a href={REPO_URL} target="_blank" rel="noopener noreferrer">
          Source on GitHub ↗
        </a>
      </div>
    </div>
  );
}
