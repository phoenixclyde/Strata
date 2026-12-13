#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Check `ci/NUM_GATE_EVIDENCE.tsv`: a numerical-gate row has to be able to be wrong.

The table is a ledger of measurements (W1370), so the failure this file exists for is not a bad
measurement -- it is a row that cannot be contradicted.  A row says both `bit_identical` (how many of
the `points` came out byte-for-byte equal) and `max_dlogit` (the largest difference seen).  Those two
are not independent: if every point is bit-identical the largest difference *is* zero, and if any
difference is non-zero then not every point can be bit-identical.  A row that says "20 of 20 identical,
max|dlogit| 3.1e-05" is therefore not a strong result -- it is a row whose two halves disagree, and the
whole point of writing the number down is that someone can catch that.

Rules (each one is a fixture in --selftest):
  R1  no UTF-8 BOM (a BOM makes the header a different string)
  R2  the header is exactly the ten columns, in order
  R3  `exe_md5` and `runner_md5` are 32 lowercase hex
  R4  `mode` is prompt or run; `arm` is not empty
  R5  `points` >= 1 and `bit_identical` <= `points`
  R6  `max_dlogit` parses as a float >= 0; `kl_mean` too
  R7  bit_identical == points  <=>  max_dlogit == 0        (both directions)
  R8  bit_identical == points  =>  kl_mean == 0
  R9  a `prompt` row measures 20 points (5 segments x 4 prefix lengths) -- a subset is not the yardstick
  R10 a row whose note starts with `!` is a tombstone (a superseded measurement) and is only checked
      for shape, not for R7-R9

