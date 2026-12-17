"""Build-time and CLI schema validation for researcher-profile artifacts.

Design rules:

- Schemas come in-process from ``researcher_profiles.schema_export``; no
  vendored copies, no network fetch.
- This module imports nothing outside the SDK's core tier.
- Conformance is Pydantic ``model_validate``. ``additionalProperties`` stays
  ``true``; strictness lives in :func:`undeclared_terms`, a separate check.
- Content quality (expertise.md length, SOUL.md sections) is out of scope.
"""

import hashlib
import json
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError as PydanticValidationError

from .profile.folder import ProfileFolder
from .schema import (
    GRANTS_URL,
    NOT_INTERESTED_PAPERS_URL,
    PAPERS_URL,
    PRIVATE_DOCUMENTS_URL,
    PROFILE_DOCUMENT,
    SEED_PAPERS_URL,
    SQLITE_INDEX_URL,
    TRIALS_URL,
    GrantsDocument,
    NotInterestedPapersDocument,
    PapersDocument,
    PrivateDocumentsDocument,
    ProfileDocument,
    ProfilePath,
    SeedPapersDocument,
    SummaryFile,
    TrialsDocument,
)
from .schema.jsonld import CONTEXT_URL
from .schema_export import build_schemas
from .utils.paths import CACHE_DIRNAME, LEGACY_CACHE_DIRNAME

if TYPE_CHECKING:
    from .schema import ArtifactRef

# ---------------------------------------------------------------------------
# Schema name -> Pydantic model mapping
# ---------------------------------------------------------------------------
_SCHEMA_MODELS: dict[str, type] = {
    "profile_jsonld": ProfileDocument,
    "papers_jsonld": PapersDocument,
    "grants_jsonld": GrantsDocument,
    "trials_jsonld": TrialsDocument,
    "seed_papers_jsonld": SeedPapersDocument,
    "not_interested_papers_jsonld": NotInterestedPapersDocument,
    "private_documents_jsonld": PrivateDocumentsDocument,
    "summary_file": SummaryFile,
}


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Violation:
    """One schema conformance violation."""

    json_pointer: str
    keyword: str
    message: str
    found: str
    expected: str
    fix: str


@dataclass(frozen=True)
class TermUse:
    """An undeclared term found in a document."""

    term: str
    json_pointer: str
    sample_value: str


@dataclass
class ArtifactResult:
    """Validation result for a single artifact."""

    path: str
    schema_name: str
    exists: bool
    parsed: bool
    ok: bool
    violations: list[Violation] = field(default_factory=list)
    truncated: int = 0
    undeclared: list[TermUse] = field(default_factory=list)


@dataclass
class ProfileValidationReport:
    """Full validation report for a profile directory."""

    profile_dir: str
    validated_at: str
    schema_fingerprint: str
    package_version: str
    artifacts: list[ArtifactResult] = field(default_factory=list)
    cross_artifact: list[Violation] = field(default_factory=list)
    #: Reported but not failing, e.g. a derived index not built on this machine.
    warnings: list[Violation] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(a.ok for a in self.artifacts) and not self.cross_artifact


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_MAX_VIOLATIONS = 25
_MAX_FOUND_CHARS = 120


def _cap(text: str, limit: int = _MAX_FOUND_CHARS) -> str:
    """Cap a string at ``limit`` chars with an ellipsis."""
    s = str(text)
    if len(s) <= limit:
        return s
    return s[: limit - 3] + "..."


# ---------------------------------------------------------------------------
# Pydantic error -> Violation conversion
# ---------------------------------------------------------------------------


