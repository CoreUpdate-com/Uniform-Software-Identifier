#!/usr/bin/env bash
# Keep the repository active, so that GitHub does not turn off the daily schedule.
#
#   bash tools/keep_active.sh [days] [--force]
#
# GitHub disables scheduled workflows after 60 days without activity in the
# repository. The daily run already re-enables its workflow; as a second guard,
# when the last commit on the default branch is older than [days] (25 by default),
# this commits STATUS.md through the contents API (no git, no checkout: the
# repository uses SHA-256 object names). --force commits now, to test it.
#
# Needs gh with a token allowed to write contents, and GH_REPO set.
# Whoever pushes from a clone afterwards needs a "git pull" first.
set -euo pipefail

days=${1:-25}
force=${2:-}
: "${GH_REPO:?GH_REPO must name the repository (owner/name)}"

branch=$(gh api "repos/$GH_REPO" --jq .default_branch)
last=$(gh api "repos/$GH_REPO/commits/$branch" --jq .commit.committer.date)
age=$(( ( $(date -u +%s) - $(date -u -d "$last" +%s) ) / 86400 ))
if [ "$age" -lt "$days" ] && [ "$force" != "--force" ]; then
    echo "last commit on $branch is $age days old (less than $days): nothing to commit"
    exit 0
fi

today=$(date -u +%Y-%m-%d)
run=""
if [ -n "${GITHUB_RUN_ID:-}" ]; then
    run="${GITHUB_SERVER_URL:-https://github.com}/$GH_REPO/actions/runs/$GITHUB_RUN_ID"
fi
content=$(printf '%s\n' \
    "# Status" \
    "" \
    "Written by the daily run when the repository has had no commit for $days days:" \
    "GitHub turns off scheduled workflows after 60 days without activity." \
    "Nothing to read here; the dictionary itself is in the \"dictionary\" release." \
    "" \
    "Last written: $today${run:+ by $run}" | base64 | tr -d '\n')

# The file's current blob, needed to replace it (absent the first time).
sha=$(gh api "repos/$GH_REPO/contents/STATUS.md?ref=$branch" --jq .sha 2>/dev/null || true)
args=(-X PUT "repos/$GH_REPO/contents/STATUS.md" -f "message=Status: the daily run is alive ($today)" -f "content=$content" -f "branch=$branch")
if [ -n "$sha" ]; then
    args+=(-f "sha=$sha")
fi
gh api "${args[@]}" --jq .commit.sha >/dev/null
echo "last commit on $branch was $age days old: STATUS.md committed"
