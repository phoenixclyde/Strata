#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""report_gate -- run report_lint on the report the round matrix says a round actually wrote.

W1387/P1437: `ci/report_lint.py` existed, and `ci/round_gate.py --ci` exercised it only on
inline fixtures (GOOD/BAD/BAD_PCT).  No gate ever linted the four-section report a round
actually produced: the report lives under `albus/` (git-ignored), the CI runner cannot see it,
and the W1282 closing script (`round_close.py`) is not in this repository.  So a round could
drop six fields and every gate stayed green -- which is what happened.

This is the caller:

  python3 ci/report_gate.py --check --matrix <ROUND_INTEGRITY.tsv> --root <dir> [--root <dir> ...]
  python3 ci/report_gate.py --self-test

`--check` reads the matrix (round <TAB> kind <TAB> anchor ...), takes the LAST FULL_ROUND row,
resolves its anchor under the given roots and runs report_lint.py on that file.  Exit 0 only
when the lint passes.  A missing matrix, a matrix with no FULL_ROUND row, or an anchor that
does not open is a FAIL, never a skip: "nothing to lint" is not a clean report.
"""
import argparse
import io
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable


def last_full_round(matrix):
    """-> (round, anchor) of the last FULL_ROUND row, or None. Header and # lines skipped."""
    rows = []
    with io.open(matrix, encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            if not line.strip() or line.startswith("#"):
                continue
            c = line.rstrip("\r\n").split("\t")
            if c[0].strip() == "round":
                continue
            if len(c) < 3:
                continue
            rows.append((c[0].strip(), c[1].strip(), c[2].strip()))
    full = [r for r in rows if r[1] == "FULL_ROUND"]
    return (full[-1][0], full[-1][2]) if full else None


def resolve(anchor, roots):
    if not anchor or anchor in ("-", "none", "NONE"):
        return None
    for r in roots:
        base = os.path.abspath(r)
        cand = os.path.normpath(os.path.join(base, anchor))
        if cand != base and cand.startswith(base + os.sep) and os.path.isfile(cand):
            return cand
    return None


def check(matrix, roots):
    """-> (exit code, message lines)."""
    if not matrix or not os.path.isfile(matrix):
        return 2, ["REPORT_GATE: FAIL (matrix not readable: %s)" % (matrix or "(unset)")]
    pick = last_full_round(matrix)
    if not pick:
        return 1, ["REPORT_GATE: FAIL (no FULL_ROUND row in %s)" % matrix]
    rnd, anchor = pick
    path = resolve(anchor, roots)
    if not path:
        return 1, ["REPORT_GATE: FAIL (%s report not found under roots: %s)" % (rnd, anchor)]
    r = subprocess.run([PY, os.path.join(HERE, "report_lint.py"), path],
                       capture_output=True, text=True)
    lines = (r.stdout + r.stderr).strip().splitlines()
    last = lines[-1] if lines else "(no output)"
    if r.returncode != 0:
        return 1, ["REPORT_GATE: FAIL (%s %s -> %s)" % (rnd, anchor, last)] + \
                  ["  " + l for l in lines[:-1][-5:]]
    return 0, ["REPORT_GATE: PASS (%s %s -> %s)" % (rnd, anchor, last)]


def self_test():
    import importlib.util
    spec = importlib.util.spec_from_file_location("round_gate_fixture",
                                                  os.path.join(HERE, "round_gate.py"))
    rg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rg)
    good, bad = rg.GOOD, rg.BAD
    ok = 0

    def case(name, cond):
        nonlocal ok
        print("  %-58s %s" % (name, "ok" if cond else "FAIL"))
        if cond:
            ok += 1

    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "ev")
        rep = os.path.join(root, "albus", "w900", "reply.md")
        os.makedirs(os.path.dirname(rep))
        mtx = os.path.join(root, "ROUND_INTEGRITY.tsv")
        with io.open(rep, "w", encoding="utf-8", newline="\n") as f:
            f.write(good)
        with io.open(mtx, "w", encoding="utf-8", newline="\n") as f:
            f.write("# header comment\nround\tkind\tanchor\tnote\n")
            f.write("W899\tFULL_ROUND\talbus/w899/reply.md\told row, anchor absent here\n")
            f.write("W900\tFULL_ROUND\talbus/w900/reply.md\tgood report\n")
            # a later PLAN_ROUND with a missing anchor must not be picked: only FULL_ROUND is linted
            f.write("W901\tPLAN_ROUND\talbus/w901/none.md\tplan\n")

        rc, msg = check(mtx, [root])
        case("last FULL_ROUND good report passes (later PLAN_ROUND ignored)",
             rc == 0 and any("REPORT_GATE: PASS (W900" in m for m in msg))

        with io.open(rep, "w", encoding="utf-8", newline="\n") as f:
            f.write(bad)
        rc, msg = check(mtx, [root])
        case("a bad real report fails the gate", rc == 1 and any("REPORT_GATE: FAIL (W900" in m for m in msg))

        with io.open(mtx, "w", encoding="utf-8", newline="\n") as f:
            f.write("round\tkind\tanchor\tnote\n")
            f.write("W900\tFULL_ROUND\talbus/w900/missing.md\tmissing anchor\n")
        rc, msg = check(mtx, [root])
        case("a FULL_ROUND anchor that does not open fails", rc == 1 and any("not found" in m for m in msg))

        with io.open(mtx, "w", encoding="utf-8", newline="\n") as f:
            f.write("round\tkind\tanchor\tnote\n")
            f.write("W900\tPLAN_ROUND\talbus/w900/reply.md\tno full round yet\n")
        rc, msg = check(mtx, [root])
        case("a matrix with no FULL_ROUND row fails (nothing to lint is not a pass)",
             rc == 1 and any("no FULL_ROUND" in m for m in msg))

        rc, msg = check(os.path.join(root, "absent.tsv"), [root])
        case("an absent matrix fails (never skip)", rc == 2 and any("not readable" in m for m in msg))

        # path escape must not resolve even if the file exists next to the root
        outside = os.path.join(tmp, "outside.md")
        with io.open(outside, "w", encoding="utf-8", newline="\n") as f:
            f.write(good)
        case("../ escape outside a root is refused", resolve("../outside.md", [root]) is None)

    print("self-test: %d/%d" % (ok, 6))
    return 0 if ok == 6 else 1


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--matrix")
    ap.add_argument("--root", action="append", default=[])
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if not a.check:
        ap.print_help()
        return 2
    rc, msg = check(a.matrix, a.root)
    for m in msg:
        print(m)
    return rc


if __name__ == "__main__":
    sys.exit(main())
