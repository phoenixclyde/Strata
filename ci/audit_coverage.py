#!/usr/bin/env python3
"""audit_coverage -- the coverage table has to be checkable, or it is one more unverified claim.

"Did the audit cover the whole project?" was answered in prose three times and prose was wrong
every time (the third answer still missed the upstream axis entirely).  So the answer is now a
table, `ci/AUDIT_COVERAGE.tsv`, and this tool validates it instead of trusting it:

  R1 checker exists      every checker named in the row is a file in this repo (or a skill dir named)
  R2 checker is called   every covered row's checker is named somewhere that runs: a workflow, ci/*.sh,
                         ci/round_gate.py, or a workflow yml -- a checker nothing calls is not coverage
  R3 gap has an id       status none/partial must carry a P#### / W#### in `note`: an uncovered face is
                         allowed to exist, an unrecorded one is not
  R4 host is known       github / 166 / host / - ; a face whose host is "-" must be status none
  R5 no duplicate axis   one row per axis+surface

Usage: python3 ci/audit_coverage.py [--self-test]
"""
import argparse
import collections
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
TSV = os.path.join(HERE, "AUDIT_COVERAGE.tsv")
HOSTS = {"github", "166", "host", "-"}
ID = re.compile(r"\b[PW]\d{3,4}\b")


def rows(path):
    out = []
    for line in io.open(path, encoding="utf-8", errors="replace"):
        if not line.strip() or line.lstrip("\ufeff").startswith("#") or line.startswith("axis\t"):
            continue
        c = line.rstrip("\n").split("\t")
        while len(c) < 7:
            c.append("")
        out.append(dict(zip(("axis", "surface", "checker", "host", "status", "evidence", "note"), c)))
    return out


def caller_text():
    """Everything that could call a checker: workflows, ci scripts, round_gate."""
    blob = []
    for base in (".github/workflows", "ci"):
        d = os.path.join(ROOT, base)
        for name in os.listdir(d):
            p = os.path.join(d, name)
            if os.path.isfile(p) and not name.startswith("."):
                try:
                    blob.append(io.open(p, encoding="utf-8", errors="replace").read())
                except OSError:
                    pass
    return "\n".join(blob)


def check(rs, root=ROOT, callers=None):
    callers = caller_text() if callers is None else callers
    fails, warns = [], []
    seen = set()
    for r in rs:
        key = (r["axis"], r["surface"])
        if key in seen:
            fails.append("R5 %s/%s: duplicate row" % key)
        seen.add(key)
        if r["host"] not in HOSTS:
            fails.append("R4 %s: host %r not in %s" % (r["axis"], r["host"], "/".join(sorted(HOSTS))))
        if r["host"] == "-" and r["status"] != "none":
            fails.append("R4 %s: host '-' but status %r" % (r["axis"], r["status"]))
        if r["status"] not in ("covered", "partial", "none"):
            fails.append("R3 %s: status %r" % (r["axis"], r["status"]))
        if r["status"] in ("none", "partial") and not ID.search(r["note"] or ""):
            fails.append("R3 %s: %s with no P/W id in note" % (r["axis"], r["status"]))
        for c in (r["checker"] or "").split():
            if c in ("(无)", "-", "", "（无）", "（一次性脚本）"):
                continue
            if c.startswith("skills/"):
                continue          # a skill lives outside the repo; named so a reader can find it
            p = os.path.join(root, c)
            if not os.path.exists(p):
                fails.append("R1 %s: checker %s does not exist" % (r["axis"], c))
            elif r["status"] == "covered" and os.path.basename(c) not in callers and c not in callers:
                fails.append("R2 %s: %s is not named by any workflow or ci script -- nothing calls it"
                             % (r["axis"], c))
    return fails, warns


def self_test():
    import tempfile
    ok = []

    def case(n, c, d=""):
        ok.append((n, bool(c), d))

    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "ci"))
        io.open(os.path.join(tmp, "ci", "real.py"), "w").write("# checker\n")
        io.open(os.path.join(tmp, "ci", "round_gate.py"), "w").write("run('ci/real.py')\n")
        good = os.path.join(tmp, "g.tsv")
        with io.open(good, "w", encoding="utf-8", newline="") as f:
            f.write("axis\tsurface\tchecker\thost\tstatus\tevidence\tnote\n")
            f.write("A\ts\tci/real.py\t166\tcovered\tev\t-\n")
            f.write("B\ts\t(无)\t-\tnone\t-\tP1600 never measured\n")
        fails, _ = check(rows(good), root=tmp)
        case("a covered row with an existing, called checker passes", not fails, str(fails))

        bad = os.path.join(tmp, "b.tsv")
        with io.open(bad, "w", encoding="utf-8", newline="") as f:
            f.write("axis\tsurface\tchecker\thost\tstatus\tevidence\tnote\n")
            f.write("A\ts\tci/missing.py\t166\tcovered\tev\t-\n")      # R1
            f.write("B\ts\tci/real.py\t166\tcovered\tev\t-\n")          # R2 (round_gate does name it...)
            f.write("C\ts\t(无)\t-\tnone\tev\tno id here\n")             # R3
            f.write("D\ts\t(无)\tnonsense\tnone\tev\tP1601\n")           # R4
            f.write("A\ts\tci/real.py\t166\tcovered\tev\t-\n")           # R5
        fails, _ = check(rows(bad), root=tmp, callers="ci/real.py")
        txt = " | ".join(fails)
        case("a missing checker file fails", "R1 A" in txt, txt)
        case("an uncovered face with no id fails", "R3 C" in txt, txt)
        case("an unknown host fails", "R4 D" in txt, txt)
        case("a duplicate row fails", "R5 A" in txt, txt)

        uncalled = os.path.join(tmp, "u.tsv")
        with io.open(uncalled, "w", encoding="utf-8", newline="") as f:
            f.write("axis\tsurface\tchecker\thost\tstatus\tevidence\tnote\n")
            f.write("A\ts\tci/real.py\t166\tcovered\tev\t-\n")
        fails, _ = check(rows(uncalled), root=tmp, callers="nothing mentions it")
        case("a checker nothing calls is not coverage", any("R2" in f for f in fails), str(fails))

    bad = [n for n, c, _ in ok if not c]
    for n, c, d in ok:
        print("  %s %s%s" % ("PASS" if c else "FAIL", n, "" if c else "  <- " + d[:200]))
    print("self-test: %d/%d" % (len(ok) - len(bad), len(ok)))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tsv", default=TSV)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not os.path.exists(a.tsv):
        print("FAIL: no coverage table at %s" % a.tsv)
        return 2
    rs = rows(a.tsv)
    if not rs:
        print("FAIL: the coverage table has no rows -- an empty table is not coverage")
        return 2
    fails, _ = check(rs)
    cnt = collections.Counter(r["status"] for r in rs)
    print("faces: %d   covered %d   partial %d   none %d   (hosts: %s)"
          % (len(rs), cnt["covered"], cnt["partial"], cnt["none"],
             ", ".join("%s=%d" % (h, n) for h, n in collections.Counter(
                 r["host"] for r in rs).most_common())))
    gaps = [r for r in rs if r["status"] != "covered"]
    for r in gaps:
        print("  %-8s %-14s %-24s %s" % (r["status"], r["axis"], r["surface"][:24], r["note"][:70]))
    for f in fails:
        print("  FAIL " + f)
    if fails:
        print("AUDIT_COVERAGE: FAIL (%d)" % len(fails))
        return 1
    print("AUDIT_COVERAGE: PASS (%d faces, %d without full coverage, all with an id)"
          % (len(rs), len(gaps)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
