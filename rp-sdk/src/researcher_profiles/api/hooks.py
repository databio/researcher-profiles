"""The host seams, one field per seam, kept on ``app.state.hooks``.

Every seam but the first takes a :class:`~researcher_profiles.api.caller.Caller`,
never a ``Request``, so service functions can run them without HTTP.

``caller_resolver(request) -> Caller``
    Who is this request. Default:
    :func:`researcher_profiles.api.deps.default_caller_resolver`.
``viewer_resolver(caller, slug | None) -> ViewerTier``
    The most permissive tier this caller may be shown for that profile.
    Default: :func:`researcher_profiles.api.deps.resolve_viewer_tier`.
``profile_tier_floor(caller, profile, slug | None) -> TierFloor``
    A host ceiling on one profile, with its reason. Default: no floor.
``list_access(caller, rows) -> {row.key: RowAccess}``
    The two questions above for many profiles at once: called once per
    listing (and once per batch a read or a ranking gates) with every
    candidate :class:`~researcher_profiles.store.ListRow`. Each
    :class:`RowAccess` carries the caller's viewer tier, the host's floor,
    and, for a host that serves some callers a per-audience view of a
    profile (``store_for``), ``declared``: what the row declares for this
    caller instead of what is stored. A row missing from the answer is
    hidden. It must answer what ``viewer_resolver`` and ``profile_tier_floor``
    answer for one profile, or a listing and a single read disagree.
    ``None``: built from those two hooks, one row at a time.
``edit_gate(caller, profile, *, read_ok=False, ref) -> None``
    May this caller edit this profile at all (``read_ok``: or read its owner
    tooling, the visibility report). ``ref`` is how the caller named the
    profile, so a refusal never discloses its resolved slug. Raises
    ``Unauthenticated``, ``Forbidden`` or ``NotFound``. ``None``: only the
    operator credential (or open mode) edits. A missing profile is
    ``NotFound`` before the gate runs, so the gate must answer ``NotFound``
    to an unauthenticated caller for any profile it may not see
    (``Unauthenticated`` only where the profile is visible anyway), or the
    refusal discloses a held-back profile.
``write_scope(caller, profile, action, detail) -> None``
    May this caller make this specific write. Raises ``InsufficientScope`` or
    ``Forbidden``. ``None``: every write the edit gate admitted is allowed.
``record_edit(caller, profile, action, fields, content_hash) -> None``
    Called after every edit commits; where a host writes its audit row.
``registry_proofs(rid) -> list[Proof]``
    The registry-issued proofs to attach to a served document.
``store_for(caller, store) -> ProfileStore``
    The per-caller read view of the store. ``None``: the store itself. Never
    used by an edit.
``resolve_ref(store, ref) -> ref | None``
    What a ref the store does not resolve means, for every read and edit
    lookup: on a store that keeps several records about one person, a host
    maps a pasted rid to the record it calls primary. A ``None`` answer: the
    miss stands (404). No hook: the store's own answer stands.
``record_fields(profile) -> dict``
    Extra top-level fields a host adds to a served profile record
    (``GET /profiles/{slug}``), for example its own key for the record.
    ``None``: none.
``list_fields(caller, rows, access) -> {row.key: dict}``
    The list twin of ``record_fields``: extra fields a host adds to each
    listed profile row (``GET /profiles`` and the change feed), called once
    per listing with the rows and the ``RowAccess`` answers they were built
    from. Anything that varies per caller here must also be in
    ``RowAccess.key``, or the row's ``etag`` would not move with it.
    ``None``: none.
``sync_fingerprint(caller) -> str``
    What the change feed's cursor binds to: everything about the caller,
    outside any one record, that decides what it may read (its key, its
    principals, its scopes, a key's cap). A changed fingerprint answers
    ``reset``. ``None``: operator flag, baseline tier, preview cap, scopes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Optional

from ..privacy import ViewerTier
from ..schema import Visibility
from .caller import Caller
from .deps import TierFloor, default_caller_resolver, resolve_viewer_tier

if TYPE_CHECKING:  # pragma: no cover
    from ..store import ListRow


def _no_floor(_caller: Caller, _prof: Any, _slug: Optional[str]) -> TierFloor:
    return TierFloor()


@dataclass(frozen=True)
class Declared:
    """What one row declares for one caller, in place of what is stored.

    The row-level form of a per-audience document: the profile-level
    ``visibility`` and the ``list_tiers`` (see
    :class:`~researcher_profiles.store.ListRow`).
    """

    visibility: Visibility
    list_tiers: Mapping[str, Optional[Visibility]]


@dataclass(frozen=True)
class RowAccess:
    """A host's answer about one row for one caller (``hooks.list_access``)."""

    #: The most permissive tier this caller may be shown of the row.
    viewer: ViewerTier
    #: The host's ceiling on the row (``TierFloor.tier``), or ``None``.
    floor: Optional[Visibility] = None
    #: Replaces the row's own ``visibility`` and ``list_tiers`` for this
    #: caller; ``None``: the row's own.
    declared: Optional[Declared] = None
    #: Anything else that decides what this caller is served of this row.
    #: Opaque to the library; it goes into the row's ``etag``.
    key: str = ""


@dataclass
class Hooks:
    """The host seams. Mutable: a host assigns the fields it fills."""

    caller_resolver: Callable[[Any], Caller] = field(default=default_caller_resolver)
    viewer_resolver: Callable[[Caller, Optional[str]], ViewerTier] = field(
        default=resolve_viewer_tier
    )
    profile_tier_floor: Callable[[Caller, Any, Optional[str]], TierFloor] = field(default=_no_floor)
    #: ``(caller, rows) -> {row.key: RowAccess}``: the viewer and floor of
    #: many rows at once. ``None``: built from the two hooks above.
    list_access: Optional[Callable[[Caller, "Sequence[ListRow]"], Mapping[Any, RowAccess]]] = None
    edit_gate: Optional[Callable[..., None]] = None
    write_scope: Optional[Callable[[Caller, Any, str, dict], None]] = None
    record_edit: Optional[Callable[[Caller, Any, str, list[str], Optional[str]], None]] = None
    registry_proofs: Optional[Callable[[str], list]] = None
    store_for: Optional[Callable[[Caller, Any], Any]] = None
    #: ``(store, ref) -> ref | None``: what a ref the store itself does not
    #: resolve means (a host maps a pasted rid to the record it calls primary).
    #: A ``None`` answer keeps the miss. Consulted by every read and edit lookup.
    resolve_ref: Optional[Callable[[Any, str], Any]] = None
    #: ``(profile) -> dict``: extra top-level fields for a served profile record.
    record_fields: Optional[Callable[[Any], dict]] = None
    #: ``(caller, rows, access) -> {row.key: dict}``: extra fields per listed row.
    list_fields: Optional[
        Callable[[Caller, "Sequence[ListRow]", Mapping[Any, RowAccess]], Mapping[Any, dict]]
    ] = None
    #: ``(caller) -> str``: what a change-feed cursor binds to.
    sync_fingerprint: Optional[Callable[[Caller], str]] = None


__all__ = ["Declared", "Hooks", "RowAccess"]
