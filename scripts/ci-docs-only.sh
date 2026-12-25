#!/usr/bin/env bash
# Reads changed file names on stdin, one per line, and prints "true" if a PR with only those
# changes can skip CI's Python checks, else "false" (.github/workflows/ci.yml, ADR 0053).
#
#   git diff --name-only --no-renames HEAD^1 HEAD | scripts/ci-docs-only.sh
#
# It lists what is safe to skip, so a new kind of file runs everything until someone adds it here.
# README.md isn't listed (the package is built with it), and neither is code that lives in docs/.
set -euo pipefail

docs_only=false  # an empty list means something went wrong: run everything
while IFS= read -r file; do
  case "$file" in
    docs/runbooks/backups.md) echo false; exit 0 ;;  # tests/unit/test_backup.py checks its list
    docs/*.md | .claude/*.md | CLAUDE.md | REVIEW.md | PRODUCT.md | DESIGN.md | SECURITY.md) docs_only=true ;;
    *) echo false; exit 0 ;;
  esac
done
echo "$docs_only"
