"""Remove a private document's text from a directory's ``.cache/embeddings.sqlite``.

The index keeps the text of every chunk it was built over. Other sources may
wait for the next build to drop what is gone; a private document may not,
because its owner was told that removing it deletes it.
"""

import sqlite3
from collections.abc import Iterable
from pathlib import Path

from ..schema import PrivateDocumentRecord
from ..utils.paths import cache_dir, drop_derived_caches

INDEX_NAME = "embeddings.sqlite"


def drop_stale_private_text(profile_dir: Path, docs: Iterable[PrivateDocumentRecord]) -> int:
    """Delete the ``private_document`` rows that hold text ``docs`` no longer has.

    Returns how many rows went; the caches computed from the index go with
    them. A file that is not an index, or has no such row, is left alone; a
    damaged one raises. Finding the rows needs no extra; deleting them needs
    sqlite-vec, and raises without it.
    """
    db_path = cache_dir(profile_dir) / INDEX_NAME
    if not db_path.is_file():
        return 0
    held = {d.doc_id: _one_line(d.abstract) for d in docs}
    stale = [
        row_id
        for row_id, doc_id, text in _private_rows(db_path)
        if _one_line(text) not in held.get(doc_id, "")
    ]
    if not stale:
        return 0

    from ..embeddings._sqlite import connect_vec

    conn = connect_vec(db_path)
    try:
        for row_id in stale:
            conn.execute("DELETE FROM chunks WHERE id = ?", (row_id,))
            conn.execute("DELETE FROM chunk_vec WHERE id = ?", (row_id,))
        conn.commit()
    finally:
        conn.close()
    drop_derived_caches(profile_dir)
    return len(stale)


def _one_line(text: str) -> str:
    """``text`` with every run of whitespace as one space: the chunker rejoins paragraphs."""
    return " ".join(text.split())


def _private_rows(db_path: Path) -> list[tuple[int, str, str]]:
    """``(id, doc_id, text)`` of the index's ``private_document`` rows."""
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT id, source_id, text FROM chunks WHERE source_type = 'private_document'"
        ).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return []
        raise
    except sqlite3.DatabaseError as e:
        if e.sqlite_errorname == "SQLITE_NOTADB":
            return []
        raise  # damaged: its bytes may still hold the text
    finally:
        conn.close()


__all__ = ["INDEX_NAME", "drop_stale_private_text"]
