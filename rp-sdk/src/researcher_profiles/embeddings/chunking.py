"""Split a profile's text into the small pieces that each get their own embedding vector."""

import re
from dataclasses import dataclass, field

from ..schema import (
    CV_URL,
    GRANTS_URL,
    PAPERS_URL,
    PRIVATE_DOCUMENTS_URL,
    SEED_PAPERS_URL,
    ProfilePath,
)
from ..schema._sources import listed_paper_id_from_node

_H2_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
_H3_RE = re.compile(r"^###\s+(.+?)\s*$", re.MULTILINE)
# Citation tags like [foo2024bar] or [foo2024bar, baz2025qux]. A paper id
# holds a 4-digit year and may end there (live2005), carry a numbered suffix
# (extracellular2023_2), start with the year (2016activation), or be all
# digits (20261062, 8+ so a bracketed year never matches). Keep in step with
# agent-runners pipelines/rprofiles/summaries.py PAPER_ID_PATTERN.
_PAPER_ID = r"(?:[^\W\d_A-Z][\w-]*?\d{4}[\w-]*|\d{4}[^\W\d_A-Z]{2,}[\w-]*|\d{8,})"
_CITATION_RE = re.compile(rf"\[(?:{_PAPER_ID}(?:,\s*)?)+\]")
_ABSTRACT_ONLY_RE = re.compile(r"\[abstract-only\]\s*", re.IGNORECASE)
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")

MAX_CHUNK_CHARS = 8000
SECTION_SPLIT_THRESHOLD = 2000

#: Longest piece of a private document, in characters: about what the default
#: model reads of one text (256 tokens). Past it the model drops the rest.
PRIVATE_DOC_CHUNK_CHARS = 1000

#: Chunk source types that represent a paper: abstracts (``lite``) and
#: summaries (``full``/``deep``). Anything counting papers must use both, or
#: lite profiles report zero papers.
PAPER_CHUNK_TYPES = ("paper_summary", "paper_abstract")

#: Chunk source types that shape the centroid and the profile vector but are
#: never returned as a passage, a search hit or match evidence, at any tier:
#: interest seed papers are not the researcher's own text, and private documents
#: are nobody's to read. Not-interested papers have no source type at all: they
#: are never chunked, because ``blend_centroid`` would average them in as
#: evidence of what the person wants.
RANK_ONLY_SOURCE_TYPES = frozenset({"seed_abstract", "private_document"})


@dataclass
class Chunk:
    """One indexable chunk."""

    source_type: str
    source_id: str
    chunk_index: int
    text: str  # stored / returned text (citations preserved)
    embed_text: str  # cleaned text actually fed to the embedder
    section: str | None = None
    meta: dict = field(default_factory=dict)


def _strip_citations(text: str) -> str:
    return _CITATION_RE.sub("", text)


def _split_long_paragraph(text: str, limit: int = MAX_CHUNK_CHARS) -> list[str]:
    """Split a chunk on paragraph boundaries when it exceeds ``limit`` chars."""
    if len(text) <= limit:
        return [text]
    out: list[str] = []
    paragraphs = re.split(r"\n\s*\n", text)
    buf: list[str] = []
    buf_len = 0
    for p in paragraphs:
        if buf_len + len(p) + 2 > limit and buf:
            out.append("\n\n".join(buf).strip())
            buf = [p]
            buf_len = len(p)
        else:
            buf.append(p)
            buf_len += len(p) + 2
    if buf:
        out.append("\n\n".join(buf).strip())
    return [c for c in out if c.strip()]


def _split_by_headings(text: str, heading_re: re.Pattern) -> list[tuple[str | None, str]]:
    """Split text by a heading regex.

    Returns a list of ``(heading_or_None, body_including_heading_line)``.
    Content before the first heading is captured under ``None``.
    """
    out: list[tuple[str | None, str]] = []
    matches = list(heading_re.finditer(text))
    if not matches:
        return [(None, text)]
    if matches[0].start() > 0:
        prelude = text[: matches[0].start()].strip()
        if prelude:
            out.append((None, prelude))
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        out.append((m.group(1).strip(), text[start:end].strip()))
    return out


