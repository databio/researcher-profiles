"""Profile archive helpers for push (``PUT``) and install (``GET .../archive``).

A profile travels as a gzipped tarball with ``profile.jsonld`` at the tar
root. Committing the staged directory belongs to the store
(:meth:`researcher_profiles.store.ProfileStore.commit_folder`). No FastAPI
here, so the install client reuses these helpers.
"""

import errno
import gzip
import hashlib
import io
import logging
import os
import shutil
import tarfile
import tempfile
import uuid
import zlib
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

from ..privacy import ViewerTier
from ..profile.folder import ProfileFolder
from ..schema import (
    FLAT_INDEX_URL,
    NOT_INTERESTED_PAPERS_URL,
    PRIVATE_DOCUMENTS_URL,
    PROFILE_DOCUMENT,
    SEED_PAPERS_URL,
    ArtifactRef,
    ProfileDocument,
    ProfilePath,
)
from ..schema.jsonld import canonical_dumps

# ``SLUG_RE`` is the directory-name grammar, not an identity check. Never
# match a ``rid`` against it; it forbids the uppercase ``X`` ORCID check digit.
from ..store import (  # noqa: F401  (re-exported)
    IngestResult,
    ProfileStore,
    UploadError,
    load_staged,
)
from ..utils.paths import CACHE_DIRNAME, LEGACY_CACHE_DIRNAME
from ..utils.slug import SLUG_RE  # noqa: F401  (re-exported)

logger = logging.getLogger(__name__)

#: Server-side size cap for profile pushes (``PUT``). A text-only profile runs
#: a few MB even with full paper text, so hitting 50 MB signals accidental
#: non-text content (scraped HTML, binaries, images).
DEFAULT_MAX_UPLOAD_BYTES = 50 * 1024 * 1024

#: What an archive may unpack to, whatever size it was sent at. The largest real
#: profile is about 40 MB in 700 files. One file is capped by
#: :data:`~researcher_profiles.profile.folder.MAX_FILE_BYTES`.
MAX_UNPACKED_BYTES = 4 * DEFAULT_MAX_UPLOAD_BYTES
MAX_MEMBERS = 20_000
#: How deep a file may sit. The format uses three levels.
MAX_DEPTH = 8

#: Profile-relative directory holding downloaded paper fulltext. Excluded from
#: served archives unless the server opts in: the extracted paper text is a
#: derived copy of third-party copyrighted works, so a public registry must not
#: redistribute it.
FULLTEXT_SUBDIR = ("sources", "papers")

#: Whitelist of documented top-level profile members (see
#: ``docs/rp-sdk/profile-format.md``). Anything else on disk never ships. Nor
#: does ``.cache/``: each machine builds its own.
PROFILE_TOP_LEVEL = frozenset(
    {"profile.jsonld", "SKILL.md", "index.html", "personality", "sources", "embeddings"}
)

#: Whitelist of documented ``sources/`` members.
SOURCES_MEMBERS = frozenset(
    {
        "papers.jsonld",
        "grants.jsonld",
        "trials.jsonld",
        "seed_papers.jsonld",
        "not_interested_papers.jsonld",
        "private_documents.jsonld",
        "citations.json",
        "papers",
        "summaries",
        "cv.md",
        "web",
    }
)


#: Why a file on disk did not enter the archive, in report order.
#: ``fulltext`` is policy (``include_fulltext=False``), ``legacy_cache`` is a
#: ``cache/`` directory, ``local_cache`` is what ``.cache/`` holds, ``bad_name`` is
#: a file whose name no manifest could list, and ``not_in_spec`` is everything
#: the whitelists reject.
DROP_REASONS = ("fulltext", "legacy_cache", "local_cache", "bad_name", "not_in_spec")


@dataclass(frozen=True)
class ProfileArchive:
    """A built archive plus the account of what stayed behind.

    ``members`` is every regular file inside the tarball, profile-relative, so
    a caller can diff the push against a server without reopening the tar.
    ``dropped`` maps a reason from :data:`DROP_REASONS` to the paths on disk
    that did not ship, so the caller can tell the user.
    """

    data: bytes
    members: frozenset[ProfilePath]
    dropped: dict[str, list[str]]


