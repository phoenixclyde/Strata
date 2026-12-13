#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prove that a verification step did not change the thing it verified (W1362 / P1600).

Why this exists
---------------
On 2026-12-13 a *check* wrote into the repository it was checking.  A git hook runs with
GIT_DIR / GIT_WORK_TREE / GIT_INDEX_FILE exported, every child inherits them, and a fixture
that does `git init` in a temp dir or `git -C <tmp> add` therefore targets the real repository.
That afternoon it cost: four commits ("base", "next", "m", "m"), phantom blobs, two tracked
files deleted out of the working tree, a stray branch `fork`, a moved real tag, and -- the part
nobody noticed for a while -- `user.name`/`user.email` left at the fixture's values (`t <a@b.c>`),
so every later commit in this repository was authored by the fixture.

Dropping those variables (round_gate.clean_env) fixes the mechanism.  This tool is the proof:
it takes a content snapshot of the repository, runs a command, takes the snapshot again, and
fails if anything moved.  A gate that cannot demonstrate this is a gate that may be editing
what it approves.

What a snapshot covers (each one is a place a fixture has actually landed):
  head       the commit HEAD resolves to
  refs       every ref and its object id, plus .git/packed-refs
  branches   the branch list (a fixture once did `checkout -b fork`)
  tags       the tag list and what each tag points at (a fixture once moved a real tag)
  index      `git ls-files -s` -- staged content, not mtimes
  worktree   `git status --porcelain -uall` -- tracked edits, deletions and new files
  config     `git config --local --list` -- the fixture left user.name/user.email behind
  objects    loose and packed object counts -- phantom blobs
  gitdir     every file under .git except objects/ -- by content hash

Usage
-----
  python ci/hook_isolation.py -- python ci/round_gate.py --self-test
  python ci/hook_isolation.py --self-test

