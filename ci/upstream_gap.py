#!/usr/bin/env python3
"""upstream_gap -- how far this fork actually is from upstream, in one number that a report can quote.

Every four-section report has said "落后 0 / 领先 899" and every one of those was measured against the
*v0.2.29 tag* -- the fork's own base.  Measured against upstream's tip (7db50583b, 2026-12-09) the same
tree is **156 commits behind**, and 20 of the files upstream changed are files this fork also changed.
Two true sentences, and only one of them was ever printed; the reader takes "落后 0" to mean "up to date".

This tool prints both, and the overlap, so the number in the report cannot pick the flattering one:

  python3 ci/upstream_gap.py [--upstream upstream/main] [--base v0.2.29] [--self-test]

It never fetches: a stale ref is reported as stale (age of the ref's tip in days), because a fetch that
silently fails is how the last stale ref went unnoticed for four days.
"""
import argparse
import datetime
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))


def git(*args):
    return subprocess.run(["git"] + list(args), cwd=ROOT, capture_output=True, text=True)


def counts(a, b):
    r = git("rev-list", "--left-right", "--count", "%s...%s" % (a, b))
    if r.returncode != 0:
        return None
    p = r.stdout.split()
    return int(p[0]), int(p[1])          # (left-only, right-only)


def set_root(path):
    global ROOT
    ROOT = os.path.abspath(path)


def gap(upstream, base):
    out = {}
    have = git("rev-parse", "--verify", "--quiet", upstream).returncode == 0
    out["ref_exists"] = have
    if not have:
        return out
    out["ahead_of_upstream"], out["behind_upstream"] = counts("HEAD", upstream)
    out["base_to_upstream"] = counts(base, upstream)[1] if counts(base, upstream) else None
    tip = git("log", "-1", "--format=%h\x1f%ad\x1f%s", "--date=short", upstream).stdout.strip()
    if tip:
        h, d, s = tip.split("\x1f", 2)
        out["upstream_tip"] = (h, d, s)
        try:
            age = (datetime.date.today() - datetime.date.fromisoformat(d)).days
        except ValueError:
            age = None
        out["ref_age_days"] = age
    a = git("diff", "--name-only", "%s..%s" % (base, upstream)).stdout.splitlines()
    b = git("diff", "--name-only", "%s..HEAD" % base).stdout.splitlines()
    out["upstream_files"] = len(a)
    out["our_files"] = len(b)
    out["shared"] = sorted(set(a) & set(b))
    return out


def self_test():
    """The arithmetic is the point, so it is tested on a synthetic repo with a known answer."""
    import tempfile
    ok = []

    def case(n, c, d=""):
        ok.append((n, bool(c), d))

    with tempfile.TemporaryDirectory() as tmp:
        def run(*a):
            return subprocess.run(["git"] + list(a), cwd=tmp, capture_output=True, text=True)

        run("init", "-q", "-b", "main")
        run("config", "user.email", "a@b.c")
        run("config", "user.name", "t")
        open(os.path.join(tmp, "shared.txt"), "w").write("1\n")
        open(os.path.join(tmp, "ours.txt"), "w").write("1\n")
        run("add", "-A")
        run("commit", "-qm", "base")
        run("tag", "v0.2.29")
        run("checkout", "-qb", "fork")
        open(os.path.join(tmp, "shared.txt"), "w").write("1.5\n")   # the same file upstream will touch
        run("commit", "-qam", "our change")
        open(os.path.join(tmp, "ours.txt"), "w").write("2\n")
        run("commit", "-qam", "our second change")
        run("checkout", "-q", "main")
        open(os.path.join(tmp, "shared.txt"), "w").write("2\n")
        open(os.path.join(tmp, "theirs.txt"), "w").write("1\n")
        run("add", "-A")
        run("commit", "-qm", "upstream change")
        run("checkout", "-q", "fork")

        g = gap_here(tmp, "main", "v0.2.29")
        case("ahead/behind are counted against the upstream tip", g.get("behind_upstream") == 1
             and g.get("ahead_of_upstream") == 2, str(g.get("behind_upstream")) + "/" + str(g.get("ahead_of_upstream")))
        case("the base tag distance is separate from the tip distance",
             g.get("base_to_upstream") == 1, str(g.get("base_to_upstream")))
        case("the overlap names the file both sides changed",
             g.get("shared") == ["shared.txt"], str(g.get("shared")))
        case("a missing ref is reported, not counted as zero", not gap_here(tmp, "nope", "v0.2.29")["ref_exists"])

    bad = [n for n, c, _ in ok if not c]
    for n, c, d in ok:
        print("  %s %s%s" % ("PASS" if c else "FAIL", n, "" if c else "  <- " + d[:200]))
    print("self-test: %d/%d" % (len(ok) - len(bad), len(ok)))
    return 0 if not bad else 1


def gap_here(root, upstream, base):
    global ROOT
    saved, ROOT = ROOT, root
    try:
        return gap(upstream, base)
    finally:
        ROOT = saved


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", help="the checkout to read (default: the repo this file is in)")
    ap.add_argument("--upstream", default="upstream/main")
    ap.add_argument("--base", default="v0.2.29")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.root:
        set_root(a.root)
    g = gap(a.upstream, a.base)
    if not g["ref_exists"]:
        print("SKIP: no %s ref here -- run this where upstream is fetched" % a.upstream)
        return 0
    h, d, s = g["upstream_tip"]
    print("upstream tip %s (%s, %s d ago): %s" % (h, d, g["ref_age_days"], s[:70]))
    print("HEAD vs upstream: ahead %d / behind %d" % (g["ahead_of_upstream"], g["behind_upstream"]))
    print("base %s -> upstream: %s commits" % (a.base, g["base_to_upstream"]))
    print("files: upstream %d, ours %d, both %d" % (g["upstream_files"], g["our_files"], len(g["shared"])))
    for f in g["shared"][:15]:
        print("  both: " + f)
    if g.get("base_to_upstream") == 0:
        print("  WARN the upstream ref IS our base tag (%s) -- it has never been fetched; any 'behind 0' "
              "read from this ref is a statement about the ref, not about upstream" % a.base)
    if g["ref_age_days"] and g["ref_age_days"] > 2:
        print("  WARN the upstream ref is %d days old -- fetch it before quoting this number"
              % g["ref_age_days"])
    print("UPSTREAM_GAP: behind=%d shared=%d ref_age=%sd"
          % (g["behind_upstream"], len(g["shared"]), g["ref_age_days"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
