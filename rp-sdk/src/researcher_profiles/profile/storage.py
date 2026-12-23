"""``ArtifactStorage``: where one profile's artifacts live.

:class:`researcher_profiles.store.ProfileStore` is a set of profiles;
:class:`ArtifactStorage` is one profile's backing: its artifacts, the derived
digest, the raw bodies, the manifest, and the transaction. The profile owns
identity, caching, validation and stamping; a storage owns I/O, serialization
and the transaction.

Implementations:

=================================  =====================================  =========
Storage                            Backing                                Extra
=================================  =====================================  =========
:class:`DirectoryArtifactStorage`  a profile directory                    core
``store.sql.SqlArtifactStorage``   the ``rp_*`` rows for one profile      ``[sql]``
``client.ApiArtifactStorage``      a live ``researcher_profiles.api``     ``[llm]``
``client.StaticArtifactStorage``   a published directory on a dumb host   ``[llm]``
=================================  =====================================  =========

It is an abstract base rather than a ``Protocol`` so it can hold shared code
and so an incomplete backend fails at construction, not at first use.
"""

import abc
import json
import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, Optional

from pydantic import ValidationError

from .._content_hash import content_hash_for
from ..build_state import BuildState
from ..errors import CapabilityUnavailableError, ProfileLoadError, ProfileWriteError
from ..schema import (
    CITATIONS_URL,
    EXPERTISE_URL,
    GRANTS_URL,
    NOT_INTERESTED_PAPERS_URL,
    PAPERS_URL,
    PRIVATE_DOCUMENTS_URL,
    PROFILE_DOCUMENT,
    SEED_PAPERS_URL,
    SOUL_URL,
    SUMMARY_SUFFIX,
    TRIALS_URL,
    ArtifactRef,
    GrantRecord,
    GrantsDocument,
    NotInterestedPaperRecord,
    NotInterestedPapersDocument,
    PaperRecord,
    PapersDocument,
    PrivateDocumentRecord,
    PrivateDocumentsDocument,
    ProfileDocument,
    ProfilePath,
    SeedPaperRecord,
    SeedPapersDocument,
    TrialRecord,
    TrialsDocument,
    summary_path,
)
from ..schema.jsonld import canonical_dumps
from .folder import ProfileFolder
from .write_unit import WriteContext

if TYPE_CHECKING:  # pragma: no cover
    from . import ResearcherProfile


def persistable_document(document: dict, *, where: str = "") -> dict:
    """``document`` fit to write as ``profile.jsonld``: registry-issued proofs dropped.

    Every filesystem write path calls this, so none can store an
    ``orcid_login`` proof (see
    :data:`~researcher_profiles.schema.REGISTRY_ISSUED_PROOF_KINDS`).
    """
    from ..schema import strip_registry_issued_from_document

    return strip_registry_issued_from_document(document, where=where)


class LazySummaries(Mapping[str, str]):
    """Lazy ``Mapping[str, str]`` over a fixed key set with fetch-on-access bodies.

    ``keys`` is snapshotted (sorted) at construction; ``fetch(key)`` is called
    at most once per key, on first access, and the body cached. Unknown keys
    raise :class:`KeyError` without calling ``fetch``. ``bodies`` are ones the
    backend already read with the keys: ``fetch`` is never called for them.
    """

    def __init__(
        self,
        keys: Iterable[str],
        fetch: Callable[[str], str],
        bodies: Optional[Mapping[str, str]] = None,
    ):
        self._keys = sorted(keys)
        self._fetch = fetch
        self._cache: dict[str, str] = dict(bodies or {})

    def __iter__(self) -> Iterator[str]:
        return iter(self._keys)

    def __len__(self) -> int:
        return len(self._keys)

    def __contains__(self, key: object) -> bool:
        return key in self._keys

    def __getitem__(self, key: str) -> str:
        if key in self._cache:
            return self._cache[key]
        if key not in self._keys:
            raise KeyError(key)
        text = self._fetch(key)
        self._cache[key] = text
        return text


