"""``_HookedStore``: shared write-hook and write-generation bookkeeping."""

import logging
from collections.abc import Iterable
from typing import Optional

from ..profile import ResearcherProfile
from ..profile.write_unit import WriteHook
from .protocol import ListRow

logger = logging.getLogger(__name__)


class _HookedStore:
    """Shared hook bookkeeping for the concrete stores.

    ``_live_profiles`` is each backend's view of profiles already handed out
    (an LRU for the filesystem, a weak set for SQL).
    """

    _pre_commit_hooks: list[WriteHook]
    _post_commit_hooks: list[WriteHook]
    _generation: int

    def _init_hooks(self) -> None:
        self._pre_commit_hooks = []
        self._post_commit_hooks = []
        self._generation = 0
        # Appended directly: at init there are no live profiles to fan out to.
        # A write through a handed-out profile never touches a store method,
        # so this hook is what moves the generation for it.
        self._post_commit_hooks.append(self._bump_generation_hook)

    # --- reads --------------------------------------------------------------

    def get_many(self, profile_ids: Iterable[int]) -> dict[int, ResearcherProfile]:
        """The profiles among ``profile_ids``, one :meth:`get` each; misses are absent.

        A backend that can read them at once (SQL) overrides this.
        """
        out: dict[int, ResearcherProfile] = {}
        for pid in profile_ids:
            try:
                out[int(pid)] = self.get(int(pid))  # type: ignore[attr-defined]
            except KeyError:  # ProfileNotFoundError is a KeyError
                continue
        return out

    def list_rows(
        self,
        *,
        rids: Optional[Iterable[str]] = None,
        profile_ids: Optional[Iterable[int]] = None,
    ) -> list[ListRow]:
        """See :meth:`~.protocol.ProfileStore.list_rows`. Loads each profile.

        Fine for a directory corpus. A profile that fails to load is logged
        and left out, never mistaken for an empty one. A backend that keeps
        the list columns (SQL) overrides this.
        """
        if rids is None:
            slugs = self.list_slugs()  # type: ignore[attr-defined]
        else:  # every record about each rid, not only the first
            slugs = list(
                dict.fromkeys(
                    ref.slug
                    for rid in rids
                    for ref in self.profiles_about(rid)  # type: ignore[attr-defined]
                )
            )
        wanted = None if profile_ids is None else {int(p) for p in profile_ids}
        rows: list[ListRow] = []
        failed = 0
        for slug in slugs:
            try:
                row = ListRow.from_profile(self.get(slug))  # type: ignore[attr-defined]
            # Boundary: one profile's load; the listing still answers for the rest.
            except Exception:
                failed += 1
                logger.exception("could not load profile %s", slug)
                continue
            if wanted is None or row.profile_id in wanted:
                rows.append(row)
        if failed:
            logger.warning("listing omitted %d profile(s) that failed to load", failed)
        rows.sort(key=lambda r: r.slug)
        return rows

    def sync_state(self):
        """``(seq, epoch, reset_floor)`` of the change counter, or ``None``: this
        backend has none, so its change feed always answers ``reset``."""
        return None

    def changed_since(self, since_seq, after, upto_seq, kinds, limit) -> list:  # noqa: ARG002
        """The change stamps after a position (see ``store.sql.sync.changed_since``)."""
        return []

    def stamps(self, kind, keys) -> dict:  # noqa: ARG002
        """``{key: (changed_seq, content_seq, gone)}``: none on a backend with no counter."""
        return {}

    def row_for(self, ref) -> ListRow:
        """See :meth:`~.protocol.ProfileStore.row_for`. Loads the profile."""
        return ListRow.from_profile(self.get(ref))  # type: ignore[attr-defined]

    # --- the write generation ------------------------------------------------

    @property
    def generation(self) -> int:
        """How many writes this store has seen. Only ever increases.

        A coarse store-wide "something changed" stamp; a derived view rebuilds
        when it moves. A read-only backend's generation never moves.
        """
        return self._generation

    def _bump_generation(self) -> None:
        """Mark the store changed. Every mutating method calls this."""
        self._generation += 1

    def _bump_generation_hook(self, ctx) -> None:  # noqa: ARG002 - the ctx is unused
        self._bump_generation()

    def _live_profiles(self) -> Iterable[ResearcherProfile]:
        """Profiles already handed out that a new hook must still reach."""
        raise NotImplementedError

    def add_pre_commit_hook(self, hook: WriteHook) -> None:
        """See :meth:`~.protocol.ProfileStore.add_pre_commit_hook`."""
        self._pre_commit_hooks.append(hook)
        for prof in self._live_profiles():
            prof.add_pre_commit_hook(hook)

    def add_post_commit_hook(self, hook: WriteHook) -> None:
        """See :meth:`~.protocol.ProfileStore.add_post_commit_hook`."""
        self._post_commit_hooks.append(hook)
        for prof in self._live_profiles():
            prof.add_post_commit_hook(hook)

    def _thread_hooks(self, prof: ResearcherProfile) -> None:
        """Copy every registered hook onto ``prof``."""
        for hook in self._pre_commit_hooks:
            prof.add_pre_commit_hook(hook)
        for hook in self._post_commit_hooks:
            prof.add_post_commit_hook(hook)
