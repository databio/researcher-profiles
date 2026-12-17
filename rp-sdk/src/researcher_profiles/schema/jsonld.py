"""JSON-LD primitives: the context IRI, canonical serialization, model base.

Nothing here performs I/O against the network.
"""

import json
from importlib import resources
from json.encoder import encode_basestring as _encode_str
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_serializer


def context_document_text() -> str | None:
    """Return the bundled JSON-LD ``@context`` document text, or ``None``.

    Shipped as package data (``researcher_profiles/context/v1.jsonld``), so a
    plain ``pip install`` can self-host the context when publishing a site.
    """
    try:
        res = resources.files("researcher_profiles").joinpath("context").joinpath("v1.jsonld")
        if res.is_file():
            return res.read_text(encoding="utf-8")
    except (ModuleNotFoundError, FileNotFoundError, OSError, AttributeError):
        pass
    return None


#: The canonical, hosted, versioned JSON-LD context IRI.
#:
#: Published documents reference it as their ``@context``, and the vocabulary
#: namespace is this IRI plus ``#`` (so ``rp:rid`` expands to
#: ``…/context/v1.jsonld#rid``).
#:
#: The runtime never fetches this: it is an identifier, not a dependency. No
#: module on the profile load path may dereference it.
#:
#: See ``researcher_profiles/context/README.md`` for the hosting arrangement
#: and freeze policy.
CONTEXT_URL = "https://profiles.databio.org/context/v1.jsonld"

#: The value every conforming published document carries in ``conformsTo``.
#:
#: The same IRI as :data:`CONTEXT_URL`, but a distinct constant: the vocabulary
#: and the document profile may diverge in a later version.
PROFILE_FORMAT_IRI = "https://profiles.databio.org/context/v1.jsonld"

#: Canonical top-level key order for ``profile.jsonld``. Keys not listed sort
#: alphabetically after these.
KEY_ORDER: tuple[str, ...] = (
    "@context",
    "@id",
    "@type",
    "conformsTo",
    "name",
    "rid",
    "provenance",
    "provenanceNote",
    "verifiedAt",
    "proof",
    "license",
    "url",
    "dateModified",
    "visibility",
    "hasCitationGraph",
    "hasEmbeddingIndex",
    "expertiseCitesPaperIds",
    "level",
    "affiliation",
    "jobTitle",
    "email",
    "field",
    "subfields",
    "summary",
    "sameAs",
    "identifier",
    "about",
    "training",
    "career",
    "expertise",
    "interests",
    "not_interests",
    "methodological_commitments",
    "recurring_positions",
    "intellectual_lineage",
    "critiques",
    "researchOutputs",
    "collaborators",
    "anchor",
    "paper_stats",
    "synthesisInputsDigest",
    "hasPart",
    "subjectOf",
)

#: Canonical key order inside one ``ScholarlyArticle`` node.
PAPER_KEY_ORDER: tuple[str, ...] = (
    "paper_id",
    "doi",
    "pmid",
    "pmcid",
    "openalex_id",
    "isVersionOf",
    "datePublished",
    "isPartOf",
    "venue",
    "type",
    "author",
    "first_author",
    "last_author",
    "author_position",
    "author_index",
    "total_authors",
    "is_corresponding",
    "citation",
    "cited_by_count",
    "abstract",
    "open_access",
    "is_oa",
    "oa_status",
    "oa_url",
    "pdf_url",
    "full_text_link",
    "access",
    "source",
)

#: Canonical key order inside one ``MonetaryGrant`` node.
GRANT_KEY_ORDER: tuple[str, ...] = (
    "id",
    "funder",
    "role",
    "status",
    "start",
    "end",
    "abstract",
)

#: Canonical key order inside one manifest entry.
PART_KEY_ORDER: tuple[str, ...] = (
    "role",
    "paperId",
    "encodingFormat",
    "contentUrl",
    "visibility",
    "derivedFrom",
    "bytes",
    "sha256",
    "inputsDigest",
)

# One merged rank map, because ``canonical_dumps`` walks untyped dicts.
_RANK: dict[str, int] = {
    key: i
    for i, key in enumerate(
        dict.fromkeys(KEY_ORDER + PAPER_KEY_ORDER + GRANT_KEY_ORDER + PART_KEY_ORDER)
    )
}
_UNRANKED = len(_RANK)


_INF = float("inf")


def _sort_key(key: str) -> tuple[int, str]:
    return (_RANK.get(key, _UNRANKED), key)


def canonicalize(obj: Any) -> Any:
    """Recursively reorder every dict in ``obj`` into canonical key order.

    Known keys come first in :data:`KEY_ORDER` (then paper / grant / part
    order); everything else follows alphabetically. List order is preserved.
    A papers list is meaningful and is never re-sorted here.
    """
    if isinstance(obj, dict):
        return {k: canonicalize(obj[k]) for k in sorted(obj, key=_sort_key)}
    if isinstance(obj, (list, tuple)):
        return [canonicalize(v) for v in obj]
    return obj


