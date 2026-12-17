"""The pinned interest vocabularies (OpenAlex topics, MeSH): one snapshot every tool builds from.

An unknown code is reported as unknown, never invented; the refresh script's file shape is pinned too.
"""

import gzip
import importlib.util
import json
from pathlib import Path

import pytest

from researcher_profiles import vocab
from researcher_profiles.vocab import MESH_SYSTEM, OPENALEX_SYSTEM


class TestLookup:
    @pytest.mark.parametrize(
        ("system", "code", "iri", "display"),
        [
            (
                OPENALEX_SYSTEM,
                "T10222",
                "https://openalex.org/T10222",
                "Genomics and Chromatin Dynamics",
            ),
            (OPENALEX_SYSTEM, "https://openalex.org/t10222", "https://openalex.org/T10222", None),
            (MESH_SYSTEM, "D057890", "http://id.nlm.nih.gov/mesh/D057890", "Epigenomics"),
        ],
        ids=["openalex", "openalex-iri-form", "mesh"],
    )
    def test_known_codes_resolve_from_the_pinned_copy(self, system, code, iri, display):
        concept = vocab.lookup(system, code)
        assert concept.id_ == iri
        assert concept.system == system
        assert concept.version == (
            vocab.OPENALEX_RELEASE if system == OPENALEX_SYSTEM else vocab.MESH_RELEASE
        )
        if display:
            assert concept.display == display

    @pytest.mark.parametrize(
        ("system", "code"),
        [(OPENALEX_SYSTEM, "T99999999"), (MESH_SYSTEM, "D999999999")],
        ids=["openalex", "mesh"],
    )
    def test_unknown_codes_are_none(self, system, code):
        assert vocab.lookup(system, code) is None

    def test_releases_name_the_snapshot_not_a_retrieval_date(self):
        assert len(vocab.MESH_RELEASE) == 4 and vocab.MESH_RELEASE.isdigit()
        year, _, month = vocab.OPENALEX_RELEASE.partition("-")
        assert year.isdigit() and month.isdigit()

    def test_search_ranks_an_exact_label_first(self):
        hits = vocab.search(MESH_SYSTEM, "machine learning", limit=3)
        assert hits[0].display == "Machine Learning"


class TestMeshTree:
    def test_ancestors_carry_the_distance_from_the_nearest_position(self):
        # Breast Neoplasms sits at C04.588.180 and C17.800.090.500.
        assert vocab.mesh_ancestors("D001943") == {
            "D009371": 1,  # Neoplasms by Site
            "D009369": 2,  # Neoplasms
            "D001941": 1,  # Breast Diseases
            "D012871": 2,  # Skin Diseases
            "D017437": 3,  # Skin and Connective Tissue Diseases
        }
        assert vocab.mesh_ancestors("D999999999") == {}

    @pytest.mark.parametrize(
        ("code", "expected"),
        [("D014481", True), ("D002947", False), ("D005260", False), ("D999999999", False)],
        ids=["united-states", "cities-also-a-topic", "female-no-tree-number", "unknown"],
    )
    def test_geographic_means_every_position_is_a_place(self, code, expected):
        assert vocab.mesh_is_geographic(code) is expected


_MESH_XML = """<?xml version="1.0"?>
<DescriptorRecordSet LanguageCode="eng">
<DescriptorRecord DescriptorClass="1">
  <DescriptorUI>D000001</DescriptorUI>
  <DescriptorName><String>Calcimycin</String></DescriptorName>
  <TreeNumberList><TreeNumber>D03.633.100</TreeNumber></TreeNumberList>
  <ConceptList><Concept><TermList>
    <Term><String>Calcimycin</String></Term>
    <Term><String>A-23187</String></Term>
  </TermList></Concept></ConceptList>
</DescriptorRecord>
</DescriptorRecordSet>
"""


_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "refresh_vocab.py"
_spec = importlib.util.spec_from_file_location("refresh_vocab", _SCRIPT)
refresh_vocab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(refresh_vocab)


class TestRefresh:
    def test_mesh_refresh_writes_the_release_from_the_file_name(
        self, tmp_path, capsys, monkeypatch
    ):
        # The one-descriptor XML has no check tags.
        monkeypatch.setattr(refresh_vocab, "MESH_CHECK_TAGS", frozenset({"D000001"}))
        src = tmp_path / "desc2031.gz"
        src.write_bytes(gzip.compress(_MESH_XML.encode()))
        out = tmp_path / "out"
        out.mkdir()
        assert refresh_vocab.main(["--mesh", str(src), "--out-dir", str(out)]) == 0
        data = json.loads(gzip.decompress((out / vocab.MESH_FILE).read_bytes()))
        assert data["release"] == "2031"
        assert data["system"] == MESH_SYSTEM
        assert data["descriptors"] == [
            {
                "id": "D000001",
                "label": "Calcimycin",
                "tree_numbers": ["D03.633.100"],
                "synonyms": ["A-23187"],
            }
        ]
        assert "1 added, 0 removed" in capsys.readouterr().out

    def test_nothing_to_refresh_is_a_usage_error(self):
        assert refresh_vocab.main([]) == 2