def _pydantic_error_to_violation(err: dict[str, Any]) -> Violation:
    """Convert one Pydantic V2 error dict to a Violation."""
    loc = err.get("loc", ())
    pointer = "/" + "/".join(str(p) for p in loc) if loc else "/"
    err_type = err.get("type", "unknown")
    msg = err.get("msg", "")
    ctx = err.get("ctx", {})

    # Compute 'found' from the input value (Pydantic may include it in ctx)
    found = _cap(str(err.get("input", "<unknown>")))

    # Compute 'expected' based on error type
    if err_type == "missing":
        expected = "field is required"
    elif err_type == "string_type":
        expected = "type: string"
    elif err_type == "int_type":
        expected = "type: integer"
    elif err_type == "list_type":
        expected = "type: list"
    elif err_type == "dict_type":
        expected = "type: object"
    elif err_type == "literal_error":
        expected_val = ctx.get("expected", "")
        expected = f"one of: {expected_val}"
    elif err_type == "value_error":
        expected = msg
    elif "min_length" in err_type:
        expected = f"min_length: {ctx.get('min_length', '?')}"
    else:
        expected = msg

    # Compute 'fix'
    if err_type == "missing":
        fix = f"add the required field at {pointer}"
    elif "value_error" in err_type and "conformsTo" in pointer:
        fix = f"set conformsTo to the @context IRI ({CONTEXT_URL})"
    elif "value_error" in err_type:
        fix = msg
    else:
        fix = f"fix the {err_type} error at {pointer}"

    return Violation(
        json_pointer=pointer,
        keyword=err_type,
        message=_cap(msg, 300),
        found=found,
        expected=expected,
        fix=fix,
    )


# ---------------------------------------------------------------------------
# Core validation
# ---------------------------------------------------------------------------


def validate_artifact(
    path: str | Path,
    schema_name: str,
) -> ArtifactResult:
    """Validate a single artifact file against its Pydantic model.

    Returns an :class:`ArtifactResult` whether or not the file passes.
    """
    p = Path(path)
    return _validate_bytes(p.read_bytes() if p.is_file() else None, schema_name, str(p))


def _validate_bytes(raw: bytes | None, schema_name: str, label: str) -> ArtifactResult:
    """:func:`validate_artifact` on a file's bytes; ``None`` is a missing file."""
    result = ArtifactResult(
        path=label,
        schema_name=schema_name,
        exists=False,
        parsed=False,
        ok=False,
    )

    if raw is None:
        result.violations = [
            Violation(
                json_pointer="/",
                keyword="file",
                message=f"file not found: {label}",
                found="<missing>",
                expected="file exists",
                fix=f"create {label.rsplit('/', 1)[-1]}",
            )
        ]
        return result

    result.exists = True

    # Parse
    try:
        doc = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        result.violations = [
            Violation(
                json_pointer="/",
                keyword="parse",
                message=f"parse error: {exc}",
                found="<unparseable>",
                expected="valid JSON",
                fix="fix the JSON syntax",
            )
        ]
        return result

    result.parsed = True

    # Validate against the Pydantic model
    model_cls = _SCHEMA_MODELS.get(schema_name)
    if model_cls is None:
        raise KeyError(f"Unknown schema name {schema_name!r}; available: {sorted(_SCHEMA_MODELS)}")

    try:
        model_cls.model_validate(doc)
    except (PydanticValidationError, ValueError) as exc:
        if isinstance(exc, PydanticValidationError):
            # A report may end up in a log, so it never quotes a private document.
            raw_errors = exc.errors(include_input=schema_name != "private_documents_jsonld")
        else:
            raw_errors = [{"loc": (), "type": "value_error", "msg": str(exc)}]

        violations = sorted(
            [_pydantic_error_to_violation(e) for e in raw_errors],
            key=lambda v: (v.json_pointer, v.keyword, v.message),
        )
        truncated = max(0, len(violations) - _MAX_VIOLATIONS)
        violations = violations[:_MAX_VIOLATIONS]
        result.violations = violations
        result.truncated = truncated
        result.ok = False
        return result

    # JSON-LD artifacts only.
    if schema_name in (
        "profile_jsonld",
        "papers_jsonld",
        "grants_jsonld",
        "trials_jsonld",
        "seed_papers_jsonld",
        "not_interested_papers_jsonld",
        "private_documents_jsonld",
    ):
        result.undeclared = undeclared_terms(doc, schema_name)
        result.violations = [_retired_term_violation(t) for t in retired_terms(doc)]

    result.ok = not result.violations
    return result


# ---------------------------------------------------------------------------
# Known terms and undeclared-term detection
# ---------------------------------------------------------------------------