class NoLocalIndex:
    """Every index operation refused with one message naming the remedy.

    The index counterpart of :class:`ReadOnlyArtifactStorage`.
    """

    def __init__(self, remedy: str, *, what: str = "the embedding index"):
        self._remedy = remedy
        self._what = what

    def _refuse(self, operation: str) -> NoReturn:
        raise CapabilityUnavailableError(
            f"{operation} needs a local profile directory ({self._what}); {self._remedy}"
        )

    def build(self, *, force: bool = False, backend: Any = None) -> NoReturn:  # noqa: ARG002
        self._refuse("build_index")

    def search(self, query: str, k: int = 5, filter: dict | None = None) -> NoReturn:  # noqa: ARG002
        self._refuse("search")

    def search_similar(
        self,
        source_type: str,  # noqa: ARG002
        source_id: str,  # noqa: ARG002
        chunk_index: int = 0,  # noqa: ARG002
        k: int = 5,  # noqa: ARG002
    ) -> NoReturn:
        self._refuse("search_similar")

    def embedding(self, kind: str = "centroid") -> NoReturn:  # noqa: ARG002
        self._refuse("the profile embedding")


class ArtifactStorage(abc.ABC):
    """Where one profile's artifacts live. The whole persistence surface."""

    # Identity

    @property
    @abc.abstractmethod
    def key(self) -> str:
        """Stable identity for ``__eq__`` / ``__hash__`` / ``__repr__``.

        ``file:/abs/path`` | ``db:<url>#<profile_id>`` | ``api:<base>/<slug>`` |
        ``static:<base>``. Opaque: compared, never parsed.
        """

    @property
    @abc.abstractmethod
    def slug(self) -> str:
        """The profile's display handle. Not identity; see ``rid``."""

    @property
    @abc.abstractmethod
    def rid_hint(self) -> str | None:
        """The rid when the backend knows it without reading a document, else ``None``.

        Lets a write unit name the profile while its document is being replaced.
        """

    @property
    def profile_id(self) -> int | None:
        """The store's record key for this profile, or ``None`` on a backend
        with none (a directory, a published site)."""
        return None

    @property
    @abc.abstractmethod
    def directory(self) -> Path | None:
        """The filesystem directory backing this profile, or ``None``.

        Only the serve-time caches under ``.cache/``, which ``ArtifactStorage``
        does not cover, may branch on it.
        """

    @abc.abstractmethod
    def locate(self, *parts: str) -> str:
        """Human-readable locator for one artifact, display only."""

    # The 8 artifacts

    @abc.abstractmethod
    def load_document(self) -> ProfileDocument:
        """Read and validate the profile document. Raises on a bad one."""

    @abc.abstractmethod
    def load_persisted_document(self) -> dict[str, Any]:
        """The serialized document currently stored; ``{}`` when absent/unreadable.

        The ``dateModified`` comparison basis. Swallows errors where
        :meth:`load_document` raises: an unreadable predecessor is no
        predecessor, so the next write gets stamped.
        """

    @abc.abstractmethod
    def save_document(self, data: Mapping[str, Any]) -> None:
        """Persist the already-stamped, canonicalized, re-validated document."""

    @abc.abstractmethod
    def load_expertise(self) -> str: ...

    @abc.abstractmethod
    def save_expertise(self, text: str) -> None: ...

    @abc.abstractmethod
    def load_soul(self) -> str: ...

    @abc.abstractmethod
    def save_soul(self, text: str) -> None: ...

    @abc.abstractmethod
    def load_papers(self) -> list[PaperRecord]: ...

    @abc.abstractmethod
    def save_papers(self, papers: list[PaperRecord]) -> None: ...

    @abc.abstractmethod
    def load_grants(self) -> list[GrantRecord]: ...

    @abc.abstractmethod
    def save_grants(self, grants: list[GrantRecord]) -> None: ...

    @abc.abstractmethod
    def write_artifact(
        self,
        content_url: ProfilePath,
        text: str,
        *,
        role: str,
        name: str,
        encoding_format: str = "text/plain",
        manifest_slot: str = "hasPart",
    ) -> None:
        """Persist one arbitrary manifest artifact's text body.

        For artifacts with no named ``save_*`` writer.

        ``role``/``name``/``encoding_format``/``manifest_slot`` describe the
        manifest entry. A backend that derives its manifest by walking a
        directory ignores them; one that stores manifest rows needs them.
        """

    @abc.abstractmethod
    def delete_artifact(self, content_url: ProfilePath) -> None:
        """Delete one artifact and its manifest entry; an absent one is not an error.

        For artifacts with no named delete (summaries have ``delete_summary``,
        citations ``save_citations(None)``).
        """

    def load_trials(self) -> list[TrialRecord]:
        """Read ``sources/trials.jsonld``; empty when absent."""
        raw = self.artifact_text(TRIALS_URL)
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ProfileLoadError(self.locate(TRIALS_URL), f"JSON parse error: {e}", e) from e
        try:
            return TrialsDocument.model_validate(data or {}).has_part
        except (ValidationError, ValueError) as e:
            raise ProfileLoadError(self.locate(TRIALS_URL), f"schema error: {e}", e) from e

    def save_trials(self, trials: list[TrialRecord]) -> None:
        """Write ``sources/trials.jsonld`` from ``trials``."""
        doc = TrialsDocument(about=self._collection_about(), has_part=trials)
        self.write_artifact(
            TRIALS_URL,
            canonical_dumps(doc.model_dump(mode="json")),
            role="trials",
            name="Clinical trials",
            encoding_format="application/ld+json",
        )

    def load_seed_papers(self) -> list[SeedPaperRecord]:
        """Read ``sources/seed_papers.jsonld``; empty when absent."""
        raw = self.artifact_text(SEED_PAPERS_URL)
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ProfileLoadError(self.locate(SEED_PAPERS_URL), f"JSON parse error: {e}", e) from e
        try:
            return SeedPapersDocument.model_validate(data or {}).has_part
        except (ValidationError, ValueError) as e:
            raise ProfileLoadError(self.locate(SEED_PAPERS_URL), f"schema error: {e}", e) from e

    def save_seed_papers(self, seeds: list[SeedPaperRecord]) -> None:
        """Write ``sources/seed_papers.jsonld`` from ``seeds``.

        An empty list writes an empty collection, so the manifest entry and
        the tier the owner chose for it survive removing the last seed.
        """
        doc = SeedPapersDocument(about=self._collection_about(), has_part=seeds)
        self.write_artifact(
            SEED_PAPERS_URL,
            canonical_dumps(doc.model_dump(mode="json")),
            role="seed_papers",
            name="Interest seed papers",
            encoding_format="application/ld+json",
        )

    def load_not_interested_papers(self) -> list[NotInterestedPaperRecord]:
        """Read ``sources/not_interested_papers.jsonld``; empty when absent."""
        url = NOT_INTERESTED_PAPERS_URL
        raw = self.artifact_text(url)
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ProfileLoadError(self.locate(url), f"JSON parse error: {e}", e) from e
        try:
            return NotInterestedPapersDocument.model_validate(data or {}).has_part
        except (ValidationError, ValueError) as e:
            raise ProfileLoadError(self.locate(url), f"schema error: {e}", e) from e

    def save_not_interested_papers(self, records: list[NotInterestedPaperRecord]) -> None:
        """Write ``sources/not_interested_papers.jsonld`` from ``records``.

        An empty list writes an empty collection, for the reason
        :meth:`save_seed_papers` does.
        """
        doc = NotInterestedPapersDocument(about=self._collection_about(), has_part=records)
        self.write_artifact(
            NOT_INTERESTED_PAPERS_URL,
            canonical_dumps(doc.model_dump(mode="json")),
            role="not_interested_papers",
            name="Not-interested papers",
            encoding_format="application/ld+json",
        )

    def load_private_documents(self) -> list[PrivateDocumentRecord]:
        """Read ``sources/private_documents.jsonld``; empty when absent."""
        url = PRIVATE_DOCUMENTS_URL
        raw = self.artifact_text(url)
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ProfileLoadError(self.locate(url), f"JSON parse error: {e}", e) from e
        try:
            return PrivateDocumentsDocument.model_validate(data or {}).has_part
        except (ValidationError, ValueError) as e:
            raise ProfileLoadError(self.locate(url), f"schema error: {e}", e) from e

    def save_private_documents(self, docs: list[PrivateDocumentRecord]) -> None:
        """Write ``sources/private_documents.jsonld`` from ``docs``.

        An empty list writes an empty collection, for the reason
        :meth:`save_seed_papers` does.
        """
        doc = PrivateDocumentsDocument(about=self._collection_about(), has_part=docs)
        self.write_artifact(
            PRIVATE_DOCUMENTS_URL,
            canonical_dumps(doc.model_dump(mode="json")),
            role="private_documents",
            name="Private documents",
            encoding_format="application/ld+json",
        )

    def _collection_about(self) -> str | None:
        """The ``@id`` a collection envelope points ``about`` at, if readable.

        ``None`` mid-create; ``about`` is a back-link, not identity.
        """
        try:
            return self.load_document().id_
        except ProfileLoadError:
            return None

    @abc.abstractmethod
    def load_citations(self) -> Any: ...

    @abc.abstractmethod
    def save_citations(self, data: Any) -> None:
        """``None`` deletes it; it is not a JSON null."""

    @abc.abstractmethod
    def load_summaries(self) -> Mapping[str, str]: ...

    @abc.abstractmethod
    def save_summary(self, paper_id: str, text: str) -> None: ...

    @abc.abstractmethod
    def delete_summary(self, paper_id: str) -> None: ...

    @abc.abstractmethod
    def load_build_state(self) -> BuildState: ...

    @abc.abstractmethod
    def save_build_state(self, state: BuildState) -> None: ...

    # Derived

    @abc.abstractmethod
    def content_hash(self) -> str:
        """``sha256:<hex>`` over the canonical document, the SOUL text and the
        expertise narrative (:func:`researcher_profiles._content_hash.content_hash_for`).

        That is exactly the surface a patch can touch, so it is a correct
        staleness signal. Derived, so there is no writer.
        """

    def _summary_path(self, paper_id: str) -> ProfilePath:
        """The address one paper's summary is written to."""
        path = summary_path(paper_id)
        if path is None:
            raise ProfileWriteError(
                self.locate("sources", "summaries"),
                f"paper_id {paper_id!r} cannot be used as a summary filename",
            )
        return path

    # Raw bodies

    @abc.abstractmethod
    def held(self) -> Mapping[ProfilePath, int | None]:
        """Each file the backend holds bytes for, with its size (``None`` when unknown).

        A manifest entry whose path is not here has no content.
        """

    @abc.abstractmethod
    def artifact_text(self, content_url: ProfilePath) -> str | None:
        """One manifest artifact's body as text, verbatim, or ``None``.

        Verbatim matters: ``read_bytes().decode()``, never ``read_text()``.
        Extracted PDF text can carry lone ``\\r``, and universal-newline
        translation would silently edit it.
        """

    @abc.abstractmethod
    def artifact_bytes(self, content_url: ProfilePath) -> bytes | None: ...

    @abc.abstractmethod
    def collection_envelope(self, content_url: ProfilePath) -> dict:
        """A collection node (papers/grants .jsonld) minus ``hasPart``."""

    # Manifest

    @abc.abstractmethod
    def build_manifest(self) -> tuple[list[ArtifactRef], list[ArtifactRef]]:
        """Generate ``(hasPart, subjectOf)`` from what the backend holds."""

    # Transaction

    @abc.abstractmethod
    def new_write_context(self, profile: "ResearcherProfile", kind: str) -> WriteContext:
        """Open whatever transaction this backend has and describe the unit."""

    def refresh_derived(self, ctx: WriteContext) -> None:
        """Refresh store-maintained derived state, inside the write unit.

        Runs before the pre-commit hooks, so a hook reading
        :meth:`content_hash` sees the new content.
        """

    def commit(self, ctx: WriteContext) -> None:
        """Commit the unit. A no-op for a backend with no transaction."""

    def rollback(self, ctx: WriteContext) -> None:
        """Roll the unit back. A no-op for a backend with no transaction.

        Compensating writes live on
        :class:`researcher_profiles.profile.write_unit.WriteUnit` and run before this.
        """

    # Capability overrides

    def persona(self, profile: "ResearcherProfile") -> Any | None:  # noqa: ARG002
        """A backend-supplied persona manager, or ``None`` for the local one."""
        return None

    def index(self, profile: "ResearcherProfile") -> Any | None:  # noqa: ARG002
        """A backend-supplied index manager, or ``None`` for the local one."""
        return None


