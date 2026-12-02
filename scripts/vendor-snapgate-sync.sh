#!/usr/bin/env bash
# Vendor snapgate's sync module byte-for-byte. Never edit the copy; re-run this.
#   scripts/vendor-snapgate-sync.sh [--check] [path/to/snapgate]
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHECK=0; if [[ "${1:-}" == "--check" ]]; then CHECK=1; shift; fi
UPSTREAM="$(cd "${1:-$REPO/../../webdev/snapgate}" && pwd)"
SRC="$UPSTREAM/backend/snapgate/sync"
DEST="$REPO/rp-sdk/src/researcher_profiles/_vendor/snapgate_sync"
# client.py is the side that keeps a copy (a consumer); this library only serves
# the feed, so it takes the cursor, models and etag pieces and leaves the client out.
EXCLUDE=(client.py)
[[ -f "$SRC/__init__.py" ]] || { echo "no sync at $SRC" >&2; exit 1; }
if (( CHECK )); then
  diff -r -x '__pycache__' "${EXCLUDE[@]/#/-x}" "$SRC" "$DEST" \
    && echo "vendored copy matches upstream"; exit
fi
mkdir -p "$DEST"
rsync -a --delete --exclude='__pycache__' "${EXCLUDE[@]/#/--exclude=}" --include='*.py' \
    --include='README.md' --include='LICENSE' --exclude='*' "$SRC/" "$DEST/"
echo "vendored snapgate sync $(grep -E '^__version__' "$DEST/__init__.py" | cut -d'"' -f2)"
