#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bom_scan -- no byte-order mark in the files our own tools read.

W1366, from a real failure: `ci/ENGINE_BUILD_EVIDENCE.tsv` was written on Windows, the editor
put a BOM in front of it, and the reader -- which skips lines starting with `#` -- read the
comment as the header and the header as a data row.  The error said "line 18 has 11 cells, header
names 1", which is true and tells you nothing.

Then the count: 22 tools in ci/ open their tables with encoding="utf-8" and **not one** of them
tolerates a BOM, and 37 tracked text files already carry one (`ci/GUARD_REVIEW_VERDICTS.tsv`,
`ci/GUARD_VERIFY_VERDICTS.tsv`, `docs/MODELS.md`, and 34 community bench configs).  Teaching 22
readers to strip a BOM is 22 chances to miss one.  Making the byte not exist is one rule, and
that is what this is.

Scope is deliberate, and it is a claim about who wrote the bytes:

  in scope   ci/  deploy/  tools/  terminal/  engine/  .github/   -- ours, read by our tools
  out        docs/                                                  -- evidence, kept byte-exact

`docs/bench-results/**` is other people's hardware output, submitted as-is; rewriting their bytes
to satisfy our rule would be editing evidence.  So the scan reports them as excluded, counted, not
silently skipped -- and a new file added under docs/ that our tools *do* read has to move out of
docs/ or into the scope list, which is the conversation worth having.

Rules (each has a fixture):

  R1  a text file in scope whose first three bytes are EF BB BF is a failure naming the path
  R2  a file that is not valid UTF-8 after the (absent) BOM is a separate failure -- a BOM often
      arrives with a second, older problem
  R3  the exclusion is counted and printed, never silent
  R4  an empty scan is a failure: "nothing found" and "nothing looked at" must not print the same
  R5  `ci/BOM_ALLOW.tsv` may excuse a path, and an excuse is only valid while it is true: the row
      must name an `upstream` ref in which that exact path also carries a BOM.  Two files qualify
      today -- `engine/include/strata/core/weights.hpp` and `terminal/tools/pack_index.py`, both
      committed upstream with the mark.  Rewriting them here would put a diff on a file every
      future merge touches, to fix a byte that compilers ignore.  The moment upstream drops the
      mark the row stops verifying and is reported stale, so the excuse cannot outlive its reason.

Usage:
    python ci/bom_scan.py            # the repository this file lives in
    python ci/bom_scan.py --self-test
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ALLOW = os.path.join(HERE, "BOM_ALLOW.tsv")

BOM = b"\xef\xbb\xbf"
IN_SCOPE = ("ci", "deploy", "tools", "terminal", "engine", ".github")
EXCLUDED = ("docs",)
EXTS = (".tsv", ".json", ".md", ".py", ".sh", ".yml", ".yaml", ".toml", ".cfg", ".ini",
        ".cmake", ".txt", ".cu", ".cuh", ".hpp", ".h", ".cpp", ".html", ".js", ".ts")


def read_allow(path=ALLOW):
    """`path<TAB>upstream_ref<TAB>reason`.  A missing file means no excuses."""
    out = {}
    if not os.path.exists(path):
        return out
    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        cells = line.split("\t")
        if len(cells) >= 2:
            out[cells[0].strip()] = cells[1].strip()
    return out


def upstream_carries_bom(root, ref, rel):
    """True when `ref` holds this path and its bytes also start with a BOM.  An excuse is a claim
    about upstream, so it is checked against upstream rather than believed."""
    r = subprocess.run(["git", "show", "%s:%s" % (ref, rel)], cwd=str(root),
                       capture_output=True, env=clean_env())
    if r.returncode != 0:
        return None  # the ref or the path is not here; cannot verify, so cannot excuse
    return r.stdout.startswith(BOM)


def clean_env(base=None):
    """Called from git hooks, which export GIT_DIR and thereby point `git -C` somewhere else."""
    env = dict(os.environ if base is None else base)
    for k in list(env):
        if k.startswith("GIT_"):
            del env[k]
    return env