@lru_cache(maxsize=None)
def known_terms(schema_name: str) -> frozenset[str]:
    """Return the known terms for one on-disk document schema.

    known = { every field alias in ``schema_name``'s own JSON Schema, and
             the ``$defs`` it reaches }
           U { every term defined in context/v1.jsonld }
           U { "@context", "@id", "@type", "@value", "@list", "@set", "@graph" }

    Scoped to one schema on purpose: ``collection`` has an ``artifacts``
    field, but that must not license ``artifacts`` inside a
    ``profile.jsonld``.
    """
    terms: set[str] = set()

    terms.update(
        {"@context", "@id", "@type", "@value", "@list", "@set", "@graph", "@vocab", "@version"}
    )

    _collect_property_names(build_schemas()[schema_name], terms)

    # The context is shared vocabulary across every document type.
    from .schema.jsonld import context_document_text

    context_text = context_document_text()
    if context_text is not None:
        try:
            ctx_doc = json.loads(context_text)
            _collect_context_terms(ctx_doc.get("@context", {}), terms)
        except json.JSONDecodeError:
            pass

    return frozenset(terms)


def _collect_context_terms(ctx: dict, terms: set[str]) -> None:
    """Collect every term a context defines, including in scoped contexts.

    A term defined only in a scoped context (``collaborators`` -> its entries'
    ``relationship``) is declared vocabulary too.
    """
    for key, definition in ctx.items():
        if not key.startswith("@"):
            terms.add(key)
        if isinstance(definition, dict) and isinstance(definition.get("@context"), dict):
            _collect_context_terms(definition["@context"], terms)


def _collect_property_names(schema: dict, terms: set[str]) -> None:
    """Recursively collect all property names from a JSON Schema."""
    for key in schema.get("properties", {}):
        terms.add(key)
    for defn in schema.get("$defs", {}).values():
        for key in defn.get("properties", {}):
            terms.add(key)


def _walk_keys(doc: Any, prefix: str = "") -> list[tuple[str, str, Any]]:
    """Walk all object keys in a document, yielding (term, json_pointer, sample_value)."""
    results: list[tuple[str, str, Any]] = []
    if isinstance(doc, dict):
        for key, value in doc.items():
            pointer = f"{prefix}/{key}"
            results.append((key, pointer, value))
            results.extend(_walk_keys(value, pointer))
    elif isinstance(doc, list):
        for i, item in enumerate(doc):
            results.extend(_walk_keys(item, f"{prefix}/{i}"))
    return results


def undeclared_terms(doc: Any, schema_name: str) -> list[TermUse]:
    """Find terms in ``doc`` that are not known to ``schema_name``.

    Returns a list of :class:`TermUse` entries, sorted by term then pointer.
    """
    known = known_terms(schema_name)
    seen: dict[str, TermUse] = {}

    for term, pointer, value in _walk_keys(doc):
        if term not in known:
            if term not in seen:
                sample = _cap(repr(value), 80)
                seen[term] = TermUse(term=term, json_pointer=pointer, sample_value=sample)

    return sorted(seen.values(), key=lambda t: (t.term, t.json_pointer))


# ---------------------------------------------------------------------------
# Retired-key detection
# ---------------------------------------------------------------------------

#: Key -> replacement key, for retired on-disk field names. Checked
#: independently of :func:`known_terms`, because a retired key may still be a
#: known term.
RETIRED_TERMS: dict[str, str] = {
    "artifacts": "researchOutputs",
}


def retired_terms(doc: Any) -> list[TermUse]:
    """Find retired keys in ``doc``, checked against :data:`RETIRED_TERMS`.

    Returns a list of :class:`TermUse` entries, sorted by term then pointer.
    """
    seen: dict[str, TermUse] = {}

    for term, pointer, value in _walk_keys(doc):
        if term in RETIRED_TERMS and term not in seen:
            sample = _cap(repr(value), 80)
            seen[term] = TermUse(term=term, json_pointer=pointer, sample_value=sample)

    return sorted(seen.values(), key=lambda t: (t.term, t.json_pointer))


def _retired_term_violation(hit: TermUse) -> Violation:
    """Build the actionable :class:`Violation` for one retired-key hit."""
    replacement = RETIRED_TERMS[hit.term]
    return Violation(
        json_pointer=hit.json_pointer,
        keyword="retired_term",
        message=f"{hit.term!r} was renamed to {replacement!r}",
        found=hit.term,
        expected=replacement,
        fix=f"rename {hit.term!r} to {replacement!r} at {hit.json_pointer}",
    )


