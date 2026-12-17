"""Permission checks in the service functions, called directly (routes and MCP tools are thin adapters).

A fake :class:`Hooks` stands in for a host: an edit gate, a write-scope check, and a ``record_edit`` recorder.
"""

from dataclasses import dataclass

import pytest

from researcher_profiles import (
    Conflict,
    Forbidden,
    InsufficientScope,
    Invalid,
    NotFound,
    Unauthenticated,
)
from researcher_profiles.api import service as svc
from researcher_profiles.api.caller import Caller
from researcher_profiles.api.deps import TierFloor
from researcher_profiles.api.hooks import Hooks
from researcher_profiles.api.service import Service
from researcher_profiles.store import FilesystemProfileStore

from .factories import PRIVATE_TEXT, PRIVATE_TITLE, private_document

SLUG = "jane-doe"
PAPER = "doe2016example"

OWNER = Caller(scopes=frozenset({"user:owner", "write:metadata", "write:works", "write:soul"}))
STRANGER = Caller(scopes=frozenset({"user:stranger"}))
SUMMARY_ONLY = Caller(scopes=frozenset({"user:owner", "write:metadata"}))


@dataclass
class Recorder:
    calls: list

    def __call__(self, caller, prof, action, fields, content_hash):
        self.calls.append((caller, prof.slug, action, fields, content_hash))


def _gate(caller, prof, *, read_ok=False, ref=None):  # noqa: ARG001
    if not caller.scopes:
        raise Unauthenticated("login required")
    if "user:owner" not in caller.scopes:
        raise Forbidden("you may not edit this profile")


def _write_scope(caller, prof, action, detail):  # noqa: ARG001
    if f"write:{action}" not in caller.scopes:
        raise InsufficientScope({f"profiles:{action}"}, missing=[action])


@pytest.fixture
def store(fixture_profiles_root):
    return FilesystemProfileStore(fixture_profiles_root(SLUG))


@pytest.fixture
def recorder():
    return Recorder(calls=[])


@pytest.fixture
def service(store, recorder):
    hooks = Hooks(edit_gate=_gate, write_scope=_write_scope, record_edit=recorder)
    return Service(store, hooks)


def _hash(service):
    return service.store.content_hash(SLUG)


def _version(service, paper_id=PAPER):
    return svc.get_paper(service, Caller(is_operator=True), SLUG, paper_id).version


@pytest.mark.parametrize(
    "caller, call, slug, args, exc",
    [
        (STRANGER, svc.edit_metadata, SLUG, ({"field": "Genomics"},), Forbidden),
        (Caller(), svc.add_work, SLUG, ({"paper_id": "x2026", "name": "X"},), Unauthenticated),
        (OWNER, svc.edit_metadata, "nobody", ({"field": "X"},), NotFound),
        (SUMMARY_ONLY, svc.edit_metadata, SLUG, ({"soul": "# new\n"},), InsufficientScope),
        (OWNER, svc.edit_metadata, SLUG, ({"no_such_field": 1},), Invalid),
        (OWNER, svc.add_work, SLUG, ({"name": "No id"},), Invalid),
        (OWNER, svc.edit_work, SLUG, ("nope", {"doi": "10.1/x"}), NotFound),
    ],
    ids=[
        "forbidden",
        "unauthenticated",
        "no-such-profile",
        "soul-needs-its-own-part",
        "unknown-field",
        "work-needs-an-id",
        "no-such-work",
    ],
)
def test_a_refused_call_raises_and_writes_nothing(service, recorder, caller, call, slug, args, exc):
    before = _hash(service)
    with pytest.raises(exc):
        call(service, caller, slug, *args)
    assert _hash(service) == before
    assert recorder.calls == []


def test_an_allowed_edit_writes_records_and_invalidates(service, recorder):
    service.graph = object()
    out = svc.edit_metadata(service, OWNER, SLUG, {"field": "Genomics", "summary": "S"})
    assert out.updated == ["field", "summary"]
    assert service.store.get(SLUG).metadata.field == "Genomics"
    assert recorder.calls == [(OWNER, SLUG, "metadata", ["field", "summary"], out.content_hash)]
    assert out.content_hash == _hash(service)
    assert service.graph is None


