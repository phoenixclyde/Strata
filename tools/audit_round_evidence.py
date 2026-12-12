#!/usr/bin/env python3
"""audit_round_evidence -- the consumer ROUND_INTEGRITY.tsv declared and never had.

`deploy/ROUND_INTEGRITY.tsv` was written by AUDIT42/W1091 with a header line saying it is
"机器可读，tools/audit_round_evidence.py 消费".  That file did not exist.  So the matrix was a
claim about evidence with nothing reading it -- the same shape as a test nobody runs, and the
reason a later audit (mine) rebuilt the same idea from scratch in ci/rounds_audit.py without
ever finding it.

What it checks, each rule stated so it can be argued with:

  A1 anchor opens        every row's evidence_anchor opens in one of the roots
  A2 kind vs artefacts   FULL_ROUND needs its anchor file *and* a ledger row; PLAN_ROUND / JOB_ROUND
                         need the anchor only (that is what the kinds mean)
  A3 unregistered round  an id >= --floor that has a reply file or a ledger row must have a row here
  A4 duplicate rows      one row per round
  A5 anchor-only row     a row whose id appears in no other channel at all (dead registration)

Roots: --root (repeatable).  Defaults are the checkout this file lives in, plus the deploy root if
STRATA_DEPLOY names one.  A matrix that cannot be read is SKIP, never PASS: a check that did not
open anything is not a clean result.

  python3 tools/audit_round_evidence.py --self-test
  python3 tools/audit_round_evidence.py --matrix /home/albus/strata166/deploy/ROUND_INTEGRITY.tsv \
      --ledger /home/albus/strata166/deploy/PROGRESS.tsv --root . --root /home/albus/strata166
"""
import argparse
import collections
import csv
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
WID = re.compile(r"\bW(\d{3,4})\b")
KINDS = ("FULL_ROUND", "PLAN_ROUND", "JOB_ROUND")


def norm(text):
    out = set()
    for n in WID.findall(text or ""):
        i = int(n)
        if 100 <= i < 7000:
            out.add("W%d" % i)
    return out


def read_matrix(path):
    rows, dup = [], []
    seen = set()
    for line in io.open(path, encoding="utf-8", errors="replace"):
        if not line.strip() or line.startswith("#"):
            continue
        c = line.rstrip("\n").split("\t")
        if c[0] == "round":
            continue
        if len(c) < 3:
            continue
        rec = {"round": c[0].strip(), "kind": c[1].strip(), "anchor": c[2].strip(),
               "note": c[3] if len(c) > 3 else ""}
        if rec["round"] in seen:
            dup.append(rec["round"])
        seen.add(rec["round"])
        rows.append(rec)
    return rows, dup


def opens(anchor, roots):
    if not anchor or anchor in ("-", "none", "NONE"):
        return None          # no file artefact claimed; the ledger row is the evidence
    for r in roots:
        if os.path.exists(os.path.join(r, anchor)):
            return True
    return False


def ledger_ids(path):
    ids = set()
    if not path or not os.path.exists(path):
        return ids
    for r in csv.DictReader(io.open(path, encoding="utf-8-sig"), delimiter="\t"):
        ids |= norm((r.get("id") or "") + " " + (r.get("source") or ""))
    return ids


def reply_files(roots):
    """Round ids that left something under albus/.

    W1360: this used to accept any *name* matching w####, so my own scratch files -- albus/w1360.bundle,
    a git bundle shipped to 166 -- invented a round that then "had evidence but no row", and the fix I
    reached for was to add a matrix row for a file.  Only a directory counts: a round leaves a directory
    of artefacts, and a loose file in albus/ is either a transfer or a mistake, never a round.
    """
    ids = set()
    for r in roots:
        d = os.path.join(r, "albus")
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            if not os.path.isdir(os.path.join(d, name)):
                continue
            m = re.match(r"[wW]0*(\d{3,4})", name)
            if m and 100 <= int(m.group(1)) < 7000:
                ids.add("W%d" % int(m.group(1)))
    return ids