def _drop_reason(path: ProfilePath, *, include_fulltext: bool) -> str | None:
    """Why one file does not ship, or None if it does."""
    top, *below = path.segments
    if top == LEGACY_CACHE_DIRNAME:
        return "legacy_cache"
    if top == CACHE_DIRNAME:
        return "local_cache"
    if top not in PROFILE_TOP_LEVEL or any(p.startswith(".") for p in below):
        return "not_in_spec"
    if top == "sources" and below:
        if below[0] not in SOURCES_MEMBERS:
            return "not_in_spec"
        if not include_fulltext and _is_fulltext(path):
            return "fulltext"
    return None


def _walk_members(
    folder: ProfileFolder, *, include_fulltext: bool
) -> tuple[list[ProfilePath], dict[str, list[str]]]:
    """Split a profile folder into ``(members, dropped)``.

    A top-level directory that is not a profile member is reported as itself,
    so a ``.git/`` does not flood the report.
    """
    members: list[ProfilePath] = []
    dropped: dict[str, list[str]] = {}
    for path in folder.files():
        reason = _drop_reason(path, include_fulltext=include_fulltext)
        if reason is None:
            members.append(path)
            continue
        top, *below = path.segments
        stranger = below and reason == "not_in_spec" and top not in PROFILE_TOP_LEVEL
        name = f"{top}/" if stranger else str(path)
        if name not in (names := dropped.setdefault(reason, [])):
            names.append(name)
    if bad := [n for n in folder.unnamable() if n.split("/")[0] in PROFILE_TOP_LEVEL]:
        dropped["bad_name"] = bad
    return members, dropped


def _only_members(
    folder: ProfileFolder, only: Sequence[str], *, include_fulltext: bool
) -> list[ProfilePath]:
    """The members of an ``only=`` archive: the document plus the named files.

    A named path that does not exist or is not a pushable member raises rather
    than being silently dropped.
    """
    held = folder.files()
    members = [PROFILE_DOCUMENT]
    for path in _named(only):
        if path not in held:
            raise ValueError(f"not a file in the profile: {str(path)!r}")
        reason = _drop_reason(path, include_fulltext=include_fulltext)
        if reason == "fulltext":
            raise ValueError(
                f"{str(path)!r} is extracted fulltext: pass include_fulltext to send it"
            )
        if reason is not None:
            raise ValueError(f"{str(path)!r} is not a profile member ({reason})")
        members.append(path)
    return members


def _named(only: Sequence[str]) -> list[ProfilePath]:
    """The files an ``only=`` names, each once, the document aside."""
    out: dict[ProfilePath, None] = {}
    for name in only:
        path = ProfilePath.parse(Path(name).as_posix())
        if path is None:
            raise ValueError(f"not a file in the profile: {name!r}")
        if path != PROFILE_DOCUMENT:
            out[path] = None
    return list(out)


def _add(tf: tarfile.TarFile, path: ProfilePath, data: bytes) -> None:
    """Pack one file: its name and bytes, and not its owner, times or mode."""
    info = tarfile.TarInfo(path)
    info.size = len(data)
    tf.addfile(info, io.BytesIO(data))


def _remote_entry(raw: dict) -> "ArtifactRef":
    """One served manifest entry back into an :class:`ArtifactRef`.

    Drops the served ``effective_visibility`` key so a derived field is not
    written back into a published document.
    """
    from ..schema import ArtifactRef

    return ArtifactRef.model_validate({k: v for k, v in raw.items() if k != "effective_visibility"})