# ---------------------------------------------------------------------------
# Profile-directory validation
# ---------------------------------------------------------------------------


def validate_profile_dir(profile_dir: str | Path) -> ProfileValidationReport:
    """Validate all artifacts in a profile directory.

    Runs per-artifact schema validation, then cross-artifact invariants.
    """
    root = Path(profile_dir)
    now = datetime.now(timezone.utc).isoformat()

    report = ProfileValidationReport(
        profile_dir=str(root),
        validated_at=now,
        schema_fingerprint=schema_fingerprint(),
        package_version=_package_version(),
    )

    folder = ProfileFolder(root)
    files = folder.files()

    # Per-artifact validation. Grants, trials and seed papers are optional.
    for path, schema_name in _DOCUMENTS:
        if path in files or path in (PROFILE_DOCUMENT, PAPERS_URL):
            report.artifacts.append(
                _validate_bytes(folder.read(path), schema_name, f"{root}/{path}")
            )

    # Per-file validation for summaries
    for path in _files_in(files, "sources/summaries", ".summary.md"):
        fm = _extract_frontmatter((folder.read(path) or b"").decode("utf-8", errors="replace"))
        if fm is not None:
            report.artifacts.append(_validate_data(fm, "summary_file", f"{root}/{path}"))

    # Character rule for paper text (full text and summaries)
    report.artifacts.extend(_check_text_artifacts(folder, files))

    # Cross-artifact invariants
    _check_cross_artifact(folder, files, report)

    return report


#: The documents a profile holds at a fixed path, and the schema of each.
_DOCUMENTS: tuple[tuple[ProfilePath, str], ...] = (
    (PROFILE_DOCUMENT, "profile_jsonld"),
    (PAPERS_URL, "papers_jsonld"),
    (GRANTS_URL, "grants_jsonld"),
    (TRIALS_URL, "trials_jsonld"),
    (SEED_PAPERS_URL, "seed_papers_jsonld"),
    (NOT_INTERESTED_PAPERS_URL, "not_interested_papers_jsonld"),
    (PRIVATE_DOCUMENTS_URL, "private_documents_jsonld"),
)


def _files_in(files: Collection[ProfilePath], directory: str, suffix: str) -> Iterator[ProfilePath]:
    """The files directly in ``directory`` whose name ends in ``suffix``."""
    for path in files:
        if path.startswith(f"{directory}/") and path.endswith(suffix):
            if path.count("/") == directory.count("/") + 1:
                yield path


#: The text artifacts the character rule covers: (directory, filename suffix,
#: manifest role).
_TEXT_ARTIFACT_DIRS: tuple[tuple[str, str, str], ...] = (
    ("sources/papers", ".md", "paper_fulltext"),
    ("sources/summaries", ".summary.md", "paper_summary"),
)


def _check_text_artifacts(
    folder: ProfileFolder, files: Collection[ProfilePath]
) -> list[ArtifactResult]:
    """Fail every paper full text or summary that is not clean text.

    Only failing files get a result. The rule lives in
    :mod:`researcher_profiles.text_artifact`.
    """
    from .text_artifact import text_artifact_problems

    results: list[ArtifactResult] = []
    for rel_dir, suffix, role in _TEXT_ARTIFACT_DIRS:
        for path in _files_in(files, rel_dir, suffix):
            problems = text_artifact_problems(folder.read(path) or b"")
            if not problems:
                continue
            results.append(
                ArtifactResult(
                    path=f"{folder.root}/{path}",
                    schema_name=role,
                    exists=True,
                    parsed=True,
                    ok=False,
                    violations=[
                        Violation(
                            json_pointer="/",
                            keyword="text_content",
                            message=_cap(problem, 300),
                            found=path,
                            expected="clean UTF-8 text",
                            fix=(
                                "delete the file and re-download the paper"
                                if role == "paper_fulltext"
                                else "delete the summary and regenerate it"
                            ),
                        )
                        for problem in problems
                    ],
                )
            )
    return results


