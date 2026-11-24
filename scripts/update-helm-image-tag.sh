#!/usr/bin/env bash
set -euo pipefail

IMAGE_TAG="${1:?Usage: update-helm-image-tag.sh <commit-sha>}"
VALUES_FILE="linkticket-app-eks/helm/linkticket/values-dev.yaml"

if [[ ! "$IMAGE_TAG" =~ ^[0-9a-f]{40}$ ]]; then
  echo "ERROR: IMAGE_TAG must be a 40-character Git commit SHA."
  exit 1
fi

if [[ ! -f "$VALUES_FILE" ]]; then
  echo "ERROR: Helm values file not found: $VALUES_FILE"
  exit 1
fi

python3 - "$VALUES_FILE" "$IMAGE_TAG" <<'PY'
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
tag = sys.argv[2]

with path.open("r", encoding="utf-8", newline="") as file:
    content = file.read()

pattern = r'(?m)^(image:\r?\n(?:[ \t]+(?!tag:)[^\r\n]*\r?\n)*[ \t]+tag:\s*)"[^"]*"'

updated, count = re.subn(
    pattern,
    lambda match: f'{match.group(1)}"{tag}"',
    content,
)

if count != 1:
    raise SystemExit(
        f"ERROR: Expected exactly one image tag entry, found {count}."
    )

if updated != content:
    with path.open("w", encoding="utf-8", newline="") as file:
        file.write(updated)

print(f"Helm image tag updated to: {tag}")
PY
