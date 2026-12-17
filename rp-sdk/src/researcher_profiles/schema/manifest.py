"""Generate the ``profile.jsonld`` manifest from the files a profile directory holds.

Every artifact gets one typed entry with a name, an encoding format, a role,
and a **relative** ``contentUrl``, so a published profile stays portable
across servers.

Build bookkeeping lives outside the content tree and is never listed. From
``.cache/`` only the embedding index is listed; the other derived caches are
regenerable and not part of the record.
"""

import hashlib
import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._parts import ArtifactRef
from ._path import (
    CITATIONS_URL,
    CLINICAL_EXPERTISE_URL,
    CV_URL,
    EXPERTISE_URL,
    FLAT_INDEX_URL,
    GRANTS_URL,
    NOT_INTERESTED_PAPERS_URL,
    PAPERS_URL,
    PRIVATE_DOCUMENTS_URL,
    PROFILE_DOCUMENT,
    SEED_PAPERS_URL,
    SOUL_URL,
    SQLITE_INDEX_URL,
    SUMMARY_SUFFIX,
    TRIALS_URL,
    ProfilePath,
)

if TYPE_CHECKING:  # pragma: no cover
    from ..profile.folder import ProfileFolder

MARKDOWN = "text/markdown"
JSONLD = "application/ld+json"
JSON = "application/json"
SQLITE = "application/vnd.sqlite3"


#: Encoding formats whose bodies are text. A store may hold a binary
#: artifact's manifest entry without its bytes.
TEXT_FORMATS: frozenset[str] = frozenset(
    {
        "text/markdown",
        "text/plain",
        "text/html",
        "application/json",
        "application/ld+json",
    }
)


def flat_index_paths(index: Any) -> tuple[ProfilePath, ProfilePath]:
    """``(blob, chunks)``: the files an ``embeddings/index.json`` is read with.

    Both sit beside it. A ``ValueError`` for an ``index`` whose ``file`` is not
    the name of a file there.
    """
    name = index.get("file") if isinstance(index, dict) else None
    blob = ProfilePath.parse(f"embeddings/{name}")
    if not isinstance(name, str) or blob is None or len(blob.segments) != 2:
        raise ValueError(f"embeddings/index.json names {name!r}, which is not a file beside it")
    return blob, ProfilePath(f"embeddings/{Path(name).stem}.chunks.json")


def is_text_artifact(encoding_format: str | None, content_url: str) -> bool:
    """Whether an artifact's body is text. The one definition of that question."""
    if encoding_format in TEXT_FORMATS:
        return True
    if encoding_format:
        return False
    return content_url.endswith((".md", ".json", ".jsonld", ".html", ".txt", ".yaml", ".yml"))


def _part(
    content_url: ProfilePath,
    *,
    name: str,
    role: str,
    encoding_format: str,
    type_: str = "DigitalDocument",
    paper_id: str | None = None,
) -> ArtifactRef:
    # `visibility` is omitted so ArtifactRef applies the role's default tier.
    return ArtifactRef(
        type_=type_,
        name=name,
        encoding_format=encoding_format,
        content_url=content_url,
        role=role,
        paper_id=paper_id,
    )


def _stamp(part: ArtifactRef, folder: "ProfileFolder") -> ArtifactRef:
    """Populate ``bytes`` and ``sha256`` from the file, when present."""
    data = folder.read(part.content_url)
    if data is not None:
        part.bytes = len(data)
        part.sha256 = hashlib.sha256(data).hexdigest()
    return part


@dataclass(frozen=True)
class _FileSpec:
    """One optional file at a fixed relative path, and how it is described."""

    rel: ProfilePath
    name: str
    role: str
    encoding_format: str
    type_: str = "DigitalDocument"


@dataclass(frozen=True)
class _DirSpec:
    """A directory scanned for files with a common suffix, sorted by name."""

    rel_dir: str
    suffix: str
    role: str
    name_prefix: str
    with_paper_id: bool