def _chunk_markdown_doc(text: str, source_type: str, source_id: str) -> list[Chunk]:
    """Generic H2/H3 chunker used for expertise and SOUL."""
    chunks: list[Chunk] = []
    sections = _split_by_headings(text, _H2_RE)
    idx = 0
    for h2, body in sections:
        if not body.strip():
            continue
        if len(body) > SECTION_SPLIT_THRESHOLD and _H3_RE.search(body):
            for h3, sub in _split_by_headings(body, _H3_RE):
                if not sub.strip():
                    continue
                section_label = h3 or h2
                for piece in _split_long_paragraph(sub):
                    embed_text = _strip_citations(piece).strip()
                    if not embed_text:
                        continue
                    chunks.append(
                        Chunk(
                            source_type=source_type,
                            source_id=source_id,
                            chunk_index=idx,
                            text=piece,
                            embed_text=(
                                f"{section_label}\n\n{embed_text}" if section_label else embed_text
                            ),
                            section=section_label,
                        )
                    )
                    idx += 1
        else:
            for piece in _split_long_paragraph(body):
                embed_text = _strip_citations(piece).strip()
                if not embed_text:
                    continue
                chunks.append(
                    Chunk(
                        source_type=source_type,
                        source_id=source_id,
                        chunk_index=idx,
                        text=piece,
                        embed_text=(f"{h2}\n\n{embed_text}" if h2 else embed_text),
                        section=h2,
                    )
                )
                idx += 1
    return chunks


def chunk_expertise(text: str) -> list[Chunk]:
    """Chunk an expertise.md document on H2/H3 boundaries."""
    return _chunk_markdown_doc(text, "expertise", "expertise")


def chunk_soul(text: str) -> list[Chunk]:
    """Chunk a SOUL.md document on H2/H3 boundaries."""
    return _chunk_markdown_doc(text, "soul", "soul")


def chunk_summary(text: str, paper_id: str) -> list[Chunk]:
    """Chunk a single paper summary, paragraph-split when long.

    The ``[abstract-only]`` marker is stripped and kept as a meta flag.
    """
    is_abstract_only = bool(_ABSTRACT_ONLY_RE.search(text))
    body = _ABSTRACT_ONLY_RE.sub("", text).strip()
    if not body:
        return []
    chunks: list[Chunk] = []
    pieces = _split_long_paragraph(body)
    for i, piece in enumerate(pieces):
        embed_text = _strip_citations(piece).strip()
        if not embed_text:
            continue
        chunks.append(
            Chunk(
                source_type="paper_summary",
                source_id=paper_id,
                chunk_index=i,
                text=piece,
                embed_text=embed_text,
                section=None,
                meta={"abstract_only": is_abstract_only} if is_abstract_only else {},
            )
        )
    return chunks


def chunk_abstract(text: str, paper_id: str) -> list[Chunk]:
    """Chunk a single paper abstract for a ``lite`` profile index."""
    body = (text or "").strip()
    if not body:
        return []
    chunks: list[Chunk] = []
    pieces = _split_long_paragraph(body)
    for i, piece in enumerate(pieces):
        embed_text = _strip_citations(piece).strip()
        if not embed_text:
            continue
        chunks.append(
            Chunk(
                source_type="paper_abstract",
                source_id=paper_id,
                chunk_index=i,
                text=piece,
                embed_text=embed_text,
                section=None,
            )
        )
    return chunks