Exit: 0 all rows consistent, 1 a row failed, 2 the file is missing/empty.
"""
import io
import os
import re
import sys

COLS = ["date", "arm", "exe_md5", "ggml_sha", "src_sha", "mode", "points", "bit_identical",
        "max_dlogit", "kl_mean", "runner_md5", "note"]
HEX32 = re.compile(r"^[0-9a-f]{32}$")
MODES = ("prompt", "run")


def check_text(text, name="<mem>"):
    """Return a list of (row_number, rule, message)."""
    bad = []
    raw = text.encode("utf-8") if isinstance(text, str) else text
    if raw.startswith(b"\xef\xbb\xbf"):
        bad.append((0, "R1", "starts with a UTF-8 BOM"))
        text = raw[3:].decode("utf-8", "replace")
    elif isinstance(raw, bytes):
        text = raw.decode("utf-8", "replace")
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines:
        return [(0, "R0", "empty file")]
    head = lines[0].split("\t")
    if head != COLS:
        bad.append((1, "R2", "header is %r, want %r" % (head, COLS)))
        return bad
    for i, line in enumerate(lines[1:], start=2):
        f = line.split("\t")
        if len(f) != len(COLS):
            bad.append((i, "R2", "has %d cells, header has %d" % (len(f), len(COLS))))
            continue
        r = dict(zip(COLS, f))
        tomb = r["note"].startswith("!")
        for k in ("exe_md5", "runner_md5"):
            if not HEX32.match(r[k]):
                bad.append((i, "R3", "%s=%r is not 32 lowercase hex" % (k, r[k])))
        if r["mode"] not in MODES:
            bad.append((i, "R4", "mode=%r not in %s" % (r["mode"], MODES)))
        if not r["arm"].strip():
            bad.append((i, "R4", "arm is empty"))
        try:
            pts, bid = int(r["points"]), int(r["bit_identical"])
        except ValueError:
            bad.append((i, "R5", "points/bit_identical are not integers: %r %r" % (r["points"], r["bit_identical"])))
            continue
        shape_bad = False
        if pts < 1:
            bad.append((i, "R5", "points=%d" % pts))
            shape_bad = True
        if not 0 <= bid <= pts:
            bad.append((i, "R5", "bit_identical=%d outside 0..%d" % (bid, pts)))
            shape_bad = True
        try:
            mx, kl = float(r["max_dlogit"]), float(r["kl_mean"])
        except ValueError:
            bad.append((i, "R6", "max_dlogit/kl_mean are not numbers: %r %r" % (r["max_dlogit"], r["kl_mean"])))
            continue
        if mx < 0 or kl < 0:
            bad.append((i, "R6", "negative difference (max_dlogit=%r kl_mean=%r)" % (mx, kl)))
            shape_bad = True
        if shape_bad:
            # R7-R9 compare the two halves of a row; with a half that is not numbers, comparing it
            # again would only repeat the same complaint under three names.
            continue
        if tomb:
            continue
        exact = bid == pts and pts > 0
        if exact and mx != 0.0:
            bad.append((i, "R7", "all %d points identical but max|dlogit|=%r -- one of the two is wrong"
                        % (pts, r["max_dlogit"])))
        if not exact and mx == 0.0:
            bad.append((i, "R7", "max|dlogit|=0 but only %d of %d points identical" % (bid, pts)))
        if exact and kl != 0.0:
            bad.append((i, "R8", "all points identical but kl_mean=%r" % r["kl_mean"]))
        if r["mode"] == "prompt" and pts != 20:
            bad.append((i, "R9", "a prompt row must measure 20 points, this one says %d" % pts))
    return bad


def report(bad, name):
    for i, rule, msg in bad:
        print("%s: line %d  %s  %s" % (name, i, rule, msg))


# ---------------------------------------------------------------------------------------------- selftest
GOOD = ("date\tarm\texe_md5\tggml_sha\tsrc_sha\tmode\tpoints\tbit_identical\tmax_dlogit\tkl_mean"
        "\trunner_md5\tnote\n"
        "2026-12-14\tA\t1eecfa29f3181444b4fb963126d0a27e\taa16847d\td81f04138\tprompt\t20\t20\t0\t0\t"
        "0123456789abcdef0123456789abcdef\tref\n")


def fixture(edit):
    """GOOD with one cell replaced: edit(rows) mutates rows[1] (list of cells)."""
    lines = GOOD.splitlines()
    cells = lines[1].split("\t")
    edit(cells)
    return "\n".join([lines[0], "\t".join(cells)]) + "\n"


def selftest():
    cases = []

    def add(name, text, expect_rules):
        cases.append((name, text, expect_rules))

    add("clean", GOOD, set())
    add("bom", "\ufeff" + GOOD, {"R1"})
    add("header_typo", GOOD.replace("max_dlogit", "max_delta"), {"R2"})
    add("md5_not_hex", fixture(lambda c: c.__setitem__(2, "1eecfa29")), {"R3"})
    add("mode_typo", fixture(lambda c: c.__setitem__(5, "prefill")), {"R4"})
    add("empty_arm", fixture(lambda c: c.__setitem__(1, " ")), {"R4"})
    add("points_zero", fixture(lambda c: c.__setitem__(6, "0")), {"R5"})
    add("bit_over_points", fixture(lambda c: (c.__setitem__(6, "10"), c.__setitem__(7, "11"))), {"R5"})
    add("max_negative", fixture(lambda c: c.__setitem__(8, "-1")), {"R6"})
    add("says_exact_but_max_nonzero",
        fixture(lambda c: c.__setitem__(8, "3.1e-05")), {"R7"})
    add("says_diff_but_max_zero",
        fixture(lambda c: (c.__setitem__(7, "19"), c.__setitem__(8, "0"))), {"R7"})
    add("exact_but_kl_nonzero",
        fixture(lambda c: c.__setitem__(9, "0.0004")), {"R8"})
    add("prompt_subset", fixture(lambda c: (c.__setitem__(6, "12"), c.__setitem__(7, "12"))), {"R9"})
    add("tombstone_is_shape_only",
        fixture(lambda c: (c.__setitem__(7, "3"), c.__setitem__(8, "0.5"), c.__setitem__(11, "!superseded"))),
        set())
    add("empty_file", "date\tarm\t\n", {"R2"})
    add("no_rows", GOOD.splitlines()[0] + "\n", set())
    bad = 0
    for name, text, expect in cases:
        got = {r for _, r, _ in check_text(text, name)}
        if expect == set() and name != "no_rows":
            ok = not got
        else:
            ok = got == expect
        if not ok:
            bad += 1
            print("FAIL %-28s expected %s got %s" % (name, sorted(expect) or "clean", sorted(got) or "clean"))
            for i, rule, msg in check_text(text, name):
                print("      line %d %s %s" % (i, rule, msg))
    print("%d fixtures, %d failed" % (len(cases), bad))
    return 1 if bad else 0


def main(argv):
    # accept_spec invokes `--self-test` (with the hyphen).  This file first answered only to
    # `--selftest`, so the ledger's "selftest:ci/num_gate_check.py" ran the TABLE check, passed on
    # the real table, and never executed a fixture -- a predicate whose name and behaviour
    # disagreed, which is the failure mode this whole file exists to refuse (W1370).
    if "--self-test" in argv or "--selftest" in argv:
        return selftest()
    paths = [a for a in argv[1:] if not a.startswith("-")] or ["ci/NUM_GATE_EVIDENCE.tsv"]
    total = 0
    for p in paths:
        if not os.path.exists(p):
            print("%s: MISSING" % p)
            return 2
        raw = io.open(p, "rb").read()
        bad = check_text(raw, p)
        report(bad, p)
        n = max(0, len([l for l in raw.decode("utf-8", "replace").splitlines() if l.strip()]) - 1)
        print("%s: %d rows, %d problems" % (p, n, len(bad)))
        total += len(bad)
    print("NUM_GATE: %s" % ("OK" if total == 0 else "FAIL %d" % total))
    return 0 if total == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