def _project_only_manifest(
    folder: ProfileFolder, only: Sequence[ProfilePath], remote_manifest: dict[str, dict]
) -> tuple[list[ArtifactRef], list[ArtifactRef]]:
    """``(hasPart, subjectOf)`` for an ``only=`` push: the server's index, refreshed.

    ``only=`` means "send these files and change nothing else". The document's
    manifest is the index the server commits, so it comes from the server,
    with only the named files' size and digest restamped from disk.

    A named file the server does not know about is added from the local
    manifest, or from a freshly built entry when the local manifest has not
    caught up either.
    """
    from ..schema.manifest import SUBJECT_ROLES, build_manifest

    doc = ProfileDocument.model_validate_json(folder.read(PROFILE_DOCUMENT) or b"")
    local = {p.content_url: p for p in (*doc.has_part, *doc.subject_of)}
    remote = [_remote_entry(raw) for raw in remote_manifest.values()]
    entries = {e.content_url: e for e in remote}

    generated: dict[ProfilePath, ArtifactRef] | None = None
    for path in sorted(only):
        entry = entries.get(path) or local.get(path)
        if entry is None:
            if generated is None:
                parts, subjects = build_manifest(folder.root)
                generated = {p.content_url: p for p in (*parts, *subjects)}
            entry = generated.get(path)
        if entry is None:
            # Nothing anywhere describes this file. It still ships (the caller
            # named it), it simply gets no manifest entry from here.
            continue
        data = folder.read(path) or b""
        refreshed = entry.model_copy(deep=True)
        refreshed.bytes = len(data)
        refreshed.sha256 = hashlib.sha256(data).hexdigest()
        entries[path] = refreshed

    has_part: list[ArtifactRef] = []
    subject_of: list[ArtifactRef] = []
    for url in sorted(entries):
        entry = entries[url]
        (subject_of if entry.role in SUBJECT_ROLES else has_part).append(entry)
    return has_part, subject_of


def build_profile_archive(
    profile_dir: str | os.PathLike,
    *,
    include_fulltext: bool = False,
    only: Sequence[str] | None = None,
    only_manifest_from_remote: dict[str, dict] | None = None,
) -> ProfileArchive:
    """Tar+gzip a profile directory's contents (``profile.jsonld`` at the root).

    Only the documented profile members ship (:data:`PROFILE_TOP_LEVEL`,
    :data:`SOURCES_MEMBERS`); everything else is named in
    :attr:`ProfileArchive.dropped`.

    ``include_fulltext`` is a copyright gate (see :data:`FULLTEXT_SUBDIR`).
    It defaults to exclude because every archive that leaves this machine
    goes through here, so saying nothing must be the safe choice.

    ``only`` narrows the archive to ``profile.jsonld`` plus the named
    profile-relative paths. The document is not optional: the server loads the
    staged directory through it. Nothing is dropped in this mode -- a named
    path either ships or raises ``ValueError``.

    ``only_manifest_from_remote`` is the server's current manifest
    (``{contentUrl: entry}``). With it, the ``only=`` archive's
    ``profile.jsonld`` is built in memory from that manifest rather than read
    off disk, so a stale local manifest cannot shrink the server's index.
    Inline sections still come from the local document.
    """
    folder = ProfileFolder(Path(profile_dir).expanduser().resolve())
    document = folder.read(PROFILE_DOCUMENT)
    if document is None:
        raise FileNotFoundError(f"not a profile directory (no {PROFILE_DOCUMENT}): {folder.root}")

    if only is None:
        members, dropped = _walk_members(folder, include_fulltext=include_fulltext)
    else:
        members, dropped = _only_members(folder, only, include_fulltext=include_fulltext), {}

    if only is not None and only_manifest_from_remote is not None:
        doc = ProfileDocument.model_validate_json(document)
        doc.has_part, doc.subject_of = _project_only_manifest(
            folder, members[1:], only_manifest_from_remote
        )
        document = canonical_dumps(doc.model_dump(mode="json")).encode("utf-8")

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for path in members:
            data = document if path == PROFILE_DOCUMENT else folder.read(path)
            _add(tf, path, data or b"")
    return ProfileArchive(data=buf.getvalue(), members=frozenset(members), dropped=dropped)