class TestEditGate:
    def test_bare_service_admits_only_the_operator(self, store):
        bare = Service(store)
        with pytest.raises(Unauthenticated):
            svc.edit_metadata(bare, Caller(), SLUG, {"field": "Genomics"})
        assert svc.edit_metadata(bare, Caller(is_operator=True), SLUG, {"field": "Genomics"})

    def test_open_mode_admits_anyone(self, store):
        assert svc.edit_metadata(Service(store, open_mode=True), Caller(), SLUG, {"field": "X"})


class TestWriteScope:
    def test_missing_part_is_insufficient_scope(self, service):
        with pytest.raises(InsufficientScope) as e:
            svc.add_work(service, SUMMARY_ONLY, SLUG, {"paper_id": "x2026", "name": "X"})
        assert e.value.missing == ["works"]
        assert all(p.paper_id != "x2026" for p in service.store.get(SLUG).papers)

    def test_the_detail_names_the_paper_and_fields(self, service):
        seen = []

        def spy(caller, prof, action, detail):  # noqa: ARG001
            seen.append((action, detail))

        service.hooks.write_scope = spy
        svc.edit_work(service, OWNER, SLUG, PAPER, {"doi": "10.1/x"})
        assert seen == [("works", {"paper_id": PAPER, "fields": ["doi"]})]


class TestConflicts:
    def test_stale_base_hash_carries_current(self, service):
        current = _hash(service)
        with pytest.raises(Conflict) as e:
            svc.edit_metadata(service, OWNER, SLUG, {"field": "X"}, base_hash="sha256:stale")
        assert e.value.kind == "profile"
        assert e.value.current == current

    def test_matching_base_hash_writes(self, service):
        before = _hash(service)
        out = svc.edit_metadata(service, OWNER, SLUG, {"field": "X"}, base_hash=before)
        assert out.content_hash == _hash(service) != before

    def test_stale_base_version_carries_current(self, service):
        current = _version(service)
        with pytest.raises(Conflict) as e:
            svc.edit_work(service, OWNER, SLUG, PAPER, {"doi": "10.1/x"}, base_version="stale")
        assert e.value.kind == "paper"
        assert e.value.current == current
        with pytest.raises(Conflict):
            svc.remove_work(service, OWNER, SLUG, PAPER, base_version="stale")

    def test_add_work_never_overwrites(self, service):
        with pytest.raises(Conflict) as e:
            svc.add_work(service, OWNER, SLUG, {"paper_id": PAPER, "name": "Clobber"})
        assert e.value.kind == "exists"


class TestRecordEdit:
    def test_one_row_per_action(self, service, recorder):
        svc.edit_metadata(service, OWNER, SLUG, {"field": "G", "soul": "# s\n"})
        assert [c[2] for c in recorder.calls] == ["metadata", "soul"]

    def test_the_expertise_narrative_is_its_own_action(self, service, recorder):
        patch = {"expertise_narrative": "# e\n"}
        with pytest.raises(InsufficientScope):
            svc.edit_metadata(service, OWNER, SLUG, patch)
        owner = Caller(scopes=OWNER.scopes | {"write:expertise_narrative"})
        result = svc.edit_metadata(service, owner, SLUG, patch)
        assert result.updated == ["expertise_narrative"]
        assert [c[2] for c in recorder.calls] == ["expertise_narrative"]
        assert service.store.get(SLUG).expertise == "# e\n"

    def test_work_edits_record(self, service, recorder):
        svc.add_work(service, OWNER, SLUG, {"paper_id": "x2026", "name": "X"})
        svc.edit_work(service, OWNER, SLUG, "x2026", {"doi": "10.1/x"})
        svc.remove_work(service, OWNER, SLUG, "x2026")
        assert [(c[2], c[3]) for c in recorder.calls] == [
            ("works", ["*"]),
            ("works", ["doi"]),
            ("works", []),
        ]