class ReadOnlyArtifactStorage(ArtifactStorage):
    """Every writer refused with one message. Reads stay fully supported.

    :meth:`new_write_context` raises, so a pre-commit hook never observes a
    write that cannot happen.
    """

    def _writes_unsupported(self, what: str) -> NoReturn:
        raise ProfileWriteError(
            self.locate(what),
            f"{type(self).__name__} is a read-only view of a published profile; "
            "pull a local copy with researcher_profiles.client.install_profile() "
            "and edit that",
        )

    # Writers

    def save_document(self, data: Mapping[str, Any]) -> None:  # noqa: ARG002
        self._writes_unsupported("profile.jsonld")

    def save_expertise(self, text: str) -> None:  # noqa: ARG002
        self._writes_unsupported(EXPERTISE_URL)

    def save_soul(self, text: str) -> None:  # noqa: ARG002
        self._writes_unsupported(SOUL_URL)

    def save_papers(self, papers: list[PaperRecord]) -> None:  # noqa: ARG002
        self._writes_unsupported(PAPERS_URL)

    def save_grants(self, grants: list[GrantRecord]) -> None:  # noqa: ARG002
        self._writes_unsupported(GRANTS_URL)

    def write_artifact(
        self,
        content_url: ProfilePath,
        text: str,  # noqa: ARG002
        *,
        role: str,  # noqa: ARG002
        name: str,  # noqa: ARG002
        encoding_format: str = "text/plain",  # noqa: ARG002
        manifest_slot: str = "hasPart",  # noqa: ARG002
    ) -> None:
        self._writes_unsupported(content_url)

    def delete_artifact(self, content_url: ProfilePath) -> None:
        self._writes_unsupported(content_url)

    def save_citations(self, data: Any) -> None:  # noqa: ARG002
        self._writes_unsupported(CITATIONS_URL)

    def save_summary(self, paper_id: str, text: str) -> None:  # noqa: ARG002
        self._writes_unsupported(f"sources/summaries/{paper_id}{SUMMARY_SUFFIX}")

    def delete_summary(self, paper_id: str) -> None:
        self._writes_unsupported(f"sources/summaries/{paper_id}{SUMMARY_SUFFIX}")

    def save_build_state(self, state: BuildState) -> None:  # noqa: ARG002
        self._writes_unsupported("build_state.json")

    def new_write_context(self, profile: "ResearcherProfile", kind: str) -> WriteContext:  # noqa: ARG002
        self._writes_unsupported(kind)

    # Reads with no remote equivalent

    def load_persisted_document(self) -> dict[str, Any]:
        """No stored predecessor to compare against: nothing to stamp."""
        return {}

    def load_build_state(self) -> BuildState:
        """Build state is local-only; a published record never carries it."""
        return BuildState()

    def held(self) -> Mapping[ProfilePath, int | None]:
        """Every manifest entry, with its recorded size.

        Not checked per file: a host that lists a file and 404s on it is
        broken, not withholding.
        """
        return {p.content_url: p.bytes for parts in self.build_manifest() for p in parts}