def build_viewer_archive(folder: ProfileFolder, *, viewer: ViewerTier) -> bytes:
    """Tar+gzip only what a viewer entitled to ``viewer`` may see.

    The egress archive an HTTP caller can reach. What ships is decided by
    :func:`~researcher_profiles.publish._export.plan_profile_export`, the
    same projection ``rp publish`` writes, so the two cannot drift. The
    whole-profile gate is the caller's job.
    """
    from ..publish._export import plan_profile_export

    plan = plan_profile_export(folder, viewer)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        _add(tf, PROFILE_DOCUMENT, plan.document)
        for path in plan.files:
            _add(tf, path, folder.read(path) or b"")
    return buf.getvalue()


def _is_fulltext(path: ProfilePath) -> bool:
    """Whether a file sits inside ``sources/papers/``."""
    return path.segments[: len(FULLTEXT_SUBDIR)] == FULLTEXT_SUBDIR


#: Path predicates for artifact classes a push may legitimately omit. When the
#: archive carries none of a class and the live profile has some, ingest keeps
#: the live copies. Deleting them takes an explicit prune.
WITHHELD_CLASSES: dict[str, Callable[[ProfilePath], bool]] = {
    "fulltext": _is_fulltext,
    "index": lambda path: path.segments[0] == FLAT_INDEX_URL.segments[0],
    # Owner-curated interest seed papers. A rebuild never carries them, so a
    # replace-mode push from a build must not wipe them.
    "seed_papers": lambda path: path == SEED_PAPERS_URL,
    # What the owner turned down, kept for the same reason.
    "not_interested_papers": lambda path: path == NOT_INTERESTED_PAPERS_URL,
    # Summaries of the owner's unpublished documents, which a build never sees.
    "private_documents": lambda path: path == PRIVATE_DOCUMENTS_URL,
}

#: What an ingest does with a live file the archive does not carry:
#:
#: * ``replace`` (the default): keep it only when it belongs to a
#:   :data:`WITHHELD_CLASSES` class the archive carried no member of.
#: * ``merge``: keep it, always (``rp push --only``).
#: * ``prune``: delete it, always. The archive is the whole profile.
#:
#: Kept files get their manifest entries spliced back in
#: (:func:`_splice_kept_into_manifest`).
PushMode = Literal["replace", "merge", "prune"]

#: The :data:`PushMode` values, for a route validating a query parameter.
PUSH_MODES = get_args(PushMode)

#: Class name for a kept file no :data:`WITHHELD_CLASSES` predicate matches
#: (only ``merge`` produces these).
OTHER_CLASS = "other"


class _Member(tarfile.TarInfo):
    """A tar header, refused as it is parsed unless it is a plain file or a folder.

    ``tarfile`` reads an extended header (a long name, pax records, a sparse
    map) into memory before it hands a member over, at whatever size it claims.
    """

    _PLAIN = frozenset({tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE})
    _EXTENDED = frozenset({tarfile.GNUTYPE_LONGNAME, tarfile.XHDTYPE, tarfile.XGLTYPE})
    _MAX_EXTENDED_BYTES = 64 * 1024

    @classmethod
    def frombuf(cls, buf, encoding, errors):
        # Older Pythons parse every header here.
        return cls._checked(super().frombuf(buf, encoding, errors))

    @classmethod
    def _frombuf(cls, buf, encoding, errors, **kw):
        # Newer ones (3.12.16, 3.14.11) parse every header here instead.
        return cls._checked(super()._frombuf(buf, encoding, errors, **kw))

    @classmethod
    def _checked(cls, member):
        if member.type in cls._EXTENDED:
            if member.size > cls._MAX_EXTENDED_BYTES:
                raise UploadError("the archive holds an oversized header")
        elif member.type not in cls._PLAIN:
            raise UploadError(f"only plain files are allowed: {member.name[:200]!r}")
        return member

    def _proc_gnusparse_10(self, next, pax_headers, tarfile):  # noqa: A002, ARG002
        raise UploadError(f"only plain files are allowed: {next.name[:200]!r}")


class _Unpacked(gzip.GzipFile):
    """A gzipped tar, decompressed as it is read, up to a fixed total."""

    #: The files, and the tar's own headers and padding around them.
    left = MAX_UNPACKED_BYTES + MAX_MEMBERS * 2048

    def read(self, size: int | None = -1) -> bytes:
        out = super().read(size)
        self.left -= len(out)
        if self.left < 0:
            raise UploadError("the archive is too large when unpacked")
        return out


