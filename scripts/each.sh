#!/usr/bin/env bash
# Run a command in every project, e.g. ./scripts/each.sh uv run pytest
# Runs them all, then exits nonzero if any failed.
set -uo pipefail

if [ $# -eq 0 ]; then
  echo "usage: $0 <command> [args...]" >&2
  exit 2
fi

cd "$(dirname "$0")/.." || exit 1

failed=()
for manifest in libs/*/pyproject.toml labs/*/pyproject.toml; do
  [ -f "$manifest" ] || continue
  project=$(dirname "$manifest")
  echo "==> $project"
  (cd "$project" && "$@") || failed+=("$project")
done

if [ ${#failed[@]} -gt 0 ]; then
  echo "Failed: ${failed[*]}" >&2
  exit 1
fi