class TestReads:
    def test_a_hidden_profile_is_not_found(self, store):
        hooks = Hooks(profile_tier_floor=lambda caller, prof, slug: TierFloor("limited"))
        hidden = Service(store, hooks)
        with pytest.raises(NotFound) as e:
            svc.get_profile(hidden, Caller(), SLUG)
        assert e.value.what == f"profile {SLUG!r} not found"
        assert svc.get_profile(hidden, Caller(is_operator=True), SLUG).slug == SLUG

    def test_a_missing_profile_reads_like_a_hidden_one(self, service):
        with pytest.raises(NotFound) as e:
            svc.get_profile(service, Caller(), "nobody")
        assert e.value.what == "profile 'nobody' not found"

    def test_an_unknown_section_is_invalid_with_the_valid_names(self, service):
        with pytest.raises(Invalid) as e:
            svc.read_profile_text(service, Caller(is_operator=True), SLUG, section="nope")
        assert e.value.code == "unknown_section"
        assert e.value.valid == ["soul", "expertise"]

    def test_a_foreign_cursor_is_invalid(self, service):
        with pytest.raises(Invalid) as e:
            svc.list_papers(service, Caller(is_operator=True), SLUG, page_token="bm90LWEtY3Vyc29y")
        assert e.value.code == "page_token_mismatch"


class TestReadMany:
    def test_matches_read_once_per_id(self, empty_sql_store, fixture_profiles_root):
        store = empty_sql_store
        root = fixture_profiles_root("jane-doe", "john-smith")
        jane, john = (store.import_directory(root / slug) for slug in ("jane-doe", "john-smith"))
        hidden = {"john-smith"}
        hooks = Hooks(
            profile_tier_floor=lambda caller, prof, slug: (
                TierFloor("limited") if slug in hidden else None
            )
        )
        service = Service(store, hooks)
        ids = [jane, john, 999_999]

        def one_by_one():
            out = {}
            for pid in ids:
                try:
                    _store, prof, viewer = service.read(Caller(), f"#{pid}")
                except NotFound:
                    continue
                out[pid] = (prof.metadata, viewer)
            return out

        many = {
            pid: (prof.metadata, viewer)
            for pid, (prof, viewer) in service.read_many(Caller(), ids).items()
        }
        assert list(many) == [jane]
        assert many == one_by_one()


class TestStoreFor:
    def test_reads_use_the_view_and_edits_do_not(self, store, recorder):
        seen = []

        def store_for(caller, inner):
            seen.append(caller)
            return inner

        hooks = Hooks(edit_gate=_gate, write_scope=_write_scope, record_edit=recorder)
        hooks.store_for = store_for
        service = Service(store, hooks)
        svc.get_profile(service, OWNER, SLUG)
        svc.list_papers(service, OWNER, SLUG)
        assert seen == [OWNER, OWNER]
        seen.clear()
        svc.edit_metadata(service, OWNER, SLUG, {"field": "X"})
        svc.edit_work(service, OWNER, SLUG, PAPER, {"doi": "10.1/x"})
        assert seen == []


class TestInvalidate:
    def test_drops_the_graph_and_the_temp_dir(self, service):
        cleaned = []

        class _Tmp:
            def cleanup(self):
                cleaned.append(True)

        service.graph = object()
        service.registry_tempdir = _Tmp()
        before = service.store.generation
        service.invalidate(SLUG)
        assert service.graph is None
        assert service.registry_tempdir is None
        assert cleaned == [True]
        assert service.store.generation > before


class TestHttpMapper:
    """The one place typed errors become HTTP: the shapes the SPA and ``rp`` read."""

    def _reply(self, exc):
        import json

        from researcher_profiles.api import service_error_response

        r = service_error_response(None, exc)
        return r.status_code, json.loads(r.body)["detail"], r.headers

    def test_conflict_carries_the_current_version_header(self):
        status, detail, headers = self._reply(Conflict("stale", current="v2", kind="paper"))
        assert status == 409
        assert detail == {"error": "conflict", "current": "v2", "message": "stale"}
        assert headers["X-RP-Paper-Version"] == "v2"

    def test_insufficient_scope_names_the_parts(self):
        status, detail, _ = self._reply(
            InsufficientScope({"profiles:write"}, required=["summary"], missing=["summary"])
        )
        assert status == 403
        assert detail["error"] == "insufficient_access"
        assert detail["required"] == ["summary"] and detail["missing"] == ["summary"]

    @pytest.mark.parametrize(
        "exc, status, detail",
        [
            (
                Conflict("x", kind="exists", detail="you already have one"),
                409,
                "you already have one",
            ),
            (Forbidden("x", detail={"error": "not_delegable"}), 403, {"error": "not_delegable"}),
            (
                Invalid("no", code="unknown_section", valid=["a"]),
                400,
                {"error": "unknown_section", "message": "no", "valid": ["a"]},
            ),
            (Invalid("bad patch"), 400, "bad patch"),
            (NotFound("profile 'x' not found"), 404, "profile 'x' not found"),
            (Unauthenticated("login required"), 401, "login required"),
        ],
        ids=[
            "conflict-detail",
            "forbidden-detail",
            "invalid-code",
            "invalid-plain",
            "not-found",
            "unauthenticated",
        ],
    )
    def test_service_error_maps_to_http(self, exc, status, detail):
        assert self._reply(exc)[:2] == (status, detail)