def chunk_grant(title: str, abstract: str | None, grant_id: str) -> list[Chunk]:
    """Chunk a grant's title plus abstract for a ``deep`` profile index."""
    parts = [p for p in ((title or "").strip(), (abstract or "").strip()) if p]
    body = "\n\n".join(parts)
    if not body:
        return []
    chunks: list[Chunk] = []
    for i, piece in enumerate(_split_long_paragraph(body)):
        embed_text = _strip_citations(piece).strip()
        if not embed_text:
            continue
        chunks.append(
            Chunk(
                source_type="grant",
                source_id=grant_id,
                chunk_index=i,
                text=piece,
                embed_text=embed_text,
                section=None,
            )
        )
    return chunks


def chunk_seed(title: str, abstract: str | None, seed_id: str) -> list[Chunk]:
    """Chunk one interest seed paper: its title plus abstract (title alone without one).

    Every profile level indexes seeds; ``seed_abstract`` is rank-only
    (:data:`RANK_ONLY_SOURCE_TYPES`) and never a paper chunk.
    """
    parts = [p for p in ((title or "").strip(), (abstract or "").strip()) if p]
    body = "\n\n".join(parts)
    if not body:
        return []
    chunks: list[Chunk] = []
    for i, piece in enumerate(_split_long_paragraph(body)):
        embed_text = _strip_citations(piece).strip()
        if not embed_text:
            continue
        chunks.append(
            Chunk(
                source_type="seed_abstract",
                source_id=seed_id,
                chunk_index=i,
                text=piece,
                embed_text=embed_text,
                section=None,
            )
        )
    return chunks


def _split_sentences(text: str, limit: int) -> list[str]:
    """``text`` packed into pieces of at most ``limit`` chars, cut at sentence ends.

    A sentence longer than ``limit`` is cut where the limit falls.
    """
    out: list[str] = []
    buf = ""
    for sentence in _SENTENCE_END_RE.split(text):
        if buf and len(buf) + 1 + len(sentence) <= limit:
            buf = f"{buf} {sentence}"
            continue
        if buf:
            out.append(buf)
        while len(sentence) > limit:
            out.append(sentence[:limit])
            sentence = sentence[limit:]
        buf = sentence
    if buf:
        out.append(buf)
    return out


def chunk_private_document(title: str, text: str, doc_id: str) -> list[Chunk]:
    """Chunk one private document's summary, short enough that all of it is embedded.

    Split at paragraphs, then at sentence ends. The title leads the first
    piece's ``embed_text``. Rank-only, like a seed.
    """
    pieces: list[str] = []
    for part in _split_long_paragraph((text or "").strip(), limit=PRIVATE_DOC_CHUNK_CHARS):
        if len(part) > PRIVATE_DOC_CHUNK_CHARS:
            pieces.extend(_split_sentences(part, PRIVATE_DOC_CHUNK_CHARS))
        else:
            pieces.append(part)
    title = (title or "").strip()
    return [
        Chunk(
            source_type="private_document",
            source_id=doc_id,
            chunk_index=i,
            text=piece,
            embed_text=f"{title}\n\n{piece}" if title and i == 0 else piece,
        )
        for i, piece in enumerate(p for p in pieces if p.strip())
    ]


def chunk_cv(text: str) -> list[Chunk]:
    """Chunk a sources/cv.md document on H2/H3 boundaries (``deep`` profiles)."""
    return _chunk_markdown_doc(text, "cv", "cv")


def chunk_web(text: str, page_id: str) -> list[Chunk]:
    """Chunk one web page (``sources/web/<page_id>.md``) for a ``deep`` index."""
    return _chunk_markdown_doc(text, "web", page_id)


# ---------------------------------------------------------------------------
# Enumeration through ArtifactStorage
# ---------------------------------------------------------------------------

#: Every chunk ``source_type`` the enumerator can produce.
ALL_SOURCE_TYPES = frozenset(
    {
        "expertise",
        "soul",
        "paper_summary",
        "paper_abstract",
        "grant",
        "cv",
        "web",
        "seed_abstract",
        "private_document",
    }
)