def canonical_dumps(obj: Any) -> str:
    """Serialize ``obj`` as canonical JSON-LD text.

    Stable key order + fixed 2-space indentation + no ASCII escaping + a
    trailing newline, so a version-controlled profile diffs cleanly and
    re-serializing an unchanged document is a byte-level no-op. The only
    writer of ``.jsonld`` bytes in the codebase.

    The text is exactly ``json.dumps(canonicalize(obj), indent=2,
    ensure_ascii=False)``. With ``indent`` the standard library encodes in
    Python, and every save hashes the document, so :func:`_write_canonical`
    sorts and writes in one pass. Anything it does not handle (a non-string
    key, a value JSON cannot hold) takes the standard path, errors included.
    """
    out: list[str] = []
    try:
        _write_canonical(obj, out, "\n")
    except _NotPlain:
        return json.dumps(canonicalize(obj), indent=2, ensure_ascii=False) + "\n"
    out.append("\n")
    return "".join(out)


#: Each key set's canonical order, worked out once: documents repeat the
#: same few shapes (a paper, a grant, a manifest entry) many times.
_KEY_ORDERS: dict[tuple[Any, ...], list[Any]] = {}


def _key_order(obj: dict[Any, Any]) -> list[Any]:
    keys = tuple(obj)
    order = _KEY_ORDERS.get(keys)
    if order is None:
        if not all(isinstance(key, str) for key in keys):
            raise _NotPlain
        if len(_KEY_ORDERS) >= 4096:
            _KEY_ORDERS.clear()
        order = _KEY_ORDERS[keys] = sorted(keys, key=_sort_key)
    return order


class _NotPlain(Exception):
    """A value :func:`_write_canonical` leaves to the standard encoder."""


def _write_canonical(obj: Any, out: list[str], newline: str) -> None:
    """Append ``obj``'s canonical text to ``out``; ``newline`` is its line break and indent.

    Mirrors the standard library's encoder for ``indent=2``: the same type
    checks in the same order, a comma and a new line between items, ``": "``
    after a key, and ``{}`` or ``[]`` for an empty container.
    """
    if isinstance(obj, str):
        out.append(_encode_str(obj))
    elif obj is None:
        out.append("null")
    elif obj is True:
        out.append("true")
    elif obj is False:
        out.append("false")
    elif isinstance(obj, int):
        out.append(int.__repr__(obj))
    elif isinstance(obj, float):
        if obj != obj or obj in (_INF, -_INF):
            raise _NotPlain
        out.append(float.__repr__(obj))
    elif isinstance(obj, dict):
        if not obj:
            out.append("{}")
            return
        inner = newline + "  "
        sep = "{" + inner
        for key in _key_order(obj):
            value = obj[key]
            out.append(sep)
            out.append(_encode_str(key))
            if value.__class__ is str:
                out.append(": " + _encode_str(value))
            else:
                out.append(": ")
                _write_canonical(value, out, inner)
            sep = "," + inner
        out.append(newline + "}")
    elif isinstance(obj, (list, tuple)):
        if not obj:
            out.append("[]")
            return
        inner = newline + "  "
        sep = "[" + inner
        for value in obj:
            if value.__class__ is str:
                out.append(sep + _encode_str(value))
            else:
                out.append(sep)
                _write_canonical(value, out, inner)
            sep = "," + inner
        out.append(newline + "]")
    else:
        raise _NotPlain


def read_jsonld(path: str | Path) -> Any:
    """Parse a ``.jsonld`` file. Raises :class:`json.JSONDecodeError` / OSError."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_jsonld(path: str | Path, model: Any) -> Path:
    """Write ``model`` (a :class:`JsonLdModel` or a plain dict) to ``path``."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = model.model_dump(mode="json") if isinstance(model, BaseModel) else model
    p.write_text(canonical_dumps(data), encoding="utf-8")
    return p


def _prune(data: dict[str, Any]) -> dict[str, Any]:
    """Drop ``None`` and empty-collection values from a serialized node.

    Null and empty values are noise in every document and diff. Consumers must
    treat an absent key and an empty one identically.
    """
    return {
        k: v
        for k, v in data.items()
        if v is not None and not (isinstance(v, (list, dict)) and len(v) == 0)
    }


class JsonLdModel(BaseModel):
    """Shared base for every model that serializes to a JSON-LD node object.

    ``extra="allow"``: conformance means the baseline fields are present and
    well formed; additional keys are preserved, and consumers must ignore
    unknown keys. Only the ``@``-keywords and a few camelCase JSON-LD terms
    carry aliases.

    Every node is pruned (:func:`_prune`). A subclass that reshapes a node
    overrides :meth:`_jsonld_node`, never the serializer, so pruning stays
    last and key order stays fixed in ``model_dump_json()``.
    """

    model_config = ConfigDict(
        extra="allow",
        populate_by_name=True,
        serialize_by_alias=True,
        str_strip_whitespace=True,
    )

    context: str | None = Field(default=None, alias="@context")
    id_: str | None = Field(default=None, alias="@id")
    type_: str | None = Field(default=None, alias="@type")

    def _jsonld_node(self, data: dict[str, Any]) -> dict[str, Any]:
        """Subclass hook: adjust the raw node before pruning. Base is identity."""
        return data

    @model_serializer(mode="wrap")
    def _ser(self, handler: Any) -> dict[str, Any]:
        return _prune(self._jsonld_node(handler(self)))


__all__ = [
    "CONTEXT_URL",
    "GRANT_KEY_ORDER",
    "JsonLdModel",
    "KEY_ORDER",
    "PAPER_KEY_ORDER",
    "PART_KEY_ORDER",
    "PROFILE_FORMAT_IRI",
    "canonical_dumps",
    "canonicalize",
    "read_jsonld",
    "write_jsonld",
]