class DirectoryArtifactStorage(ArtifactStorage):
    """A profile directory. The reference backend. Every file goes through :class:`ProfileFolder`."""

    def __init__(self, path: str | os.PathLike):
        p = Path(path).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"profile dir does not exist: {p}")
        if not p.is_dir():
            raise NotADirectoryError(f"profile path is not a directory: {p}")
        self._folder = ProfileFolder(p)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"DirectoryArtifactStorage({str(self.directory)!r})"

    # Identity

    @property
    def key(self) -> str:
        return f"file:{self.directory}"

    @property
    def slug(self) -> str:
        return self.directory.name

    @property
    def rid_hint(self) -> None:
        return None

    @property
    def directory(self) -> Path:
        return self._folder.root

    def locate(self, *parts: str) -> str:
        return "/".join((str(self.directory), *parts))

    # One file

    def _text(self, path: ProfilePath) -> str | None:
        """One file's text, or ``None`` when the directory does not hold it."""
        try:
            raw = self._folder.read(path)
            return None if raw is None else raw.decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise ProfileLoadError(
                self.locate(path), f"could not read {path.segments[-1]}: {e}", e
            ) from e

    def _json(self, path: ProfilePath) -> Any:
        """One file's parsed JSON, or ``None`` when the directory does not hold it."""
        raw = self._text(path)
        try:
            return None if raw is None else json.loads(raw)
        except json.JSONDecodeError as e:
            raise ProfileLoadError(self.locate(path), f"JSON parse error: {e}", e) from e

    def _write(self, path: ProfilePath, text: str) -> None:
        try:
            self._folder.write(path, text.encode("utf-8"))
        except OSError as e:
            raise ProfileWriteError(
                self.locate(path), f"could not write {path.segments[-1]}: {e}", e
            ) from e

    def _delete(self, path: ProfilePath) -> None:
        try:
            self._folder.delete(path)
        except OSError as e:
            raise ProfileWriteError(
                self.locate(path), f"could not delete {path.segments[-1]}: {e}", e
            ) from e

    # The profile document

    def load_persisted_document(self) -> dict[str, Any]:
        """The serialized document on disk; ``{}`` when absent or unreadable."""
        from ..utils.date_modified import read_published_document

        return read_published_document(self.directory)

    def load_document(self) -> ProfileDocument:
        """Read and validate ``profile.jsonld``."""
        if self._folder.stat(PROFILE_DOCUMENT) is None:
            raise ProfileLoadError(
                self.locate(PROFILE_DOCUMENT), "could not read profile.jsonld: no such file"
            )
        try:
            return ProfileDocument.model_validate(self._json(PROFILE_DOCUMENT) or {})
        except ValidationError as e:
            raise ProfileLoadError(self.locate(PROFILE_DOCUMENT), f"schema error: {e}", e) from e

    def save_document(self, data: Mapping[str, Any]) -> None:
        """Persist the already stamped and validated profile document."""
        data = persistable_document(dict(data), where=self.locate(PROFILE_DOCUMENT))
        self._write(PROFILE_DOCUMENT, canonical_dumps(data))

    def content_hash(self) -> str:
        """Recomputed on every call.

        A SOUL or narrative read failure propagates: a digest over part of its
        surface would report a changed profile as fresh forever.
        """
        return content_hash_for(
            self.load_persisted_document(), self.load_soul() or "", self.load_expertise() or ""
        )

    # Persona documents

    def load_expertise(self) -> str:
        return self._text(EXPERTISE_URL) or ""

    def save_expertise(self, text: str) -> None:
        self._write(EXPERTISE_URL, text)

    def load_soul(self) -> str:
        return self._text(SOUL_URL) or ""

    def save_soul(self, text: str) -> None:
        self._write(SOUL_URL, text)

    # Collections

    def _about(self) -> str | None:
        """The ``@id`` a collection envelope points ``about`` at."""
        return self.load_document().id_

    def _load_collection(self, path: ProfilePath, model: Any) -> list:
        """A collection file's ``hasPart`` records; empty when the file is absent."""
        data = self._json(path)
        if data is None:
            return []
        try:
            return model.model_validate(data or {}).has_part
        except (ValidationError, ValueError) as e:
            raise ProfileLoadError(self.locate(path), f"schema error: {e}", e) from e

    def load_papers(self) -> list[PaperRecord]:
        return self._load_collection(PAPERS_URL, PapersDocument)

    def save_papers(self, papers: list[PaperRecord]) -> None:
        doc = PapersDocument(about=self._about(), has_part=papers)
        self._write(PAPERS_URL, canonical_dumps(doc.model_dump(mode="json")))

    def load_grants(self) -> list[GrantRecord]:
        return self._load_collection(GRANTS_URL, GrantsDocument)

    def save_grants(self, grants: list[GrantRecord]) -> None:
        doc = GrantsDocument(about=self._about(), has_part=grants)
        self._write(GRANTS_URL, canonical_dumps(doc.model_dump(mode="json")))

    def write_artifact(
        self,
        content_url: ProfilePath,
        text: str,
        *,
        role: str,  # noqa: ARG002 - the manifest is a directory walk here
        name: str,  # noqa: ARG002
        encoding_format: str = "text/plain",  # noqa: ARG002
        manifest_slot: str = "hasPart",  # noqa: ARG002
    ) -> None:
        """Write one artifact body into the directory.

        The manifest comes from a directory walk, so the descriptive
        arguments are unused here.
        """
        self._write(content_url, text)

    def delete_artifact(self, content_url: ProfilePath) -> None:
        """Remove one artifact file; the manifest is a directory walk, so that is all."""
        self._delete(content_url)

    # Citations and summaries

    def load_citations(self) -> Any:
        return self._json(CITATIONS_URL)

    def save_citations(self, data: Any) -> None:
        """Write ``sources/citations.json``; ``None`` deletes it."""
        if data is None:
            self._delete(CITATIONS_URL)
        else:
            self._write(CITATIONS_URL, json.dumps(data, indent=2))

    def load_summaries(self) -> Mapping[str, str]:
        """Return a mapping of summary-id -> markdown body.

        Keys come from the files in ``sources/summaries``. Bodies are read on
        first access.
        """
        paths = {
            p.segments[-1][: -len(SUMMARY_SUFFIX)]: p
            for p in self._folder.files()
            if p.segments[:-1] == ("sources", "summaries") and p.endswith(SUMMARY_SUFFIX)
        }

        def fetch(key: str) -> str:
            text = self._text(paths[key])
            if text is None:
                raise ProfileLoadError(self.locate(paths[key]), "could not read summary: gone")
            return text

        return LazySummaries(paths, fetch)

    def save_summary(self, paper_id: str, text: str) -> None:
        """Write ``sources/summaries/<paper_id>.summary.md``."""
        self._write(self._summary_path(paper_id), text)

    def delete_summary(self, paper_id: str) -> None:
        """Remove ``sources/summaries/<paper_id>.summary.md``; absent is fine."""
        self._delete(self._summary_path(paper_id))

    # Build state

    def load_build_state(self) -> BuildState:
        """Read ``.build/<slug>/meta/build_state.json``; empty when absent."""
        return BuildState.load(self.directory)

    def save_build_state(self, state: BuildState) -> None:
        """Persist ``.build/<slug>/meta/build_state.json``."""
        try:
            state.save(self.directory)
        except OSError as e:
            raise ProfileWriteError(
                self.locate(".build", "meta", "build_state.json"),
                f"could not write build state: {e}",
                e,
            ) from e

    # Raw bodies

    def held(self) -> Mapping[ProfilePath, int]:
        return self._folder.files()

    def artifact_text(self, content_url: ProfilePath) -> str | None:
        """One artifact's body as text, verbatim (see the base class)."""
        raw = self._folder.read(content_url)
        try:
            return None if raw is None else raw.decode("utf-8")
        except UnicodeDecodeError:
            return None

    def artifact_bytes(self, content_url: ProfilePath) -> bytes | None:
        return self._folder.read(content_url)

    def collection_envelope(self, content_url: ProfilePath) -> dict:
        """A collection node minus ``hasPart``, so a re-render is faithful."""
        try:
            data = self._json(content_url)
        except ProfileLoadError:
            data = None
        if not isinstance(data, dict):
            model = PapersDocument if content_url == PAPERS_URL else GrantsDocument
            data = model(about=self._about(), has_part=[]).model_dump(mode="json")
        return {k: v for k, v in data.items() if k != "hasPart"}

    # Manifest

    def build_manifest(self) -> tuple[list[ArtifactRef], list[ArtifactRef]]:
        """Generate ``(hasPart, subjectOf)`` from the files the directory holds."""
        from ..schema.manifest import build_manifest as _build

        return _build(self.directory)

    # Transaction

    def new_write_context(self, profile: "ResearcherProfile", kind: str) -> WriteContext:
        """No session and no transaction: ``atomic=False``."""
        return WriteContext(
            profile=profile,
            slug=self.slug,
            rid=profile.rid_or_empty(),
            kind=kind,
            session=None,
            atomic=False,
        )


__all__ = [
    "DirectoryArtifactStorage",
    "NoLocalIndex",
    "LazySummaries",
    "ArtifactStorage",
    "ReadOnlyArtifactStorage",
]