#: Persona documents: things *about* the person, carried in ``subjectOf``.
_SUBJECT_SPECS: tuple[_FileSpec, ...] = (
    _FileSpec(SOUL_URL, "SOUL", "soul", MARKDOWN),
    _FileSpec(EXPERTISE_URL, "Expertise", "expertise", MARKDOWN),
    # Optional clinical extension.
    _FileSpec(
        CLINICAL_EXPERTISE_URL,
        "Clinical expertise",
        "clinical_expertise",
        MARKDOWN,
    ),
    _FileSpec(ProfilePath("personality/topics.json"), "Research topics", "topics", JSON),
)

#: The roles that live in ``subjectOf`` rather than ``hasPart``.
SUBJECT_ROLES: frozenset[str] = frozenset(spec.role for spec in _SUBJECT_SPECS)

#: The record and its sources, carried in ``hasPart``.
_PART_SPECS: tuple[_FileSpec, ...] = (
    _FileSpec(ProfilePath("index.html"), "Profile page", "html", "text/html"),
    _FileSpec(ProfilePath("SKILL.md"), "Agent entry point", "agent_entry_point", MARKDOWN),
    _FileSpec(PAPERS_URL, "Works", "works", JSONLD, type_="Collection"),
    _FileSpec(GRANTS_URL, "Grants", "grants", JSONLD, type_="Collection"),
    # Optional clinical extension; ``limited`` by role default.
    _FileSpec(TRIALS_URL, "Clinical trials", "trials", JSONLD, type_="Collection"),
    # Interest seed papers: interest, never authorship; ``private`` by role default.
    _FileSpec(
        SEED_PAPERS_URL,
        "Interest seed papers",
        "seed_papers",
        JSONLD,
        type_="Collection",
    ),
    # Papers marked off-topic, the seeds' counterpart; ``private`` by role default.
    _FileSpec(
        NOT_INTERESTED_PAPERS_URL,
        "Not-interested papers",
        "not_interested_papers",
        JSONLD,
        type_="Collection",
    ),
    # Summaries of the person's unpublished documents; ``private`` by role default.
    _FileSpec(
        PRIVATE_DOCUMENTS_URL,
        "Private documents",
        "private_documents",
        JSONLD,
        type_="Collection",
    ),
    _FileSpec(CITATIONS_URL, "Citations", "citations", JSON),
    _FileSpec(CV_URL, "CV", "cv", MARKDOWN),
    _FileSpec(ProfilePath("sources/interview.md"), "Interview digest", "interview", MARKDOWN),
)

_DIR_SPECS: tuple[_DirSpec, ...] = (
    _DirSpec("sources/summaries", SUMMARY_SUFFIX, "paper_summary", "Summary: ", True),
    _DirSpec("sources/papers", ".md", "paper_fulltext", "Full text: ", True),
    _DirSpec("sources/web", ".md", "web", "Web page: ", False),
)

#: The search index. Separate from ``_PART_SPECS`` because it is listed after
#: the directory scans, and that order is part of the published bytes.
_INDEX_SPECS: tuple[_FileSpec, ...] = (
    _FileSpec(
        FLAT_INDEX_URL,
        "Embedding index",
        "embedding_index",
        JSON,
        type_="DataDownload",
    ),
    # A derived index served at tier ``private``; nothing else under ``.cache/``
    # is listed. The public embeddings are the flat files above.
    _FileSpec(
        SQLITE_INDEX_URL,
        "Embedding index (local sqlite)",
        "embedding_index_sqlite",
        SQLITE,
        type_="DataDownload",
    ),
)


def _present_parts(files: Collection[ProfilePath], specs: Sequence[_FileSpec]) -> list[ArtifactRef]:
    """A part for each spec whose file exists, in spec order."""
    return [
        _part(
            spec.rel,
            name=spec.name,
            role=spec.role,
            encoding_format=spec.encoding_format,
            type_=spec.type_,
        )
        for spec in specs
        if spec.rel in files
    ]