def unpack_archive(
    data: bytes, folder: ProfileFolder, *, include_fulltext: bool = True
) -> set[ProfilePath]:
    """Write a gzipped profile tarball's files into ``folder``; returns every path it named.

    Raises :class:`UploadError` for the whole archive when a member is not a
    plain file, a name is not a :class:`~researcher_profiles.schema.ProfilePath`
    or comes twice, there are too many files or bytes, or ``profile.jsonld`` is
    not at the root.

    Two classes are counted as sent and not written: everything under
    ``.cache/``, since a reader builds its own index and opens no other, and,
    without ``include_fulltext``, ``sources/papers/``. The ingest path passes
    the server's ``accept_fulltext``, so a client cannot land full text on a
    registry by sending it anyway.
    """
    sent: set[ProfilePath] = set()
    total = 0
    try:
        body = _Unpacked(fileobj=io.BytesIO(data))
        with tarfile.open(fileobj=body, mode="r|", tarinfo=_Member) as tf:
            for n, member in enumerate(tf):
                if n >= MAX_MEMBERS:
                    raise UploadError(f"the archive holds more than {MAX_MEMBERS} entries")
                if member.isdir():
                    continue
                path = ProfilePath.parse(member.name.removeprefix("./"))
                if path is None or member.issparse() or len(path.segments) > MAX_DEPTH:
                    raise UploadError(f"not a usable file name: {member.name[:200]!r}")
                if path in sent:
                    raise UploadError(f"the archive holds {path!r} twice")
                sent.add(path)
                total += member.size
                if total > MAX_UNPACKED_BYTES:
                    raise UploadError("the archive is too large when unpacked")
                if path.segments[0] == CACHE_DIRNAME:
                    continue
                if not include_fulltext and _is_fulltext(path):
                    continue
                if member.size > folder.max_file_bytes:
                    raise UploadError(f"{path} is larger than {folder.max_file_bytes} bytes")
                folder.write(path, tf.extractfile(member).read())
    except (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError, RecursionError) as e:
        raise UploadError(f"not a readable gzipped tar archive: {e}") from e
    except OSError as e:
        # Two names that cannot both be files, such as ``a`` and ``a/b``.
        if e.errno not in _CLASHES:
            raise
        raise UploadError(f"the archive names one path as a file and a folder: {e}") from e
    if not sent:
        raise UploadError("empty archive")
    if PROFILE_DOCUMENT not in sent:
        raise UploadError(
            "archive must contain profile.jsonld at its root "
            "(tar the profile directory's contents, not the directory itself)"
        )
    return sent


_CLASHES = frozenset({errno.ENOTDIR, errno.EISDIR, errno.EEXIST, errno.ENOTEMPTY})


def ingest_archive(
    store: ProfileStore,
    slug: str,
    data: bytes,
    *,
    include_fulltext: bool = False,
    build_index: bool = False,
    gate: "Callable[[str], None] | None" = None,
    mode: PushMode = "replace",
) -> IngestResult:
    """Validate, stage, and commit an uploaded profile tarball into ``store``.

    ``build_index`` as in :meth:`ProfileStore.commit_folder`.

    ``gate`` is called with the staged profile's rid after extraction and
    before commit; whatever it raises aborts the ingest with nothing written.
    The rid says who the profile is about, so any "may you write this
    profile" check has to see it. See ``app.state.push_gate``.

    Absence from the tarball is not automatically a deletion: :data:`PushMode`
    says what it means. Kept files are merged into staging before commit, so
    the store still sees one complete folder.
    """
    with staging_folder(slug, beside=store.root) as folder:
        sent = unpack_archive(data, folder, include_fulltext=include_fulltext)
        if gate is not None:
            gate(_staged_rid(folder))
        dropped = _not_landed(sent, folder)
        kept = _keep_omitted(store, slug, folder, sent, mode=mode)
        kept_flat = {path for paths in kept.values() for path in paths}
        spliced = (
            _splice_kept_into_manifest(folder, _live_manifest(store, slug), kept_flat)
            if kept_flat
            else 0
        )
        _settle_interest_lists(folder, kept)
        result = store.commit_folder(slug, folder, build_index=build_index)
        result.kept = {cls: len(paths) for cls, paths in kept.items()}
        result.dropped = dropped
        result.spliced = spliced
        result.mode = mode
        result.manifest_counts = _committed_manifest_counts(store, slug)
        return result


