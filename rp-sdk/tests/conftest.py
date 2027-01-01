"""Pytest fixtures for the whole suite: thin wrappers over ``tests.factories``.

Two rules: every builder lives in :mod:`tests.factories` and fixtures here only
bind it to pytest's lifecycle; and no optional dependency is imported at module
scope (``fastapi``, ``numpy``, ... go inside fixture bodies).
"""

import itertools
import os
import sqlite3
from contextlib import ExitStack, suppress
from pathlib import Path

import pytest

from .factories import (
    FIXTURE_DIR,
    ConceptBackend,
    FakeBackend,
    SqliteEnginePool,
    TeiEmulator,
    add_fulltext_pdf,
    copy_fixture,
    new_sql_store,
    patch_embedding_backends,
    tree_digest,
)
from .factories import tier_from_header as _tier_from_header

# ---------------------------------------------------------------------------
# Isolation
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session", autouse=True)
def _no_fsync():
    """No disk sync per commit or file save: a test's files only have to outlive the test."""
    real = sqlite3.connect

    def connect(*args, **kwargs):
        conn = real(*args, **kwargs)
        # A corrupt file opens fine and fails on its first read, as in production.
        with suppress(sqlite3.DatabaseError):
            conn.execute("PRAGMA synchronous=OFF")
        return conn

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sqlite3, "connect", connect)
        mp.setattr(os, "fsync", lambda fd: None)
        yield


@pytest.fixture(scope="session", autouse=True)
def _no_translations():
    """argparse looks for a translation of every help string, on disk each time,
    when the computer's language is set: 2 s over the CLI tests."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("LANGUAGE", "C")
        yield


@pytest.fixture(scope="session", autouse=True)
def _entry_points_once():
    """``rp`` looks for CLI plugins in every installed package's metadata on
    each run: 0.7 s over the CLI tests. Nothing is installed mid-session, so
    each lookup is made once. A test can still monkeypatch ``entry_points``."""
    import importlib.metadata

    real = importlib.metadata.entry_points
    found: dict = {}

    def entry_points(**params):
        key = tuple(sorted(params.items()))
        if key not in found:
            found[key] = real(**params)
        return found[key]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(importlib.metadata, "entry_points", entry_points)
        yield


@pytest.fixture(scope="session", autouse=True)
def _parser_once():
    """``main()`` builds the whole ``rp`` parser on every call. Parsing does not
    change a parser, so each call reuses the one built with the same plugin
    lookup. A test that swaps ``_load_cli_plugins`` or ``entry_points`` gets its own."""
    import importlib.metadata

    import researcher_profiles.cli._root as root

    real = root.build_parser
    built: dict = {}

    def build_parser(*, load_plugins: bool = True):
        key = (load_plugins, root._load_cli_plugins, importlib.metadata.entry_points)
        if key not in built:
            built[key] = real(load_plugins=load_plugins)
        return built[key]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(root, "build_parser", build_parser)
        yield


@pytest.fixture(scope="session")
def _new_dirs(tmp_path_factory):
    """``next(_new_dirs)`` -> a new, empty directory. Not ``mktemp`` per test:
    that scans every directory made before it, so it slows down as the suite grows."""
    root = tmp_path_factory.mktemp("t")

    def dirs():
        for n in itertools.count():
            path = root / str(n)
            path.mkdir()
            yield path

    return dirs()


@pytest.fixture
def tmp_path(_new_dirs) -> Path:
    """pytest's own ``tmp_path``, made the quick way (see ``_new_dirs``)."""
    return next(_new_dirs)


@pytest.fixture(autouse=True)
def _isolated_operator_config(monkeypatch, _new_dirs):
    """Hide an operator's own settings (root, database URL, retired ``RP_*`` names, login)."""
    from researcher_profiles.env import RETIRED_ENV_VARS
    from researcher_profiles.store.config import DATABASE_URL_ENV_VAR, PROFILES_ROOT_ENV_VAR

    monkeypatch.delenv(PROFILES_ROOT_ENV_VAR, raising=False)
    monkeypatch.delenv(DATABASE_URL_ENV_VAR, raising=False)
    for name in RETIRED_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    # The same applies to a stored `rp login`: a developer's real credentials.json
    # would otherwise supply a URL and token to every remote command.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(next(_new_dirs)))
    monkeypatch.delenv("RESEARCHER_PROFILES_TOKEN", raising=False)