def test_a_gate_not_found_names_the_callers_ref(store):
    def hide(caller, prof, *, read_ok=False, ref=None):  # noqa: ARG001
        raise NotFound(f"profile {prof.slug!r} not found")

    service = Service(store, Hooks(edit_gate=hide))
    rid = store.get(SLUG).rid
    with pytest.raises(NotFound) as e:
        svc.edit_metadata(service, OWNER, rid, {"field": "X"})
    assert e.value.what == f"profile {rid!r} not found"


#: The two listed-paper parts, and the service function that adds to / lists each.
LISTED_PARTS = pytest.mark.parametrize(
    ("part", "add", "listing"),
    [
        pytest.param("seed_papers", svc.add_seed_papers, svc.list_seed_papers, id="seeds"),
        pytest.param(
            "not_interested_papers",
            svc.add_not_interested_papers,
            svc.list_not_interested_papers,
            id="not-interested",
        ),
    ],
)


class TestPrivateDocuments:
    """Gated like every edit, hidden below their tier, and named by id alone in the audit."""

    OWNER = Caller(scopes=frozenset({"user:owner", "write:private_documents"}))
    READER = Caller(is_operator=True)

    def _add(self, service, caller=OWNER, **fields):
        given = {"title": PRIVATE_TITLE, "text": PRIVATE_TEXT, "added_via": "owner", **fields}
        return svc.add_private_document(service, caller, SLUG, **given)

    def test_add_list_get_and_remove(self, service, recorder):
        out = self._add(service, kind="grant_application", added_via="interview")
        [row] = svc.list_private_documents(service, self.READER, SLUG)
        assert (row["doc_id"], row["title"], row["kind"], row["added_via"]) == (
            out.doc_id,
            PRIVATE_TITLE,
            "grant_application",
            "interview",
        )
        assert PRIVATE_TEXT not in row.values()
        one = svc.get_private_document(service, self.READER, SLUG, out.doc_id)
        assert one == {**row, "summary": PRIVATE_TEXT}
        svc.remove_private_document(service, self.OWNER, SLUG, out.doc_id)
        assert svc.list_private_documents(service, self.READER, SLUG) == []
        with pytest.raises(NotFound):
            svc.get_private_document(service, self.READER, SLUG, out.doc_id)
        with pytest.raises(NotFound):
            svc.remove_private_document(service, self.OWNER, SLUG, out.doc_id)
        # The audit names the document by its id, never by what it says.
        assert [(a, f) for _c, _s, a, f, _h in recorder.calls] == [
            ("private_documents", [out.doc_id])
        ] * 2

    def test_needs_its_own_write_scope(self, service):
        with pytest.raises(InsufficientScope):
            self._add(service, Caller(scopes=frozenset({"user:owner", "write:seed_papers"})))

    @pytest.mark.parametrize("tier", ["public", "limited"])
    def test_a_reader_below_the_tier_is_told_nothing(self, service, tier):
        out = self._add(service)
        reader = Caller(tier=tier)
        with pytest.raises(NotFound) as listed:
            svc.list_private_documents(service, reader, SLUG)
        with pytest.raises(NotFound) as got:
            svc.get_private_document(service, reader, SLUG, out.doc_id)
        assert out.doc_id not in str(listed.value) + str(got.value)

    @pytest.mark.parametrize(
        ("fields", "names"),
        [
            ({"title": " "}, "title"),
            ({"text": PRIVATE_TEXT[:100]}, "summary"),
            ({"text": PRIVATE_TEXT * 30}, "summary"),
            ({"text": "%PDF-1.7 " + PRIVATE_TEXT}, "summary"),
            ({"kind": "zyxwvutin"}, "kind"),
        ],
        ids=["no-title", "too-short", "too-long", "pdf", "kind"],
    )
    def test_a_bad_field_is_named_and_not_quoted(self, service, fields, names):
        with pytest.raises(Invalid) as e:
            self._add(service, **fields)
        assert str(e.value).startswith(names)
        assert "zyxwvutin" not in str(e.value) and "quokkazoic" not in str(e.value)
        assert svc.list_private_documents(service, self.READER, SLUG) == []

    def test_a_full_list_is_a_conflict(self, service):
        service.store.get(SLUG).save_private_documents(
            [private_document(f"d{i:03d}") for i in range(50)]
        )
        with pytest.raises(Conflict, match="full"):
            self._add(service)


