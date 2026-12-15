"""The strong ids a work carries: its DOI, OpenAlex id and PMID, in one spelling."""

import re
from collections.abc import Mapping
from typing import Any

from .schema import normalize_doi
from .schema._sources import _bare_openalex_id

_DIGITS_RE = re.compile(r"[0-9]+")


def _get(record: Any, name: str) -> Any:
    """A field of a mapping (on-disk spelling) or a model; ``None`` when empty."""
    value = record.get(name) if isinstance(record, Mapping) else getattr(record, name, None)
    return None if value in ("", [], {}) else value


def work_ids(record: Any) -> tuple[str, ...]:
    """Every strong id of a work, in order: ``doi:``, ``openalex:``, ``pmid:``.

    ``record`` is a mapping in on-disk spelling or a :class:`PaperRecord` /
    :class:`SeedPaperRecord`. The DOI loses any resolver prefix and is
    lowercased; the OpenAlex id is the bare ``W…`` id; the PMID is the last run
    of digits in the value, so a prefix or a PubMed URL is dropped. Empty values
    are skipped, and so is a PMC id in the PMID field: its digits name a
    different article.

    Two records that share an id are the same work. Two that share none may
    still be.
    """
    ids: list[str] = []
    doi = _get(record, "doi")
    bare_doi = normalize_doi(str(doi)) if doi is not None else None
    if bare_doi:
        ids.append("doi:" + bare_doi.lower())
    oa = _bare_openalex_id(_get(record, "openalex_id"))
    if oa:
        ids.append("openalex:" + oa)
    pmid = str(_get(record, "pmid") or "")
    runs = _DIGITS_RE.findall(pmid)
    if runs and "pmc" not in pmid.lower():
        ids.append("pmid:" + runs[-1])
    return tuple(ids)


__all__ = ["work_ids"]
