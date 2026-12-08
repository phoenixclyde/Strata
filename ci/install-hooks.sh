#!/bin/bash
# install the gates as git hooks: code cannot be committed or pushed unless
# the static gate and the round gate both pass.
#
# W1046: this used to assume `.git` is a directory. In a linked worktree
# (`pr/k10` is one, of the `strata-fork` repo) `.git` is a 64-byte FILE, so
# `install ... .git/hooks/pre-commit` died with "Not a directory" -- and because
# it runs with `set -e`, the failure looked like "the hooks were never installed".
# Hooks are shared across worktrees, so they belong in the COMMON dir.
#
# W1324: that history left TWO destinations -- a copy in the common hooks dir and a
# tracked copy in .githooks/ -- and only the tracked one runs once hooksPath is set.
# On 2026-12-08 this clone had hooksPath UNSET (git used .git/hooks/, which held no
# pre-push) and a .githooks/pre-push two hours older than ci/hooks/pre-push, so the
# "only hard gate" was not running.  One source (ci/hooks/), one destination
# (.githooks/), and ci/round_gate.py --status fails if the two ever differ again.
set -e
common=$(git rev-parse --git-common-dir)
[ -d "$common" ] || { echo "not a git repo: $common" >&2; exit 1; }
mkdir -p .githooks
install -m 755 ci/hooks/pre-commit .githooks/pre-commit
install -m 755 ci/hooks/pre-push   .githooks/pre-push
echo "installed .githooks/{pre-commit,pre-push} from ci/hooks/"

# W1074 (G3b): hooks live in-repo at .githooks/ (versioned, auditable).
git config core.hooksPath .githooks
echo "hooksPath=$(git config --get core.hooksPath) (hooks are tracked; git runs these)"
