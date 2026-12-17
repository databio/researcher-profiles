"""A file path inside a profile, as a type.

A leaf of the ``schema`` package: it imports nothing from its siblings.
"""

import re
from typing import Any

from pydantic_core import core_schema

# One file has one spelling, and a client resolves it as a URL: ``%``, ``?``,
# ``#`` and a space at either end change which file a URL names. No lookahead:
# some regex engines that read the published schema lack it.
_NOT_IN_URL = r"/\\%?#\x00-\x1f\x7f-\x9f"


def _segment(never: str = "") -> str:
    """One path segment: not empty, not ``.`` or ``..``, no space at either end.

    ``never`` adds characters it may not hold.
    """
    char, end, start = (rf"[^{never}{extra}{_NOT_IN_URL}]" for extra in ("", " ", ". "))
    return rf"(?:\.?{start}(?:{char}*{end})?|\.[. ]{char}*{end})"


#: The rule, and the ``pattern`` in the published JSON Schema. The first segment
#: holds no colon: it would read as a scheme (``https:``).
PROFILE_PATH_PATTERN = f"^{_segment(':')}(?:/{_segment()})*$"
MAX_PATH_CHARS = 1024
MAX_SEGMENT_BYTES = 255

#: The rule in words, for an error message.
PROFILE_PATH_RULE = (
    "a plain relative path inside the profile: no '.', '..' or empty segment, no leading slash, "
    "no scheme, no space at either end of a name, and no backslash, %, ?, # or control character; "
    f"at most {MAX_PATH_CHARS} characters, {MAX_SEGMENT_BYTES} bytes a name"
)

_RE = re.compile(PROFILE_PATH_PATTERN)
# Half a character, which no file can be named with. Not in the pattern: other
# regex engines refuse to read it there.
_SURROGATE = re.compile("[\ud800-\udfff]")


class ProfilePathError(ValueError):
    """The value is not a path inside a profile."""


class ProfilePath(str):
    """One file's path inside a profile. A bad path cannot be one.

    Equal to its plain string, so it is a dict key, JSON and SQL as any string
    is. Any string operation on it gives a plain ``str``, which
    :class:`~researcher_profiles.profile.folder.ProfileFolder` refuses: a
    derived path has to be checked again.
    """

    __slots__ = ()

    def __new__(cls, value: str) -> "ProfilePath":
        if type(value) is ProfilePath:
            return value
        if (
            not isinstance(value, str)
            or len(value) > MAX_PATH_CHARS
            or _RE.fullmatch(value) is None
            or _SURROGATE.search(value)
            or any(len(s.encode()) > MAX_SEGMENT_BYTES for s in value.split("/"))
        ):
            raise ProfilePathError(f"{str(value)[:200]!r} is not {PROFILE_PATH_RULE}")
        return super().__new__(cls, value)

    @classmethod
    def parse(cls, value: Any) -> "ProfilePath | None":
        """The path, or ``None``: for a place where a bad name means "no such file"."""
        try:
            return cls(value)
        except ProfilePathError:
            return None

    @property
    def segments(self) -> tuple[str, ...]:
        return tuple(self.split("/"))

    def __reduce__(self):
        return (ProfilePath, (str(self),))

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: Any) -> core_schema.CoreSchema:  # noqa: ARG003
        return core_schema.no_info_after_validator_function(
            cls, core_schema.str_schema(), serialization=core_schema.to_string_ser_schema()
        )

    @classmethod
    def __get_pydantic_json_schema__(cls, schema: Any, handler: Any) -> dict[str, Any]:  # noqa: ARG003
        return {"type": "string", "pattern": PROFILE_PATH_PATTERN, "maxLength": MAX_PATH_CHARS}


# ---------------------------------------------------------------------------
# The files the format names
# ---------------------------------------------------------------------------

PROFILE_DOCUMENT = ProfilePath("profile.jsonld")
PAPERS_URL = ProfilePath("sources/papers.jsonld")
GRANTS_URL = ProfilePath("sources/grants.jsonld")
TRIALS_URL = ProfilePath("sources/trials.jsonld")
SEED_PAPERS_URL = ProfilePath("sources/seed_papers.jsonld")
PRIVATE_DOCUMENTS_URL = ProfilePath("sources/private_documents.jsonld")
NOT_INTERESTED_PAPERS_URL = ProfilePath("sources/not_interested_papers.jsonld")
CITATIONS_URL = ProfilePath("sources/citations.json")
CV_URL = ProfilePath("sources/cv.md")
SOUL_URL = ProfilePath("personality/SOUL.md")
EXPERTISE_URL = ProfilePath("personality/expertise.md")
CLINICAL_EXPERTISE_URL = ProfilePath("personality/clinical_expertise.md")
#: The published, flat form of the search index; see ``manifest.flat_index_paths``.
FLAT_INDEX_URL = ProfilePath("embeddings/index.json")
#: The local search index. Built where it is used, never taken from a sender.
SQLITE_INDEX_URL = ProfilePath(".cache/embeddings.sqlite")

SUMMARY_SUFFIX = ".summary.md"


def _named(directory: str, stem: str, suffix: str) -> ProfilePath | None:
    if not stem or stem in (".", "..") or "/" in stem:
        return None
    return ProfilePath.parse(f"{directory}/{stem}{suffix}")


def summary_path(paper_id: str) -> ProfilePath | None:
    """The file of one paper's summary; ``None`` for an id that cannot name a file."""
    return _named("sources/summaries", paper_id, SUMMARY_SUFFIX)


def fulltext_path(paper_id: str) -> ProfilePath | None:
    """The file of one paper's full text; ``None`` for an id that cannot name a file."""
    return _named("sources/papers", paper_id, ".md")


__all__ = [
    "CITATIONS_URL",
    "CLINICAL_EXPERTISE_URL",
    "CV_URL",
    "EXPERTISE_URL",
    "FLAT_INDEX_URL",
    "GRANTS_URL",
    "MAX_PATH_CHARS",
    "MAX_SEGMENT_BYTES",
    "PAPERS_URL",
    "PROFILE_DOCUMENT",
    "PROFILE_PATH_PATTERN",
    "PROFILE_PATH_RULE",
    "NOT_INTERESTED_PAPERS_URL",
    "PRIVATE_DOCUMENTS_URL",
    "SEED_PAPERS_URL",
    "SOUL_URL",
    "SQLITE_INDEX_URL",
    "SUMMARY_SUFFIX",
    "TRIALS_URL",
    "ProfilePath",
    "ProfilePathError",
    "fulltext_path",
    "summary_path",
]
