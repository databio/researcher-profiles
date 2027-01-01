# Changelog

All notable changes to the packages in this repository are documented here.
Each part is versioned on its own; see `docs-dev/releasing.md`. Changes to the
specification are tracked in `docs/rp-spec/CHANGELOG.md`.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the parts follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### rp-sdk

- Breaking: a manifest `contentUrl` is a `ProfilePath` (`researcher_profiles.schema`), a plain relative path with one spelling. A document that holds any other does not load, and `rp validate` says why. `schemas/profile_jsonld.schema.json` carries the rule as a `pattern`.
- Breaking: `ProfileFolder` (`researcher_profiles.profile.folder`) is the one class that opens profile files. It follows no link and refuses a file over 64 MiB. It needs Linux or macOS.
- Breaking renames, no aliases: `ProfileStore.commit_directory` is `commit_folder` and `export_directory` is `export_folder` (both use a `ProfileFolder`), `build_missing_index` is `build_index`, `held_artifacts` is `ArtifactStorage.held` (a custom storage must define it), `api.upload.extract_profile_archive` is `unpack_archive`, and `FlatEmbeddingIndex.load`, `build_viewer_archive` and `plan_profile_export` take the profile folder.
- Breaking: a server stores and opens no search index from a push. `rp push` sends the flat index under `embeddings/` and leaves `.cache/` here. `python -m researcher_profiles.api` embeds a pushed profile itself after it answers; a host turns that on with `create_app(refresh_vectors_on_push=True)` or schedules the new `store.refresh_vectors`.
- A manifest entry whose file did not arrive is stored with no content. A push answer counts files the server left out in `dropped`.
- An uploaded archive must be a gzipped tar of plain files: at most 20,000 entries, 64 MiB a file and 200 MiB unpacked.
- Fixed: a failed or partial embedding index build is never stored. `IndexReport` gains `total` and `complete`. `refresh_vectors` keeps the profile's old vectors when the build fails, and `commit_folder(build_index=True)` reports `indexed=False` and stores no vectors.
- Embeddings go through one vendored client (`researcher_profiles/_vendor/embedclient`). `TEIBackend` and `FastEmbedBackend` are thin adapters over it. The default spec is `fastembed:all-MiniLM-L6-v2`; an `st:` spec still reads as the same space but builds the fastembed backend.
- Removed: `SentenceTransformerBackend`, `OpenAIBackend`, `VoyageBackend`, `TEIServerInfo`, the `[st]`, `[openai]` and `[voyage]` extras, `RESEARCHER_PROFILES_EMBEDDING_DEVICE`, and a `tei` spec's `batch_size`. The `RESEARCHER_PROFILES_EMBEDDING_DENSE_URL`, `_API_KEY` and `_TIMEOUT` variables are renamed `EMBEDDING_URL` (service root) or `EMBEDDING_DENSE_URL` (one model's full base), `EMBEDDING_API_KEY`, `EMBEDDING_TIMEOUT` and `EMBEDDING_QUERY_TIMEOUT`; the old names stop the process at start.
- An upload to a SQL store (`put`, so `commit_folder` and `import_directory`) now runs the store's write hooks, with kind `import`. A pre-commit hook that raises refuses the upload, and post-commit hooks fire after it.
- `create_bundle` takes `papers` and `grants` and saves them in its one write unit.
- `ArtifactStorage.delete_artifact` deletes one file from a profile. Breaking for a custom `ArtifactStorage` subclass, which must now define it.
- Fixed: writing an artifact to a SQL store now records its `sha256` and `size_bytes`, so a changed file no longer looks unchanged.
- New `researcher_profiles.work_keys.work_ids`: a paper record's DOI, OpenAlex id and PMID in one spelling. `add_seed_papers` uses it, so it now also matches on PMID.
- `topic_score` no longer adds an inferred topic's share of papers, and `topic_matches` no longer lists it. Only an entry with a weight moves a score. The share is already in the embedding centroid, and the feed benchmark ranked better without it (+0.022 recall@200). `INFERRED_TOPIC_FACTOR` is gone. The same holds for `/match`'s topic term, which uses `topic_score`.
- `topic_score` now counts an inferred or imported weight, at `INFERRED_WEIGHT_FACTOR` (0.5) of a declared one. Only a declared -1 hard-excludes. A `/match` caller who passes such weights will see them count. `topic_matches` returns the matching `ResearchInterest` entries (any positive weight, whatever its method) instead of display names.
- New not-interested list, `sources/not_interested_papers.jsonld`: papers the person marked off-topic, the negative counterpart of the interest seeds. `private` by default, at most 500 entries (the oldest are dropped), never chunked into the embedding index, and kept by a replace-mode push. New `NotInterestedPaperRecord`, `prof.not_interested_papers`, `prof.add_not_interested_papers`, `prof.remove_not_interested_paper`, the matching `api.service` functions, and `GET|POST /profiles/{slug}/not-interested-papers` with `DELETE .../{entry_id}`.
- A work is on the seed list or the not-interested list, never both: adding it to one removes it from the other in the same write. `add_seed_papers` now returns a `ListedPaperChanges` (`added`, `skipped`, `moved`, `evicted`) instead of a tuple, and the seed-papers `POST` also answers `was_not_interested`.
- A push never puts one work on both interest lists. A list the server keeps wins over the archive's: a paper the owner has since turned down leaves the pushed interest papers, and the other way round.
- `commit_folder` and `merge_into` refuse interest, not-interested and private-document lists that do not load. One interest paper listed twice no longer fails the whole index build.
- New private documents, `sources/private_documents.jsonld`: short summaries of the person's own unpublished work (a draft, a grant application, an aims page). `private` by default, at most 50, and kept by a replace-mode push. They shape the centroid, one seed vote each, and are never a work, a passage, a search hit, persona context or match evidence. New `PrivateDocumentRecord`, `prof.private_documents`, `prof.save_private_documents`, `prof.add_private_document`, `prof.remove_private_document`, and `list_`, `get_`, `add_` and `remove_private_document(s)` in `api.service`. There are no HTTP routes; a host adds its own.
- Removing a private document also takes its text out of the profile's local index at once. The temporary copy of a SQL store that the graph reads never holds one. An upload whose private documents break the format is refused.
- `CENTROID_RULE` is `blend-v2`: private documents count on the seed side, and seeds are counted by type and id. Cached centroids recompute on their next read.
- `prof.index.search`, `rp search` and `FlatEmbeddingIndex.search_vector` no longer return rank-only chunks (interest seeds, private documents).
- `SqlProfileStore.refresh_vectors` removes the stored vectors of a profile that has no text left to embed, instead of keeping the old ones.
- The index file overwrites deleted chunks (`PRAGMA secure_delete`).
- `PaperRecord.mesh` holds a work's MeSH headings (new `MeshHeading`: `descriptor`, `name`, `major`), and `InterestEvidence.major_share` the share of papers on which a heading is a major topic. `parse_work` fills `mesh` through the new `work_mesh`; an empty list means unknown.
- New `fetch_work_meta(client, work_ids)`: topics, MeSH, references and authors of known works as `WorkMeta`, one OpenAlex call per 100 ids.
- New `researcher_profiles.mesh`: `mesh_prevalence` infers MeSH interests from a person's papers (`pubmed-mesh@<year>`), and `mesh_score` and `mesh_matches` compare a work's headings with them. Nothing in the SDK ranks by MeSH yet.
- `researcher_profiles.vocab` gains `MESH_CHECK_TAGS`, `mesh_tree_numbers`, `mesh_ancestors` and `mesh_is_geographic`.
- `save_papers` takes `kind`. Pass `"paper_tags"` when only `topics` or `mesh` changed, so a hook that re-embeds on `"papers"` can skip the write.
- `fetch_new_works` takes `until` (an upper publication-date bound) and `newest_first` (sort every query by publication date, newest first). Unsorted, OpenAlex returns the most-cited works first, so a query that hit its page cap got the same works every time and reached new, uncited ones last.
- `GET /collection/topics.json` serves the static site's topics index over the caller's cards: each OpenAlex topic among a profile's research interests, with the profiles that claim it. A profile whose interests the caller may not read is in no topic. New `service.collection_topics` and `service.profile_topic_labels`.
- A push plan names `retagged` manifest entries (ones the server lacks or records differently) and says `changes_nothing` when the server already holds every file and entry the push sends, so a caller can skip an upload after a dry run.
- Importing `researcher_profiles.api` no longer builds the environment-driven app (or logs its OPEN MODE warning); `uvicorn researcher_profiles.api.app:app` builds it on first access.
- The SQL store keeps list columns so listings never read a document; backfill once with `rp db rebuild-list-columns`.
- List rows and single reads carry a per-caller `etag`; a matching `If-None-Match` answers 304 before the record loads.
- Breaking: `/health` is replaced by `/health/live` (touches nothing; for container checks) and `/health/ready` (503 when DOWN), from the vendored lab `vitals` package (`researcher_profiles/_vendor/vitals`). Both answer `{"status": "UP" | "DOWN", "checks": [{"name", "status"}]}` and nothing else. `HealthResponse` and `app.state.embedding_health_detail` are gone; a host logs why it is down. A host adds its own ready checks with `app.state.health.add_ready(name, check)`.
- Importing the OpenAlex client no longer quiets `httpx`.
- `/match` and `/match/reviewers` drop profiles the caller may not see before the `prefilter` and `k` cuts (`rank(allowed=...)`), so a caller who sees few profiles still gets a full ranking. `/match/reviewers` now also filters evidence to the caller's tier.
- `/match` takes `rids` (at most 500) to rank only those people, and reports `rids_applied`.
- `/collection.json` links the stored centroids of the caller's cards, as a static `collection.jsonld` does, so the browser's Similar researchers works against a server. They are served at `/collection/embeddings/index.json` and `/collection/embeddings/centroids.bin` (SQL store only), with a row only for a profile the caller may see. New `store.centroids.stacked()`: the stacked matrix, read once per write.