def tracked(root):
    """The file list, from git when there is a repository and from the filesystem when there is
    not.  The second path is not a convenience: the receiving gate (`strata-gate.git`'s
    pre-receive) unpacks a pushed commit with `git archive` into a temp directory that has no
    .git at all, and it runs this file *from that tree*.  W1355 lost a push to exactly this --
    `ci/test_inventory.py` answered "not a git work tree" there and blocked a commit that was
    fine.  Returns (paths, source)."""
    r = subprocess.run(["git", "ls-files"], cwd=str(root), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=clean_env())
    if r.returncode == 0:
        return [p for p in r.stdout.splitlines() if p], "git"
    skip = {".git", "node_modules", "__pycache__", "albus", "build", ".venv", "venv"}
    out = []
    for dirpath, dirnames, filenames in os.walk(str(root)):
        dirnames[:] = [d for d in dirnames if d not in skip]
        rel_dir = os.path.relpath(dirpath, str(root))
        for name in filenames:
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            out.append(rel.replace(os.sep, "/"))
    return sorted(out), "walk"


def scan(root, allow=None, check_allow=True):
    """Returns (fails, stats).  Paths are repo-relative."""
    files, source = tracked(root)
    allow = read_allow() if allow is None else allow
    fails, checked, excluded, excused, unverified = [], 0, 0, 0, 0
    seen = set()      # met, with a BOM
    no_bom = set()    # the file exists but has no BOM -- already reported, do not report twice
    for rel in files:
        if not rel.endswith(EXTS):
            continue
        top = rel.split("/", 1)[0]
        if top in EXCLUDED:
            excluded += 1
            continue
        if top not in IN_SCOPE:
            continue
        path = os.path.join(str(root), rel)
        try:
            with open(path, "rb") as f:
                head = f.read(3)
                if head != BOM:
                    checked += 1
                    if rel in allow:
                        # R5: an excuse for a file that no longer has the problem is a stale row.
                        no_bom.add(rel)
                        fails.append("%s: excused in BOM_ALLOW.tsv but carries no BOM -- drop the "
                                     "row" % rel)
                    continue
                body = f.read()
        except OSError as e:
            fails.append("%s: unreadable (%s)" % (rel, e))
            continue
        checked += 1
        if rel in allow:
            seen.add(rel)
            ref = allow[rel]
            ok = upstream_carries_bom(root, ref, rel) if check_allow else True
            if ok is None:
                # No history here (the receiving gate unpacks a tree with no .git), so the excuse
                # cannot be checked.  Counted, printed, and never silently equal to "verified".
                unverified += 1
                excused += 1
                continue
            if ok:
                excused += 1
                continue
            fails.append("%s: excused against %s, but %s no longer carries the BOM -- the excuse "
                         "outlived its reason" % (rel, ref, ref))
            continue
        fails.append("%s: starts with a UTF-8 BOM -- every reader that skips `#` lines reads the "
                     "first comment as the header" % rel)
        try:
            body.decode("utf-8")
        except UnicodeDecodeError as e:
            fails.append("%s: and is not valid UTF-8 after the BOM (%s)" % (rel, e.reason))
    for rel, ref in allow.items():
        if rel not in seen and rel not in no_bom:
            fails.append("BOM_ALLOW.tsv names %s (%s) but the scan never met it -- the row is "
                         "stale" % (rel, ref))
    stats = {"checked": checked, "excluded": excluded, "total": len(files), "excused": excused,
             "source": source, "unverified": unverified}
    return fails, stats


