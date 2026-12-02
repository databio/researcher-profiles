# snapgate.sync

The shared pieces of the "what changed?" contract a data service offers:
a version (`etag`) on every record, a cheap re-check of one record
(`If-None-Match`), and a change feed, `GET /api/v1/changes?since=<cursor>`.

It imports only the standard library, pydantic and its own sibling modules,
so this folder can be copied alone into any package. It ships under the MIT
license (`LICENSE`). It names no app and holds no secrets.

**Never edit a copy.** Change it upstream in `webdev/snapgate`, then re-vendor.

| Module | What it does |
|---|---|
| `cursor.py` | `encode_cursor(seq, epoch, fingerprint, kinds, after=None)`, `decode_cursor(token)` (`None` when the token is not a cursor: answer `reset`), `Cursor` (`.delivered`) |
| `etag.py` | `short_etag(*parts)` (first 20 hex of SHA-256 over the parts joined with NUL), `quote_etag`, `etag_matches(if_none_match, etag)` |
| `models.py` | `ChangesPage` (`cursor`, `more`, `reset`, `changes`) and `Change` (`kind`, `id`, then `etag` and `record`, or `removed: true`; `Change.row`, `Change.gone`) |

A server answers the feed in this order: no `since`, the current cursor and no
rows; a cursor that does not decode, or whose epoch, fingerprint or kinds
differ, or whose `seq` is ahead of the store or whose `delivered` is below the
reset floor, `reset: true` with a fresh cursor; a cursor at the store's `seq`
with no `after`, the same cursor and no rows; otherwise the rows stamped above
the cursor, each evaluated for this caller now.
