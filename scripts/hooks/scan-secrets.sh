#!/usr/bin/env bash
# Stops a commit or a push that carries an API key, token or private key.
# The repository is public: CI's gitleaks job only sees a key after it is on
# GitHub, where it must be treated as leaked. This runs before that, on the
# machine that made the commit. Turn it on once per clone with `make hooks`
# (scripts/agents/new-worktree.sh does it for you); install.sh has the details.
#
#   pre-commit  scans what is staged
#   pre-push    scans the commits about to be pushed (git passes the remote's name)
#
# Keys belong in the GNOME keyring ("Cachivache keys" app), never in a file.
# A false positive: add its fingerprint (printed below) to .gitleaksignore in
# the same commit and say why in the PR. Do not skip the hook with --no-verify.
set -uo pipefail

mode=${1:-pre-commit}
remote=${2:-} # pre-push only: the name of the remote being pushed to
root=$(git rev-parse --show-toplevel) || exit 1
cd "$root" || exit 1

# The pinned binary from scripts/ci/tools.sh: this worktree's, else the main
# checkout's (worktrees share it), else one on PATH.
main_root=$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")
gitleaks=
for candidate in "$root/.tools/bin/gitleaks" "$main_root/.tools/bin/gitleaks" "$(command -v gitleaks || true)"; do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then
    gitleaks=$candidate
    break
  fi
done
if [ -z "$gitleaks" ]; then
  echo "secret scan: gitleaks is not installed. Run 'make tools' once, then try again." >&2
  exit 1
fi

fail() {
  echo >&2
  echo "secret scan: BLOCKED. Something above looks like a key, token or private key." >&2
  echo "Take it out (keys live in the GNOME keyring) and try again. If it already" >&2
  echo "left this machine, it is leaked: tell Sergio which provider key to replace." >&2
  exit 1
}

case "$mode" in
  pre-commit)
    "$gitleaks" git --pre-commit --staged --no-banner --log-level warn --redact --exit-code 1 . || fail
    ;;
  pre-push)
    # stdin: <local ref> <local sha> <remote ref> <remote sha>, one line per ref.
    zero=0000000000000000000000000000000000000000
    while read -r _ local_sha _ remote_sha; do
      [ "$local_sha" = "$zero" ] && continue # a branch delete
      if [ "$remote_sha" = "$zero" ] || ! git cat-file -e "$remote_sha^{commit}" 2>/dev/null; then
        # New branch: scan what the remote being pushed to does not have yet.
        # Only that remote counts: a commit on some other remote (a private
        # backup) has never been public. Pushed by URL, nothing is known: scan all.
        if [ -n "$remote" ] && git config --get "remote.$remote.url" >/dev/null 2>&1; then
          range="$local_sha --not --remotes=$remote"
        else
          range="$local_sha"
        fi
      else
        range="$remote_sha..$local_sha"
      fi
      "$gitleaks" git --log-opts="$range" --no-banner --log-level warn --redact --exit-code 1 . || fail
    done
    ;;
  *)
    echo "usage: $0 pre-commit|pre-push" >&2
    exit 2
    ;;
esac