def _dir_parts(files: Collection[ProfilePath], spec: _DirSpec) -> list[ArtifactRef]:
    """A part for each matching file directly in one directory, sorted by name."""
    out: list[ArtifactRef] = []
    for path in sorted(files):
        *dirs, name = path.segments
        if "/".join(dirs) != spec.rel_dir or not name.endswith(spec.suffix):
            continue
        stem = name[: -len(spec.suffix)]
        out.append(
            _part(
                path,
                name=f"{spec.name_prefix}{stem}",
                role=spec.role,
                encoding_format=MARKDOWN,
                paper_id=stem if spec.with_paper_id else None,
            )
        )
    return out


def _recorded_digests(folder: "ProfileFolder") -> dict[tuple[str, str], str]:
    """``(contentUrl, sha256) -> inputsDigest`` from the recorded manifest."""
    try:
        doc = json.loads(folder.read(PROFILE_DOCUMENT) or b"null")
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict):
        return {}
    out: dict[tuple[str, str], str] = {}
    for entry in [*(doc.get("hasPart") or []), *(doc.get("subjectOf") or [])]:
        if not isinstance(entry, dict):
            continue
        url, sha, digest = entry.get("contentUrl"), entry.get("sha256"), entry.get("inputsDigest")
        if url and sha and digest:
            out[(str(url), str(sha))] = str(digest)
    return out


def _carry_digest(part: ArtifactRef, recorded: dict[tuple[str, str], str]) -> ArtifactRef:
    """Keep a recorded ``inputs_digest`` only while the file is byte-identical.

    A file whose bytes changed was edited outside the generator, so it reads
    as edited, never as current.
    """
    if part.sha256:
        part.inputs_digest = recorded.get((part.content_url, part.sha256))
    return part


def build_manifest(profile_dir: str | Path) -> tuple[list[ArtifactRef], list[ArtifactRef]]:
    """Return ``(hasPart, subjectOf)`` for the profile at ``profile_dir``.

    ``subjectOf`` carries the persona documents, things *about* the person.
    ``hasPart`` carries everything else: the record, its sources, the index.
    An ``inputsDigest`` already recorded in ``profile.jsonld`` is carried over
    for every file whose ``sha256`` still matches.
    """
    from ..profile.folder import ProfileFolder

    folder = ProfileFolder(profile_dir)
    files = folder.files()
    subjects = _present_parts(files, _SUBJECT_SPECS)
    parts = _present_parts(files, _PART_SPECS)
    for dir_spec in _DIR_SPECS:
        parts.extend(_dir_parts(files, dir_spec))
    parts.extend(_present_parts(files, _INDEX_SPECS))

    recorded = _recorded_digests(folder)
    parts = [_carry_digest(_stamp(p, folder), recorded) for p in parts]
    subjects = [_carry_digest(_stamp(s, folder), recorded) for s in subjects]
    return parts, subjects


def manifest_drift(profile_dir: str | Path, recorded: list[ArtifactRef]) -> dict[str, list[str]]:
    """Compare a recorded manifest against what is actually on disk.

    Returns ``{"missing": [...], "stale": [...]}``: ``missing`` is files
    present on disk but absent from the manifest, and ``stale`` is manifest
    entries whose file is gone.
    """
    parts, subjects = build_manifest(profile_dir)
    on_disk = {p.content_url for p in (*parts, *subjects)}
    in_manifest = {p.content_url for p in recorded}
    return {
        "missing": sorted(on_disk - in_manifest),
        "stale": sorted(in_manifest - on_disk),
    }


__all__ = [
    "SUBJECT_ROLES",
    "TEXT_FORMATS",
    "build_manifest",
    "flat_index_paths",
    "is_text_artifact",
    "manifest_drift",
]