def _extract_frontmatter(text: str) -> dict | None:
    """Extract YAML frontmatter from markdown text."""
    if not text.startswith("---"):
        return None
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None
    import yaml as _yaml

    try:
        data = _yaml.safe_load(parts[1])
    except _yaml.YAMLError:
        return None
    return data if isinstance(data, dict) else None


def _validate_data(data: dict, schema_name: str, label: str) -> ArtifactResult:
    """Validate an in-memory dict against a Pydantic model."""
    result = ArtifactResult(
        path=label,
        schema_name=schema_name,
        exists=True,
        parsed=True,
        ok=False,
    )
    model_cls = _SCHEMA_MODELS.get(schema_name)
    if model_cls is None:
        raise KeyError(f"Unknown schema name {schema_name!r}")

    try:
        model_cls.model_validate(data)
    except (PydanticValidationError, ValueError) as exc:
        if isinstance(exc, PydanticValidationError):
            raw_errors = exc.errors()
        else:
            raw_errors = [{"loc": (), "type": "value_error", "msg": str(exc)}]
        violations = sorted(
            [_pydantic_error_to_violation(e) for e in raw_errors],
            key=lambda v: (v.json_pointer, v.keyword, v.message),
        )
        truncated = max(0, len(violations) - _MAX_VIOLATIONS)
        violations = violations[:_MAX_VIOLATIONS]
        result.violations = violations
        result.truncated = truncated
        return result

    result.ok = True
    return result


def _load_json_doc(folder: ProfileFolder, path: ProfilePath) -> dict | None:
    """Read a JSON-LD document, or ``None`` when it is absent or unreadable.

    A document that is valid JSON but not an object is ``None`` here too: the
    per-artifact pass already reports its shape, and the cross-artifact checks
    have nothing to read from it.
    """
    try:
        doc = json.loads(folder.read(path) or b"null")
    except (ValueError, OSError):
        return None
    return doc if isinstance(doc, dict) else None


def _paper_ids(papers_doc: dict) -> set[str]:
    """The paper_id of every record in a papers document."""
    return {
        p["paper_id"]
        for p in papers_doc.get("hasPart", [])
        if isinstance(p, dict) and p.get("paper_id")
    }


def _manifest_refs(profile_doc: dict, report: ProfileValidationReport) -> "list[ArtifactRef]":
    """Parse the manifest entries, reporting any that are not a valid ArtifactRef.

    A malformed entry is a finding, not something to skip: dropping it silently
    would let the drift check call an unclean profile clean.
    """
    from .schema import ArtifactRef

    refs: list[ArtifactRef] = []
    for section_name in ("hasPart", "subjectOf"):
        for entry in profile_doc.get(section_name, []):
            if not isinstance(entry, dict):
                continue
            try:
                refs.append(ArtifactRef.model_validate(entry))
            except PydanticValidationError as exc:
                report.cross_artifact.append(
                    Violation(
                        json_pointer=f"/{section_name}",
                        keyword="manifest_entry",
                        message=f"manifest entry is not a valid ArtifactRef: {_cap(str(exc), 300)}",
                        found=_cap(repr(entry)),
                        expected="a valid ArtifactRef object",
                        fix="run `rp manifest --write` to regenerate",
                    )
                )
    return refs


def _split_legacy_cache_stale(
    files: Collection[str], stale: list[str], report: ProfileValidationReport
) -> list[str]:
    """Pull pre-rename-cache-dir entries out of ``stale``, reporting them.

    Without this, generic drift would report a file still sitting under the
    retired un-dotted ``cache/`` directory as missing.

    Returns the remaining ``stale`` entries, for the caller to report as
    ordinary drift.
    """
    legacy_prefix = f"{LEGACY_CACHE_DIRNAME}/"
    legacy = [entry for entry in stale if entry.startswith(legacy_prefix) and entry in files]
    if legacy:
        report.cross_artifact.append(
            Violation(
                json_pointer="/hasPart",
                keyword="legacy_cache_dirname",
                message=(
                    f"{len(legacy)} manifest entry(ies) under the retired cache "
                    f"directory name {LEGACY_CACHE_DIRNAME!r}: {legacy[:5]}"
                ),
                found=f"{LEGACY_CACHE_DIRNAME}/",
                expected=f"{CACHE_DIRNAME}/",
                fix=(
                    f"move the file(s) from {LEGACY_CACHE_DIRNAME}/ to {CACHE_DIRNAME}/ "
                    "and run `rp manifest --write` (it will show what changes and "
                    "refuse to drop entries)"
                ),
            )
        )
    return [entry for entry in stale if entry not in legacy]