`--` separates our options from the command to watch.  The command's own exit code is reported
but does not decide ours: this tool answers one question -- did the repository change? -- and it
returns 0 only when the answer is no.
"""
import argparse
import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX", "GIT_NAMESPACE")


def clean_env(base=None):
    env = dict(os.environ if base is None else base)
    for k in GIT_ENV_DROP:
        env.pop(k, None)
    return env


def _h(data):
    if isinstance(data, str):
        data = data.encode("utf-8", "replace")
    return hashlib.sha256(data).hexdigest()[:16]


def _git(root, *args):
    r = subprocess.run(["git", "-C", str(root)] + list(args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=clean_env())
    return r.returncode, r.stdout


def snapshot(root):
    """A content snapshot.  Nothing here reads a timestamp on purpose: mtimes move on every
    `git status` and would drown the signal we are after."""
    root = pathlib.Path(root).resolve()
    snap = {}
    for key, args in (("head", ("rev-parse", "HEAD")),
                      ("refs", ("for-each-ref", "--format=%(refname) %(objectname)")),
                      ("branches", ("branch", "--list", "--format=%(refname) %(objectname)")),
                      ("tags", ("tag", "-l", "--format=%(refname) %(objectname)")),
                      ("index", ("ls-files", "-s")),
                      ("worktree", ("status", "--porcelain", "--untracked-files=all")),
                      ("config", ("config", "--local", "--list")),
                      ("objects", ("count-objects", "-v")),
                      ("reflog", ("reflog", "--all", "--format=%H %gD %gs"))):
        rc, out = _git(root, *args)
        snap[key] = out if rc == 0 else "<git %s failed rc=%d>" % (args[0], rc)
        if key == "head":
            snap[key] = snap[key].strip()
        else:
            snap[key] = _h("\n".join(sorted(snap[key].splitlines())))
    gitdir = root / ".git"
    if gitdir.is_dir():
        rows = []
        for dirpath, dirnames, filenames in os.walk(gitdir):
            dirnames[:] = sorted(d for d in dirnames if d != "objects")
            for name in sorted(filenames):
                p = pathlib.Path(dirpath) / name
                try:
                    rel = p.relative_to(gitdir).as_posix()
                    rows.append("%s %d %s" % (rel, p.stat().st_size,
                                              _h(p.read_bytes())))
                except OSError as exc:                      # a file that vanished mid-walk
                    rows.append("%s <unreadable %s>" % (p.name, type(exc).__name__))
        snap["gitdir"] = _h("\n".join(rows))
    else:
        snap["gitdir"] = "<no .git>"
    return snap


def compare(before, after):
    diffs = []
    for k in before:
        if before[k] != after.get(k):
            diffs.append((k, before[k], after.get(k, "<missing>")))
    return diffs


def watch(root, argv, quiet=False, full=False):
    root = pathlib.Path(root).resolve()
    before = snapshot(root)
    r = subprocess.run(list(argv), capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=clean_env(), cwd=str(root))
    after = snapshot(root)
    diffs = compare(before, after)
    if full:
        sys.stdout.write(r.stdout)
        sys.stdout.write(r.stderr)
    if diffs:
        print("HOOK_ISOLATION: FAIL (%d surface(s) changed while the command ran)" % len(diffs))
        for k, b, a in diffs:
            print("  - %-8s %s -> %s" % (k, b, a))
        print("  command: %s" % " ".join(argv))
        print("  command rc=%d (not used as a verdict)" % r.returncode)
        if not quiet:
            tail = (r.stdout + r.stderr).strip().splitlines()[-6:]
            for line in tail:
                print("  | " + line)
        return 1
    print("HOOK_ISOLATION: PASS (10 surfaces unchanged: head refs branches tags index worktree "
          "config objects reflog gitdir)")
    print("  command rc=%d (%d line(s) of output)" % (r.returncode, len(r.stdout.splitlines())))
    last = (r.stdout.strip().splitlines() or [""])[-1]
    if last:
        print("  command said: " + last[:220])
    return 0


# --------------------------------------------------------------------------- self-test

def _mk(script_lines, tmp, name="s.py"):
    p = pathlib.Path(tmp) / name
    p.write_text("\n".join(script_lines) + "\n", encoding="utf-8")
    return str(p)


def self_test():
    """Five cases.  Each one is a shape of interference that has actually happened here, or its
    innocent twin -- a self-test that only proves PASS is a self-test that cannot fail."""
    cases = []
    tmp = tempfile.mkdtemp(prefix="hookiso-")
    repo = pathlib.Path(tmp) / "repo"
    repo.mkdir()
    env = clean_env()
    for cmd in (["git", "init", "-q", str(repo)],
                ["git", "-C", str(repo), "config", "user.name", "fixture"],
                ["git", "-C", str(repo), "config", "user.email", "f@x"],
                ["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "seed"]):
        subprocess.run(cmd, capture_output=True, env=env)

    def case(name, lines, expect_clean):
        p = _mk(lines, tmp)
        rc = watch(str(repo), [sys.executable, p], quiet=True)
        ok = (rc == 0) if expect_clean else (rc != 0)
        cases.append((name, ok, rc))
        return ok

    case("reads only", ["import os",
                        "print(len(os.listdir('.')))"], True)
    case("commits into the repository", ["import subprocess",
                                         "subprocess.run(['git','commit','-q','--allow-empty','-m','m'])"], False)
    case("creates a branch", ["import subprocess",
                              "subprocess.run(['git','branch','sneak'])"], False)
    case("writes config", ["import subprocess",
                           "subprocess.run(['git','config','user.name','t'])"], False)
    case("writes a tracked file", ["open('tracked.txt','w').write('x')"], False)

    # --self-test must also survive a repository whose .git is a worktree pointer file
    wt = pathlib.Path(tmp) / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(wt)],
                   capture_output=True, env=env)
    if wt.is_dir():
        base = snapshot(wt)
        again = snapshot(wt)
        cases.append(("worktree pointer file is stable", base == again, 0))

    shutil.rmtree(tmp, ignore_errors=True)
    bad = [c for c in cases if not c[1]]
    if bad:
        print("HOOK_ISOLATION SELF-TEST: FAIL (%d/%d)" % (len(bad), len(cases)))
        for name, ok, rc in cases:
            print("  %-32s %s rc=%d" % (name, "ok" if ok else "WRONG", rc))
        return 1
    print("HOOK_ISOLATION SELF-TEST: PASS (%d/%d)" % (len(cases), len(cases)))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(pathlib.Path(__file__).resolve().parent.parent))
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--full", action="store_true", help="also relay the watched command's output")
    ap.add_argument("cmd", nargs=argparse.REMAINDER,
                    help="after `--`: the command to watch")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    cmd = [c for c in a.cmd if c != "--"]
    if not cmd:
        print("usage: hook_isolation.py [--root DIR] -- <command...>", file=sys.stderr)
        return 2
    return watch(a.root, cmd, quiet=a.quiet, full=a.full)


if __name__ == "__main__":
    sys.exit(main())
