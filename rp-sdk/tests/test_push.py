"""The push and archive surface: ``api/routers/push.py`` and ``api/upload.py``.

``PUT /api/v1/profiles/{slug}`` (tarball and JSON), ``GET .../archive``,
``/capabilities``, and the spec-whitelist archive builder. The client side of
push (``push_profile``) is tested in test_client.py.
"""

import functools
import io
import json
import re
import tarfile
from pathlib import Path

import pytest

from researcher_profiles.client import (
    push_profile,
)
from researcher_profiles.schema import SEED_PAPERS_URL, ProfilePath

from .factories import (
    FIXTURE_DIR,
    PRIVATE_TEXT,
    add_fulltext_pdf,
    private_document,
    tar_names,
)

SLUG = "jane-doe"


OTHER = "john-smith"


def _tar_with_symlink() -> bytes:
    """A tarball whose second member is a symlink escaping to /etc/passwd."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        data = b"name: X\n"
        info = tarfile.TarInfo(name="profile.jsonld")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo(name="escape")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tf.addfile(link)
    return buf.getvalue()


def _tar_of_dir(src: Path) -> bytes:
    """Gzipped tar of a directory's CONTENTS (``profile.jsonld`` at tar root)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for child in sorted(src.iterdir()):
            tf.add(child, arcname=child.name)
    return buf.getvalue()


@functools.cache
def _other_tar() -> bytes:
    """The read-only OTHER fixture tarred once for the whole module."""
    return _tar_of_dir(FIXTURE_DIR / OTHER)