def is_derived_cache(entry: str) -> bool:
    """A manifest path for a rebuildable index under ``.cache/`` (``rp index``)."""
    return entry == SQLITE_INDEX_URL


def _split_unbuilt_cache(stale: list[str], report: ProfileValidationReport) -> list[str]:
    """Pull missing derived indexes out of ``stale`` and report them as a warning.

    A fresh clone has no index; that is "not built here yet", not a broken profile.
    """
    unbuilt = [entry for entry in stale if is_derived_cache(entry)]
    if unbuilt:
        report.warnings.append(
            Violation(
                json_pointer="/hasPart",
                keyword="index_not_built",
                message=f"derived index not built on this machine: {unbuilt}",
                found="no file",
                expected="a built index",
                fix="run `rp index <profile>` or `rp queue reindex`",
            )
        )
    return [entry for entry in stale if entry not in unbuilt]


def _check_manifest_drift(
    folder: ProfileFolder,
    files: Collection[str],
    profile_doc: dict,
    report: ProfileValidationReport,
) -> None:
    """Manifest entries match what is on disk."""
    from .schema.manifest import manifest_drift

    drift = manifest_drift(folder.root, _manifest_refs(profile_doc, report))
    if drift["missing"]:
        report.cross_artifact.append(
            Violation(
                json_pointer="/hasPart",
                keyword="manifest_unlisted",
                message=(
                    f"{len(drift['missing'])} file(s) on disk not in manifest: "
                    f"{drift['missing'][:5]}"
                ),
                found=f"{len(drift['missing'])} unlisted files",
                expected="manifest lists all artifacts on disk",
                fix="run `rp manifest --write` to regenerate",
            )
        )
    stale = _split_unbuilt_cache(_split_legacy_cache_stale(files, drift["stale"], report), report)
    if stale:
        # Distinct from ``manifest_unlisted`` because the fix is opposite: in a
        # partial copy, regenerating the manifest deletes these entries for good.
        report.cross_artifact.append(
            Violation(
                json_pointer="/hasPart",
                keyword="manifest_stale",
                message=f"{len(stale)} manifest entry(ies) with no file: {stale[:5]}",
                found=f"{len(stale)} dangling entries",
                expected="every manifest entry has a file on disk",
                fix=(
                    "either restore the files, or if this copy is intentionally "
                    "partial, do not run `rp manifest --write` here: it would drop "
                    "these entries"
                ),
            )
        )


def _check_orphan_summaries(
    files: Collection[ProfilePath], paper_ids: set[str], report: ProfileValidationReport
) -> None:
    """Summary files match real papers."""
    summary_stems = {
        f.segments[-1][: -len(".summary.md")]
        for f in _files_in(files, "sources/summaries", ".summary.md")
    }
    orphan_summaries = sorted(summary_stems - paper_ids)
    if orphan_summaries:
        report.cross_artifact.append(
            Violation(
                json_pointer="/sources/summaries",
                keyword="cross_artifact",
                message=(
                    f"{len(orphan_summaries)} summary file(s) with no "
                    f"matching paper_id: {orphan_summaries[:5]}"
                ),
                found=f"{len(orphan_summaries)} orphan summaries",
                expected="every summary matches a paper in papers.jsonld",
                fix="remove orphan summaries or add papers to papers.jsonld",
            )
        )


def _check_content_urls(
    files: Collection[str], profile_doc: dict, report: ProfileValidationReport
) -> None:
    """Every manifest contentUrl names a file the profile holds.

    One that is not a path inside the profile is a schema violation already.
    """
    for section_name in ("hasPart", "subjectOf"):
        for entry in profile_doc.get(section_name, []):
            if not isinstance(entry, dict):
                continue
            url = ProfilePath.parse(entry.get("contentUrl"))
            # A missing derived index is reported once, as a warning, by the
            # drift check.
            if url is None or url in files or is_derived_cache(url):
                continue
            report.cross_artifact.append(
                Violation(
                    json_pointer=f"/{section_name}/contentUrl",
                    keyword="content_url_missing",
                    message=f"contentUrl resolves to a missing file: {url}",
                    found=url,
                    expected="file exists on disk",
                    fix=f"create {url} or remove the manifest entry",
                )
            )


