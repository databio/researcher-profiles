# Changelog

All notable changes to the packages in this repository are documented here.
Each part is versioned on its own; see `docs-dev/releasing.md`. Changes to the
specification are tracked in `docs/rp-spec/CHANGELOG.md`.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the parts follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### rp-sdk

- Embeddings go through one vendored client (`researcher_profiles/_vendor/embedclient`). `TEIBackend` and `FastEmbedBackend` are thin adapters over it. The default spec is `fastembed:all-MiniLM-L6-v2`; an `st:` spec still reads as the same space but builds the fastembed backend.
- Removed: `SentenceTransformerBackend`, `OpenAIBackend`, `VoyageBackend`, `TEIServerInfo`, the `[st]`, `[openai]` and `[voyage]` extras, `RESEARCHER_PROFILES_EMBEDDING_DEVICE`, and a `tei` spec's `batch_size`. The `RESEARCHER_PROFILES_EMBEDDING_DENSE_URL`, `_API_KEY` and `_TIMEOUT` variables are renamed `EMBEDDING_URL` (service root) or `EMBEDDING_DENSE_URL` (one model's full base), `EMBEDDING_API_KEY`, `EMBEDDING_TIMEOUT` and `EMBEDDING_QUERY_TIMEOUT`; the old names stop the process at start.
- An upload to a SQL store (`put`, so `commit_directory` and `import_directory`) now runs the store's write hooks, with kind `import`. A pre-commit hook that raises refuses the upload, and post-commit hooks fire after it.
- `create_bundle` takes `papers` and `grants` and saves them in its one write unit.
- `ArtifactStorage.delete_artifact` deletes one file from a profile. Breaking for a custom `ArtifactStorage` subclass, which must now define it.
- Fixed: writing an artifact to a SQL store now records its `sha256` and `size_bytes`, so a changed file no longer looks unchanged.
- New `researcher_profiles.work_keys.work_ids`: a paper record's DOI, OpenAlex id and PMID in one spelling. `add_seed_papers` uses it, so it now also matches on PMID.
- `GET /collection/topics.json` serves the static site's topics index over the caller's cards: each OpenAlex topic among a profile's research interests, with the profiles that claim it. A profile whose interests the caller may not read is in no topic. New `service.collection_topics` and `service.profile_topic_labels`.
- A push plan names `retagged` manifest entries (ones the server lacks or records differently) and says `changes_nothing` when the server already holds every file and entry the push sends, so a caller can skip an upload after a dry run.
- Importing `researcher_profiles.api` no longer builds the environment-driven app (or logs its OPEN MODE warning); `uvicorn researcher_profiles.api.app:app` builds it on first access.
- The SQL store keeps list columns so listings never read a document; backfill once with `rp db rebuild-list-columns`.
- List rows and single reads carry a per-caller `etag`; a matching `If-None-Match` answers 304 before the record loads.
- `/health` is replaced by `/livez` (touches nothing; for container checks) and `/readyz` (503 when degraded).
- Importing the OpenAlex client no longer quiets `httpx`.
- `/match` and `/match/reviewers` drop profiles the caller may not see before the `prefilter` and `k` cuts (`rank(allowed=...)`), so a caller who sees few profiles still gets a full ranking. `/match/reviewers` now also filters evidence to the caller's tier.
- `/match` takes `rids` (at most 500) to rank only those people, and reports `rids_applied`.
- `/collection.json` links the stored centroids of the caller's cards, as a static `collection.jsonld` does, so the browser's Clusters page works against a server. They are served at `/collection/embeddings/index.json` and `/collection/embeddings/centroids.bin` (SQL store only), with a row only for a profile the caller may see. New `store.centroids.stacked()`: the stacked matrix, read once per write.

### rp-browser

- The compliance check reads `/livez` and `/readyz` instead of `/health`.
- The validator sizes a collection's centroid blob by its index's row count, not the card count, so a collection where some profiles have no centroid passes.
- The Clusters page draws clusters as soon as a source's centroids arrive, instead of only after you leave the page and come back.
- A "?" beside the Clusters heading explains what the page does.

## [0.3.1] - 2026-12-01

Releases `rp-sdk` 0.3.1 and spec 0.3.1. `scholarcore`, `rp-browser` and
`rp-ui-lib` are unchanged.

### rp-sdk 0.3.1

- The `postgres` extra installs psycopg 3 instead of psycopg2. Postgres URLs
  must name it: `postgresql+psycopg://`. A bare `postgresql://` URL makes
  SQLAlchemy look for psycopg2.
- Added the `tei:` embedding backend and the `[tei]` extra. Its vectors are
  stored as `fastembed:<model>`.
- Added `set_fastembed_mem_arena` to turn onnxruntime's CPU memory arena off
  for fastembed models.
- `same_space` moved to `researcher_profiles.embeddings`.
- `/match` embeds the query once and answers 503 when the encoder is down.
- Stores can read many profiles at once (`get_many`), and the service reads
  each profile once per request.
- Feed search survives a query OpenAlex refuses: it retries without the type
  filter, skips a query mode that still fails, and reports what it skipped.