def audit(matrix, roots, ledger, floor, allow_missing_anchors=False):
    rows, dup = read_matrix(matrix)
    led = ledger_ids(ledger)
    fils = reply_files(roots)
    fails, warns = [], []
    unverifiable = []

    for rec in rows:
        if rec["kind"] not in KINDS:
            fails.append("A2 %s: kind %r is not one of %s" % (rec["round"], rec["kind"], "/".join(KINDS)))
        o = opens(rec["anchor"], roots)
        if o is False:
            line = "A1 %s: anchor does not open: %s" % (rec["round"], rec["anchor"])
            # The 166 rows anchor into the governance archive (4.1 GB) that lives on the workspace host,
            # not on the deploy host.  Demoting is only allowed explicitly, and it is reported as a count,
            # never folded into "pass": a matrix whose anchors cannot be opened here is verified for A2-A5
            # and *unverified* for A1, and the summary line says so.
            (unverifiable if allow_missing_anchors else fails).append(line)
        has_led = rec["round"] in led
        if rec["kind"] == "FULL_ROUND" and not has_led:
            fails.append("A2 %s: FULL_ROUND but no ledger row" % rec["round"])
        if rec["kind"] == "PLAN_ROUND" and has_led:
            warns.append("%s: PLAN_ROUND but has a ledger row (a plan round expects none; check the kind)"
                         % rec["round"])
        if rec["round"] not in led and rec["round"] not in fils and o is None:
            fails.append("A5 %s: registered but no channel at all" % rec["round"])

    registered = {r["round"] for r in rows}
    for d in sorted(set(dup)):
        fails.append("A4 %s: duplicate row" % d)
    for i in sorted(led | fils):
        if int(i[1:]) >= floor and i not in registered:
            fails.append("A3 %s: has evidence but no row in the matrix" % i)
    return rows, led, fils, fails, warns, unverifiable