@pytest.fixture(scope="session", autouse=True)
def _fixture_tree_is_read_only():
    """Fail the session if any test wrote into ``tests/fixtures/`` (inputs, not scratch)."""
    before = tree_digest(FIXTURE_DIR)
    yield
    after = tree_digest(FIXTURE_DIR)
    assert after == before, (
        "a test mutated tests/fixtures/: every test must work on a copy "
        "(see the fixture_profile / jane_doe fixtures)"
    )


# ---------------------------------------------------------------------------
# Fixture-derived profiles (writable copies)
# ---------------------------------------------------------------------------


@pytest.fixture
def fixture_profile(tmp_path: Path):
    """Factory: ``fixture_profile(slug, with_build=True, drop_index=False)`` -> a writable copy."""
    made: list[str] = []

    def _make(slug: str, *, with_build: bool = True, drop_index: bool = False) -> Path:
        root = tmp_path if slug not in made else tmp_path / f"copy-{len(made)}"
        made.append(slug)
        return copy_fixture(slug, root, with_build=with_build, drop_index=drop_index)

    return _make


@pytest.fixture
def fixture_profiles_root(tmp_path: Path):
    """Factory: ``fixture_profiles_root(*slugs)`` -> a root dir; the same set returns the same root."""
    roots: dict[tuple, Path] = {}

    def _make(*slugs: str, with_build: bool = True) -> Path:
        key = (slugs, with_build)
        if key in roots:
            return roots[key]
        root = tmp_path / (f"profiles{len(roots)}" if roots else "profiles")
        root.mkdir(parents=True, exist_ok=True)
        for slug in slugs:
            copy_fixture(slug, root, with_build=with_build)
        roots[key] = root
        return root

    return _make


@pytest.fixture
def jane_doe_dir(fixture_profile) -> Path:
    """A writable copy of the ``jane-doe`` fixture directory."""
    return fixture_profile("jane-doe")


@pytest.fixture
def jane_doe(jane_doe_dir: Path):
    """A ``ResearcherProfile`` over a writable copy of ``jane-doe``."""
    from researcher_profiles import ResearcherProfile

    return ResearcherProfile.from_files(jane_doe_dir)


@pytest.fixture(scope="session")
def jane_doe_readonly_dir(tmp_path_factory) -> Path:
    """One session-wide copy of ``jane-doe``, for suites that only assert."""
    return copy_fixture("jane-doe", tmp_path_factory.mktemp("readonly"))


@pytest.fixture
def jane_doe_readonly(jane_doe_readonly_dir: Path):
    """A fresh ``ResearcherProfile`` per test over the shared read-only copy (lazy loads stay unloaded)."""
    from researcher_profiles import ResearcherProfile

    return ResearcherProfile.from_files(jane_doe_readonly_dir)


@pytest.fixture(scope="session")
def golden(tmp_path_factory):
    """Factory: ``golden(name, build)`` -> a dir built once per session by ``build(dest)``.

    Never hand the returned dir to a test; copy it (``shutil.copytree``) into tmp_path.
    """
    built: dict[str, tuple[Path, str]] = {}

    def _get(name: str, build) -> Path:
        if name not in built:
            dest = tmp_path_factory.mktemp(f"golden-{name}")
            build(dest)
            built[name] = (dest, tree_digest(dest))
        return built[name][0]

    yield _get
    changed = [n for n, (p, d) in built.items() if tree_digest(p) != d]
    assert not changed, f"a test wrote into a golden corpus: {changed}"


# ---------------------------------------------------------------------------
# Embedding backends
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_real_embedding_model(request, monkeypatch):
    """Fail any non-integration test that loads a real local embedding model."""
    if request.node.get_closest_marker("integration"):
        yield
        return
    from researcher_profiles._vendor.embedclient import _local

    tried: list[str] = []

    def _refuse(kind, model, engine, opts):
        tried.append(model)
        raise RuntimeError(f"unit test tried to load real model {model!r}")

    monkeypatch.setattr(_local, "_build", _refuse)
    monkeypatch.setattr(_local, "_CACHE", {})
    yield
    # Callers catch Exception around backend loads, so the raise alone could be swallowed.
    assert not tried, f"real embedding model requested: {tried}; use the fake_backend fixture"


