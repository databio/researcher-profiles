"""``ProfilePath`` and ``ProfileFolder``: which file names exist, and what opens them."""

import json
import os
import pickle

import pytest
from pydantic import BaseModel, Field, ValidationError

from researcher_profiles.profile.folder import ProfileFolder, ProfileFolderError
from researcher_profiles.schema import PROFILE_PATH_PATTERN, ProfilePath, ProfilePathError

CV = ProfilePath("sources/cv.md")


class _Entry(BaseModel):
    content_url: ProfilePath = Field(alias="contentUrl")


class TestProfilePath:
    GOOD = [
        "a",
        "sources/cv.md",
        ".cache/embeddings.sqlite",
        "sources/web/a b.md",
        "sources/summaries/10.1000_x.summary.md",
        "x/...y",
        "é/ü.md",
        "a/b:c",
    ]
    BAD = [
        "",
        ".",
        "..",
        "/x",
        "../x",
        "a/..",
        "a/../b",
        "./a",
        "a/.",
        "sources/./cv.md",
        "a//b",
        "a/",
        "a\\b",
        "http://x/y",
        "C:/x",
        "a%2e",
        "a?b",
        "a#b",
        " a",
        "a ",
        "a/ b",
        "a\x00b",
        "a\nb",
        "a\n",
        "a\ud800",
        "x" * 1025,
        "a/" + "é" * 128,
    ]

    @pytest.mark.parametrize("value", GOOD)
    def test_a_plain_relative_path_is_one(self, value):
        assert type(ProfilePath(value)) is ProfilePath

    @pytest.mark.parametrize("value", [*BAD, 5, None, b"a"], ids=lambda v: repr(v)[:20])
    def test_anything_else_is_refused(self, value):
        assert ProfilePath.parse(value) is None
        with pytest.raises(ProfilePathError):
            ProfilePath(value)

    def test_a_model_field_holds_the_type_and_writes_a_plain_string(self):
        entry = _Entry.model_validate({"contentUrl": "sources/cv.md"})
        for copy in (
            entry.content_url,
            entry.model_copy(deep=True).content_url,
            entry.model_dump()["content_url"],
            pickle.loads(pickle.dumps(entry.content_url)),
        ):
            assert type(copy) is ProfilePath
        assert json.loads(entry.model_dump_json(by_alias=True)) == {"contentUrl": "sources/cv.md"}
        with pytest.raises(ValidationError, match="a plain relative path inside the profile"):
            _Entry.model_validate({"contentUrl": "sources/./cv.md"})
        schema = _Entry.model_json_schema()["properties"]["contentUrl"]
        assert schema["pattern"] == PROFILE_PATH_PATTERN

    def test_a_derived_string_is_not_a_path(self):
        assert CV == "sources/cv.md" and hash(CV) == hash("sources/cv.md")
        assert type(CV + "x") is str and type(CV.replace("cv", "x")) is str


@pytest.fixture
def folder(tmp_path):
    """A profile folder beside an ``outside`` folder that links in it point to."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "note.md").write_text("outside")
    f = ProfileFolder(tmp_path / "profile", create=True)
    f.write(CV, b"cv")
    os.symlink(outside / "note.md", f.root / "sources" / "link.md")
    os.symlink(outside, f.root / "linked")
    os.mkfifo(f.root / "sources" / "pipe.md")
    return f


class TestProfileFolder:
    def test_write_read_stat_delete(self, folder):
        assert folder.read(CV) == b"cv" and folder.stat(CV).st_size == 2
        folder.write(CV, b"new")
        assert folder.read(CV) == b"new"
        assert folder.delete(CV) is True and folder.delete(CV) is False
        assert folder.read(CV) is None and folder.stat(CV) is None

    def test_pruning_removes_only_the_folders_a_delete_emptied(self, folder):
        deep = ProfilePath("sources/new/one/two.md")
        folder.write(deep, b"x")
        assert folder.delete(deep, prune=True)
        assert not (folder.root / "sources" / "new").exists()
        assert folder.read(CV) == b"cv"

    @pytest.mark.parametrize("raw", ["sources/cv.md", "../outside/note.md", CV + ""])
    def test_a_plain_string_is_refused(self, folder, raw):
        for call in (folder.read, folder.stat, folder.delete, lambda p: folder.write(p, b"x")):
            with pytest.raises(TypeError):
                call(raw)

    @pytest.mark.parametrize(
        "name",
        ["sources/link.md", "linked/note.md", "linked", "sources/pipe.md", "sources", "no/such"],
    )
    def test_only_a_regular_file_in_the_folder_is_read(self, folder, name):
        assert folder.read(ProfilePath(name)) is None
        assert folder.stat(ProfilePath(name)) is None

    def test_a_write_stays_in_the_folder(self, folder):
        outside = folder.root.parent / "outside"
        with pytest.raises(OSError):
            folder.write(ProfilePath("linked/new.md"), b"x")
        folder.write(ProfilePath("sources/link.md"), b"mine")
        assert folder.delete(ProfilePath("linked/note.md")) is False
        assert [p.name for p in outside.iterdir()] == ["note.md"]
        assert (outside / "note.md").read_text() == "outside"
        assert folder.read(ProfilePath("sources/link.md")) == b"mine"

    def test_files_lists_what_the_folder_holds(self, folder):
        (folder.root / "a%b.md").write_text("x")
        (folder.root / f".{'0' * 32}.tmp").write_text("left by a crashed write")
        assert folder.files() == {"sources/cv.md": 2}
        assert all(type(p) is ProfilePath for p in folder.files())
        assert folder.unnamable() == ["a%b.md"]

    def test_a_file_over_the_limit_is_refused(self, folder):
        small = ProfileFolder(folder.root, max_file_bytes=1)
        with pytest.raises(ProfileFolderError):
            small.read(CV)
        with pytest.raises(ProfileFolderError):
            small.write(CV, b"xx")
        assert folder.read(CV) == b"cv"

    def test_no_descriptor_is_left_open(self, folder):
        before = len(os.listdir("/dev/fd"))
        for name in ("sources/cv.md", "linked/note.md", "sources/pipe.md", "no/such"):
            folder.read(ProfilePath(name))
        folder.files()
        assert len(os.listdir("/dev/fd")) == before