def _settle_interest_lists(folder: ProfileFolder, kept: Collection[str]) -> None:
    """Take a work that is on both interest lists off one of them.

    ``kept`` names the :data:`WITHHELD_CLASSES` the server kept from the live
    profile. A kept list wins over one the archive carried: the archive says
    nothing about it, so its sender had not seen what the owner put there since.
    When both came in the archive, the not-interested list wins.
    """
    from ..profile.researcher_profile import _split_same_works

    staged = load_staged(folder)
    seeds, turned_down = staged.seed_papers, staged.not_interested_papers
    if "seed_papers" in kept:
        if "not_interested_papers" in kept:
            return
        rest, both = _split_same_works(turned_down, seeds)
        path, save = NOT_INTERESTED_PAPERS_URL, staged.storage.save_not_interested_papers
    else:
        rest, both = _split_same_works(seeds, turned_down)
        path, save = SEED_PAPERS_URL, staged.storage.save_seed_papers
    if not both:
        return
    save(rest)
    _restamp(folder, path)
    logger.info("dropped %d entries of %s that the other interest list holds", len(both), path)


def _restamp(folder: ProfileFolder, path: ProfilePath) -> None:
    """Make the staged manifest entry for ``path`` describe the bytes now there."""
    doc = load_staged(folder).metadata
    data = folder.read(path) or b""
    for part in (*doc.has_part, *doc.subject_of):
        if part.content_url == path:
            part.bytes, part.sha256 = len(data), hashlib.sha256(data).hexdigest()
    folder.write(PROFILE_DOCUMENT, canonical_dumps(doc.model_dump(mode="json")).encode("utf-8"))


def _not_landed(sent: set[ProfilePath], folder: ProfileFolder) -> dict[str, int]:
    """How many sent files :func:`unpack_archive` left out, by drop reason."""
    counts: dict[str, int] = {}
    for path in sent - set(folder.files()):
        reason = "fulltext" if _is_fulltext(path) else "local_cache"
        counts[reason] = counts.get(reason, 0) + 1
    return counts


def _live_manifest(store: ProfileStore, slug: str) -> dict[ProfilePath, tuple[str, ArtifactRef]]:
    """``{contentUrl: (manifest_slot, entry)}`` for the profile the store holds.

    Empty when the store does not hold it yet.
    """
    if not store.exists(slug):
        return {}
    meta = store.get(slug).metadata
    return {
        **{p.content_url: ("subjectOf", p) for p in meta.subject_of},
        # ``hasPart`` wins a duplicate contentUrl, as in the SQL store.
        **{p.content_url: ("hasPart", p) for p in meta.has_part},
    }


def _splice_kept_into_manifest(
    folder: ProfileFolder,
    live_manifest: Mapping[ProfilePath, tuple[str, ArtifactRef]],
    kept: set[ProfilePath],
) -> int:
    """Add the live manifest entries for every kept file the staged manifest omits.

    A kept file the committed manifest does not list is a file no reader can
    fetch, and the SQL store (which writes rows by the manifest) never
    persists it. Keeping bytes without the entry would be a silent delete.
    Returns how many entries were added; spliced entries follow the staged
    ones, sorted by ``contentUrl``.
    """
    doc = load_staged(folder).metadata
    staged = {p.content_url for p in (*doc.has_part, *doc.subject_of)}
    missing = sorted(p for p in kept if p not in staged and p in live_manifest)
    if not missing:
        return 0

    parts = {"hasPart": list(doc.has_part), "subjectOf": list(doc.subject_of)}
    for path in missing:
        slot, entry = live_manifest[path]
        parts[slot].append(entry)
    doc.has_part, doc.subject_of = parts["hasPart"], parts["subjectOf"]
    # ``dateModified`` is left alone: the push stamps it through the normal
    # write path.
    folder.write(PROFILE_DOCUMENT, canonical_dumps(doc.model_dump(mode="json")).encode("utf-8"))
    logger.info("spliced %d kept manifest entry(ies) back into %s", len(missing), folder.root)
    return len(missing)


