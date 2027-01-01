#!/usr/bin/env bash
# Re-vendor paging (GA4GH list paging) from the api-vitals checkout,
# byte-for-byte. Never edit the vendored copy.
#
# Each app keeps its own copy of this script in scripts/ and sets DEST once:
#   src/paging              an app nothing else installs
#   <pkg>/_vendor/paging    a package other lab apps install
#
#   scripts/vendor-paging.sh [path/to/api-vitals]   # default: ../../webdev/api-vitals from the app
#
# Exit codes: 0 copied; 2 no paging at that path, or the path is api-vitals itself.
set -euo pipefail
# --help prints the comment block at the top of this file, lines 2 to 11.
[[ "${1:-}" == -h || "${1:-}" == --help ]] && { sed -n '2,11p' "$0" | cut -c3-; exit 0; }

DEST="rp-sdk/src/researcher_profiles/_vendor/paging"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UPSTREAM="${1:-$REPO/../../webdev/api-vitals}"
[[ -d "$UPSTREAM" ]] || { echo "no folder $UPSTREAM; pass the path to api-vitals" >&2; exit 2; }
SRC="$(cd "$UPSTREAM" && pwd)/src/paging"
[[ -f "$SRC/__init__.py" ]] || { echo "no paging at $SRC; pass the path to api-vitals" >&2; exit 2; }

dest="$REPO/$DEST"
mkdir -p "$dest"
[[ "$SRC" != "$(cd "$dest" && pwd)" ]] \
  || { echo "refusing to vendor paging onto itself; run this from an app, not api-vitals" >&2; exit 2; }
rsync -a --delete --exclude='__pycache__' "$SRC/" "$dest/"
echo "vendored paging $(sed -n 's/^__version__[^=]*= "\(.*\)"/\1/p' "$dest/__init__.py") into $dest"