@pytest.fixture
def use_backend(monkeypatch):
    """Factory: ``use_backend(backend)`` -> ``backend``, now every backend lookup in the SDK."""
    return lambda backend: patch_embedding_backends(monkeypatch, backend)


@pytest.fixture
def fake_backend(use_backend) -> FakeBackend:
    """Every backend lookup resolves to one ``FakeBackend``: no model, no network."""
    return use_backend(FakeBackend())


@pytest.fixture
def concept_backend(use_backend) -> ConceptBackend:
    """Every backend lookup resolves to one meaning-aware ``ConceptBackend``."""
    return use_backend(ConceptBackend())


@pytest.fixture
def tei_server(monkeypatch) -> TeiEmulator:
    """A TEI server double behind every ``tei:`` backend; no network, no real sleeps.

    Clears the ``RESEARCHER_PROFILES_EMBEDDING_*`` and ``EMBEDDING_*`` variables (``use_tei_env``
    sets them), routes the shared clients to the emulator, records retry waits
    on a fake clock, and empties the query-encoder caches. Do not combine with
    ``fake_backend`` / ``concept_backend``: they replace ``get_backend``.
    """
    import os

    import httpx

    from researcher_profiles._vendor import embedclient
    from researcher_profiles._vendor.embedclient import _client
    from researcher_profiles.api import _semantic

    for name in list(os.environ):
        if name.startswith(("RESEARCHER_PROFILES_EMBEDDING_", "EMBEDDING_")):
            monkeypatch.delenv(name)
    emulator = TeiEmulator()
    embedclient.reset_connections()
    monkeypatch.setattr(_client, "_TRANSPORT", httpx.MockTransport(emulator))
    monkeypatch.setattr(_client, "_sleep", emulator.sleep)
    monkeypatch.setattr(_client, "_monotonic", emulator.clock)
    monkeypatch.setattr(_semantic, "_backends", {})
    monkeypatch.setattr(_semantic, "_query_cache", {})

    # In tei: mode no local model may load: the autouse fixture above refuses
    # one, and this records it so the refusal cannot be swallowed.
    from researcher_profiles._vendor.embedclient import _local

    def _refuse(kind, model, engine, opts):
        emulator.local_loads.append(model)
        raise RuntimeError(f"tei mode tried to load the local model {model!r}")

    monkeypatch.setattr(_local, "_build", _refuse)
    yield emulator
    embedclient.reset_connections()
    assert not emulator.local_loads, f"local model loaded in tei mode: {emulator.local_loads}"


# ---------------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def _sqlite_engines():
    return SqliteEnginePool()


@pytest.fixture
def make_sql_store(_sqlite_engines):
    """Factory: ``make_sql_store(url="sqlite://")`` -> a fresh, empty SQL store, for tests needing two.

    An in-memory store gets a reused engine, emptied first (see ``SqliteEnginePool``).
    """
    from researcher_profiles.store.sql import SqlProfileStore

    taken: list = []

    def _make(url: str = "sqlite://", *, snapshot=None):
        if url != "sqlite://":
            return new_sql_store(url)
        taken.append(_sqlite_engines.take(snapshot))
        return SqlProfileStore(taken[-1])

    yield _make
    _sqlite_engines.give_back(taken)


@pytest.fixture
def empty_sql_store(make_sql_store):
    """An empty in-memory ``SqlProfileStore`` with its tables created."""
    return make_sql_store()


@pytest.fixture(scope="session")
def _jane_doe_pushed(_sqlite_engines, tmp_path_factory):
    """``jane-doe`` put into an empty SQL store once: ``(snapshot, profile_id)``."""
    from researcher_profiles import ResearcherProfile
    from researcher_profiles.store.sql import SqlProfileStore

    engine = _sqlite_engines.take()
    src = copy_fixture("jane-doe", tmp_path_factory.mktemp("jane-sql"))
    profile_id = SqlProfileStore(engine).put(ResearcherProfile.from_files(src))
    snapshot = _sqlite_engines.snapshot(engine)
    _sqlite_engines.give_back([engine])
    return snapshot, profile_id


