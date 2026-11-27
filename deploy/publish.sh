#!/usr/bin/env bash
# Makes the public copy of this project: the committed tree, minus every path
# marked export-ignore in .gitattributes, committed into a separate checkout
# of the public repository. None of this tree's history goes with it.
#
# Usage (from Git Bash, in this project's folder):
#   deploy/publish.sh <folder of the public checkout> [commit message] [--push]
#
# Before anything is written to the public checkout, the copy is searched for
#   - every pattern in deploy/private_strings.local (one extended regular
#     expression a line, case ignored, # for comments; the file is never
#     committed, and without it nothing is copied; never list the publishing
#     account's own public name there: README and LICENSE name it, so every
#     run would stop on them), and
#   - text that looks like a key, a token or a real mail address.
# File names and the commit message are searched too. A file that is not
# plain UTF-8 text, or a link, counts as a hit: a search cannot vouch for it.
# The public checkout must hold nothing of its own that is not committed.
# One hit stops the run, names the file and line, and leaves the public
# checkout as it was. Fix the tree, commit, run again.
#
# The public checkout must name its own user.name and user.email (git config
# in that folder), so a public commit never carries a name or an address from
# this machine's global settings. The name and address git would put on the
# commit there (git var GIT_AUTHOR_IDENT and GIT_COMMITTER_IDENT, so the
# GIT_AUTHOR_* and GIT_COMMITTER_* variables count too) are searched like the
# copy before anything is copied. A copy that fails halfway puts the public
# checkout back as it was. Nothing is pushed without --push.
set -u

die() { echo "publish: $*" >&2; exit 1; }

private=''
public=''
message=''
push=no
for argument in "$@"; do
  case "$argument" in
    --push) push=yes ;;
    *) if [ -z "$public" ]; then public="$argument"; else message="$argument"; fi ;;
  esac
done
[ -n "$public" ] || die "name the folder of the public checkout. Usage: deploy/publish.sh <folder> [commit message] [--push]"

root="$(cd "$(dirname "$0")/.." && pwd)"
private_list="$root/deploy/private_strings.local"
PLACEHOLDER_MAIL='@(([a-z0-9.-]+\.)?example\.(com|org|net)|[a-z0-9.-]+\.(invalid|test|example|localhost)|users\.noreply\.github\.com)$'
MAIL='[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}'
KEYS='BEGIN [A-Z ]*PRIVATE KEY|gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{20}|[0-9]{8,10}:[A-Za-z0-9_-]{35}|sk-[A-Za-z0-9_-]{32}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10}'

# The patterns of deploy/private_strings.local as one alternation: grep -f
# with -i aborts in Git for Windows.
private_patterns() {
  tr -d '\r' < "$private_list" | grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$' | paste -sd'|' -
}

check_source() {
  [ -f "$private_list" ] || die "deploy/private_strings.local is missing. Write the names, addresses and folders that must never be public into it, one pattern a line. Nothing was copied."
  private="$(private_patterns)"
  [ -n "$private" ] || die "deploy/private_strings.local holds no pattern, so it guards nothing. Nothing was copied."
  [ -z "$(git -C "$root" status --porcelain)" ] || die "this tree has uncommitted work, and only committed work is published. Commit first. Nothing was copied."
}

# Succeeds when the text $1 holds a private pattern, key-like text or a real
# mail address. A pattern grep cannot read ends the run: it is no "no hit".
holds_private() {
  local status
  printf '%s\n' "$1" | grep -qiE -e "$private" -e "$KEYS"
  status=$?
  [ "$status" -le 1 ] || die "a pattern in deploy/private_strings.local is not a valid extended regular expression. Fix it. Nothing was copied."
  [ "$status" -eq 0 ] && return 0
  printf '%s\n' "$1" | grep -oE -e "$MAIL" | grep -qviE -e "$PLACEHOLDER_MAIL"
}

# The name and address the public commit would carry, as git works them out
# in the public checkout, searched before anything is copied.
check_identity() {
  local variable ident
  for variable in GIT_AUTHOR_IDENT GIT_COMMITTER_IDENT; do
    ident="$(git -C "$public" var "$variable")" || die "git could not work out $variable in $public. Set user.name and user.email there. Nothing was copied."
    if holds_private "$ident"; then
      die "the public checkout's $variable, the name and address its commit would carry, holds private, key-like or real mail text. Set user.name and user.email there to what may be public, and check the GIT_AUTHOR_* and GIT_COMMITTER_* variables. Nothing was copied."
    fi
  done
}