def _tar_of_members(members) -> bytes:
    """Gzipped tar built member-by-member, so a test can plant a hostile name."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class TestPush:
    """``PUT /api/v1/profiles/{slug}`` with a tarball."""

    def test_push_new_profile_appears_live(self, api_client):
        r = api_client.put(f"/api/v1/profiles/{OTHER}", content=_other_tar())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["slug"] == OTHER
        assert body["name"]
        assert body["indexed"] is False  # fixture has no embeddings.sqlite

        slugs = [x["slug"] for x in api_client.get("/api/v1/profiles").json()["results"]]
        assert OTHER in slugs
        assert api_client.get(f"/api/v1/profiles/{OTHER}").status_code == 200

    def test_a_sql_push_replace_keeps_the_record(self, make_api_client, empty_sql_store):
        http = make_api_client(empty_sql_store)
        first = http.put(f"/api/v1/profiles/{OTHER}", content=_other_tar())
        assert first.status_code == 200, first.text
        pid = empty_sql_store.profile_id_for(OTHER)
        again = http.put(f"/api/v1/profiles/{OTHER}", content=_other_tar())
        assert again.status_code == 200, again.text
        assert empty_sql_store.profile_id_for(OTHER) == pid

    def test_push_overwrites_existing_profile(
        self, api_client, fixture_profiles_root, fixture_profile
    ):
        root = fixture_profiles_root(SLUG)
        # Warm the cache with the original profile.
        orig_name = api_client.get(f"/api/v1/profiles/{SLUG}").json()["fields"]["name"]

        staged = fixture_profile(SLUG)
        py = (staged / "profile.jsonld").read_text()
        assert orig_name in py
        (staged / "profile.jsonld").write_text(py.replace(orig_name, "Renamed Person"))

        r = api_client.put(f"/api/v1/profiles/{SLUG}", content=_tar_of_dir(staged))
        assert r.status_code == 200, r.text
        assert r.json()["name"] == "Renamed Person"
        # The cached profile object was evicted -> reads reflect the new content.
        d = api_client.get(f"/api/v1/profiles/{SLUG}").json()
        assert d["fields"]["name"] == "Renamed Person"
        # No leftover staging/backup dirs in the profiles root or the listing.
        leftovers = [p.name for p in root.iterdir() if p.name.startswith((".upload-", ".old-"))]
        assert leftovers == []

    @pytest.mark.parametrize(
        "slug, make_body, detail",
        [
            ("Bad_Slug", lambda: _other_tar(), "invalid slug"),
            (OTHER, lambda: _tar_of_members({"notes.md": b"hello"}), "profile.jsonld"),
            (
                OTHER,
                lambda: _tar_of_members({"profile.jsonld": b"name: X\n", "../evil.txt": b"pwned"}),
                "not a usable file name",
            ),
            (
                OTHER,
                lambda: _tar_of_members(
                    {"profile.jsonld": b"name: X\n", "/tmp/evil.txt": b"pwned"}
                ),
                None,
            ),
            (OTHER, _tar_with_symlink, "only plain files"),
            (OTHER, lambda: b"not a tarball", None),
        ],
        ids=[
            "bad-slug",
            "missing-profile-document",
            "path-traversal",
            "absolute-path",
            "symlink-member",
            "garbage-body",
        ],
    )
    def test_push_rejects_bad_upload(self, api_client, slug, make_body, detail):
        """Every malformed or hostile upload is a 400, never a 5xx or a partial write."""
        r = api_client.put(f"/api/v1/profiles/{slug}", content=make_body())
        assert r.status_code == 400
        if detail is not None:
            assert detail in r.json()["detail"]

    def test_push_size_cap(self, make_api_client, fixture_profiles_root):
        c = make_api_client(fixture_profiles_root(SLUG), max_upload_bytes=1024)
        r = c.put(
            f"/api/v1/profiles/{OTHER}",
            content=_other_tar(),
        )
        assert r.status_code == 413

    def test_push_requires_token_when_configured(self, make_api_client, fixture_profiles_root):
        c = make_api_client(fixture_profiles_root(SLUG), token="sekrit")
        r = c.put(
            f"/api/v1/profiles/{OTHER}",
            content=_other_tar(),
        )
        assert r.status_code == 401
        r = c.put(
            f"/api/v1/profiles/{OTHER}",
            content=_other_tar(),
            headers={"Authorization": "Bearer sekrit"},
        )
        assert r.status_code == 200

    def test_failed_push_leaves_existing_profile_intact(self, api_client):
        orig = api_client.get(f"/api/v1/profiles/{SLUG}").json()
        r = api_client.put(
            f"/api/v1/profiles/{SLUG}",
            content=_tar_of_members({"profile.jsonld": b": not [valid yaml\n"}),
        )
        assert r.status_code == 400
        assert api_client.get(f"/api/v1/profiles/{SLUG}").json() == orig

    def test_push_moves_the_write_generation_and_drops_disk_caches(
        self, api_client, fixture_profiles_root
    ):
        """A profile pushed after a /match must appear in later matches: the push moves the store generation."""
        reg_dir = fixture_profiles_root(SLUG) / ".cache"
        reg_dir.mkdir()
        (reg_dir / "centroids.npz").write_bytes(b"stale")
        (reg_dir / "topics.json").write_text("{}")

        app = api_client.app
        store = app.state.service.store
        before = store.generation
        roster = store._rostered()
        assert roster.slugs == [SLUG]

        r = api_client.put(
            f"/api/v1/profiles/{OTHER}",
            content=_other_tar(),
        )
        assert r.status_code == 200
        assert store.generation > before
        # Nobody called invalidate: the stamp moved, so the roster rebuilt.
        assert store._rostered() is not roster
        assert store._rostered().slugs == sorted([SLUG, OTHER])
        assert not (reg_dir / "centroids.npz").exists()
        assert not (reg_dir / "topics.json").exists()

    def test_push_strips_non_spec_html(self, api_client, fixture_profile):
        """A sources/html/ scrape on disk never reaches the server via push."""
        src = fixture_profile(OTHER)
        html_dir = src / "sources" / "html"
        html_dir.mkdir(parents=True, exist_ok=True)
        (html_dir / "big.html").write_text("<html>" + "x" * 200000 + "</html>")

        result = push_profile("http://testserver", src, client=api_client)
        assert result.summary["slug"] == OTHER
        # ...and the preflight said so before the bytes moved.
        assert result.plan.dropped["not_in_spec"] == ["sources/html/big.html"]

        # The pushed-and-swapped profile on the server carries no sources/html/.
        server_profile = api_client.app.state.store.root / OTHER
        assert not (server_profile / "sources" / "html").exists()
        assert (server_profile / "profile.jsonld").is_file()


_LOCAL_RID_RE = re.compile(r"^local:[a-z0-9][a-z0-9-]*-[0-9a-f]{6}$")


class TestJsonUpsertAndMint:
    """``PUT`` with ``application/json``: document-only upsert, ``If-Match``, ``local:`` rid minting."""

    def test_json_create_then_replace(self, make_api_client, tmp_path):
        c = make_api_client(tmp_path)
        body = {"name": "Ada Lovelace", "rid": "local:ada-a1b2c3", "provenance": "synthetic"}
        r = c.put("/api/v1/profiles/ada", json=body)
        assert r.status_code == 200, r.text
        payload = r.json()
        # PushResponse shape.
        assert payload["slug"] == "ada"
        assert payload["rid"] == "local:ada-a1b2c3"
        assert payload["name"] == "Ada Lovelace"
        assert "level" in payload
        assert payload["indexed"] is False  # JSON upsert never carries an index
        assert c.get("/api/v1/profiles/ada").json()["fields"]["name"] == "Ada Lovelace"

        # Replace: same slug + rid, new name.
        body["name"] = "Ada, Countess of Lovelace"
        r = c.put("/api/v1/profiles/ada", json=body)
        assert r.status_code == 200, r.text
        assert c.get("/api/v1/profiles/ada").json()["fields"]["name"] == (
            "Ada, Countess of Lovelace"
        )

    @pytest.mark.parametrize(
        ("path", "body", "status"),
        [
            # a malformed rid passes the mint check but fails ProfileDocument validation
            ("ada", {"name": "Ada", "rid": "not-a-valid-rid", "provenance": "synthetic"}, 422),
            (
                "Bad_Slug",
                {"name": "Ada", "rid": "local:ada-a1b2c3", "provenance": "synthetic"},
                400,
            ),
            ("ada", {"name": "Ada", "provenance": "synthetic"}, 400),
            ("ada", {"name": "", "mintLocalRid": True, "provenance": "synthetic"}, 400),
            (
                "ada",
                {
                    "name": "Ada",
                    "rid": "local:ada-a1b2c3",
                    "mintLocalRid": True,
                    "provenance": "synthetic",
                },
                400,
            ),
        ],
        ids=[
            "invalid-rid-422",
            "bad-slug",
            "no-rid-no-opt-in",
            "mint-empty-name",
            "rid-and-mint-flag",
        ],
    )
    def test_json_upsert_rejected(self, make_api_client, tmp_path, path, body, status):
        r = make_api_client(tmp_path).put(f"/api/v1/profiles/{path}", json=body)
        assert r.status_code == status, r.text

    def test_if_match_conflict_returns_409_with_current_hash(self, make_api_client, tmp_path):
        c = make_api_client(tmp_path)
        body = {"name": "Ada Lovelace", "rid": "local:ada-a1b2c3", "provenance": "synthetic"}
        assert c.put("/api/v1/profiles/ada", json=body).status_code == 200
        current = c.get("/api/v1/profiles/ada").json()["content_hash"]

        body["name"] = "Someone Else"
        r = c.put(
            "/api/v1/profiles/ada",
            json=body,
            headers={"If-Match": "sha256:stale-and-wrong"},
        )
        assert r.status_code == 409, r.text
        assert r.headers["X-RP-Content-Hash"] == current

        # A matching If-Match is accepted.
        r = c.put("/api/v1/profiles/ada", json=body, headers={"If-Match": current})
        assert r.status_code == 200, r.text

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            (
                "/api/v1/profiles/ada",
                {"name": "Ada Lovelace", "mintLocalRid": True, "provenance": "synthetic"},
            ),
            (
                "/api/v1/profiles/grace?mint=local",
                {"name": "Grace Hopper", "provenance": "synthetic"},
            ),
        ],
        ids=["json-flag", "query-param"],
    )
    def test_mint_local_rid(self, make_api_client, tmp_path, path, body):
        r = make_api_client(tmp_path).put(path, json=body)
        assert r.status_code == 200, r.text
        assert _LOCAL_RID_RE.match(r.json()["rid"])

    def test_a_non_json_body_still_takes_the_tarball_path(self, make_api_client, tmp_path):
        """Content-Type dispatch must not break the tarball push."""
        c = make_api_client(tmp_path)
        r = c.put(f"/api/v1/profiles/{OTHER}", content=_other_tar())
        assert r.status_code == 200, r.text
        assert c.get(f"/api/v1/profiles/{OTHER}").status_code == 200


class TestArchive:
    """The archive endpoint and the spec-whitelist archive builder."""

    def test_archive_endpoint_headers(self, make_api_client, server_root_with_pdf):
        http = make_api_client(server_root_with_pdf)
        resp = http.get(f"/api/v1/profiles/{SLUG}/archive")
        assert resp.status_code == 200
        assert resp.headers["X-RP-Archive-Digest"]
        assert resp.headers["X-RP-Archive-Tier"] == "public"
        assert "attachment" in resp.headers["content-disposition"]

    def test_archive_404_for_unknown_slug(self, make_api_client, server_root_with_pdf):
        http = make_api_client(server_root_with_pdf)
        assert http.get("/api/v1/profiles/nobody/archive").status_code == 404

    def test_archive_drops_non_spec_members(self, fixture_profile) -> None:
        """A stale sources/html/ (and other cruft) never reaches the tarball."""
        from researcher_profiles.api.upload import build_profile_archive

        src = fixture_profile(SLUG)
        # Scrape residue + assorted non-spec cruft on disk.
        (src / "sources" / "html").mkdir(parents=True, exist_ok=True)
        (src / "sources" / "html" / "big.html").write_text("<html>" + "x" * 100000 + "</html>")
        (src / "sources" / "works.json").write_text("[]")  # non-spec file
        (src / "scratch.txt").write_text("not a profile member")

        names = tar_names(build_profile_archive(src, include_fulltext=True).data)

        # No non-spec member survives.
        assert not any(n.startswith("sources/html") for n in names)
        assert "sources/works.json" not in names
        assert "scratch.txt" not in names
        # Documented members are kept.
        assert "profile.jsonld" in names
        # Pushing a profile publishes the RECORD, not the build: the sidecar with
        # download attempts, rejection reasons, and verification bookkeeping never
        # leaves this machine.
        assert "meta/build_state.json" not in names
        assert not any(
            n.startswith("meta/") and n != "meta" for n in names if n != "meta/embeddings.sqlite"
        )
        assert any(n.startswith("sources/papers/") for n in names)
        assert "sources/papers.jsonld" in names
        assert any(n.startswith("sources/summaries/") for n in names)

    @pytest.mark.parametrize(
        "archive_kwargs, expect_papers",
        [
            ({"include_fulltext": True}, True),
            ({"include_fulltext": False}, False),
            # The shared builder's *default* is the safe one, not the permissive
            # one. Every archive that leaves this machine is built here; a caller
            # who says nothing about fulltext must not end up redistributing it.
            ({}, False),
        ],
        ids=["include-fulltext", "exclude-fulltext", "default-no-kwarg"],
    )
    def test_archive_fulltext_gate(self, fixture_profile, archive_kwargs, expect_papers) -> None:
        """The gate is copyright-scoped: it drops sources/papers/ and nothing else."""
        from researcher_profiles.api.upload import build_profile_archive

        src = fixture_profile(SLUG)
        (src / "index.html").write_text("<html>rendered profile page</html>")

        names = tar_names(build_profile_archive(src, **archive_kwargs).data)

        assert any(n.startswith("sources/papers/") for n in names) is expect_papers
        assert "index.html" in names  # a manifest part (role html), so it ships
        # Scoped to sources/papers/ only; summaries + metadata always remain.
        assert "profile.jsonld" in names
        assert "sources/papers.jsonld" in names
        assert any(n.startswith("sources/summaries/") for n in names)

    def test_archive_reports_what_it_dropped(self, fixture_profile) -> None:
        """Every exclusion is named, by reason. Silent is how a user loses work."""
        from researcher_profiles.api.upload import build_profile_archive

        src = fixture_profile(SLUG)
        (src / "sources" / "html").mkdir(parents=True, exist_ok=True)
        (src / "sources" / "html" / "scrape.html").write_text("<html></html>")
        (src / "scratch.txt").write_text("not a profile member")
        (src / "cache").mkdir()  # pre-rename .cache/
        (src / "cache" / "embeddings.sqlite").write_bytes(b"not really sqlite")
        (src / ".git").mkdir()
        (src / ".git" / "HEAD").write_text("ref: refs/heads/main\n")

        archive = build_profile_archive(src)

        assert archive.dropped["legacy_cache"] == ["cache/embeddings.sqlite"]
        assert archive.dropped["fulltext"] == [
            "sources/papers/doe2016example.md",
            "sources/papers/doe2019methods.md",
        ]
        not_in_spec = archive.dropped["not_in_spec"]
        assert "sources/html/scrape.html" in not_in_spec
        assert "scratch.txt" in not_in_spec
        # A non-member top-level directory is reported as itself, not walked:
        # a profile that is also a git checkout must not drown the report.
        assert ".git/" in not_in_spec
        assert ".git/HEAD" not in not_in_spec
        # members is what the tarball actually holds, and agrees with it.
        assert archive.members == tar_names(archive.data)
        assert "profile.jsonld" in archive.members
        assert not (set(archive.members) & set(not_in_spec))

    def test_archive_only_ships_the_named_files(self, fixture_profile) -> None:
        """``only=`` is the document plus exactly what was asked for."""
        from researcher_profiles.api.upload import build_profile_archive

        src = fixture_profile(SLUG)

        archive = build_profile_archive(src, only=["sources/papers.jsonld"])

        assert tar_names(archive.data) == {"profile.jsonld", "sources/papers.jsonld"}
        assert archive.members == {"profile.jsonld", "sources/papers.jsonld"}
        assert archive.dropped == {}  # nothing was dropped; the rest was not asked for

    @pytest.mark.parametrize(
        "only, match",
        [
            (["sources/nope.jsonld"], "not a file in the profile"),
            (["scratch.txt"], "not a profile member"),
            (["sources/papers/doe2016example.md"], "include_fulltext"),
        ],
        ids=["missing", "not-a-member", "withheld-fulltext"],
    )
    def test_archive_only_refuses_a_path_it_cannot_ship(self, fixture_profile, only, match) -> None:
        """Naming a file and watching it vanish is the bug ``only=`` replaces."""
        from researcher_profiles.api.upload import build_profile_archive

        src = fixture_profile(SLUG)
        (src / "scratch.txt").write_text("not a profile member")

        with pytest.raises(ValueError, match=match):
            build_profile_archive(src, only=only)


class TestPushCopyrightBoundary:
    """The server must not rely on the client: ingest trims fulltext unless the operator opts in."""

    @pytest.fixture
    def push_src(self, fixture_profile) -> Path:
        """A local profile directory carrying a copyrighted fulltext PDF."""
        src = fixture_profile(SLUG)
        add_fulltext_pdf(src)
        return src

    @pytest.fixture
    def push_target(self, tmp_path: Path) -> Path:
        root = tmp_path / "push-target"
        root.mkdir()
        return root

    @pytest.mark.parametrize(
        "client_kwargs, expect_stored_fulltext",
        [
            # Server-side enforcement: a client that sends fulltext anyway is
            # trimmed. The boundary must not depend on the client behaving.
            ({}, False),
            # accept_fulltext=True is the operator's call: what the registry STORES.
            ({"accept_fulltext": True}, True),
        ],
        ids=["strips-on-ingest", "accepts-when-operator-opts-in"],
    )
    def test_server_ingest_fulltext_gate(
        self,
        make_api_client,
        push_src: Path,
        push_target: Path,
        client_kwargs,
        expect_stored_fulltext,
    ) -> None:
        """What the server keeps on ingest is the operator's call, not the client's."""
        from researcher_profiles.api.upload import build_profile_archive

        payload = build_profile_archive(push_src, include_fulltext=True).data
        assert "sources/papers/paper-001.pdf" in tar_names(payload)  # client sent it

        http = make_api_client(push_target, **client_kwargs)
        resp = http.put(
            f"/api/v1/profiles/{SLUG}",
            content=payload,
            headers={"Content-Type": "application/gzip"},
        )

        assert resp.status_code == 200
        stored = push_target / SLUG
        pdf = stored / "sources" / "papers" / "paper-001.pdf"
        if expect_stored_fulltext:
            assert pdf.is_file()
        else:
            assert not pdf.exists()
        assert (stored / "profile.jsonld").is_file()
        # Non-fulltext members survive either way.
        assert (stored / "sources" / "papers.jsonld").is_file()


# The jane-doe fixture's extracted paper text, profile-relative.
_JANE_FULLTEXT = ("sources/papers/doe2016example.md", "sources/papers/doe2019methods.md")
#: The flat search index: its own entry, and the two files it is read with.
_INDEX = "embeddings/index.json"


def _put_archive(http, payload: bytes, **params):
    return http.put(
        f"/api/v1/profiles/{SLUG}",
        content=payload,
        headers={"Content-Type": "application/gzip"},
        params=params or None,
    )


def _stored_files(server_root: Path) -> set[str]:
    """Every profile-relative file the server's live directory holds."""
    live = server_root / SLUG
    return {p.relative_to(live).as_posix() for p in live.rglob("*") if p.is_file()}