def _check_derivation(profile_doc: dict, report: ProfileValidationReport) -> None:
    """Every ``derivedFrom`` reference resolves, and the graph has no cycle.

    An unresolved reference is a restriction the projection silently failed
    to apply. Wraps :func:`~researcher_profiles.privacy.derivation_errors`.
    """
    from .privacy import derivation_errors
    from .schema import ProfileDocument

    try:
        document = ProfileDocument.model_validate(profile_doc)
    except PydanticValidationError:
        # Already reported as schema violations.
        return
    for message in derivation_errors(document):
        report.cross_artifact.append(
            Violation(
                json_pointer="/hasPart/derivedFrom",
                keyword="derivation",
                message=message,
                found="an unresolvable derivedFrom graph",
                expected="every derivedFrom names a manifest paperId or role, acyclically",
                fix="point derivedFrom at an artifact in this manifest, or remove it",
            )
        )


def _check_cross_artifact(
    folder: ProfileFolder, files: Collection[ProfilePath], report: ProfileValidationReport
) -> None:
    """Check cross-artifact invariants and append violations to the report.

    An unreadable artifact skips only its own checks, so one bad file never
    makes a corrupt profile read as clean.
    """
    profile_doc = _load_json_doc(folder, PROFILE_DOCUMENT)
    papers_doc = _load_json_doc(folder, PAPERS_URL)

    if profile_doc is not None:
        _check_manifest_drift(folder, files, profile_doc, report)
        _check_content_urls(files, profile_doc, report)
        _check_derivation(profile_doc, report)
    if papers_doc is not None:
        _check_orphan_summaries(files, _paper_ids(papers_doc), report)


# ---------------------------------------------------------------------------
# Served links (a profile over HTTP)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DeadLink:
    """A manifest entry whose ``contentUrl`` does not resolve where it is served."""

    content_url: str
    href: str
    status: int


def served_dead_links(get: Any, profile_url: str) -> list[DeadLink]:
    """Every manifest link that does not answer 200, read the way a consumer reads it.

    Base conformance rule 6 (every ``hasPart`` / ``subjectOf`` entry resolves
    at its ``contentUrl``), checked over HTTP rather than on disk. ``profile_url``
    is turned into the document URL by the spec's consumer rule: used as is if it
    ends in ``/profile.jsonld``, else ``/profile.jsonld`` is appended. Each
    relative ``contentUrl`` is resolved against the URL the document was served
    from (after redirects), as RFC 3986 says, and fetched.

    ``get`` is any callable taking an absolute URL and returning a response with
    ``status_code``, ``json()`` and optionally ``url`` (``httpx`` or a
    ``TestClient``). Templated (``{...}``) and absolute contentUrls are skipped,
    as the browser validator skips them.
    """
    from urllib.parse import urljoin

    doc_url = profile_url
    if not doc_url.endswith("/profile.jsonld"):
        doc_url = doc_url.rstrip("/") + "/profile.jsonld"
    r = get(doc_url)
    if r.status_code != 200:
        return [DeadLink("profile.jsonld", doc_url, r.status_code)]
    served_at = str(getattr(r, "url", None) or doc_url)
    doc = r.json()
    dead: list[DeadLink] = []
    for entry in list(doc.get("hasPart") or []) + list(doc.get("subjectOf") or []):
        rel = entry.get("contentUrl") or ""
        if not rel or "{" in rel or rel.startswith(("http://", "https://")):
            continue
        href = urljoin(served_at, rel)
        status = get(href).status_code
        if status != 200:
            dead.append(DeadLink(rel, href, status))
    return dead


# ---------------------------------------------------------------------------
# Fingerprint and version
# ---------------------------------------------------------------------------


