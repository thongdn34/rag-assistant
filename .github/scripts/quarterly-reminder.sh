#!/usr/bin/env bash
# Opens the quarterly security reminder issue: the unchecked list and the state of the last scheduled CI run.
# Run by .github/workflows/quarterly-security.yml. Needs `gh` with GH_TOKEN and GH_REPO. It runs no check itself,
# and nothing from a running system goes into the issue.
set -euo pipefail

checklist="$(dirname "$0")/../quarterly-security-check.md"
today=${TODAY:-$(date -u +%F)}
year=${today:0:4}
quarter=$(((10#${today:5:2} - 1) / 3 + 1))
if [ "$quarter" -eq 1 ]; then
  previous="$((year - 1))-Q4"
else
  previous="$year-Q$((quarter - 1))"
fi
title="Quarterly security check $year-Q$quarter"

# Captured first: a failed listing must stop here, not pass for "no such issue".
open_titles=$(gh issue list --state open --search "\"$title\" in:title" --json title --jq '.[].title')
if grep -qxF "$title" <<<"$open_titles"; then
  echo "An open issue \"$title\" already exists."
  exit 0
fi

# The reminder matters more than this line, so a failed read is reported in the issue instead of stopping it.
ci=$(gh run list --workflow ci.yml --event schedule --limit 1 --json conclusion,createdAt,url \
  --jq '.[] | "\(if .conclusion == "" then "not finished" else .conclusion end), \(.createdAt), \(.url)"') ||
  ci="could not be read"

{
  echo "Quarter to review: $previous."
  echo
  echo "Last scheduled CI run: ${ci:-none found}."
  echo
  cat "$checklist"
} | gh issue create --title "$title" --body-file -
