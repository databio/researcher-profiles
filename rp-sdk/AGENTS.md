# rp: researcher profiles (SDK)

The `researcher-profiles` package (rp-sdk) is the portable, validated
representation of an on-disk researcher profile, plus the read, match and serve
surface: loading, validating, querying, rendering, publishing, and persona
consumption (`.ask` / `.review` / `.innovate` / `.riff`) of an already finished
profile.

Creating a profile's content is out of scope for this package. The SDK's job
starts once a profile directory exists.

## Quick start

```bash
rp list                    # every profile in the local cache
rp where voss-elena           # path to one profile (accepts a slug OR an ORCID)
rp validate <profile>      # does the profile conform to the format?
rp render <profile>        # render index.html + refresh the manifest, in place
rp publish <profiles> -o DIR  # the static folder one audience may see (--who)
rp index <profile>         # build/update the embedding index  ([vectors,fastembed])
rp search <profile> "..."  # query that index                  ([vectors,fastembed])
rp export <profile>        # one text blob + metadata, for a knowledge base
```

The HTTP server has its own entry point, `python -m researcher_profiles.api`.
See `docs/rp-sdk/reference/api.md`.

## Install

scholarcore is not on PyPI, and neither is this package. Install from the
checkout, scholarcore first:

```bash
pip install -e ../scholarcore
pip install -e ".[dev]"
```

## Files of a profile

A path that comes from data (a manifest, an archive, a database row, another
server) is a `ProfilePath`. Only `ProfileFolder` (`profile/folder.py`) opens
profile files. Never join such a path to a directory yourself, and never use a
check plus an open. `tests/test_guardrails.py::TestProfileFilesOnDisk` fails the
build on either. Both need Linux or macOS.

## Documentation

`docs/rp-sdk/reference/python-api.md` is rendered when the site builds, by
doc-hubs (the `hub-python-api` renderer declared in `docs/docs.yml`), from the
`::: module.Object` directives in that page. Nothing generated is committed.
Docstrings in `src/researcher_profiles/` remain the source of truth, including
the `#: comment` style used on most dataclass, SQLModel and pydantic fields and
`Field(description=...)`; the renderer reads all three statically from source.
To change what the page says, edit the docstring. To change which classes and
functions appear, or their order, add, remove or move `::: module.Object` lines
in that page (keep the mirrored-codebase order).

To preview the rendered page, run the doc-hubs CLI from the monorepo root (with
a doc-hubs checkout beside this repo; it needs `griffe` and `pyyaml`):

```bash
python ../doc-hubs/scripts/render_python_api.py \
    --package-root rp-sdk/src --package-root scholarcore/src \
    --package researcher_profiles --package scholarcore \
    --docstring-style sphinx docs/rp-sdk/reference/python-api.md
```

Narrative content (module layout, the storage interface, capability managers, the
export idempotency contract) is hand written and lives in
`docs-dev/rp-sdk/explanation/sdk-architecture.md`.

## Where the cache is

`rp` reads a local profile cache: one directory per researcher, plus rosters and
an index. Resolution order, highest first (every command uses the same one):

1. `--root`
2. `$RP_PROFILES_ROOT`
3. `~/researcher-profiles`

## Identity vs. name

A rid is a person: an ORCID, or a minted `local:` id for someone without it.
A store holds one record per person by default, so a rid is a `ref`:
`store.get`, `exists` and `resolve_slug` take a slug or a rid (and, on SQL, a
`profile_id` / `#<id>`). A host that keeps several records about one person
(`SqlProfileStore(one_profile_per_rid=False)`) lists them with
`store.profiles_about` and says which one a bare rid means, to the caller
asking, through `hooks.resolve_ref(store, ref, caller)`.

The directory name is only a display handle. `voss-elena` and
`0000-0002-1825-0097` are both valid directory names and both occur.
`<root>/.cache/index.json` maps between them. Never infer meaning from a directory
name; resolve it:

```bash
rp where 0000-0002-1825-0097     # -> /path/to/voss-elena   (the one profile about that rid)
rp seek voss-elena                  # -> /path/to/voss-elena   (for $(...) pipelines)
rp db about 0000-0002-1825-0097  # every record about that person in a SQL store
```

## Interest seed papers are not works

`sources/seed_papers.jsonld` (role and write-unit kind `seed_papers`,
`private` by role default) holds papers that define a person's interests:
`SeedPaperRecord`, deliberately not a `PaperRecord` and with no authorship
fields. `prof.seed_papers`, `prof.save_seed_papers`, `prof.add_seed_papers`
and `prof.remove_seed_paper` are the profile API; `api/service.py` has
`list_seed_papers`, `add_seed_papers` and `remove_seed_paper`, served at
`GET|POST /api/v1/profiles/{slug}/seed-papers` and
`DELETE .../seed-papers/{seed_id}`. Seeds are indexed as `seed_abstract`
chunks at every level, which are rank-only (`RANK_ONLY_SOURCE_TYPES`): they
shape `blend_centroid` and the feed query, and never appear as a works row,
a paper count, a passage, a search hit or match evidence. A replace-mode push
keeps the live seed file (`WITHHELD_CLASSES["seed_papers"]`).