## [0.3.0] - 2026-11-03

### rp-sdk 0.3.0

- `rp login` uses OAuth. Log in again after upgrading.
- `rp whoami` finds the server's `whoami_endpoint` in its OAuth metadata.
- Renamed career level to current rank.
- SQL store keys profiles by `profile_id`. Rebuild old databases.
- Added `one_profile_per_rid` option to the SQL store.
- Removed `rp agent`, `rp profile` and `rp work`; they belong to the hosted
  service that uses them.
- Added seed papers, self-reported rank, typed research interests and a
  clinical flag.
- Added `record_fields` and `push_response_extra` hooks.
- Every list endpoint returns `{results, pagination}`, with `page` and
  `page_size` (or `page_token` for papers). `GET /profiles` filters on
  `rid`, `clinical` and `affiliation`; unknown parameters are a 400.

### scholarcore 0.2.0

- Added `normalize_pmcid` and `normalize_arxiv_id`.
- `normalize_doi` accepts more forms.

### rp-browser 0.3.0

- Added host slots, an Interests tab, seed papers and rank.
- "Copy link" copies the profile link.
- Compliance checks read the paged list format.

### rp-ui-lib 0.3.0

- Added research interest components. `research_interests` is now typed.
- Added types for paged lists.

## [0.2.0] - 2026-10-12

Releases `rp-sdk` 0.2.0, `rp-browser` 0.2.0, and `rp-ui-lib` 0.2.0, matching
spec 0.2.0. `scholarcore` is unchanged and stays at 0.1.0. This release has
breaking changes: the visibility tiers are renamed, the command-line login
endpoints moved, full text is no longer locked to a fixed tier, and host apps
call profile reads and edits through service functions.

### rp-sdk

- Rename the visibility tiers to `public`, `limited`, and `private` (were
  `public`, `internal`, and `restricted`). The old names are rejected, and
  validation names the replacement
- Add `researchInterests`: one concept per entry, with an optional signed
  weight, its method, and its evidence. `interests` and `not_interests` are now
  rebuilt from it. Add pinned OpenAlex and MeSH vocabularies for coding them
- Decide app and account-key access per part (`none`, `read`, or `write`) in
  `rp agent` and `rp push`, with an `insufficient_access` refusal
- Move command-line login to standard RFC 8628 endpoints: `POST /api/auth/device`
  and `POST /api/auth/token` replace `/api/manage/cli-auth` and its poll route
- Make the `paper_fulltext` tier a default instead of a fixed floor, and drop
  `locked` and `lock_reason` from artifact tier reports
- Add push modes (`replace`, `merge`, `prune`) with a preflight diff, and
  `GET /capabilities` so a client can check what a server accepts
- Make `rp publish` prune removed profiles and handle failures more safely
- Add read routes for record views, paged lists, full text in pages, and
  passage search, and serve profile files beside `profile.jsonld`
- Add section and per-attribute visibility, with clinical trial and clinical
  artifacts, and withhold embeddings and chunks the reader may not see
- Label served manifest entries with `accessRights`
- Add interview self-report profiles
- Add rid aliases, so a merged profile's old slug still resolves, and ORCID login
  proof
- Add `Caller`, `Hooks`, and `Service` to the API: host apps call profile reads
  and edits as service functions that raise typed errors, and read helpers no
  longer take a `Request`
- Make every AI-written profile field editable by the owner, and merge partial
  edits into single-object fields
- Add `isVersionOf` links between a preprint and its journal paper, and a
  collaborator relationship term
- Record input digests on generated files
- Add feed search fallbacks and paper matching, route all OpenAlex calls through
  one keyed client, and let callers set the fastembed batch size
- Rename the `grants` source to `mygrants`
- Fail validation on garbled paper text, and warn instead of failing on an
  unbuilt index
- Fix a partial manifest deleting files on push, a doubled `profile.jsonld` in
  compliance checks, and citation tags for some paper id shapes
- Fix the bugs found in two pre-release reviews

### rp-browser

- Switch in-browser embeddings to `@huggingface/transformers`
- Let a host app supply the header brand, and add `homeHero` slots for a logo
  and extra actions
- Accept a slug in the profile page URL and build explore links on the `/p` route
- Show each person once across sources, and name sources from their own cards
- Show a file table with visibility, link each paper's summary and full text,
  and always show the profile tabs
- Give data tables a distinct header and row style
- Drop the ORCID round-trip badge from the validator

### rp-ui-lib

- Add sized read types for the new paged read routes
- Add a `fullTextHref` prop to `PaperRow` and `PapersList` (with an exported
  `FullTextHref` type) and a "Summary · Full text · Publisher" action row
- Add `SectionTier` and `SectionTierReport` types, and fields for research
  interests, section visibility, and therapeutic areas
- Remove `locked` and `lock_reason` from artifact tiers

## [0.1.0] - 2026-09-25

First tagged release of every part: `rp-sdk` 0.1.0, `scholarcore` 0.1.0,
`rp-browser` 0.1.0, and `rp-ui-lib` 0.1.0.
