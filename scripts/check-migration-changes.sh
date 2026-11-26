#!/usr/bin/env bash
set -euo pipefail
BASE_SHA="${1:?Usage: check-migration-changes.sh <base-sha> <target-sha>}"
TARGET_SHA="${2:?Usage: check-migration-changes.sh <base-sha> <target-sha>}"
if ! [[ "$BASE_SHA" =~ ^[0-9a-f]{40}$ && "$TARGET_SHA" =~ ^[0-9a-f]{40}$ ]]; then
  echo "ERROR: Both arguments must be 40-character Git commit SHAs."
  exit 1
fi
git cat-file -e "${BASE_SHA}^{commit}"
git cat-file -e "${TARGET_SHA}^{commit}"
echo "Checking migrations: $BASE_SHA -> $TARGET_SHA"
CHANGED_FILES="$(git diff --name-only "$BASE_SHA" "$TARGET_SHA" -- ":(glob)linkticket-app-eks/**/migrations/*.py")"
if [[ -n "$CHANGED_FILES" ]]; then
  echo "MIGRATIONS_CHANGED=true"
  echo "$CHANGED_FILES"
else
  echo "MIGRATIONS_CHANGED=false"
fi