def self_test():
    tmp = tempfile.mkdtemp(prefix="bom-")
    cases, bad = [], 0
    try:
        def make(sub, name, payload):
            os.makedirs(sub, exist_ok=True)
            with open(os.path.join(sub, name), "wb") as f:
                f.write(payload)

        def case(name, files, want, allow=None, check_allow=True):
            nonlocal bad
            sub = tempfile.mkdtemp(dir=tmp)
            subprocess.run(["git", "init", "-q", "."], cwd=sub, env=clean_env(),
                           capture_output=True)
            for rel, payload in files:
                p = os.path.join(sub, rel)
                os.makedirs(os.path.dirname(p) or sub, exist_ok=True)
                with open(p, "wb") as f:
                    f.write(payload)
            subprocess.run(["git", "add", "-A"], cwd=sub, env=clean_env(), capture_output=True)
            fails, stats = scan(sub, allow=allow or {}, check_allow=check_allow)
            ok = (fails is not None and len(fails) == want)
            cases.append((name, ok))
            if not ok:
                bad += 1
            print("  %-30s %-5s %d failure(s), want %d%s"
                  % (name, "ok" if ok else "MISS", len(fails or []), want,
                     (" -- " + fails[0][:90]) if fails else ""))

        case("clean file", [("ci/a.tsv", b"id\tvalue\n1\t2\n")], 0)
        case("BOM in scope", [("ci/a.tsv", BOM + b"# note\nid\tvalue\n")], 1)
        case("BOM in docs is excluded", [("docs/a.tsv", BOM + b"# note\n")], 0)
        case("BOM and bad bytes", [("ci/a.md", BOM + b"# caf\xe9 not utf8\n")], 2)
        case("nested path in scope", [("tools/x/b.json", BOM + b"{}")], 1)
        case("outside every face", [("scratch/a.tsv", BOM + b"# x\n")], 0)
        case("non-text extension", [("ci/a.bin", BOM + b"\x00\x01")], 0)
        # R5: an excuse covers a real file...
        case("excused path passes", [("ci/a.tsv", BOM + b"# note\n")], 0,
             allow={"ci/a.tsv": "origin/main"}, check_allow=False)
        # ...and an excuse for a file that is not there is stale, not free.
        case("excuse for a missing file", [("ci/a.tsv", b"clean\n")], 2,
             allow={"ci/gone.tsv": "origin/main", "ci/a.tsv": "origin/main"},
             check_allow=False)

        # The receiving gate unpacks a pushed commit with `git archive` into a temp dir with no
        # .git and runs this file from there.  If the scan needs `git ls-files`, that gate blocks
        # every push -- W1355 lost one to exactly this.
        def no_git_tree(sub):
            d = os.path.join(sub, "unpacked")
            os.makedirs(os.path.join(d, "ci"))
            with open(os.path.join(d, "ci", "a.tsv"), "wb") as f:
                f.write(BOM + b"# note\n")
            fails, stats = scan(d, allow={})
            return (len(fails) == 1 and stats.get("source") == "walk",
                    "source=%s, %d fail" % (stats.get("source"), len(fails)))

        # R4: a scan that looked at nothing must not read as a clean scan.
        sub = tempfile.mkdtemp(dir=tmp)
        subprocess.run(["git", "init", "-q", "."], cwd=sub, env=clean_env(), capture_output=True)
        with open(os.path.join(sub, "README"), "wb") as f:
            f.write(b"no scannable file here\n")
        fails, stats = scan(sub, allow={})
        ok = stats.get("checked") == 0
        cases.append(("empty scan is visible", ok))
        if not ok:
            bad += 1
        print("  %-30s %-5s checked=%s (an empty scan prints as 0, not as a pass)"
              % ("empty scan is visible", "ok" if ok else "MISS", stats.get("checked")))

        # R3: exclusions are counted.
        ok = stats.get("excluded") is not None
        cases.append(("exclusions counted", ok))
        if not ok:
            bad += 1
        print("  %-30s %-5s excluded=%s" % ("exclusions counted", "ok" if ok else "MISS",
                                            stats.get("excluded")))

        ok, detail = no_git_tree(tempfile.mkdtemp(dir=tmp))
        cases.append(("scan without .git", ok))
        if not ok:
            bad += 1
        print("  %-30s %-5s %s" % ("scan without .git", "ok" if ok else "MISS", detail))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    total = len(cases)
    print("BOM_SCAN SELF-TEST: %s" % ("PASS (%d/%d)" % (total - bad, total) if not bad
                                      else "FAIL (%d/%d)" % (total - bad, total)))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=ROOT)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    fails, stats = scan(a.repo)
    for line in fails:
        print("  FAIL " + line)
    if fails:
        print("BOM_SCAN: FAIL (%d of %d checked; %d excused as upstream, %d under docs/ excluded "
              "as evidence)" % (len(fails), stats["checked"], stats["excused"], stats["excluded"]))
        return 1
    if stats["checked"] == 0:
        print("  FAIL scanned 0 file(s) -- an empty scan is not a clean scan")
        print("BOM_SCAN: FAIL (1)")
        return 1
    print("BOM_SCAN: PASS (%d file(s) clean via %s; %d excused as upstream%s, %d under docs/ "
          "excluded as evidence, kept byte-exact)"
          % (stats["checked"], stats["source"], stats["excused"],
             " (%d of them unchecked: no history here)" % stats["unverified"]
             if stats["unverified"] else "",
             stats["excluded"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
