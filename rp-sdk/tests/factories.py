"""Every builder used by more than one test module: documents, trees, doubles.

Plain functions, dataclasses and constants: no pytest fixtures, because
``tests/integration/`` imports from here, so no test module ever has
to import another test module or reach into a conftest. ``tests/conftest.py`` is a
thin fixture layer over this file; anything needing a shape no fixture covers
calls the factory directly.

A builder with exactly one consumer does not belong here; it belongs in that
module, as an underscore-prefixed local helper. Promote it back on the second
consumer, not in advance.

Two rules hold for everything in here:

1. No optional dependency at module scope. ``conftest.py`` imports this
   module on every collection, including on a bare core install (no extras)
   where ``fastapi``, ``httpx``, ``numpy``, ``sqlite_vec`` and
   ``sentence_transformers`` are all absent.
   ``researcher_profiles.embeddings`` counts as optional too. Those imports go
   inside function bodies.
2. Nothing writes into ``tests/fixtures/``. Every builder that starts from a
   committed fixture copies it first. ``tests/conftest.py`` enforces this with a
   session-scoped digest of the fixture tree.

What does not belong here: malformed or nonconforming documents that are
the *subject* of a test. A helper that can produce them is a helper that can
hide them. Use :func:`write_raw_profile` for the boilerplate and leave the
deviation visible in the test body.
"""

import hashlib
import io
import json
import shutil
import tarfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from researcher_profiles.schema import GrantsDocument, PapersDocument, ProfileDocument
from researcher_profiles.schema.jsonld import canonical_dumps
from researcher_profiles.utils.paths import build_dir_for, cache_dir

# ---------------------------------------------------------------------------
# Paths and identity
# ---------------------------------------------------------------------------

#: The rp-sdk component root: the directory holding pyproject.toml, src/,
#: tests/, docs/, schemas/, skills/ and scripts/. The package-level guardrail
#: modules (test_guardrails, test_packaging, test_spec_docs) all resolve
#: SDK assets from here, and hatchling builds are rooted at it.
REPO_ROOT = Path(__file__).resolve().parents[1]

#: The monorepo root, one level above rp-sdk. The ratified spec (spec/) and the
#: shared conformance corpus (spec/conformance/) live here, OUTSIDE the SDK
#: component, so anything asserting against ratified text resolves from this.
MONOREPO_ROOT = REPO_ROOT.parent

#: Committed fixture profiles. Read-only: copy before handing one to a test.
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures"

#: The one context IRI every conforming document carries.
CONTEXT_IRI = "https://profiles.databio.org/context/v1.jsonld"

ADA = "0000-0002-1825-0097"
HOPPER = "0000-0001-2345-6789"

#: A fixed timestamp, so anything that saves a document stays byte-stable.
NOW = "2026-08-07T12:00:00+00:00"


