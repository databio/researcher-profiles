"""What one audience may receive from one profile: the shared egress projection.

Both the HTTP archive and the static export build from
:func:`plan_profile_export`, so they cannot disagree about what a tier may see.
"""

from dataclasses import dataclass, field

from ..privacy import (
    TierExplanation,
    ViewerTier,
    explain_tiers,
    project_document,
    tier_allows,
)
from ..profile.folder import ProfileFolder
from ..schema import FLAT_INDEX_URL, PROFILE_DOCUMENT, ProfileDocument, ProfilePath
from ..schema.jsonld import canonical_dumps

#: Directories whose files are parts of one manifest artifact rather than
#: entries of their own. The flat embedding blob and chunk metadata are named
#: by ``embeddings/index.json`` (its ``file`` field), so they travel at its tier.
_COMPANION_DIRS: dict[str, ProfilePath] = {"embeddings": FLAT_INDEX_URL}


@dataclass(frozen=True)
class ExportPlan:
    """What a viewer at one tier receives from one profile folder."""

    #: The projected, canonical ``profile.jsonld``. Never the bytes on disk:
    #: inline sections carry their own tiers, and a file list cannot redact a
    #: field out of a document.
    document: bytes
    #: Profile-relative paths that ship, sorted. Directories are implied.
    files: list[ProfilePath]
    #: Profile-relative paths on disk that do not ship, each with the reason.
    withheld: dict[ProfilePath, str] = field(default_factory=dict)
    #: Whether the ``embeddings/index.json`` artifact reaches this viewer.
    embeddings: bool = False


def _withheld_reason(entry: TierExplanation) -> str:
    """The sentence a dry run prints for an artifact above the viewer's tier."""
    if entry.raised_by:
        return f"{entry.effective}: " + "; ".join(entry.raised_by)
    return f"{entry.effective}: declared {entry.declared}"


def plan_profile_export(folder: ProfileFolder, viewer: ViewerTier) -> ExportPlan:
    """Decide what a viewer entitled to ``viewer`` receives from one profile.

    Rules, in order:

    * ``profile.jsonld`` always ships, projected through
      :func:`~researcher_profiles.privacy.project_document`; its manifest is
      tier-invariant (spec section 6), its inline sections are not;
    * a path with any dot part (``.cache/``, ``.keys/``, dotfiles) never ships;
    * a file the manifest does not list never ships: it is not part of the
      published record. The one exception is a file under ``embeddings/``,
      which is part of the ``embeddings/index.json`` artifact and takes its
      tier;
    * a manifest artifact ships when ``tier_allows(viewer, effective_tier)``;
    * ``hasEmbeddingIndex`` in the projected document is true only when
      ``embeddings/index.json`` ships.

    The whole-profile gate (``privacy.profile_visible``) is the caller's job: it
    decides whether this profile reaches the viewer at all.
    """
    raw = folder.read(PROFILE_DOCUMENT)
    if raw is None:
        raise FileNotFoundError(f"not a profile directory (no {PROFILE_DOCUMENT}): {folder.root}")
    profile = ProfileDocument.model_validate_json(raw)
    explain = explain_tiers(profile)

    files: list[ProfilePath] = []
    withheld: dict[ProfilePath, str] = {}
    for rel in folder.files():
        if rel == PROFILE_DOCUMENT or any(p.startswith(".") for p in rel.segments):
            continue
        entry = explain.get(rel) or explain.get(_COMPANION_DIRS.get(rel.segments[0]))
        if entry is None:
            withheld[rel] = "not in the manifest"
        elif tier_allows(viewer, entry.effective):
            files.append(rel)
        else:
            withheld[rel] = _withheld_reason(entry)

    emb = explain.get(FLAT_INDEX_URL)
    embeddings = emb is not None and tier_allows(viewer, emb.effective)
    projected = project_document(profile, viewer)
    if not embeddings and projected.has_embedding_index:
        projected.has_embedding_index = False
    document = canonical_dumps(projected.model_dump(mode="json")).encode("utf-8")
    return ExportPlan(document=document, files=files, withheld=withheld, embeddings=embeddings)


__all__ = ["ExportPlan", "plan_profile_export"]