`sources/not_interested_papers.jsonld` (role and write-unit kind
`not_interested_papers`, `private` by role default) is the seeds' negative
counterpart: papers the person marked off-topic, as `NotInterestedPaperRecord`
(id property `entry_id`). `prof.not_interested_papers`,
`prof.save_not_interested_papers`, `prof.add_not_interested_papers` and
`prof.remove_not_interested_paper` mirror the seed methods, and so do the
service functions and the `not-interested-papers` routes. What differs:

- **A work is on one list at most.** Each `add_*` removes the same work (any
  shared `work_keys.work_ids` id) from the other list in the same write, and
  reports it in `ListedPaperChanges.moved`. So either write-unit kind can change
  the seeds, and a host that re-embeds on one must re-embed on both. `save_*`
  writes a list as given and checks nothing.
- **The list never refuses.** Past `NOT_INTERESTED_PAPERS_MAX` the oldest by
  `added_at` are dropped and reported in `evicted`.
- **Never chunked, so never in the centroid.** `blend_centroid` averages every
  chunk that is not a seed as the person's own work, so a chunk type for these
  would turn a "no" into a "yes". A consumer that wants vectors embeds the title
  and abstract itself.

A replace-mode push keeps this file too.

## Private documents never leave

`sources/private_documents.jsonld` (role and write-unit kind
`private_documents`, `private` by role default) holds summaries of the person's
own unpublished work: `PrivateDocumentRecord` (id property `doc_id`, random).
`prof.private_documents`, `prof.save_private_documents`,
`prof.add_private_document` and `prof.remove_private_document` are the profile
API, and `api/service.py` has the list, get, add and remove functions. There are
no routes. Chunks are `private_document`, indexed at every level and rank-only;
`blend_centroid` counts each document as one seed. Keep these true:

- **A title or summary goes nowhere but the file and the local index.** Errors,
  logs and audit rows name the `doc_id`. The models hide their input in errors,
  so do not put it back with an f-string.
- **The rules are in the models**, the cap and unique ids included, so `save_*`
  and an upload (`_check_private_documents`) enforce them as `add_*` does.
- **Removing one removes its text now.** `profile/private_text.py` takes it out
  of `.cache/embeddings.sqlite` in the same call, without waiting for a build. A
  new cache that keeps chunk text has to do the same.
- **A rank-only chunk is never a hit.** `SqliteEmbeddingIndex.search` and
  `FlatEmbeddingIndex.search_vector` skip them, so no caller has to remember.

## Tests

```bash
CUDA_VISIBLE_DEVICES="" python -m pytest -q
```

The supported install is `pip install -e ".[dev]"`. Its `dev` extra pulls in the
`api`, `vectors`, `client`, and `sql` tiers, so the suite exercises the real
FastAPI app, the sqlite-vec / numpy analytics, the httpx remote client, and the
SQL profile store (on SQLite).

Storage and stores are two interfaces. `researcher_profiles.storage` holds
`ArtifactStorage`, an ABC for one profile's backing, and `DirectoryArtifactStorage`. Both are
core. A profile composes a storage; a backend implements `ArtifactStorage` and
never subclasses `ResearcherProfile`. One level up, `researcher_profiles.store`
holds the `ProfileStore` protocol (a set of profiles) and the filesystem store;
both are also core. `store/sql/` holds `SqlArtifactStorage` and `SqlProfileStore` behind
the `sql` tier: a peer backing store a whole profile can live in, not a
projection of a directory. `client/` holds the two read-only HTTP backends.
`create_app` takes a store, never a path.

Capabilities are composed too. `prof.persona`, `.index`, `.cite`, `.coverage`,
`.topics` and `.edit` are manager objects, each built lazily on first access.
Nothing monkey-patches methods onto `ResearcherProfile`, and a guardrail greps
`src/` to keep it that way. `ResearcherProfile` itself is a package,
`profile/__init__.py`, mirroring `analytics/`: one file per manager sits beside it
(`profile/persona.py`, `profile/index.py`, `profile/cite.py`,
`profile/coverage.py`, `profile/topics.py`, `profile/edit.py`), each holding only
the thin manager class. The heavy logic each one calls into stays in
`generative/llm.py`, `generative/core.py`, `generative/chat.py`, `embeddings/`,
`citations.py`, `coverage.py` and
`topics.py`.

Two guardrails in `test_guardrails.py` protect that shape. `db.py` and `store/sql/` are the only modules allowed to import
sqlmodel/sqlalchemy, and `import researcher_profiles` must not pull SQLAlchemy
even on a machine that has the extra. The SQL names are therefore resolved by
PEP 562 `__getattr__` on first access, never by a module-scope
`try/except ImportError`, which defers nothing.

`tests/test_store.py` owns the protocol and the filesystem backend, and
parametrizes its contract over both stores. `tests/test_db.py` owns the `rp_*`
schema and the SQL backend's specifics.

Mask CUDA: on a host whose GPU is incompatible with the installed torch,
`tests/test_embeddings.py` fails for that reason alone.