def now_iso() -> str:
    """A second-resolution UTC timestamp, for markers that want a real clock."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------------------
# Default content for synthetic profiles
# ---------------------------------------------------------------------------

DEFAULT_EXPERTISE = (
    "# Expertise\n\n"
    "## ATAC-seq\n\n"
    "We analyze ATAC-seq data using PEPATAC [smith2021pepatac].\n\n"
    "## Region sets\n\n"
    "ExampleOverlap tests example region enrichment [doe2016example]. "
    "We build region universes.\n"
)

DEFAULT_SOUL = "# Soul\n\n## Mission\n\nMake metadata interoperable.\n"

DEFAULT_SUMMARIES = {
    "paperA": "PEPATAC processes ATAC-seq reads with serial alignment.\n",
    "paperB": "[abstract-only]\nA review on single-cell multi-omics methods.\n",
}

DEFAULT_PAPERS: list[dict] = [
    {"paperId": "test2020a", "title": "A Paper", "year": 2020},
]

DEFAULT_GRANTS: list[dict] = [
    {
        "id": "grantX",
        "name": "A grant on regulatory genomics",
        "abstract": "Funds work on enhancer prediction.",
    },
]

DEFAULT_CV = "# CV\n\n## Education\n\nPhD in genomics, 2015.\n"

DEFAULT_WEB = {
    "1-lab": "# Lab site\n\n## Research\n\nWe study chromatin accessibility.\n",
}


# ---------------------------------------------------------------------------
# Validated document writers (they go through the Pydantic models)
# ---------------------------------------------------------------------------


def write_profile(
    profile_dir: Path,
    *,
    name: str = "Test Researcher",
    rid: str = ADA,
    provenance: str = "third_party",
    **extra: Any,
) -> Path:
    """Write a minimal conforming ``profile.jsonld``.

    ``provenance`` has no default in the format itself; this helper supplies
    ``third_party`` because that is what a test fixture almost always is.
    """
    profile_dir.mkdir(parents=True, exist_ok=True)
    doc = ProfileDocument(name=name, rid=rid, provenance=provenance, **extra)
    path = profile_dir / "profile.jsonld"
    path.write_text(canonical_dumps(doc.model_dump(mode="json")), encoding="utf-8")
    return path


def write_papers(profile_dir: Path, papers: list[dict], *, about: str | None = None) -> Path:
    """Write ``sources/papers.jsonld`` from plain dicts of PaperRecord fields."""
    doc = PapersDocument.model_validate({"about": about, "hasPart": papers})
    path = profile_dir / "sources" / "papers.jsonld"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical_dumps(doc.model_dump(mode="json")), encoding="utf-8")
    return path


def write_grants(profile_dir: Path, grants: list[dict] | None = None) -> Path:
    """Write ``sources/grants.jsonld``: a deep-level, private source."""
    doc = GrantsDocument.model_validate({"hasPart": grants or DEFAULT_GRANTS})
    path = profile_dir / "sources" / "grants.jsonld"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical_dumps(doc.model_dump(mode="json")), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Raw document writers (unvalidated)
# ---------------------------------------------------------------------------


def write_raw_profile(profile_dir: Path, doc: dict) -> Path:
    """Write ``profile.jsonld`` verbatim, bypassing the models.

    For documents that must be malformed, nonconforming, or otherwise unrepresentable
    through ``ProfileDocument``. The deviation belongs in the caller.
    """
    profile_dir.mkdir(parents=True, exist_ok=True)
    path = profile_dir / "profile.jsonld"
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return path


#: A private document's title and summary. Each carries a word used nowhere
#: else, so finding either word in an output means the document reached it. The
#: summary also names :data:`CONCEPT_WORDS`, so it is a near neighbour of a query.
PRIVATE_TITLE = "Aims for the quokkazoic renewal"
PRIVATE_TEXT = " ".join(
    ["We propose that zyxwvutin opens chromatin accessibility at enhancers."] * 4
)
PRIVATE_MARKS = ("quokkazoic", "zyxwvutin")


def private_document(doc_id: str = "dabc123", **fields: Any):
    """One valid ``PrivateDocumentRecord``."""
    from researcher_profiles.schema import PrivateDocumentRecord

    return PrivateDocumentRecord.model_validate(
        {
            "doc_id": doc_id,
            "title": PRIVATE_TITLE,
            "abstract": PRIVATE_TEXT,
            "kind": "specific_aims",
            **fields,
        }
    )


def break_papers(profile_dir: Path) -> Path:
    """Make ``sources/papers.jsonld`` schema-invalid, leaving the tree intact."""
    path = profile_dir / "sources" / "papers.jsonld"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"hasPart": [{"year": "not-a-year"}]}), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Content writers
# ---------------------------------------------------------------------------


def write_personality(
    profile_dir: Path,
    *,
    expertise: str = DEFAULT_EXPERTISE,
    soul: str = DEFAULT_SOUL,
) -> Path:
    """Write ``personality/expertise.md`` and ``personality/SOUL.md``."""
    d = profile_dir / "personality"
    d.mkdir(parents=True, exist_ok=True)
    (d / "expertise.md").write_text(expertise, encoding="utf-8")
    (d / "SOUL.md").write_text(soul, encoding="utf-8")
    return d


def write_summaries(profile_dir: Path, mapping: Mapping[str, str]) -> Path:
    """Write ``sources/summaries/<paper_id>.summary.md`` for each entry."""
    d = profile_dir / "sources" / "summaries"
    d.mkdir(parents=True, exist_ok=True)
    for paper_id, body in mapping.items():
        (d / f"{paper_id}.summary.md").write_text(body, encoding="utf-8")
    return d


def write_cv(profile_dir: Path, text: str = DEFAULT_CV) -> Path:
    """Write ``sources/cv.md``: a deep-level, private source."""
    path = profile_dir / "sources" / "cv.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_web(profile_dir: Path, mapping: Mapping[str, str] | None = None) -> Path:
    """Write ``sources/web/<page_id>.md``: deep-level, private sources."""
    d = profile_dir / "sources" / "web"
    d.mkdir(parents=True, exist_ok=True)
    for page_id, body in (mapping or DEFAULT_WEB).items():
        (d / f"{page_id}.md").write_text(body, encoding="utf-8")
    return d


def write_sqlite_index_stub(profile_dir: Path) -> Path:
    """A ``.cache/embeddings.sqlite`` file that is a marker, not an index.

    Enough for a milestone probe (which asks only whether the file exists);
    never enough to search. A real index comes from ``SqliteEmbeddingIndex.build_index``.
    """
    path = cache_dir(profile_dir) / "embeddings.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"SQLite format 3\x00")
    return path


def write_flat_index_stub(profile_dir: Path) -> Path:
    """An ``embeddings/index.json`` marker for the flat half of the index any-of."""
    path = profile_dir / "embeddings" / "index.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"count": 0, "dim": 0}), encoding="utf-8")
    return path


def refresh_manifest(profile_dir: Path) -> None:
    """Record the directory's actual contents in the profile's manifest."""
    from researcher_profiles.profile import ResearcherProfile

    ResearcherProfile.from_files(profile_dir).build_manifest(write=True)


# ---------------------------------------------------------------------------
# The composite builder: one call per synthetic profile
# ---------------------------------------------------------------------------


def build_profile_dir(
    path: Path,
    *,
    name: str = "Test Researcher",
    rid: str = "0000-0004-4600-113X",
    level: str = "full",
    papers: bool | list[dict] = True,
    personality: bool = True,
    summaries: bool | Mapping[str, str] = True,
    grants: bool | list[dict] = False,
    cv: bool | str = False,
    web: bool | Mapping[str, str] = False,
    index: str | None = None,
    manifest: bool = True,
    **extra: Any,
) -> Path:
    """Materialize the suite's standard built profile at ``path``.

    Every synthetic profile in the suite is one call to this. Flags may be
    ``True`` for the default content or an explicit payload (rows, mapping,
    text).

    ``index`` is ``None | "sqlite" | "flat" | "both"`` and writes **stub** files:
    enough for a milestone probe, never enough to search. A profile with a
    real, searchable index comes from the ``indexed_profile`` fixture, which
    runs ``SqliteEmbeddingIndex.build_index``.
    """
    path.mkdir(parents=True, exist_ok=True)
    write_profile(path, name=name, rid=rid, level=level, **extra)
    if papers:
        write_papers(path, DEFAULT_PAPERS if papers is True else list(papers))
    if personality:
        write_personality(path)
    if summaries:
        write_summaries(path, DEFAULT_SUMMARIES if summaries is True else summaries)
    if grants:
        write_grants(path, None if grants is True else list(grants))
    if cv:
        write_cv(path, DEFAULT_CV if cv is True else cv)
    if web:
        write_web(path, None if web is True else web)
    if index in ("sqlite", "both"):
        write_sqlite_index_stub(path)
    if index in ("flat", "both"):
        write_flat_index_stub(path)
    if index not in (None, "sqlite", "flat", "both"):
        raise ValueError(f"index must be None|sqlite|flat|both, got {index!r}")
    if manifest:
        refresh_manifest(path)
    return path


# ---------------------------------------------------------------------------
# Copying
# ---------------------------------------------------------------------------


def copy_profile_tree(src: Path, dest: Path, *, drop_index: bool = True) -> Path:
    """Copy a profile directory and (by default) strip any prebuilt index.

    Tests always build their own index so a stale one from the source tree
    cannot decide the outcome.
    """
    shutil.copytree(src, dest, symlinks=False)
    if drop_index:
        sqlite = cache_dir(dest) / "embeddings.sqlite"
        if sqlite.exists():
            sqlite.unlink()
    return dest


def copy_fixture(
    slug: str, dest_root: Path, *, with_build: bool = True, drop_index: bool = False
) -> Path:
    """Copy ``tests/fixtures/<slug>`` into ``dest_root`` and return the copy.

    The sibling build sidecar (``tests/fixtures/.build/<slug>``) comes along by
    default: it lives outside the content tree but it is part of the committed
    fixture, and code under test reads it through ``profile.build_state``. Pass
    ``with_build=False`` for a content-root-only copy.
    """
    src = FIXTURE_DIR / slug
    if not src.is_dir():
        raise FileNotFoundError(f"no such fixture profile: {src}")
    dest_root.mkdir(parents=True, exist_ok=True)
    dest = copy_profile_tree(src, dest_root / slug, drop_index=drop_index)
    if with_build:
        src_build = build_dir_for(src)
        if src_build.exists():
            shutil.copytree(src_build, build_dir_for(dest))
    return dest


def tree_digest(root: Path) -> str:
    """A digest of every file under ``root``: path and bytes."""
    h = hashlib.sha256()
    for f in sorted(p for p in root.rglob("*") if p.is_file()):
        h.update(str(f.relative_to(root)).encode("utf-8"))
        h.update(b"\0")
        h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class FakeBackend:
    """Deterministic backend producing FINITE, normalized vectors.

    Byte-normalized rather than hash-float-unpacked: unpacking a sha256 digest
    as float32 occasionally yields NaN, which sqlite-vec tolerates but which
    breaks exact numeric round-trip asserts on the flat export.
    """

    def __init__(self, name: str = "fake:tiny", dim: int = 16):
        self.name = name
        self.dim = dim

    def embed(self, texts):
        out = []
        for t in texts:
            h = hashlib.sha256(t.encode("utf-8")).digest()
            vals = [(h[i % len(h)] / 255.0) - 0.5 for i in range(self.dim)]
            mag = sum(x * x for x in vals) ** 0.5 or 1.0
            out.append([x / mag for x in vals])
        return out


#: Word -> concept dimension for :class:`ConceptBackend`. Dimension 7 is a
#: small constant so no text embeds to the zero vector.
CONCEPT_WORDS = {
    0: "chromatin accessibility atac nucleosome nucleosomes open",
    1: "transcription transcriptional enhancer enhancers regulation regulatory switched genes",
    2: "methylation epigenetic",
    3: "metadata standards reproducible",
    4: "region enrichment sets lola",
    5: "nuclei intact lysis membrane",
    6: "protein folding",
}


class ConceptBackend:
    """A tiny meaning-aware encoder: embeds by counting concept words.

    Two texts that share no word but name the same concept ("how genes get
    switched on", "transcriptional regulation") point the same way, and a
    symbol outside the vocabulary (``GATA1``) points nowhere in particular.
    That is what a paraphrase-versus-keyword search test needs and
    :class:`FakeBackend`'s hash vectors cannot give.
    """

    def __init__(self, name: str = "fake:concept", dim: int = 8):
        import re

        self.name = name
        #: At least 8; dimensions past the eighth stay zero, so a wider
        #: ConceptBackend can stand in for a real model's vector size.
        self.dim = max(8, dim)
        self._word = {w: d for d, ws in CONCEPT_WORDS.items() for w in ws.split()}
        self._tok = re.compile(r"\w+")

    def embed(self, texts):
        out = []
        for t in texts:
            v = [0.0] * self.dim
            v[7] = 0.1
            for w in self._tok.findall(t.lower()):
                if w in self._word:
                    v[self._word[w]] += 1.0
            n = sum(x * x for x in v) ** 0.5
            out.append([x / n for x in v])
        return out


def patch_embedding_backends(mp, backend):
    """Route every embedding-backend lookup in the SDK to ``backend``.

    ``mp`` is a ``pytest.MonkeyPatch`` (a fixture's, or ``MonkeyPatch.context()``).
    """
    import researcher_profiles.analytics.centroids as centroids
    import researcher_profiles.api._semantic as semantic
    import researcher_profiles.embeddings as embeddings
    import researcher_profiles.embeddings.backends as backends
    import researcher_profiles.embeddings.cache as cache
    import researcher_profiles.embeddings.profile_vec as profile_vec

    mp.delenv("RESEARCHER_PROFILES_EMBEDDING_BACKEND", raising=False)
    for mod in (backends, embeddings, cache, centroids, profile_vec):
        mp.setattr(mod, "get_backend", lambda spec=None, **kw: backend)
    mp.setattr(semantic, "_query_backend", lambda store: backend)
    return backend


#: The base URL every ``tei:`` test backend talks to (never resolved: the
#: transport is a :class:`TeiEmulator`).
TEI_URL = "https://embed.test/tei/all-MiniLM-L6-v2"

#: Embed API's real ``GET /info`` body for all-MiniLM-L6-v2 (``routers/tei.py``).
TEI_INFO = {
    "model_id": "sentence-transformers/all-MiniLM-L6-v2",
    "model_sha": None,
    "model_dtype": "float32",
    "served_model_name": "all-MiniLM-L6-v2",
    "model_type": {"embedding": {"pooling": "mean"}},
    "max_concurrent_requests": 0,
    "max_input_length": 256,
    "max_batch_tokens": 256 * 32,
    "max_batch_requests": None,
    "max_client_batch_size": 64,
    "auto_truncate": True,
    "tokenization_workers": 1,
    "version": "0.0.0",
    "sha": None,
    "docker_label": None,
}


@dataclass
class TeiRequest:
    """One request a :class:`TeiEmulator` received."""

    method: str
    #: ``"info"`` or ``"embed"``: the route under the base URL.
    route: str
    url: str
    #: The ``inputs`` sent to ``/embed`` (``[]`` for ``/info``).
    inputs: list
    body: Any
    headers: dict
    #: ``request.extensions["timeout"]``: ``{"connect", "read", "write", "pool"}``.
    timeout: dict


class TeiEmulator:
    """A TEI server (Embed API's per-model route) for ``httpx.MockTransport``.

    ``GET /info`` answers :data:`TEI_INFO` (with ``info`` overrides), and
    ``POST /embed`` answers ``encoder.embed(inputs)`` (384-d hash vectors by
    default). Every request is recorded in :attr:`requests`.

    Scripted answers replace the normal ones. Each is an ``httpx.Response``
    factory ``(request) -> Response``, or an ``httpx`` exception class to
    raise: :attr:`embed_queue` answers the next ``/embed`` requests in order,
    then :attr:`embed_default` (``None``: real vectors) answers the rest;
    :attr:`info_answer` (``None``: the body) answers every ``/info``.

    :meth:`sleep` and :meth:`clock` stand in for embedclient's ``_sleep`` and
    ``_monotonic``: time moves only when the backend sleeps, and every wait is
    kept in :attr:`sleeps`.
    """

    def __init__(self, encoder=None, *, info: Mapping[str, Any] | None = None):
        self.encoder = encoder if encoder is not None else FakeBackend(dim=384)
        self.info = {**TEI_INFO, **(info or {})}
        self.requests: list[TeiRequest] = []
        self.embed_queue: list = []
        self.embed_default = None
        self.info_answer = None
        self.sleeps: list[float] = []
        self.now = 1000.0
        #: Names of local backends that tried to load a model (the
        #: ``tei_server`` fixture refuses and records them).
        self.local_loads: list[str] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now

    def routes(self) -> list[str]:
        """The route of every request so far, in order."""
        return [r.route for r in self.requests]

    def __call__(self, request):
        import httpx

        body = json.loads(request.content) if request.content else None
        route = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        inputs = list(body.get("inputs") or []) if isinstance(body, dict) else []
        self.requests.append(
            TeiRequest(
                method=request.method,
                route=route,
                url=str(request.url),
                inputs=inputs,
                body=body,
                headers=dict(request.headers),
                timeout=dict(request.extensions.get("timeout") or {}),
            )
        )
        if route == "info" and request.method == "GET":
            answer = self.info_answer
            if answer is None:
                return httpx.Response(200, json=self.info)
        elif route == "embed" and request.method == "POST":
            answer = self.embed_queue.pop(0) if self.embed_queue else self.embed_default
            if answer is None:
                return httpx.Response(200, json=self.encoder.embed(inputs))
        else:
            return httpx.Response(404, json={"error": "Not Found", "error_type": "Validation"})
        if isinstance(answer, type) and issubclass(answer, Exception):
            raise answer("emulated failure", request=request)
        return answer(request)


def tei_answer(status: int, *, json_body: Any = None, headers: Mapping[str, str] | None = None):
    """A :class:`TeiEmulator` answer factory: ``status`` with an optional JSON body."""

    def _answer(request):
        import httpx

        kw = {"json": json_body} if json_body is not None else {}
        return httpx.Response(status, headers=dict(headers or {}), **kw)

    return _answer


def use_tei_env(mp, *, key: str | None = None, url: str | None = TEI_URL) -> None:
    """Set the environment a ``tei:all-MiniLM-L6-v2`` process runs with."""
    mp.setenv("RESEARCHER_PROFILES_EMBEDDING_BACKEND", "tei:all-MiniLM-L6-v2")
    if url is not None:
        mp.setenv("EMBEDDING_DENSE_URL", url)
    mp.setenv("EMBEDDING_API_KEY", key if key is not None else "ems_test")


def fake_llm_response(
    text: str = "reply",
    *,
    model: str = "claude-sonnet-4-6",
    usage: dict | None = None,
    request_id: str = "req_test_123",
):
    """An ``LLMResponse`` literal with a plausible usage block."""
    from unittest.mock import MagicMock

    from researcher_profiles import LLMResponse

    return LLMResponse(
        text=text,
        model=model,
        usage=usage
        or {
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_creation_input_tokens": 80,
            "cache_read_input_tokens": 0,
        },
        stop_reason="end_turn",
        raw=MagicMock(),
        request_id=request_id,
    )


def stub_llm(profile, response_text: str | None = None):
    """Attach a stubbed LLM client + no-op ``index.search``; return the fake client.

    With ``response_text`` the client answers every ``.complete`` with it; without,
    the mock is left unprimed so a test can assert the LLM was never called.
    """
    from unittest.mock import MagicMock

    from researcher_profiles import LLMClient

    fake = MagicMock(spec=LLMClient)
    if response_text is not None:
        fake.complete.return_value = fake_llm_response(response_text)
    object.__setattr__(profile, "_llm_client", fake)
    profile.index.search = MagicMock(return_value=[])  # type: ignore[method-assign]
    return fake


# ---------------------------------------------------------------------------
# Archives and the HTTP client
# ---------------------------------------------------------------------------


def add_fulltext_pdf(profile_dir: Path) -> Path:
    """Plant a publisher-copyrighted PDF the archive boundary must withhold."""
    papers = profile_dir / "sources" / "papers"
    papers.mkdir(parents=True, exist_ok=True)
    path = papers / "paper-001.pdf"
    path.write_bytes(b"%PDF-1.4 fake fulltext")
    return path


def tar_names(data: bytes) -> set[str]:
    """The member names of a gzipped tarball."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        return {m.name for m in tf.getmembers()}


def tar_gz_of_dir(src: Path) -> bytes:
    """A gzipped tarball of a directory's contents, ``profile.jsonld`` at the root."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for child in sorted(src.iterdir()):
            tf.add(child, arcname=child.name)
    return buf.getvalue()


def remote_from_app(app, slug: str = "jane-doe"):
    """Build an ``ApiArtifactStorage``-backed profile that talks to the in-process app
    using a starlette TestClient (which is itself an httpx.Client)."""
    from fastapi.testclient import TestClient

    from researcher_profiles import ResearcherProfile
    from researcher_profiles.client import ApiArtifactStorage

    http = TestClient(app)
    return ResearcherProfile(
        ApiArtifactStorage(slug=slug, base_url="http://testserver", client=http)
    )


# ---------------------------------------------------------------------------
# Publish / serve
# ---------------------------------------------------------------------------


def new_sql_store(url: str = "sqlite://"):
    """A ``SqlProfileStore`` with its tables created (in-memory by default)."""
    from researcher_profiles.store.sql import SqlProfileStore

    store = SqlProfileStore(url)
    store.create_all()
    return store


class SqliteEnginePool:
    """In-memory SQLite engines that outlive one test, for fast new SQL stores.

    SQLAlchemy compiles each statement once per engine, so a store on a new
    engine spent about half its first write compiling SQL. ``take`` hands out
    an engine that has already done that, emptied back to just the created
    ``rp_*`` tables by copying a template database over it. ``give_back``
    returns engines once the test that took them is over.
    """

    def __init__(self):
        self._free: list = []
        self._empty = None

    def take(self, snapshot=None):
        """A free engine holding a copy of ``snapshot`` (default: just the empty tables)."""
        from researcher_profiles.store.sql import SqlProfileStore

        if self._empty is None:
            self._empty = self.snapshot(new_sql_store().engine)
        # Built the way SqlProfileStore("sqlite://") builds its own engine.
        engine = self._free.pop() if self._free else SqlProfileStore("sqlite://").engine
        with engine.connect() as dst:
            (snapshot or self._empty).backup(dst.connection.driver_connection)
        return engine

    @staticmethod
    def snapshot(engine):
        """A copy of what ``engine``'s database holds now, for ``take`` to start from."""
        import sqlite3

        copy = sqlite3.connect(":memory:", check_same_thread=False)
        with engine.connect() as src:
            src.connection.driver_connection.backup(copy)
        return copy

    def give_back(self, engines) -> None:
        self._free.extend(engines)


def tier_from_header(request):
    """Caller resolver: the caller's tier comes from the ``X-Tier`` header."""
    from researcher_profiles.api.caller import Caller

    return Caller(tier=request.headers.get("X-Tier", "public"))


def profile_about(store, rid: str):
    """The one profile ``store`` holds about ``rid`` (a rid is not a ref)."""
    about = store.profiles_about(rid)
    assert len(about) == 1, f"expected one profile about {rid!r}, got {about!r}"
    return store.get(about[0].ref)