class TestPushKeepsWithheld:
    """A push is a filtered view of the sender's directory, not the whole of it.

    ``build_profile_archive`` withholds fulltext by default, so absence from
    the tarball must not read as "delete": under the default ``?mode=replace``
    the server keeps the fulltext and index files it already holds when the
    archive carries none of that class. ``?mode=merge`` keeps every omitted
    file; ``?mode=prune`` keeps none.
    """

    @pytest.fixture
    def empty_server_root(self, tmp_path: Path) -> Path:
        # Not ``tmp_path`` itself: ``fixture_profile`` writes the sender's copy
        # there, and the server's live directory must be a different tree.
        root = tmp_path / "server"
        root.mkdir()
        return root

    @pytest.fixture
    def src(self, fixture_profile, fake_backend) -> Path:
        """A local jane-doe carrying fulltext and a built index, both forms of it."""
        from researcher_profiles.embeddings import build_index, write_flat_export
        from researcher_profiles.store import FilesystemProfileStore

        src = fixture_profile(SLUG, drop_index=True)
        build_index(src)
        write_flat_export(src)
        # ``rp manifest --write``, as a build leaves the folder.
        FilesystemProfileStore(src.parent).get(src.name).build_manifest(write=True)
        return src

    @pytest.fixture
    def full_push(self, src: Path) -> bytes:
        """Push A: everything, fulltext and index included."""
        from researcher_profiles.api.upload import build_profile_archive

        payload = build_profile_archive(src, include_fulltext=True).data
        names = tar_names(payload)
        assert set(_JANE_FULLTEXT) <= names and _INDEX in names
        assert not any(n.startswith(".cache/") for n in names)
        return payload

    @pytest.fixture
    def only_push(self, src: Path) -> bytes:
        """Push C: the ``rp push --only sources/papers.jsonld`` view."""
        from researcher_profiles.api.upload import build_profile_archive

        payload = build_profile_archive(src, only=["sources/papers.jsonld"]).data
        assert tar_names(payload) == {"profile.jsonld", "sources/papers.jsonld"}
        return payload

    @pytest.fixture
    def bare_push(self, src: Path) -> bytes:
        """Push B: the default ``rp push`` view, no fulltext and no index."""
        import shutil

        from researcher_profiles.api.upload import build_profile_archive

        shutil.rmtree(src / "embeddings")
        payload = build_profile_archive(src, include_fulltext=False).data
        names = tar_names(payload)
        assert not any(n.startswith("sources/papers/") for n in names)
        assert _INDEX not in names
        return payload

    def test_a_bare_push_keeps_the_live_fulltext_and_index(
        self, make_api_client, empty_server_root, full_push, bare_push
    ):
        http = make_api_client(empty_server_root, accept_fulltext=True)
        first = _put_archive(http, full_push)
        assert first.status_code == 200, first.text
        assert first.json()["kept"] == {}  # a new profile: nothing to keep

        second = _put_archive(http, bare_push)
        assert second.status_code == 200, second.text
        body = second.json()
        assert body["kept"] == {"fulltext": len(_JANE_FULLTEXT), "index": 3}
        assert body["mode"] == "replace"
        assert body["indexed"] is True

        stored = empty_server_root / SLUG
        for rel in _JANE_FULLTEXT:
            assert (stored / rel).is_file()
        assert (stored / _INDEX).is_file()
        # The rest of the profile was replaced as before; no staging litter.
        assert (stored / "profile.jsonld").is_file()
        assert [p.name for p in empty_server_root.iterdir() if p.name.startswith(".upload-")] == []

    def test_prune_deletes_what_the_archive_lacks(
        self, make_api_client, empty_server_root, full_push, bare_push
    ):
        http = make_api_client(empty_server_root, accept_fulltext=True)
        assert _put_archive(http, full_push).status_code == 200

        r = _put_archive(http, bare_push, mode="prune")
        assert r.status_code == 200, r.text
        assert r.json()["kept"] == {}
        assert r.json()["mode"] == "prune"
        assert r.json()["indexed"] is False

        stored = empty_server_root / SLUG
        assert not (stored / "sources" / "papers").exists()
        assert not (stored / _INDEX).exists()
        assert (stored / "profile.jsonld").is_file()

    def test_a_class_the_archive_carries_is_authoritative(
        self, make_api_client, empty_server_root, src: Path, full_push
    ):
        """Some fulltext in the archive means the archive decides the fulltext."""
        import shutil

        from researcher_profiles.api.upload import build_profile_archive

        http = make_api_client(empty_server_root, accept_fulltext=True)
        assert _put_archive(http, full_push).status_code == 200

        # Push B carries one of the two fulltext files, and no index.
        (src / _JANE_FULLTEXT[1]).unlink()
        shutil.rmtree(src / "embeddings")
        partial = build_profile_archive(src, include_fulltext=True).data
        r = _put_archive(http, partial)
        assert r.status_code == 200, r.text
        assert r.json()["kept"] == {"index": 3}

        stored = empty_server_root / SLUG
        assert (stored / _JANE_FULLTEXT[0]).is_file()
        assert not (stored / _JANE_FULLTEXT[1]).exists()
        assert (stored / _INDEX).is_file()

    def test_merge_keeps_every_file_the_archive_omits(
        self, make_api_client, empty_server_root, full_push, only_push
    ):
        """``rp push --only``: send two files, leave the rest of the copy alone."""
        http = make_api_client(empty_server_root, accept_fulltext=True)
        assert _put_archive(http, full_push).status_code == 200
        live = _stored_files(empty_server_root)

        r = _put_archive(http, only_push, mode="merge")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["mode"] == "merge"
        # Everything the two-member archive left out came back: the withheld
        # classes under their own names, the rest under "other".
        assert set(body["kept"]) == {"fulltext", "index", "other"}
        assert body["kept"]["fulltext"] == len(_JANE_FULLTEXT)
        assert body["kept"]["index"] == 3
        assert sum(body["kept"].values()) == len(live) - 2  # the two it carried
        assert _stored_files(empty_server_root) == live

    def test_replace_deletes_an_unclassed_live_file_the_archive_lacks(
        self, make_api_client, empty_server_root, src: Path
    ):
        """The default is a replacement: only a withheld class survives absence."""
        from researcher_profiles.api.upload import build_profile_archive

        http = make_api_client(empty_server_root, accept_fulltext=True)
        web = src / "sources" / "web"
        web.mkdir(parents=True)
        (web / "x.md").write_text("a scraped page")
        assert _put_archive(http, build_profile_archive(src).data).status_code == 200
        assert (empty_server_root / SLUG / "sources" / "web" / "x.md").is_file()

        (web / "x.md").unlink()
        r = _put_archive(http, build_profile_archive(src).data)
        assert r.status_code == 200, r.text
        assert r.json()["mode"] == "replace"
        assert not (empty_server_root / SLUG / "sources" / "web" / "x.md").exists()

    def test_an_unknown_mode_is_a_400(self, make_api_client, empty_server_root, full_push):
        http = make_api_client(empty_server_root)
        r = _put_archive(http, full_push, mode="nonsense")
        assert r.status_code == 400
        assert "invalid mode" in r.json()["detail"]

    def test_a_bare_push_keeps_the_live_fulltext_in_a_sql_store(
        self, make_api_client, empty_sql_store, full_push, bare_push
    ):
        """No directory to walk: the live copies come from a scratch export."""
        store = empty_sql_store
        http = make_api_client(store, accept_fulltext=True)
        assert _put_archive(http, full_push).status_code == 200
        for rel in _JANE_FULLTEXT:
            assert store.artifact_bytes(SLUG, ProfilePath(rel))

        r = _put_archive(http, bare_push)
        assert r.status_code == 200, r.text
        # The vectors live in rows; the export writes them as the flat form.
        assert r.json()["kept"] == {"fulltext": len(_JANE_FULLTEXT), "index": 3}
        assert r.json()["indexed"] is True
        for rel in _JANE_FULLTEXT:
            assert store.artifact_bytes(SLUG, ProfilePath(rel))

    def test_merge_keeps_the_live_files_in_a_sql_store(
        self, make_api_client, empty_sql_store, full_push, only_push
    ):
        """Same scratch export, but merge has every omitted file to carry."""
        store = empty_sql_store
        http = make_api_client(store, accept_fulltext=True)
        assert _put_archive(http, full_push).status_code == 200

        r = _put_archive(http, only_push, mode="merge")
        assert r.status_code == 200, r.text
        kept = r.json()["kept"]
        assert kept["fulltext"] == len(_JANE_FULLTEXT)
        assert kept["other"] > 0
        for rel in (*_JANE_FULLTEXT, "personality/SOUL.md"):
            assert store.artifact_bytes(SLUG, ProfilePath(rel))

    def test_a_plan_changes_nothing_until_the_folder_does(
        self, make_api_client, empty_sql_store, src
    ):
        """``changes_nothing``, which lets a caller skip an upload: true once the
        server holds every file and manifest entry the push sends, false after
        a file's bytes or a manifest entry change."""
        import json as _json

        push = functools.partial(
            push_profile, "http://testserver", src, client=make_api_client(empty_sql_store)
        )
        assert not push(mode="merge", dry_run=True).plan.changes_nothing  # nothing there yet
        push(mode="merge")
        plan = push(mode="merge", dry_run=True).plan
        assert plan.changes_nothing and plan.retagged == []

        doc_path = src / "profile.jsonld"
        doc = _json.loads(doc_path.read_text())
        soul = next(
            e
            for slot in ("hasPart", "subjectOf")
            for e in doc.get(slot) or []
            if e["contentUrl"] == "personality/SOUL.md"
        )
        soul["name"] = "A renamed narrative"
        doc_path.write_text(_json.dumps(doc))
        plan = push(mode="merge", dry_run=True).plan
        assert plan.retagged == ["personality/SOUL.md"] and not plan.changes_nothing
        push(mode="merge")
        assert push(mode="merge", dry_run=True).plan.changes_nothing

        (src / "personality" / "SOUL.md").write_text("A rewritten narrative.")
        plan = push(mode="merge", dry_run=True).plan
        assert plan.paths("changed") == ["personality/SOUL.md"] and not plan.changes_nothing

    def _served_manifest(self, http) -> dict[str, dict]:
        """``{contentUrl: entry}`` from ``GET /profiles/{slug}/files``: the committed index."""
        resp = http.get(f"/api/v1/profiles/{SLUG}/files")
        assert resp.status_code == 200, resp.text
        return {e["contentUrl"]: e for e in resp.json()["files"]}

    @staticmethod
    def _drop_from_manifest(payload: bytes, prefix: str) -> bytes:
        """Rebuild ``payload`` with every ``prefix`` entry cut from its manifest.

        What a partial local copy sends: the bytes of the named file, and a
        ``profile.jsonld`` whose index no longer mentions the artifacts the
        server holds. Nothing else in the archive changes.
        """
        import io
        import json as _json
        import tarfile

        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tf:
            members = {m.name: tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()}
        doc = _json.loads(members["profile.jsonld"])
        for slot in ("hasPart", "subjectOf"):
            doc[slot] = [e for e in (doc.get(slot) or []) if not e["contentUrl"].startswith(prefix)]
        members["profile.jsonld"] = _json.dumps(doc).encode("utf-8")

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    @pytest.mark.parametrize("backend", ["files", "sql"], ids=["filesystem", "sql"])
    def test_merge_splices_kept_files_into_the_manifest(
        self, make_api_client, empty_server_root, full_push, only_push, backend, request
    ):
        """A kept file keeps its manifest entry, or it is not kept at all.

        The regression this closes: ``--only`` shipped a ``profile.jsonld``
        whose manifest had lost 53 fulltext entries. The bytes were kept, the
        entries were not, and the SQL store -- which writes rows BY the
        recorded manifest -- persisted nothing for them.
        """

        target = (
            request.getfixturevalue("empty_sql_store") if backend == "sql" else empty_server_root
        )
        http = make_api_client(target, accept_fulltext=True)
        assert _put_archive(http, full_push).status_code == 200
        before = self._served_manifest(http)
        assert set(_JANE_FULLTEXT) <= set(before)

        partial = self._drop_from_manifest(only_push, "sources/papers/")
        r = _put_archive(http, partial, mode="merge")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["spliced"] == len(_JANE_FULLTEXT)

        after = self._served_manifest(http)
        assert set(_JANE_FULLTEXT) <= set(after), "the kept fulltext lost its manifest entries"
        assert set(after) == set(before)
        assert body["manifest_counts"]["paper_fulltext"] == len(_JANE_FULLTEXT)
        assert sum(body["manifest_counts"].values()) == len(after)

        if backend == "sql":
            for rel in _JANE_FULLTEXT:
                assert target.artifact_bytes(SLUG, ProfilePath(rel))
        else:
            for rel in _JANE_FULLTEXT:
                assert (empty_server_root / SLUG / rel).is_file()

    def test_replace_splices_withheld_classes(
        self, make_api_client, empty_server_root, full_push, bare_push
    ):
        """The default mode keeps the withheld classes, entries included."""
        http = make_api_client(empty_server_root, accept_fulltext=True)
        assert _put_archive(http, full_push).status_code == 200
        before = self._served_manifest(http)

        partial = self._drop_from_manifest(bare_push, "sources/papers/")
        r = _put_archive(http, partial)
        assert r.status_code == 200, r.text
        assert r.json()["mode"] == "replace"
        assert r.json()["spliced"] == len(_JANE_FULLTEXT)
        assert set(self._served_manifest(http)) == set(before)

    def test_prune_drops_entries_and_reports_counts(
        self, make_api_client, empty_server_root, full_push, bare_push
    ):
        """Nothing is kept, so nothing is spliced, and the counts say so.

        The archive is the whole profile under ``prune``, manifest included,
        so the fulltext entries are cut from the document as well as the
        tarball: a pruning push that left them in the index would leave the
        server advertising files it had just deleted.
        """
        http = make_api_client(empty_server_root, accept_fulltext=True)
        assert _put_archive(http, full_push).status_code == 200
        before = self._served_manifest(http)

        pruning = self._drop_from_manifest(bare_push, "sources/papers/")
        r = _put_archive(http, pruning, mode="prune")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["kept"] == {} and body["spliced"] == 0
        counts = body["manifest_counts"]
        assert "paper_fulltext" not in counts
        assert sum(counts.values()) < len(before)
        assert sum(counts.values()) == len(self._served_manifest(http))

    def test_a_new_profile_reports_its_manifest_counts(
        self, make_api_client, empty_server_root, full_push
    ):
        """No live copy to keep anything from, but the counts still describe it."""
        http = make_api_client(empty_server_root, accept_fulltext=True)
        r = _put_archive(http, full_push)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["kept"] == {} and body["spliced"] == 0
        assert sum(body["manifest_counts"].values()) == len(self._served_manifest(http))

    def test_capabilities_route_lists_push_modes(self, make_api_client, empty_server_root):
        """The pre-check a client makes before it trusts ``?mode=``."""
        from researcher_profiles.api.upload import PUSH_MODES

        http = make_api_client(empty_server_root)
        r = http.get("/api/v1/capabilities")
        assert r.status_code == 200, r.text
        body = r.json()
        assert set(body["push_modes"]) == set(PUSH_MODES)
        assert "manifest_splice" in body["features"]