One setup layer, in two files. Builders used by more than one test module
(document writers, the `build_profile_dir` / `ProfilesTree` factories,
`FakeBackend`, the LLM stubs, `copy_fixture`) live in `tests/factories.py` as
plain functions, importable from any subdirectory. Fixtures live in
`tests/conftest.py` as thin wrappers over them. Four rules follow:

- A helper with exactly one consumer does not live in the setup layer. It
  belongs in the module that uses it, as an underscore-prefixed local. Promote
  it on the second consumer, not in advance.
- No test writes into `tests/fixtures/`. Take a copy (`fixture_profile`,
  `jane_doe`, `copy_fixture`). A session-scoped digest guard fails the run if
  the tree changed. See `tests/fixtures/README.md` for what each one is.
- No test module imports another test module, and nothing imports a conftest. If
  two files need the same helper, it belongs in `factories.py`.
- `conftest.py` imports no optional dependency at module scope. Optional imports
  go inside fixture bodies, so it stays importable on any install.

Malformed and hostile payloads stay written out inline in the test that
is about them. A helper that can produce them is a helper that can hide them.

### Where a test goes

One domain file per source domain, named for the domain. `tests/test_*.py`
mirrors `src/researcher_profiles/`: `test_api.py` owns the HTTP app and its
read/generative/search/identity/edit routes, `test_push.py` owns push and archive
(`api/routers/push.py`, `api/upload.py`), `test_client.py` owns `client/`,
`test_profile.py` owns a profile directory and its sidecars,
`test_llm.py` owns everything that calls a model, and so on. Within a file, each
area is a class (`TestPush`, `TestManifest`, and so on), which is also what stops
two same-named tests from silently shadowing each other. A new test goes in the
file named for the module it exercises, as a method on the class for that area,
not in a new flat file.

Subdirectories exist only for suites with a run condition of their own, declared
in that directory's `conftest.py`. `tests/integration/` auto-marks its items
`integration`, which `addopts` deselects by default; `../scripts/test-integration.sh`
passes `-m integration` to run them. A directory with no conftest and no run
condition does not earn one: its files belong at the top level, named for their
domain.

Adding a test file means "this is a new source domain", and it needs a
matching module under `src/`. If no existing file fits, the domain
is wrong, not the file list.

The one family of exceptions is the package-level guardrails, which are about
the distribution rather than about any module under `src/`:
`test_guardrails.py` (runtime shape: import cost, the `rp` command, the
`@context` and model parity, the slug rule), `test_packaging.py` (what the built
wheel and sdist contain), and `test_spec_docs.py` (SKILL.md, the repo-root
`spec/` examples, the published fixture corpus). These three are the whole
family. A new guardrail goes on a class inside one of them; it does not earn a
fourth file.

### What to test

Public entry points, not internal helpers. The entry points are the CLI
(`main([...])`), the HTTP API (`TestClient` over `create_app`), and the
documented Python API (`ResearcherProfile`, `validate_*`, `render_profile`,
`build_site`, `ProfileStore` and its analytics accessors, `render_export_text`
/ `build_export_bundle`).
A private helper is covered through the entry point that uses it; if it needs
its own test to be trustworthy, it wants to be public.

Do not test that a function returns the type it is annotated to return.

### What earns a test

A test earns its place by pinning something we must be able to control:
something an outside consumer, another repo, or a future us would break by
accident. Everything else is noise that makes a real failure harder to find.

Keep a test that pins:

- an on-disk format: `profile.jsonld` and its manifest, `papers.jsonld`,
  `grants.jsonld`, the flat `embeddings/` form, the `rp publish` export tree,
  the `build_site` collection files, or the byte-level canonical JSON-LD
  serialization;
- a privacy or refusal guarantee: what never leaves the machine, what never
  reaches the published tree, when the model is not called;
- a CLI exit code or machine-readable output shape (see Exit codes);
- a cross-tool contract: the consumer skill, the static client, the HTTP API,
  the OpenAlex parser output contract, the shared conformance corpus;
- a guardrail: import cost, packaging (the wheel ships the skill tree and the
  JSON-LD context), the frozen `v1` context lock.

Delete a test that is:

- a redundant angle on a contract already pinned elsewhere;
- an internal helper's own test when a public entry point already covers it;
- an assertion about error-message wording where the error type or the exit code
  is the contract (naming which rule fired via `match=` is fine);
- mock in, mock out: it asserts back the value the mock was handed;
- an exhaustive flag or mode sweep where one representative pins the parsing;
- an assertion that cannot fail, or that restates its own arithmetic or its own
  constant;
- a `hasattr` / `isinstance` / `repr` / "returns `None`" check.

Coverage is not the goal. An uncovered private helper whose public entry point
is tested is correctly uncovered.

### How to add a case

Prefer `pytest.mark.parametrize` over a copy-pasted variant. If a new test would
be an existing test with one value changed, it is a new row in that test's table,
not a new function. Always pass `ids=`: the id is what a failure reads as, so it
carries the intent a function name would otherwise carry.

Add a new function only when the assertion shape differs: a different exception,
a different code path, a claim the existing test does not make.

## Exit codes

`0` ok, `1` general error, `2` invalid usage, `4` validation/contract failure