def _committed_manifest_counts(store: ProfileStore, slug: str) -> dict[str, int]:
    """``{role: count}`` over the manifest the store now holds, post-commit.

    Read back from the store, so it describes what was committed, not what
    was offered.
    """
    try:
        entries = store.get(slug).manifest()
    # Boundary: reporting must never fail a push that already committed.
    except Exception:  # noqa: BLE001
        logger.warning("could not read back the committed manifest for %s", slug, exc_info=True)
        return {}
    counts: dict[str, int] = {}
    for entry in entries:
        role = entry.role or OTHER_CLASS
        counts[role] = counts.get(role, 0) + 1
    return counts


def _keep_omitted(
    store: ProfileStore,
    slug: str,
    folder: ProfileFolder,
    sent: set[ProfilePath],
    *,
    mode: PushMode,
) -> dict[str, list[ProfilePath]]:
    """Copy the live files the archive omitted into ``folder``, per ``mode``.

    Under ``replace`` a :data:`WITHHELD_CLASSES` class is kept only when the
    archive carried none of it: one member of a class makes the archive
    authoritative for the whole class. Under ``merge`` every live file the
    archive did not name is kept, counted under its class or
    :data:`OTHER_CLASS`. Under ``prune`` nothing is. Nothing under ``.cache/``
    ever is. Returns ``{class: [paths kept]}``.

    Fulltext kept this way is the server's own copy, already admitted under
    its ``accept_fulltext`` policy, so that gate does not apply here.
    """
    if mode == "prune" or not store.exists(slug):
        return {}

    if mode == "merge":
        classes: dict[str, Callable[[ProfilePath], bool]] = {
            **WITHHELD_CLASSES,
            OTHER_CLASS: lambda path: path.segments[0] != CACHE_DIRNAME,
        }
    else:
        classes = {
            cls: match
            for cls, match in WITHHELD_CLASSES.items()
            if not any(match(path) for path in sent)
        }
        if not classes:
            return {}

    kept: dict[str, list[ProfilePath]] = {}
    live_slug = store.resolve_slug(slug)
    with tempfile.TemporaryDirectory(prefix=f"rp-keep-{slug}-") as tmp:
        # The folder form, not a lookup per manifest entry: no entry names the
        # flat index's own files.
        live = (
            ProfileFolder(store.root / live_slug)
            if store.root is not None
            else store.export_folder(live_slug, Path(tmp))
        )
        for path in live.files():
            if path in sent:
                continue
            cls = next((c for c, match in classes.items() if match(path)), None)
            if cls is None:
                continue
            try:
                folder.write(path, live.read(path) or b"")
            except OSError as e:
                raise UploadError(f"the archive puts something else at {path!r}") from e
            kept.setdefault(cls, []).append(path)
    return kept


def _staged_rid(folder: ProfileFolder) -> str:
    """The rid a staged folder declares, read the way ``commit_folder`` reads it."""
    return load_staged(folder).metadata.rid


@contextmanager
def staging_folder(slug: str, *, beside: Path | None = None) -> Iterator[ProfileFolder]:
    """An empty folder to receive a profile in, removed on the way out.

    ``beside`` is a profiles root to make it in, since ``os.rename`` cannot
    cross a filesystem; otherwise it is made in temporary space.
    """
    parent = beside or Path(tempfile.mkdtemp(prefix=f"rp-upload-{slug}-"))
    folder = ProfileFolder(parent / f".upload-{slug}-{uuid.uuid4().hex}", create=True)
    try:
        yield folder
    finally:
        shutil.rmtree(folder.root if beside else parent, ignore_errors=True)
