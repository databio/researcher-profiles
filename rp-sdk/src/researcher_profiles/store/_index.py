"""A store's own search index for one profile folder, best effort.

``embeddings`` pulls numpy, so it is imported inside the function: this module
is on the core import path.
"""

import logging

from ..profile.folder import ProfileFolder
from ..schema import SQLITE_INDEX_URL

logger = logging.getLogger(__name__)


def build_search_index(folder: ProfileFolder, *, reuse_flat: bool = False) -> bool:
    """Build ``.cache/embeddings.sqlite`` from a folder's files; whether there is one afterwards.

    ``reuse_flat`` as in :func:`~researcher_profiles.embeddings.build_index`.
    A failed or partial build leaves none, so the profile keeps the vectors its
    flat form carries rather than part of an index.
    """
    try:
        from ..embeddings import build_index

        report = build_index(folder.root, reuse_flat=reuse_flat)
        if not report.complete:
            raise RuntimeError(f"the build wrote only part of {report.total} chunks")
    # Boundary: anything the embedding stack raises leaves the profile
    # committed, without an index of the store's own.
    except Exception:
        logger.warning("could not build the search index of %s", folder.root, exc_info=True)
        for path in folder.files():
            if path.startswith(SQLITE_INDEX_URL):  # and its journal
                folder.delete(path)
    return folder.stat(SQLITE_INDEX_URL) is not None
