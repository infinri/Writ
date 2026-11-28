#!/bin/bash
# Run in the owner's trusted Writ checkout. Creates a draft, with no merge action.
set -euo pipefail
test "$#" -eq 3 || {
  echo "usage: $0 REVIEWED_SOURCE_SHA PUSH_REMOTE NEW_BRANCH" >&2
  exit 2
}
reviewed=$1 remote=$2 branch=$3
repo=infinri/Writ
base_branch=v2/architecture-rebuild
[[ $reviewed =~ ^[a-f0-9]{40}$ && $remote =~ ^[a-zA-Z0-9._-]+$ && $branch == m5a12/rehearsal-* ]]
git check-ref-format --branch "$branch" >/dev/null
test "$(git cat-file -t "$reviewed")" = commit
test -z "$(git status --porcelain=v1 --untracked-files=all)"
case "$(git remote get-url --push "$remote")" in
  https://github.com/infinri/Writ|https://github.com/infinri/Writ.git|git@github.com:infinri/Writ.git) ;;
  *) echo "push remote must target the same-repository Writ rehearsal" >&2; exit 2 ;;
esac
base=$(gh api --hostname github.com "repos/$repo/branches/v2%2Farchitecture-rebuild" --jq .commit.sha)
[[ $base =~ ^[a-f0-9]{40}$ ]]
git fetch "https://github.com/$repo.git" "refs/heads/$base_branch"
test "$(git rev-parse FETCH_HEAD)" = "$base"
git merge-base --is-ancestor "$base" "$reviewed"
tree=$(git rev-parse "$reviewed^{tree}")
test "$tree" != "$(git rev-parse "$base^{tree}")" || {
  echo "reviewed source has no tree change against the PR target" >&2; exit 2;
}
head=$(printf 'Prepare M5a-12 qualification rehearsal\n\nReviewed source: %s\n' "$reviewed" |
  git commit-tree "$tree" -p "$reviewed")
test "$(git rev-parse "$head^{tree}")" = "$tree"
git branch "$branch" "$head"
ref=refs/heads/$branch
git push --force-with-lease="$ref:" "$remote" "$ref:$ref"
body=$(mktemp)
trap 'unlink "$body"' EXIT
printf 'M5a-12 rehearsal. Keep this PR unmerged.\n\nReviewed source: `%s`\nRehearsal head: `%s`\nBase at creation: `%s`\n' \
  "$reviewed" "$head" "$base" > "$body"
gh pr create --repo "$repo" --base "$base_branch" --head "$branch" --draft \
  --title "M5a-12 containment qualification rehearsal" --body-file "$body"
gh pr view "$branch" --repo "$repo" --json number,isDraft,baseRefName,baseRefOid,headRefOid,mergeCommit,url
