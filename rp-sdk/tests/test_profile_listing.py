"""``GET /api/v1/profiles``: page-based, with exact ``rid``/``clinical``/``affiliation`` filters."""

import json

import pytest

from researcher_profiles import ResearcherProfile
from researcher_profiles.api._projection import row_visible, summary_from_row
from researcher_profiles.api.deps import TierFloor
from researcher_profiles.api.hooks import RowAccess
from researcher_profiles.build_state import BuildState
from researcher_profiles.models.api import ProfileSummary
from researcher_profiles.privacy import profile_visible
from researcher_profiles.profile.payloads import profile_summary_dict
from researcher_profiles.store import FilesystemProfileStore

from .factories import build_profile_dir, refresh_manifest

AREA = {"system": "http://snomed.info/sct", "code": "363346000", "label": "Cancer"}
DOC = "0000-0002-1825-0097"
RES = "0000-0004-4600-113X"
LAB = "0000-0001-5109-3700"


@pytest.fixture
def client(tmp_path, make_api_client):
    root = tmp_path / "root"
    build_profile_dir(root / "doc", rid=DOC, therapeutic_areas=[AREA], affiliation="UVA")
    build_profile_dir(root / "res", rid=RES, affiliation="Stanford")
    build_profile_dir(
        root / "held",
        rid=LAB,
        therapeutic_areas=[AREA],
        affiliation="uva ",
        section_visibility=[{"section": "clinical", "visibility": "private"}],
    )
    return make_api_client(root)


def _list(c, **params):
    r = c.get("/api/v1/profiles", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _slugs(body):
    return [row["slug"] for row in body["results"]]


def test_the_envelope_pages_in_slug_order(client):
    body = _list(client)
    assert _slugs(body) == ["doc", "held", "res"]
    assert body["pagination"] == {
        "page": 0,
        "page_size": 100,
        "total": 3,
        "total_pages": 1,
    }
    second = _list(client, page=1, page_size=2)
    assert _slugs(second) == ["res"]
    assert second["pagination"]["total_pages"] == 2


def test_clinical_counts_only_clinical_rows(client):
    body = _list(client, clinical="true")
    # ``held`` has therapeutic areas, but its clinical section is private.
    assert _slugs(body) == ["doc"]
    assert body["pagination"]["total"] == 1
    assert _slugs(_list(client, clinical="false")) == ["held", "res"]


def test_rid_is_repeatable_and_ors(client):
    assert _slugs(_list(client, rid=[RES, DOC])) == ["doc", "res"]
    unknown = "0000-0003-1415-9269"
    assert _slugs(_list(client, rid=[unknown])) == []


def test_filters_and_together(client):
    assert _slugs(_list(client, rid=[DOC, RES], clinical="true")) == ["doc"]


def test_affiliation_is_exact_ignoring_case_and_spaces(client):
    assert _slugs(_list(client, affiliation="UVA")) == ["doc", "held"]
    assert _slugs(_list(client, affiliation="UV")) == []


def test_an_invalid_rid_is_400(client):
    r = client.get("/api/v1/profiles", params={"rid": "not-an-orcid"})
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "invalid_argument"


def test_orcid_is_not_a_filter(client):
    r = client.get("/api/v1/profiles", params={"orcid": DOC})
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "invalid_argument"
    assert "orcid" in r.json()["detail"]["message"]


def test_a_hidden_profile_is_never_counted(client):
    client.app.state.hooks.profile_tier_floor = lambda caller, prof, slug: (
        TierFloor("private", "held back") if slug == "res" else None
    )
    body = _list(client)
    assert _slugs(body) == ["doc", "held"]
    assert body["pagination"]["total"] == 2
    assert _slugs(_list(client, rid=[RES])) == []


# ---------------------------------------------------------------------------
# A listed row summarizes exactly as the loaded profile does
# ---------------------------------------------------------------------------

SITE = {"infrastructure": {"phase_experience": ["II"]}}
PAPERS = [
    {"paper_id": "p1", "title": "One", "year": 2020},
    {"paper_id": "p2", "title": "Two", "year": 2021},
    {"paper_id": "p3", "title": "Three", "year": 2022},
]


def _held(section, tier):
    return [{"section": section, "visibility": tier}]


#: slug -> (build_profile_dir kwargs, tier of a ``trials`` part or None for none).
TIERED = {
    "open": ({"affiliation": "UVA", "therapeutic_areas": [AREA], "site_capabilities": SITE}, None),
    "background-limited": (
        {"affiliation": "UVA", "section_visibility": _held("background", "limited")},
        None,
    ),
    "background-private": (
        {"affiliation": "UVA", "section_visibility": _held("background", "private")},
        None,
    ),
    "clinical-limited": (
        {"therapeutic_areas": [AREA], "section_visibility": _held("clinical", "limited")},
        None,
    ),
    "clinical-private": (
        {"therapeutic_areas": [AREA], "section_visibility": _held("clinical", "private")},
        None,
    ),
    "site-limited": (
        {"site_capabilities": SITE, "section_visibility": _held("site_capabilities", "limited")},
        None,
    ),
    "site-empty": ({"site_capabilities": {}}, None),
    "trials-default": ({}, "default"),
    "trials-public": ({}, "public"),
    "trials-private": ({}, "private"),
    "profile-limited": ({"affiliation": "UVA", "visibility": "limited"}, None),
    "built": ({"papers": PAPERS, "summaries": {"p1": "One.\n", "p3": "Three.\n"}}, None),
}


def _tiered_dir(root, i, slug, kwargs, trials):
    kwargs = dict(kwargs)
    path = build_profile_dir(
        root / slug,
        rid=f"local:{slug}-{i:06x}",
        provenance="synthetic",
        papers=kwargs.pop("papers", True),
        summaries=kwargs.pop("summaries", True),
        **kwargs,
    )
    if trials is not None:
        (path / "sources" / "trials.jsonld").write_text(
            json.dumps({"@type": "Collection", "hasPart": []}), encoding="utf-8"
        )
        refresh_manifest(path)
        if trials != "default":
            ResearcherProfile.from_files(path).edit.set_visibility(
                artifacts=[{"role": "trials", "visibility": trials}]
            )
    if slug == "built":
        state = BuildState()
        state.paper("p1").status = "downloaded"
        state.paper("p2").status = "downloaded"
        state.paper("p2").contaminated = True
        state.save(path)
    return path


@pytest.fixture(params=["filesystem", "sql"], ids=["filesystem", "sql"])
def tiered_store(request, tmp_path, make_sql_store):
    """Every :data:`TIERED` profile in one store, once per backend."""
    root = tmp_path / "root"
    dirs = [_tiered_dir(root, i, slug, *spec) for i, (slug, spec) in enumerate(TIERED.items())]
    if request.param == "filesystem":
        return FilesystemProfileStore(root)
    store = make_sql_store()
    for path in dirs:
        store.import_directory(path)
    return store


@pytest.mark.parametrize(
    "viewer", ["public", "limited", "private"], ids=["public", "limited", "private"]
)
def test_a_listed_row_summarizes_as_the_profile_does(tiered_store, viewer):
    """``summary_from_row`` and the gate on a row answer what the loaded profile answers."""
    rows = tiered_store.list_rows()
    assert [r.slug for r in rows] == sorted(TIERED)
    for row in rows:
        prof = tiered_store.get(row.slug)
        access = RowAccess(viewer=viewer)
        assert row_visible(row, access) == profile_visible(prof.metadata, viewer), row.slug
        expected = ProfileSummary.model_validate(profile_summary_dict(prof, viewer))
        assert summary_from_row(row, access) == expected, row.slug