check_public() {
  [ -d "$public/.git" ] || die "$public is not a git checkout. Clone or git init the public repository there first. Nothing was copied."
  command -v iconv >/dev/null || die "iconv is needed to tell text from other files, and it is not on PATH (Git for Windows brings it). Nothing was copied."
  local strays
  strays="$(git -C "$public" status --porcelain --untracked-files=all --ignored)" || die "could not read the state of $public. Nothing was copied."
  [ -z "$strays" ] || die "the public checkout holds work of its own, which no search here would see:
$strays
Commit or remove it there first. Nothing was copied."
  [ -n "$(git -C "$public" config --local user.email)" ] || die "the public checkout names no user.email of its own. Set it there: git -C \"$public\" config user.email <the address public commits may carry>. Nothing was copied."
  [ -n "$(git -C "$public" config --local user.name)" ] || die "the public checkout names no user.name of its own. Set it there: git -C \"$public\" config user.name <the name public commits may carry>. Nothing was copied."
}

# One search of the current folder: prints file:line:text for every hit. A
# grep that breaks is no "nothing found": it ends the run.
search() {
  grep -rnaE "$@" .
  [ "$?" -le 1 ] || { echo "SEARCH FAILED"; return 2; }
}

# Names every file of the current folder a text search cannot read: one with
# a zero byte, or one that is not UTF-8. Such a file cannot be called clean.
not_plain_text() {
  local file
  find . -type f | while IFS= read -r file; do
    if ! tr -d '\0' < "$file" | cmp -s - "$file" || ! iconv -f UTF-8 -t UTF-8 "$file" >/dev/null 2>&1; then
      echo "$file:not plain text"
    fi
  done
}

# Names every path of the current folder whose own name holds a real mail address.
mail_in_names() {
  local path
  find . -mindepth 1 | while IFS= read -r path; do
    if printf '%s\n' "$path" | grep -oE -e "$MAIL" | grep -qviE -e "$PLACEHOLDER_MAIL"; then
      echo "$path:name"
    fi
  done
}

# Prints file:line for every hit in the folder $1; fails when there is one.
scan() {
  local hits
  if printf '%s\n' "$message" | grep -qiE -e "$private" -e "$KEYS" -e "$MAIL"; then
    die "the commit message holds private or key-like text. Nothing was copied."
  fi
  hits="$(cd "$1" && {
    search -i -e "$private"
    search -e "$KEYS"
    search -o -e "$MAIL" | grep -viE -e "$PLACEHOLDER_MAIL"
    find . -mindepth 1 | grep -iE -e "$private" -e "$KEYS" | sed 's|$|:name|'
    mail_in_names
    find . -type l | sed 's|$|:link, and links are not published|'
    not_plain_text
  } | cut -d: -f1,2 | sed 's|^\./||' | sort -u)"
  case "$hits" in *'SEARCH FAILED'*) die "the search of the copy broke (is a pattern in deploy/private_strings.local a valid extended regular expression?). Nothing was copied." ;; esac
  [ -z "$hits" ] && return 0
  echo "publish: private or key-like text in the copy, at file:line" >&2
  echo "$hits" >&2
  return 1
}

# Puts the public checkout back to its last commit and removes everything else
# in it: check_public saw it hold nothing of its own, so the rest is this run's.
restore_public() {
  if git -C "$public" rev-parse -q --verify HEAD >/dev/null; then
    git -C "$public" reset -q --hard || return 1
  else
    git -C "$public" rm -rqf --cached --ignore-unmatch . >/dev/null || return 1
  fi
  git -C "$public" clean -qfdx
}

# Ends the run after commit_copy began changing the public checkout ($1 says what failed).
copy_failed() {
  restore_public || die "$1 Putting it back failed too: run git -C \"$public\" reset --hard and git -C \"$public\" clean -fdx there."
  die "$1 The public checkout was put back as it was. Check the disk and its permissions, then run again."
}

# Replaces the tracked files of the public checkout with the folder $1 and commits.
commit_copy() {
  git -C "$public" rm -rqf --ignore-unmatch . >/dev/null || copy_failed "could not clear the old files in $public."
  cp -a "$1/." "$public/" || copy_failed "could not copy into $public."
  git -C "$public" add -A || copy_failed "git add failed in $public."
  if git -C "$public" diff --cached --quiet; then
    echo "nothing new: the public checkout already holds this tree."
    return 0
  fi
  git -C "$public" commit -q -m "${message:-Update}" || die "the commit failed in $public."
  echo "committed in $public: $(git -C "$public" log -1 --format='%h %s')"
}

check_source
check_public
check_identity
staging="$(mktemp -d)"
trap 'rm -rf "$staging"' EXIT
git -C "$root" archive HEAD | tar -x -C "$staging" || die "could not export the committed tree. Nothing was copied."
scan "$staging" || die "nothing was copied. Take that text out of the tree, commit, and run again."
commit_copy "$staging"
if [ "$push" = yes ]; then
  git -C "$public" push || die "the push failed. The commit is in $public; push it from there."
  echo "pushed."
else
  echo "not pushed. To publish: run again with --push, or: git -C \"$public\" push"
fi