def strip_frontmatter(text: str) -> str:
    """Drop a leading ``---`` YAML frontmatter block, if present."""
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    if end == -1:
        return text
    return text[end + len("\n---") :].lstrip("\n")


def _collection_entries(storage, content_url: ProfilePath) -> list:
    """The raw ``hasPart`` entries of a collection artifact, ``[]`` when absent."""
    import json

    raw = storage.artifact_text(content_url)
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    return data.get("hasPart", []) or []


def _corpus_ids(storage) -> set[str] | None:
    """Paper ids in ``sources/papers.jsonld``; None when the profile has none.

    None means "no corpus to filter against" (a profile with no papers
    file), not "an empty corpus".
    """
    if not storage.artifact_text(PAPERS_URL):
        return None
    return {
        str(e["paper_id"])
        for e in _collection_entries(storage, PAPERS_URL)
        if isinstance(e, dict) and e.get("paper_id")
    }


def _seed_chunks(storage) -> list[Chunk]:
    """``seed_abstract`` chunks for every seed in ``sources/seed_papers.jsonld``.

    Each seed id is indexed once: a chunk's key must be unique.
    """
    out: list[Chunk] = []
    seen: set[str] = set()
    for entry in _collection_entries(storage, SEED_PAPERS_URL):
        if not isinstance(entry, dict):
            continue
        seed_id = listed_paper_id_from_node(entry)
        if seed_id is None or seed_id in seen:
            continue
        seen.add(seed_id)
        out.extend(
            chunk_seed(
                str(entry.get("name") or entry.get("title") or ""), entry.get("abstract"), seed_id
            )
        )
    return out


def _private_document_chunks(storage) -> list[Chunk]:
    """``private_document`` chunks for every entry in ``sources/private_documents.jsonld``.

    Each ``doc_id`` is indexed once: a chunk's key must be unique.
    """
    out: list[Chunk] = []
    seen: set[str] = set()
    for entry in _collection_entries(storage, PRIVATE_DOCUMENTS_URL):
        if not isinstance(entry, dict):
            continue
        doc_id = str(entry.get("doc_id") or "")
        if not doc_id or doc_id in seen:
            continue
        seen.add(doc_id)
        out.extend(
            chunk_private_document(
                str(entry.get("name") or ""), str(entry.get("abstract") or ""), doc_id
            )
        )
    return out


def _web_pages(storage) -> list[ProfilePath]:
    """The ``sources/web/*.md`` files the storage holds, sorted."""
    return sorted(
        p for p in storage.held() if p.segments[:-1] == ("sources", "web") and p.endswith(".md")
    )


def enumerate_source_chunks(
    source,
    *,
    source_types=None,
    level: str | None = None,
    build_state=None,
    corpus_only: bool = False,
) -> list[Chunk]:
    """Every chunk a profile's index is built over, read through ``ArtifactStorage``.

    The indexer and serve-time text recovery both use this, so a vector row's
    ``(source_type, source_id, chunk_index)`` names the same text on both sides.

    ``source`` is a :class:`~researcher_profiles.profile.ResearcherProfile`
    (its storage, level and build state are used) or an ``ArtifactStorage``
    (pass ``level`` and ``build_state``). ``source_types`` limits the work to
    those types; ``None`` means all of them.

    A ``lite`` profile is indexed over paper abstracts (contaminated papers
    skipped) and any SOUL its owner wrote; ``full`` and ``deep`` over expertise, SOUL and summaries, and
    ``deep`` adds grants, the CV and web pages. A ``full`` or ``deep`` profile
    with no summaries yet is indexed over its abstracts, as ``lite`` is.
    Every level adds the interest seed papers (``seed_abstract``) and the
    private documents (``private_document``), and no level adds the
    not-interested papers: a consumer that wants vectors for those embeds their
    titles and abstracts itself.

    ``corpus_only`` skips a summary whose paper is not in
    ``sources/papers.jsonld``. Off by default: the format does not require
    summary names to match the corpus.
    """
    storage = getattr(source, "storage", source)
    if level is None:
        try:
            level = str(getattr(source.metadata, "level", None) or "full")
        except Exception:  # noqa: BLE001 - an unreadable document indexes as full
            level = "full"
    if build_state is None:
        try:
            build_state = source.build_state
        except Exception:  # noqa: BLE001
            build_state = None
    want = ALL_SOURCE_TYPES if source_types is None else frozenset(source_types)

    out: list[Chunk] = []
    if level == "lite":
        if "paper_abstract" in want:
            out.extend(_lite_abstract_chunks(storage, build_state))
        # A lite profile has no built narrative, but its owner may write one
        # (an interview's "how I think"): index it, so a profile with no
        # papers still has vectors to match on.
        if "soul" in want:
            text = storage.load_soul()
            if text:
                out.extend(chunk_soul(text))
    else:
        out.extend(
            _narrative_chunks(
                storage, want, level=level, corpus_only=corpus_only, build_state=build_state
            )
        )
    if "seed_abstract" in want:
        out.extend(_seed_chunks(storage))
    if "private_document" in want:
        out.extend(_private_document_chunks(storage))
    return out