@lru_cache(maxsize=None)
def schema_fingerprint() -> str:
    """SHA-256 over the canonical JSON Schema bundle.

    Computed once per process: the bundle comes from the code alone, and
    building it took longer than validating a whole profile.
    """
    raw = json.dumps(build_schemas(), sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _package_version() -> str:
    """Return the installed researcher_profiles version."""
    import researcher_profiles

    return researcher_profiles.__version__


# ---------------------------------------------------------------------------
# Report serialization
# ---------------------------------------------------------------------------


def report_to_dict(report: ProfileValidationReport) -> dict[str, Any]:
    """Serialize a report to a JSON-safe dict."""
    return {
        "profile_dir": report.profile_dir,
        "validated_at": report.validated_at,
        "schema_fingerprint": report.schema_fingerprint,
        "package_version": report.package_version,
        "ok": report.ok,
        "artifacts": [
            {
                "path": a.path,
                "schema_name": a.schema_name,
                "exists": a.exists,
                "parsed": a.parsed,
                "ok": a.ok,
                "violations": [
                    {
                        "json_pointer": v.json_pointer,
                        "keyword": v.keyword,
                        "message": v.message,
                        "found": v.found,
                        "expected": v.expected,
                        "fix": v.fix,
                    }
                    for v in a.violations
                ],
                "truncated": a.truncated,
                "undeclared": [
                    {
                        "term": t.term,
                        "json_pointer": t.json_pointer,
                        "sample_value": t.sample_value,
                    }
                    for t in a.undeclared
                ],
            }
            for a in report.artifacts
        ],
        "cross_artifact": [
            {
                "json_pointer": v.json_pointer,
                "keyword": v.keyword,
                "message": v.message,
                "found": v.found,
                "expected": v.expected,
                "fix": v.fix,
            }
            for v in report.cross_artifact
        ],
        "warnings": [
            {
                "json_pointer": v.json_pointer,
                "keyword": v.keyword,
                "message": v.message,
                "fix": v.fix,
            }
            for v in report.warnings
        ],
    }


def format_text_report(report: ProfileValidationReport) -> str:
    """Format a report as human-readable text grouped by artifact."""
    lines: list[str] = []
    status = "PASS" if report.ok else "FAIL"
    lines.append(f"Validation: {status}")
    lines.append(f"Profile: {report.profile_dir}")
    lines.append(f"Schema fingerprint: {report.schema_fingerprint[:16]}...")
    lines.append(f"Package version: {report.package_version}")
    lines.append("")

    for artifact in report.artifacts:
        mark = "OK" if artifact.ok else "FAIL"
        lines.append(f"  [{mark}] {artifact.path} ({artifact.schema_name})")
        if not artifact.exists:
            lines.append("       file not found")
            continue
        if not artifact.parsed:
            lines.append("       parse error")
            continue
        for v in artifact.violations:
            lines.append(f"       {v.json_pointer}: {v.keyword} - {v.message}")
            lines.append(f"         found: {v.found}")
            lines.append(f"         expected: {v.expected}")
            lines.append(f"         fix: {v.fix}")
        if artifact.truncated:
            lines.append(f"       ... {artifact.truncated} more violation(s) truncated")
        if artifact.undeclared:
            lines.append(f"       undeclared terms ({len(artifact.undeclared)}):")
            for t in artifact.undeclared[:10]:
                lines.append(f"         {t.term} at {t.json_pointer}")

    if report.cross_artifact:
        lines.append("")
        lines.append("  Cross-artifact invariants:")
        for v in report.cross_artifact:
            lines.append(f"    {v.json_pointer}: {v.keyword} - {v.message}")

    if report.warnings:
        lines.append("")
        lines.append("  Warnings:")
        for v in report.warnings:
            lines.append(f"    {v.json_pointer}: {v.keyword} - {v.message}")
            lines.append(f"      fix: {v.fix}")

    return "\n".join(lines)


__all__ = [
    "RETIRED_TERMS",
    "is_derived_cache",
    "ArtifactResult",
    "ProfileValidationReport",
    "TermUse",
    "Violation",
    "format_text_report",
    "known_terms",
    "report_to_dict",
    "retired_terms",
    "schema_fingerprint",
    "undeclared_terms",
    "validate_artifact",
    "validate_profile_dir",
]