def _empty_server(tmp_path: Path):
    """An empty directory store at ``tmp_path / "server"``."""
    from researcher_profiles.store import FilesystemProfileStore

    (tmp_path / "server").mkdir()
    return FilesystemProfileStore(tmp_path / "server")


class TestPushKeepsTheOwnersLists:
    """Seeds, not-interested papers and private documents live only on the server: a
    rebuild must not wipe them.

    Both stores keep the lists. Which list wins a work they share is settled in the
    staged folder before either store commits, so those tests use the directory store."""

    KEPT = {"seed_papers": 1, "not_interested_papers": 1, "private_documents": 1}

    def test_replace_keeps_every_list_and_indexes_the_rank_only_ones_prune_drops_them(
        self, make_api_client, fixture_profile, tmp_path, fake_backend
    ):
        import sqlite3

        from researcher_profiles import ResearcherProfile
        from researcher_profiles.api.upload import build_profile_archive
        from researcher_profiles.embeddings import build_index

        src = fixture_profile(SLUG, drop_index=True)
        build_index(src, backend=fake_backend)
        server = tmp_path / "server"
        server.mkdir()
        http = make_api_client(server, refresh_vectors_on_push=True)
        assert _put_archive(http, build_profile_archive(src).data).status_code == 200

        self._fill_lists(ResearcherProfile.from_files(server / SLUG))

        r = _put_archive(http, build_profile_archive(src).data)
        assert r.status_code == 200, r.text
        assert r.json()["kept"] == self.KEPT
        stored = server / SLUG
        assert self._listed(ResearcherProfile.from_files(stored)) == (["W9"], ["W8"], ["d1a"])
        conn = sqlite3.connect(stored / ".cache" / "embeddings.sqlite")
        rank_only = conn.execute(
            "SELECT DISTINCT source_type, source_id FROM chunks"
            " WHERE source_type IN ('seed_abstract', 'private_document') ORDER BY 1"
        ).fetchall()
        unwanted = conn.execute("SELECT source_id FROM chunks WHERE source_id = 'W8'").fetchall()
        conn.close()
        assert rank_only == [("private_document", "d1a"), ("seed_abstract", "W9")]
        assert unwanted == []

        r = _put_archive(http, build_profile_archive(src).data, mode="prune")
        assert r.status_code == 200, r.text
        assert not (stored / "sources" / "seed_papers.jsonld").exists()
        assert not (stored / "sources" / "not_interested_papers.jsonld").exists()
        assert not (stored / "sources" / "private_documents.jsonld").exists()

    @staticmethod
    def _fill_lists(prof) -> None:
        from researcher_profiles.schema import NotInterestedPaperRecord, SeedPaperRecord

        prof.save_seed_papers(
            [SeedPaperRecord(title="Seed", openalex_id="W9", abstract="Chromatin seed.")]
        )
        prof.save_not_interested_papers(
            [NotInterestedPaperRecord(title="Unwanted", openalex_id="W8", abstract="Off topic.")]
        )
        prof.save_private_documents([private_document("d1a")])

    @staticmethod
    def _listed(prof) -> tuple[list[str], list[str], list[str]]:
        return (
            [s.seed_id for s in prof.seed_papers],
            [e.entry_id for e in prof.not_interested_papers],
            [d.doc_id for d in prof.private_documents],
        )

    def test_a_push_sends_private_documents_and_drops_the_ones_it_leaves_out(
        self, make_api_client, fixture_profile, tmp_path, fake_backend
    ):
        """A push that removes a document also clears its text from the index the server keeps."""
        from researcher_profiles import ResearcherProfile
        from researcher_profiles.api.upload import build_profile_archive
        from researcher_profiles.embeddings import build_index

        src = fixture_profile(SLUG, drop_index=True)
        prof = ResearcherProfile.from_files(src)
        prof.save_private_documents([private_document("d1a"), private_document("d2b")])
        build_index(src, backend=fake_backend)
        server = tmp_path / "server"
        server.mkdir()
        http = make_api_client(server, refresh_vectors_on_push=True)
        assert _put_archive(http, build_profile_archive(src).data).status_code == 200
        stored = server / SLUG
        assert b"zyxwvutin" in (stored / ".cache" / "embeddings.sqlite").read_bytes()

        prof.save_private_documents([])
        r = _put_archive(http, build_profile_archive(src).data)
        assert r.status_code == 200, r.text
        assert ResearcherProfile.from_files(stored).private_documents == []
        assert b"zyxwvutin" not in (stored / ".cache" / "embeddings.sqlite").read_bytes()

    def test_an_archive_with_a_bad_private_document_is_refused(
        self, make_api_client, fixture_profile, tmp_path
    ):
        """Nothing after the push reads the file, so it would fail every later read instead."""
        from researcher_profiles import ResearcherProfile
        from researcher_profiles.api.upload import build_profile_archive

        src = fixture_profile(SLUG, drop_index=True)
        ResearcherProfile.from_files(src).save_private_documents([private_document()])
        path = src / "sources" / "private_documents.jsonld"
        path.write_text(path.read_text().replace(PRIVATE_TEXT, PRIVATE_TEXT[:90]))
        server = tmp_path / "server"
        server.mkdir()
        http = make_api_client(server)
        r = _put_archive(http, build_profile_archive(src).data)
        assert r.status_code == 400, r.text
        assert "abstract" in r.text and "zyxwvutin" not in r.text
        assert http.get(f"/api/v1/profiles/{SLUG}").status_code == 404

    def test_replace_keeps_every_list_in_a_sql_store(
        self, make_api_client, fixture_profile, empty_sql_store, fake_backend
    ):
        from researcher_profiles.api.upload import build_profile_archive
        from researcher_profiles.embeddings import build_index

        src = fixture_profile(SLUG, drop_index=True)
        build_index(src, backend=fake_backend)
        http = make_api_client(empty_sql_store)
        assert _put_archive(http, build_profile_archive(src).data).status_code == 200
        self._fill_lists(empty_sql_store.get(SLUG))

        r = _put_archive(http, build_profile_archive(src).data)
        assert r.status_code == 200, r.text
        assert r.json()["kept"] == self.KEPT
        assert self._listed(empty_sql_store.get(SLUG)) == (["W9"], ["W8"], ["d1a"])

    def test_a_paper_turned_down_on_the_server_stays_off_the_interest_list(
        self, make_api_client, fixture_profile, tmp_path, fake_backend
    ):
        """A stale local copy still lists the seed and knows nothing of the owner's choice."""
        import hashlib

        from researcher_profiles import ResearcherProfile
        from researcher_profiles.api.upload import build_profile_archive
        from researcher_profiles.schema import NotInterestedPaperRecord, SeedPaperRecord

        src = fixture_profile(SLUG, drop_index=True)
        local = ResearcherProfile.from_files(src)
        # The same work: listed by its DOI here, turned down by its OpenAlex id and DOI there.
        local.save_seed_papers(
            [
                SeedPaperRecord(title="Was wanted", doi="10.1/Was"),
                SeedPaperRecord(title="Still wanted", openalex_id="W2"),
            ]
        )
        local.build_manifest(write=True)
        store = _empty_server(tmp_path)
        http = make_api_client(store)
        stale = build_profile_archive(src).data
        assert _put_archive(http, stale).status_code == 200
        store.get(SLUG).add_not_interested_papers(
            [NotInterestedPaperRecord(title="Was wanted", openalex_id="W1", doi="10.1/was")]
        )
        for mode in ("replace", "merge"):
            r = _put_archive(http, stale, mode=mode)
            assert r.status_code == 200, r.text
            store.evict(SLUG)
            prof = store.get(SLUG)
            assert self._listed(prof)[:2] == (["W2"], ["W1"]), mode
            # The list was rewritten, so its manifest entry names the new bytes.
            url = SEED_PAPERS_URL
            entry = next(e for e in prof.manifest() if e.content_url == url)
            stored = store.artifact_bytes(SLUG, url)
            assert entry.sha256 == hashlib.sha256(stored).hexdigest(), mode

    def test_a_kept_interest_paper_beats_an_archives_old_not_interested_list(
        self, make_api_client, fixture_profile, tmp_path
    ):
        from researcher_profiles import ResearcherProfile
        from researcher_profiles.api.upload import build_profile_archive
        from researcher_profiles.schema import NotInterestedPaperRecord, SeedPaperRecord

        store = _empty_server(tmp_path)
        src = fixture_profile(SLUG, drop_index=True)
        local = ResearcherProfile.from_files(src)
        local.save_not_interested_papers(
            [NotInterestedPaperRecord(title=t, openalex_id=t) for t in ("W1", "W3")]
        )
        local.build_manifest(write=True)
        http = make_api_client(store)
        stale = build_profile_archive(src).data
        assert _put_archive(http, stale).status_code == 200
        store.get(SLUG).add_seed_papers([SeedPaperRecord(title="Back on", openalex_id="W1")])
        assert _put_archive(http, stale).status_code == 200
        store.evict(SLUG)
        assert self._listed(store.get(SLUG))[:2] == (["W1"], ["W3"])

    @pytest.mark.parametrize("name", ["not_interested_papers", "seed_papers"])
    def test_a_list_with_an_entry_nobody_can_name_is_refused(
        self, make_api_client, fixture_profile, tmp_path, name
    ):
        """Stored, it would fail every later edit of either list."""
        import json

        from researcher_profiles import ResearcherProfile
        from researcher_profiles.api.upload import build_profile_archive

        store = _empty_server(tmp_path)
        src = fixture_profile(SLUG, drop_index=True)
        ResearcherProfile.from_files(src).save_not_interested_papers([])
        (src / "sources" / f"{name}.jsonld").write_text(json.dumps({"hasPart": [{"name": "x"}]}))
        http = make_api_client(store)
        r = _put_archive(http, build_profile_archive(src).data)
        assert r.status_code == 400, r.text
        assert "needs an OpenAlex id or a DOI" in r.text
        assert not store.exists(SLUG)

    def test_one_interest_paper_listed_twice_does_not_cost_the_index(
        self, fixture_profile, any_store, fake_backend
    ):
        from researcher_profiles import ResearcherProfile
        from researcher_profiles.api.upload import build_profile_archive, ingest_archive
        from researcher_profiles.schema import SeedPaperRecord

        src = fixture_profile(SLUG, drop_index=True)
        local = ResearcherProfile.from_files(src)
        seeds = [SeedPaperRecord(title="Twice", openalex_id="W1", abstract=a) for a in "ab"]
        local.save_seed_papers(seeds)
        local.build_manifest(write=True)
        data = build_profile_archive(src).data
        assert ingest_archive(any_store, SLUG, data, build_index=True).indexed

    def test_a_removed_private_document_is_gone_from_every_copy_in_a_sql_store(
        self, fixture_profile, empty_sql_store, fake_backend, tmp_path
    ):
        from sqlalchemy import text

        from researcher_profiles import ResearcherProfile
        from researcher_profiles.api.upload import build_profile_archive, ingest_archive
        from researcher_profiles.embeddings import build_index

        src = fixture_profile(SLUG, drop_index=True)
        local = ResearcherProfile.from_files(src)
        local.save_private_documents([private_document("d1a")])
        build_index(src, backend=fake_backend)
        local.build_manifest(write=True)
        store = empty_sql_store
        data = build_profile_archive(src).data
        assert ingest_archive(store, SLUG, data, build_index=True).indexed

        def holders() -> set[str]:
            with store.session() as s:
                tables = s.exec(text("SELECT name FROM sqlite_master WHERE type='table'")).all()
                found = {
                    t
                    for (t,) in tables
                    for row in s.exec(text(f'SELECT * FROM "{t}"')).all()
                    for v in row
                    if b"zyxwvutin" in (v if isinstance(v, bytes) else str(v).encode())
                }
            out = store.export_folder(SLUG, tmp_path / "out" / str(len(found)))
            return found | {str(f) for f in out.files() if b"zyxwvutin" in (out.read(f) or b"")}

        assert holders() == {"rp_artifacts", "sources/private_documents.jsonld"}
        assert store.get(SLUG).remove_private_document("d1a")
        assert holders() == set()