def _lite_abstract_chunks(storage, build_state) -> list[Chunk]:
    """A ``lite`` profile's paper abstracts, contaminated papers skipped.

    Each paper id is indexed once: a corpus can list one id twice, and a chunk's
    key (type, id, index) must be unique."""
    out: list[Chunk] = []
    seen: set[str] = set()
    for i, entry in enumerate(_collection_entries(storage, PAPERS_URL)):
        if not isinstance(entry, dict):
            continue
        paper_id = str(entry.get("paper_id") or entry.get("openalex_id") or f"paper-{i}")
        if build_state is not None and build_state.is_contaminated(entry.get("paper_id")):
            continue
        abstract = (entry.get("abstract") or "").strip()
        if abstract and paper_id not in seen:
            seen.add(paper_id)
            out.extend(chunk_abstract(abstract, paper_id))
    return out


def _narrative_chunks(
    storage, want, *, level: str, corpus_only: bool, build_state=None
) -> list[Chunk]:
    """A ``full``/``deep`` profile's expertise, SOUL, summaries and ``deep`` extras."""
    out: list[Chunk] = []
    if "expertise" in want:
        text = storage.load_expertise()
        if text:
            out.extend(chunk_expertise(text))
    if "soul" in want:
        text = storage.load_soul()
        if text:
            out.extend(chunk_soul(text))
    summaries = storage.load_summaries() if {"paper_summary", "paper_abstract"} & want else {}
    if "paper_summary" in want:
        corpus = _corpus_ids(storage) if corpus_only else None
        for paper_id in sorted(summaries):
            if corpus is not None and paper_id not in corpus:
                continue
            out.extend(chunk_summary(summaries[paper_id], paper_id))
    if "paper_abstract" in want and not summaries:
        # No summaries yet (a record that came with its papers only, or a build
        # that stopped before them): its abstracts stand in, so a profile with
        # abstracts is never left with nothing to match on.
        out.extend(_lite_abstract_chunks(storage, build_state))
    if level == "deep":
        if "grant" in want:
            for i, entry in enumerate(_collection_entries(storage, GRANTS_URL)):
                if not isinstance(entry, dict):
                    continue
                grant_id = str(entry.get("id") or f"grant-{i}")
                out.extend(
                    chunk_grant(str(entry.get("name") or ""), entry.get("abstract"), grant_id)
                )
        if "cv" in want:
            cv = storage.artifact_text(CV_URL)
            if cv:
                out.extend(chunk_cv(strip_frontmatter(cv)))
        if "web" in want:
            for page in _web_pages(storage):
                body = storage.artifact_text(page)
                if body:
                    page_id = page.segments[-1].removesuffix(".md")
                    out.extend(chunk_web(strip_frontmatter(body), page_id))
    return out