@pytest.fixture
def jane_doe_sql_store(make_sql_store, _jane_doe_pushed):
    """``(store, profile_id)``: a SQL store holding ``jane-doe``, as ``store.put(jane_doe)``
    leaves it. Copied from one put made per session."""
    snapshot, profile_id = _jane_doe_pushed
    return make_sql_store(snapshot=snapshot), profile_id


@pytest.fixture(params=["filesystem", "sql"])
def any_store(request, tmp_path: Path):
    """An empty store, once per backend (ids ``filesystem`` / ``sql``)."""
    if request.param == "sql":
        return request.getfixturevalue("empty_sql_store")
    from researcher_profiles.store import FilesystemProfileStore

    root = tmp_path / "profiles"
    root.mkdir()
    return FilesystemProfileStore(root)


@pytest.fixture
def server_root_with_pdf(fixture_profiles_root) -> Path:
    """A served root whose jane-doe profile carries a copyrighted PDF."""
    root = fixture_profiles_root("jane-doe")
    add_fulltext_pdf(root / "jane-doe")
    return root


# ---------------------------------------------------------------------------
# API clients
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def _share_routes():
    """``share(app, settings)``: give ``app`` the included routers of the first
    app built with equal ``settings``.

    FastAPI analyses every included route again for each app, on its first
    request, and that took longer than the requests (about 8 s of the suite).
    Only equal settings share, so anything ``create_app`` decides per app (a
    gate in token mode, say) is still tested as built. Handlers read the store
    and hooks from ``request.app.state``; an app's own routes
    (``/openapi.json``) and its health router (``/health/live``,
    ``/health/ready``) close over it and are not shared.

    Shared routes read the first app's ``dependency_overrides``, so every app
    here holds that same dict: set keys in it, do not replace it. It is emptied
    after each test.
    """
    from starlette.routing import Route

    first: dict = {}

    def is_own(route):
        if isinstance(route, Route):
            return True
        sub = getattr(route, "original_router", None)
        return any(
            getattr(r, "path", "").startswith("/health/") for r in getattr(sub, "routes", ())
        )

    def share(app, settings):
        donor = first.setdefault(settings, app)
        own = [r for r in app.router.routes if is_own(r)]
        included = [r for r in donor.router.routes if not is_own(r)]
        assert included and len(own) + len(included) == len(app.router.routes)
        app.router.routes[:] = [*own, *included]
        app.dependency_overrides = donor.dependency_overrides
        return app

    return share


@pytest.fixture
def make_api_client(_share_routes):
    """Factory: ``make_api_client(store_or_root, token=None, tier_from_header=False, **kw)``.

    A path is wrapped in a ``FilesystemProfileStore``; ``tier_from_header`` makes
    the ``X-Tier`` header set the caller's tier. Clients close at teardown.
    """
    from fastapi.testclient import TestClient

    stack = ExitStack()

    def _make(store_or_root, *, token: str | None = None, tier_from_header: bool = False, **kw):
        from researcher_profiles.api.app import create_app
        from researcher_profiles.store import FilesystemProfileStore, ProfileStore

        store = (
            store_or_root
            if isinstance(store_or_root, ProfileStore)
            else FilesystemProfileStore(store_or_root)
        )
        app = create_app(store, token=token, **kw)
        if "pre_commit_hooks" not in kw:  # those belong to one test
            _share_routes(app, (token, *sorted(kw.items())))
            stack.callback(app.dependency_overrides.clear)
        client = stack.enter_context(TestClient(app))
        if tier_from_header:
            client.app.state.hooks.caller_resolver = _tier_from_header
        return client

    yield _make
    stack.close()


@pytest.fixture
def api_client(make_api_client, fixture_profiles_root):
    """A TestClient over a profiles root holding one copy of ``jane-doe``."""
    return make_api_client(fixture_profiles_root("jane-doe"))