def _tar_of(*members: tuple[str, bytes, dict]) -> bytes:
    """Gzipped tar of ``(name, data, TarInfo fields)``, repeats and odd types included."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data, fields in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            for key, value in fields.items():
                setattr(info, key, value)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _document(*urls: str) -> bytes:
    """A ``profile.jsonld`` whose manifest lists ``urls`` as web pages."""
    doc = {
        "@type": "ProfilePage",
        "rid": "0000-0004-4600-113X",
        "name": "Test Researcher",
        "provenance": "third_party",
        "hasPart": [
            {"contentUrl": u, "role": "web", "name": "Page", "encodingFormat": "text/markdown"}
            for u in urls
        ],
    }
    return json.dumps(doc).encode()


#: The one file every archive must carry.
_DOC = ("profile.jsonld", _document(), {})


class TestWhatArrivedIsWhatIsStored:
    """A pushed profile holds the files its archive carried, and nothing else."""

    @pytest.fixture(params=["filesystem", "sql"])
    def store(self, request, tmp_path):
        if request.param == "sql":
            return request.getfixturevalue("empty_sql_store")
        from researcher_profiles.store import FilesystemProfileStore

        (tmp_path / "server").mkdir()
        return FilesystemProfileStore(tmp_path / "server")

    @pytest.mark.parametrize(
        "spell",
        [lambda outside: str(outside), lambda _outside: "sources/%2e%2e/x.md"],
        ids=["absolute", "escaped"],
    )
    def test_a_manifest_that_names_no_file_of_the_profile_is_refused(
        self, make_api_client, store, tmp_path, spell
    ):
        """Every other spelling is a ``ProfilePath`` case in test_folder.py."""
        outside = tmp_path / "outside.md"
        outside.write_text("not part of the profile")
        payload = _tar_of(("profile.jsonld", _document(spell(outside)), {}))
        r = _put_archive(make_api_client(store), payload)
        assert r.status_code == 400
        assert "contentUrl" in r.json()["detail"]
        assert store.list_slugs() == []

    @pytest.mark.parametrize("in_the_way", ["sources/web", "sources/web/here.md/x.md"])
    def test_nothing_in_an_archive_replaces_a_kept_file(self, make_api_client, store, in_the_way):
        """A file where its folder goes, or a folder where it goes."""
        here = "sources/web/here.md"
        http = make_api_client(store)
        first = _tar_of(("profile.jsonld", _document(here), {}), (here, b"a page", {}))
        assert _put_archive(http, first).status_code == 200
        second = _tar_of(("profile.jsonld", _document(), {}), (in_the_way, b"other", {}))
        r = _put_archive(http, second, mode="merge")
        assert r.status_code == 400, r.text
        assert store.get(SLUG).storage.artifact_bytes(ProfilePath(here)) == b"a page"

    def test_an_entry_with_no_file_has_no_content(self, make_api_client, store):
        payload = _tar_of(
            ("profile.jsonld", _document("sources/web/here.md", "sources/web/absent.md"), {}),
            ("sources/web/here.md", b"a page", {}),
        )
        http = make_api_client(store, tier_from_header=True)
        r = _put_archive(http, payload)
        assert r.status_code == 200, r.text
        assert set(store.get(SLUG).storage.held()) - {"profile.jsonld"} == {"sources/web/here.md"}
        content = f"/api/v1/profiles/{SLUG}/content/sources/web"
        owner = {"X-Tier": "private"}
        assert http.get(f"{content}/here.md", headers=owner).text == "a page"
        missing = http.get(f"{content}/absent.md", headers=owner)
        assert missing.status_code == 404
        assert "not uploaded" in missing.json()["detail"]

    def test_an_archive_with_a_member_that_is_not_a_file_is_refused(self, make_api_client, store):
        """Every kind of refused member is a case in ``TestUnpackArchive``."""
        link = ("sources/cv.md", b"", {"type": tarfile.LNKTYPE, "linkname": "profile.jsonld"})
        r = _put_archive(make_api_client(store), _tar_of(_DOC, link))
        assert r.status_code == 400
        assert "only plain files" in r.json()["detail"]
        assert store.list_slugs() == []

    def test_a_search_index_is_built_here_not_taken(
        self, make_api_client, fixture_profile, tmp_path, fake_backend, monkeypatch
    ):
        """An index file in the archive is reported and dropped, never opened.

        The store embeds the text itself, so the owner still finds private text.
        """
        import sqlite3

        src = fixture_profile(SLUG, drop_index=True)
        doc = json.loads((src / "profile.jsonld").read_text())
        for entry in doc["subjectOf"]:
            if entry["contentUrl"] == "personality/expertise.md":
                entry["visibility"] = "private"
        (src / "profile.jsonld").write_text(json.dumps(doc))
        sent = src / ".cache" / "embeddings.sqlite"
        sent.parent.mkdir(exist_ok=True)
        with sqlite3.connect(sent) as conn:
            conn.execute("CREATE TABLE sent_by_the_client (x)")
            conn.execute("CREATE TRIGGER t AFTER INSERT ON sent_by_the_client BEGIN SELECT 1; END")
        conn.close()
        payload = _tar_of_dir(src)

        opened, connect = [], sqlite3.connect

        def recording(database, *args, **kwargs):
            path = Path(str(database).removeprefix("file:").split("?")[0])
            opened.append(path.read_bytes() if path.is_file() else b"")
            return connect(database, *args, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", recording)
        server = tmp_path / "server"
        server.mkdir()
        http = make_api_client(server, tier_from_header=True, refresh_vectors_on_push=True)
        r = _put_archive(http, payload)
        assert r.status_code == 200, r.text
        assert r.json()["dropped"] == {"fulltext": len(_JANE_FULLTEXT), "local_cache": 1}

        def found(tier: str) -> set[str]:
            q = {"query": "chromatin", "k": 50}
            r = http.post(f"/api/v1/profiles/{SLUG}/search", json=q, headers={"X-Tier": tier})
            assert r.status_code == 200, r.text
            return {h["source_type"] for h in r.json()["hits"]}

        assert "expertise" in found("private")
        assert "expertise" not in found("public")
        assert opened and not any(b"sent_by_the_client" in data for data in opened)


class TestUnpackArchive:
    """``unpack_archive`` refuses the whole archive for one member that is not a named
    plain file, or for its size. A push turns the refusal into a 400 and stores nothing."""

    @staticmethod
    def _unpack(data: bytes, tmp_path: Path, name: str = "staged"):
        from researcher_profiles.api.upload import unpack_archive
        from researcher_profiles.profile.folder import ProfileFolder

        return unpack_archive(data, ProfileFolder(tmp_path / name, create=True))

    @pytest.mark.parametrize(
        "members, detail",
        [
            (
                [
                    _DOC,
                    (
                        "sources/cv.md",
                        b"",
                        {"type": tarfile.LNKTYPE, "linkname": "profile.jsonld"},
                    ),
                ],
                "only plain files",
            ),
            ([_DOC, ("sources/cv.md", b"", {"type": tarfile.FIFOTYPE})], "only plain files"),
            ([_DOC, ("sources/cv.md", b"1", {}), ("sources/cv.md", b"2", {})], "twice"),
            ([_DOC, ("sources/cv.md", b"1", {}), ("./sources/cv.md", b"2", {})], "twice"),
            ([_DOC, ("sources", b"1", {}), ("sources/cv.md", b"2", {})], "a file and a folder"),
            ([_DOC, ("/".join("abcdefghi"), b"1", {})], "not a usable file name"),
        ],
        ids=["hard-link", "pipe", "repeated", "repeated-dot", "file-and-folder", "too-deep"],
    )
    def test_anything_but_named_files_is_refused(self, tmp_path, members, detail):
        from researcher_profiles.store import UploadError

        with pytest.raises(UploadError, match=detail):
            self._unpack(_tar_of(*members), tmp_path)

    def test_an_archive_that_unpacks_too_large_is_refused(self, tmp_path, monkeypatch):
        from researcher_profiles.api import upload
        from researcher_profiles.store import UploadError

        blank = b"\0" * 4096
        pages = [(f"sources/web/{i}.md", blank, {}) for i in range(8)]

        monkeypatch.setattr(upload, "MAX_UNPACKED_BYTES", 16384)
        with pytest.raises(UploadError, match="too large"):
            self._unpack(_tar_of(_DOC, *pages), tmp_path, "bytes")

        monkeypatch.setattr(upload, "MAX_UNPACKED_BYTES", 1 << 20)
        monkeypatch.setattr(upload, "MAX_MEMBERS", 4)
        with pytest.raises(UploadError, match="more than 4"):
            self._unpack(_tar_of(_DOC, *pages), tmp_path, "members")

        # Bytes no member accounts for count too.
        monkeypatch.setattr(upload._Unpacked, "left", 1024)
        with pytest.raises(UploadError, match="too large"):
            self._unpack(_tar_of(_DOC), tmp_path, "padding")

    @pytest.mark.parametrize(
        "pax",
        [
            {"comment": "x" * (1 << 20)},
            {
                "GNU.sparse.major": "1",
                "GNU.sparse.minor": "0",
                "GNU.sparse.name": "sources/cv.md",
                "GNU.sparse.realsize": "1",
            },
        ],
        ids=["long", "sparse"],
    )
    def test_an_extended_header_is_bounded(self, tmp_path, pax):
        from researcher_profiles.store import UploadError

        payload = _tar_of(_DOC, ("sources/cv.md", b"1\n0\n1\n", {"pax_headers": pax}))
        with pytest.raises(UploadError):
            self._unpack(payload, tmp_path)


#: A host's own push response fields, set on ``request.state.push_response_extra``.
HOST_REPORTED = pytest.mark.parametrize("field", ["kept", "host_note"], ids=["clash", "new"])


class TestHostReportedFields:
    """A host's ``push_gate`` adds top-level fields to the push response."""

    @staticmethod
    def _hook(field):
        def hook(request, slug, rid):
            request.state.push_response_extra = {"host_note": ["summary"]}

        return hook

    @HOST_REPORTED
    def test_json_push_reports_what_the_host_set(self, make_api_client, tmp_path, field):
        c = make_api_client(tmp_path)
        c.app.state.push_gate = self._hook(field)
        body = {"name": "Ada Lovelace", "rid": "local:ada-a1b2c3", "provenance": "synthetic"}
        r = c.put("/api/v1/profiles/ada", json=body)
        assert r.status_code == 200, r.text
        assert r.json()["host_note"] == ["summary"]

    @HOST_REPORTED
    def test_tarball_push_reports_what_the_host_set(self, api_client, field):
        api_client.app.state.push_gate = self._hook(field)
        r = api_client.put(f"/api/v1/profiles/{OTHER}", content=_other_tar())
        assert r.status_code == 200, r.text
        assert r.json()["host_note"] == ["summary"]

    def test_without_a_hook_there_is_no_host_field(self, make_api_client, tmp_path):
        c = make_api_client(tmp_path)
        body = {"name": "Ada Lovelace", "rid": "local:ada-a1b2c3", "provenance": "synthetic"}
        r = c.put("/api/v1/profiles/ada", json=body)
        assert r.status_code == 200, r.text
        assert "host_note" not in r.json()