### rp-ui-lib

- Regenerated the wire types.
- `sourceOf` says "from papers" for inferred MeSH interests too.
- `ProfileArticle` and `ProfileHeader` take `badges`, shown under the role and field, above the links.

### rp-browser

- The validator has an `Artifact Paths` check: every `contentUrl` is a plain relative path.
- The compliance check reads `/health/live` and `/health/ready` instead of `/health`, and wants `status` `UP`.
- The validator sizes a collection's centroid blob by its index's row count, not the card count, so a collection where some profiles have no centroid passes.
- Browse has tabs at `/browse` and `/browse/topics`. Search is a table of everyone, sortable by name, affiliation, field, level and papers, and the text box narrows it by name, affiliation or field (`?q=`). It replaces the Inventory page that was at `/browse` and the Search page at `/search`. Topics shows only when the host fills the new `topics` slot. With nothing loaded, Browse shows the first-run screen (`Welcome`), or the host's `emptyScreen`.
- Removed: `/search` and the Clusters page at `/clusters`, with no forwards, and k-means from `vec/ops`.
- Breaking: the `searchIdle` slot is gone. Search lists everyone before you type.
- `profileActions` renders only in the profile header. Search's rows carry no host actions.
- New `profileBadges` slot: badges a host renders in the profile header.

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
