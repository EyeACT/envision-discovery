#!/bin/bash

# Pull schema.prisma from the portal repo, so this copy stays in sync with it.
#
# Usage:  ./scripts/get-schema.sh [branch]     (default branch: staging)

set -euo pipefail

BRANCH="${1:-staging}"
URL="https://raw.githubusercontent.com/EyeACT/envision-portal/${BRANCH}/prisma/schema.prisma"
DEST="$(cd "$(dirname "$0")/.." && pwd)/schema.prisma"
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT

echo "Fetching schema.prisma from envision-portal@${BRANCH}..."
curl -fsSL "$URL" -o "$TMP"

if cmp -s "$TMP" "$DEST"; then
    echo "schema.prisma is already up to date."
else
    mv "$TMP" "$DEST"
    echo "Updated $DEST"
fi
