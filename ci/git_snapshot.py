#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Export the three git facts the deploy host cannot read for itself (W1342/P1548).

The ledger lives on 166 (`deploy/PROGRESS.tsv`), the source checkout lives on the Windows box.
`ci/ledger_check.py` needs three things from git -- the commit subjects (C1), the tag list with
the sha each tag points at (C2), and the tree (C4) -- and 166 has none of them.  This writes them
as plain files next to the ledger:

  gitlog.txt          git log --format=%s
  tags_from_git.tsv   tag<TAB>sha of tag^{commit}   (git tag -l 'mi50-*')
  tree.txt            git ls-tree -r --name-only HEAD

Then, on 166:
  python3 ci/ledger_check.py --ledger deploy/PROGRESS.tsv ... \\
      --git-log deploy/gitlog.txt --tags-from-git deploy/tags_from_git.tsv --tree-list deploy/tree.txt

Usage: python ci/git_snapshot.py [--out DIR] [--repo DIR] [--tag-glob 'mi50-*']
"""
import argparse
import os
import pathlib
import subprocess
import sys


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo)] + list(args),
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise SystemExit("git %s failed: %s" % (" ".join(args), r.stderr.strip()[:300]))
    return r.stdout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=str(pathlib.Path(__file__).resolve().parent.parent))
    ap.add_argument("--out", default=None, help="directory to write into (default: the repo's deploy/)")
    ap.add_argument("--tag-glob", default="mi50-*")
    a = ap.parse_args()
    repo = pathlib.Path(a.repo).resolve()
    out = pathlib.Path(a.out) if a.out else repo / "deploy"
    out.mkdir(parents=True, exist_ok=True)

    (out / "gitlog.txt").write_text(git(repo, "log", "--format=%s"), encoding="utf-8")
    tags = [t.strip() for t in git(repo, "tag", "-l", a.tag_glob).splitlines() if t.strip()]
    rows = []
    for t in tags:
        rows.append("%s\t%s" % (t, git(repo, "rev-parse", "%s^{commit}" % t).strip()))
    (out / "tags_from_git.tsv").write_text("\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
    (out / "tree.txt").write_text(git(repo, "ls-tree", "-r", "--name-only", "HEAD"), encoding="utf-8")

    # P1577/W1405: the same step applies the backup retention next to the ledger -- for every
    # *.bak* file keep the newest two copies, pack the rest into an archive (verified member by
    # member) and remove only those.  A snapshot with no old backups does nothing here.
    try:
        import backup_keep
        rep = backup_keep.prune_dir(str(out), keep=backup_keep.DEFAULT_KEEP)
        if rep["archived"]:
            print("GIT_SNAPSHOT: backup retention archived %d file(s) (%d bytes) -> %s"
                  % (rep["archived"], rep["bytes"], rep["archive"]))
    except Exception as exc:   # never fail the snapshot itself because of housekeeping
        print("GIT_SNAPSHOT: backup retention skipped: %s" % exc)

    print("GIT_SNAPSHOT: %d subjects, %d tags, %d paths -> %s"
          % (len((out / "gitlog.txt").read_text(encoding="utf-8").splitlines()), len(rows),
             len((out / "tree.txt").read_text(encoding="utf-8").splitlines()), out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