class TestSeedPapers:
    """Interest seeds and not-interested papers: gated like every edit, deduped, hidden
    from the public by default."""

    SEED_OWNER = Caller(scopes=frozenset({"user:owner", "write:seed_papers"}))
    LISTED_OWNER = Caller(
        scopes=frozenset({"user:owner", "write:seed_papers", "write:not_interested_papers"})
    )

    def test_add_dedupes_reports_and_records(self, service, recorder):
        jane = service.store.get(SLUG)
        authored = jane.edit.patch_work(PAPER, {"doi": "10.1093/jane.1"})
        out = svc.add_seed_papers(
            service,
            self.SEED_OWNER,
            SLUG,
            [
                {"title": "New seed", "openalex_id": "W77"},
                {"title": "Again", "openalex_id": "https://openalex.org/W77"},
                {"title": "Hers", "doi": authored.doi},
            ],
            added_via="interview",
        )
        assert (out.added, out.already_seed, out.already_authored, out.over_cap) == (
            ["W77"],
            ["W77"],
            [f"doi:{authored.doi}"],
            0,
        )
        assert [a for _c, _s, a, _f, _h in recorder.calls] == ["seed_papers"]
        rows = svc.list_seed_papers(service, Caller(is_operator=True), SLUG)
        assert [(r["seed_id"], r["added_via"]) for r in rows] == [("W77", "interview")]
        assert len(service.store.get(SLUG).papers) == len(jane.papers)  # never a work

    @LISTED_PARTS
    def test_needs_the_parts_own_write_scope(self, service, part, add, listing):  # noqa: ARG002
        """The scope for one list does not open the other."""
        others = self.LISTED_OWNER.scopes - {f"write:{part}"}
        with pytest.raises(InsufficientScope):
            add(
                service,
                Caller(scopes=others),
                SLUG,
                [{"title": "S", "openalex_id": "W1"}],
                added_via="owner",
            )

    def test_a_record_without_an_identifier_is_invalid(self, service):
        with pytest.raises(Invalid):
            svc.add_seed_papers(service, self.SEED_OWNER, SLUG, [{"title": "S"}], added_via="owner")

    @LISTED_PARTS
    def test_the_public_cannot_list_by_default(self, service, part, add, listing):  # noqa: ARG002
        add(
            service,
            self.LISTED_OWNER,
            SLUG,
            [{"title": "S", "openalex_id": "W1"}],
            added_via="owner",
        )
        assert len(listing(service, Caller(is_operator=True), SLUG)) == 1
        with pytest.raises(NotFound):
            listing(service, Caller(), SLUG)

    def test_a_not_interested_paper_leaves_the_seed_list_and_is_recorded(self, service, recorder):
        record = {"title": "Changed my mind", "openalex_id": "W77"}
        svc.add_seed_papers(service, self.LISTED_OWNER, SLUG, [record], added_via="owner")
        out = svc.add_not_interested_papers(
            service, self.LISTED_OWNER, SLUG, [record], added_via="feed_downvote"
        )
        assert (out.added, out.was_seed, out.evicted) == (["W77"], ["W77"], [])
        assert recorder.calls[-1][2] == "not_interested_papers"
        back = svc.add_seed_papers(service, self.LISTED_OWNER, SLUG, [record], added_via="owner")
        assert (back.added, back.was_not_interested) == (["W77"], ["W77"])

    def test_remove(self, service):
        svc.add_seed_papers(
            service,
            self.SEED_OWNER,
            SLUG,
            [{"title": "S", "doi": "10.1093/s.1"}],
            added_via="owner",
        )
        out = svc.remove_seed_paper(service, self.SEED_OWNER, SLUG, "doi:10.1093/s.1")
        assert out.updated == ["doi:10.1093/s.1"]
        assert service.store.get(SLUG).seed_papers == []
        with pytest.raises(NotFound):
            svc.remove_seed_paper(service, self.SEED_OWNER, SLUG, "doi:10.1093/s.1")