def self_test():
    import tempfile
    ok = []

    def case(name, cond, detail=""):
        ok.append((name, bool(cond), detail))

    with tempfile.TemporaryDirectory() as tmp:
        repo = os.path.join(tmp, "repo")
        os.makedirs(os.path.join(repo, "albus", "w1072"))
        open(os.path.join(repo, "albus", "w1072", "reply.md"), "w").write("x")
        # the "evidence with no row" case gets its own tree, so the clean matrix stays clean
        repo2 = os.path.join(tmp, "repo2")
        os.makedirs(os.path.join(repo2, "albus", "w1074"))
        open(os.path.join(repo2, "albus", "w1074", "reply.md"), "w").write("x")
        os.makedirs(os.path.join(repo2, "albus", "w1072"))
        open(os.path.join(repo2, "albus", "w1072", "reply.md"), "w").write("x")
        led = os.path.join(tmp, "P.tsv")
        with io.open(led, "w", encoding="utf-8", newline="") as f:
            f.write("block\tid\titem\tsource\tkind\tcount\tdone\tstatus\tnote\tref\n")
            f.write("x\tP1\titem\tW1072\tk\t1\t1\tDONE\tn\tr\n")
        m = os.path.join(tmp, "RI.tsv")
        good = os.path.join(tmp, "good.tsv")
        with io.open(good, "w", encoding="utf-8", newline="") as f:
            f.write("# header\nround\tkind\tevidence_anchor\tnote\n")
            f.write("W1072\tFULL_ROUND\talbus/w1072/reply.md\tn\n")
        rows, led_ids, fils, fails, warns, _un = audit(good, [repo], led, 1072)
        case("a clean matrix passes", not fails, str(fails))
        case("the ledger row is read from the source column", "W1072" in led_ids, str(led_ids))

        with io.open(m, "w", encoding="utf-8", newline="") as f:
            f.write("round\tkind\tevidence_anchor\tnote\n")
            f.write("W1072\tFULL_ROUND\talbus/w1072/reply.md\tn\n")
            f.write("W1073\tFULL_ROUND\talbus/w1073/missing.md\tn\n")   # A1 dangling
            f.write("W1072\tFULL_ROUND\talbus/w1072/reply.md\tn\n")      # A4 duplicate
            f.write("W1099\tWEIRD\tnone\tn\n")                           # A2 bad kind
        rows, led_ids, fils, fails, warns, _un = audit(m, [repo2], led, 1072)
        txt = " | ".join(fails)
        case("a dangling anchor fails", "A1 W1073" in txt, txt)
        case("a duplicate row fails", "A4 W1072" in txt, txt)
        case("an unknown kind fails", "A2 W1099" in txt, txt)
        case("a FULL_ROUND with no ledger row fails", "A2 W1073" in txt, txt)
        case("a reply file with no matrix row fails", "A3 W1074" in txt, txt)
        open(os.path.join(repo2, "albus", "w1076.bundle"), "w").write("x")
        _r2, _l2, f2, _f2, _w2, _u2 = audit(m, [repo2], led, 1072)
        case("a loose file named like a round is not a round", "W1076" not in f2, str(sorted(f2))[:200])
        _, _, _, f2, _, un2 = audit(m, [repo2], led, 1072, allow_missing_anchors=True)
        case("with --allow-missing-anchors a missing anchor is UNVERIFIABLE, not a pass",
             any(x.startswith("A1 W1073") for x in un2) and not any(x.startswith("A1 W1073") for x in f2),
             "un=%d fails=%d" % (len(un2), len(f2)))

        empty = os.path.join(tmp, "empty.tsv")
        open(empty, "w").write("round\tkind\tevidence_anchor\tnote\n")
        rows, led_ids, fils, fails, warns, _un = audit(empty, [repo2], led, 1072)
        case("an empty matrix is not a pass", bool(fails), txt)

    bad = [n for n, c, _ in ok if not c]
    for n, c, d in ok:
        print("  %s %s%s" % ("PASS" if c else "FAIL", n, "" if c else "  <- " + d[:220]))
    print("self-test: %d/%d" % (len(ok) - len(bad), len(ok)))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--matrix", default=os.path.join(os.environ.get("STRATA_DEPLOY", ""), "ROUND_INTEGRITY.tsv")
                    if os.environ.get("STRATA_DEPLOY") else "")
    ap.add_argument("--ledger", default=os.path.join(os.environ.get("STRATA_DEPLOY", ""), "PROGRESS.tsv")
                    if os.environ.get("STRATA_DEPLOY") else "")
    ap.add_argument("--root", action="append", default=[])
    ap.add_argument("--floor", type=int, default=1072, help="the matrix's own scope floor")
    ap.add_argument("--allow-missing-anchors", action="store_true",
                    help="report anchors that are not under any root as A1 UNVERIFIABLE instead of FAIL; "
                         "only for a host that cannot hold them (166 has no governance archive)")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()

    roots = a.root or [ROOT]
    if not a.matrix or not os.path.exists(a.matrix):
        print("SKIP: no ROUND_INTEGRITY.tsv at %r -- run this where the deploy root is readable"
              % (a.matrix or "(unset)"))
        return 0
    rows, led, fils, fails, warns, unver = audit(a.matrix, roots, a.ledger, a.floor,
                                                 a.allow_missing_anchors)
    if not rows:
        print("FAIL: the matrix has no rows -- an empty matrix is not a clean one")
        return 2
    print("matrix rows: %d   ledger ids: %d   reply files: %d   roots: %s"
          % (len(rows), len(led), len(fils), ", ".join(roots)))
    for w in warns[:10]:
        print("  WARN " + w)
    by_rule = collections.Counter(f.split()[0] for f in fails)
    for rule, n in sorted(by_rule.items()):
        sample = [f for f in fails if f.startswith(rule + " ")][:5]
        print("  %s: %d   e.g. %s" % (rule, n, " | ".join(sample)))
    if unver:
        print("  A1 UNVERIFIABLE: %d row(s) -- their anchors are not under any given root "
              "(the governance archive is on the workspace host, not here)" % len(unver))
        print("  A1 sample: " + " | ".join(unver[:3]))
    if fails:
        print("ROUND_EVIDENCE: FAIL (%d)" % len(fails))
        return 1
    print("ROUND_EVIDENCE: PASS (%d rows, %d kinds, floor W%d, A1 unverifiable %d)"
          % (len(rows), len({r["kind"] for r in rows}), a.floor, len(unver)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
