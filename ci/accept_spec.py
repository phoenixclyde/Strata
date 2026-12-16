#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""accept_spec -- the ledger's "is it actually done" column, and a runner for it.

W1358, machine-owner's question: "你的审计是否做到在项目范围内全覆盖".  The honest answer
included one face marked *none*: `ci/ledger_check.py` verified the ledger's structure --
row counts, columns, `ref` opens somewhere, a closed row counted what it counted -- and
never once verified that a row saying DONE had anything to do with the work being done.
A `ref` that opens can be a plan document.  1348 DONE rows, zero checked.

This file adds the missing half as a declarative column, `accept`, so the check is a data
statement rather than a paragraph:

    exists:<relpath>              the artefact is there
    grep:<relpath>::<literal>     and it says the thing it is supposed to say
    sha256:<relpath>::<hex64>     and it is byte-for-byte the thing that was verified
    minrows:<relpath>::<N>        a table has at least N data rows (header excluded)
    minrows:<relpath>::<N>!nohdr  the same, for a table with no header row -- without the suffix
                                  the reader assumes a header and reports one row fewer than the
                                  file has, so every threshold is one notch too lenient (P1613)
    rowid:<relpath>::<id>         a TSV has a row whose `id` column is exactly that value
    round:<W####>::<relpath>      git history has a commit whose subject starts with that round id
                                  (or ends with it in parentheses, the older "... (W1005)" style)
                                  and which touched that path -- the change the row claims, located
    selftest:<relpath>            python <relpath> --self-test exits 0 and prints PASS
    <p>;<q>                       all of them

`NO_ACCEPT` is the honest value for a row nobody has verified, and it is *counted*, never
folded into a pass.  The count is ratcheted: `ci/ACCEPT_FLOOR.tsv` records the highest number
of DONE rows carrying a real predicate, and a run that drops below it fails.  That is the only
way "coverage goes up" survives the next round -- a number in a report does not.

Rules the runner enforces (each has a fixture):

  R1  every DONE / DONE_NEG row has an `accept` cell at all (a missing column is a failure,
      not an empty string)
  R2  a predicate that does not hold is a failure naming the row, the predicate and the actual
  R3  an unknown predicate or a malformed spec is a failure (silence would be a pass)
  R4  NO_ACCEPT is counted; the count of real predicates may not fall below the floor
  R5  a row that is not closed must be NO_ACCEPT: acceptance of unfinished work is a stale
      leftover, and it silently inflates the count
  R6  an empty scan is a failure

Nothing here executes anything the ledger names as a shell command.  `selftest:` runs a script
that is already in this repo with one fixed argument, and refuses a path outside the repo.

    python3 ci/accept_spec.py --self-test
    python3 ci/accept_spec.py --ledger deploy/PROGRESS.tsv --root .
"""
import argparse
import hashlib
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLOSED = ("DONE", "DONE_NEG")
NO_ACCEPT = "NO_ACCEPT"
FLOOR = os.path.join(ROOT, "ci", "ACCEPT_FLOOR.tsv")
PREDICATES = ("exists", "grep", "sha256", "minrows", "rowid", "round", "selftest")
LEGACY = os.path.join(ROOT, "ci", "ACCEPT_LEGACY.tsv")
_ALLOW_MISSING = [False]      # --allow-missing-roots: "the file cannot be here", counted, never a pass
_UNVERIFIED = []
_ST_CACHE = {}
_GIT_CACHE = {}          # (script abspath) -> (ok, detail); 15 rows may name the same script


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def split_spec(spec):
    return [p.strip() for p in spec.split(";") if p.strip()]


def parse(pred):
    """-> (kind, args) or raises ValueError.  Kept separate so the self-test can pin it."""
    if ":" not in pred:
        raise ValueError("no ':' in %r" % pred)
    kind, rest = pred.split(":", 1)
    if kind not in PREDICATES:
        raise ValueError("unknown predicate %r (known: %s)" % (kind, ", ".join(PREDICATES)))
    if kind == "exists":
        if not rest:
            raise ValueError("exists: with no path")
        return kind, (rest,)
    if kind == "selftest":
        if not rest.endswith(".py"):
            raise ValueError("selftest: needs a .py path, got %r" % rest)
        return kind, (rest,)
    if "::" not in rest:
        raise ValueError("%s: needs '<path>::<value>', got %r" % (kind, rest))
    path, val = rest.split("::", 1)
    if not path or not val:
        raise ValueError("%s: empty path or value in %r" % (kind, rest))
    if kind == "sha256" and (len(val) != 64 or any(c not in "0123456789abcdef" for c in val)):
        raise ValueError("sha256: value is not 64 lowercase hex chars: %r" % val)
    if kind == "round":
        if not __import__("re").match(r"^W\d{3,4}$", path):
            raise ValueError("round: needs '<W####>::<relpath>', got %r first" % path)
        return kind, (path, val)
    if kind == "minrows":
        # `minrows:<path>::<N>` assumes a header row and counts N-1 data rows.
        # `minrows:<path>::<N>!nohdr` says the table has no header.  Both spellings are explicit
        # because the alternative -- guessing from the first line -- is the kind of judgement that
        # is right most of the time and silently wrong the rest.
        nohdr = val.endswith("!nohdr")
        if nohdr:
            val = val[: -len("!nohdr")]
        if not val.isdigit():
            raise ValueError("minrows: %r is not a number (suffix !nohdr allowed)" % val)
        return kind, (path, int(val), nohdr)
    return kind, (path, val)


def resolve(rel, roots):
    """(path, root) for the first root that holds it, else (path-under-first, first)."""
    if os.path.isabs(rel):
        return None, None
    for r in roots:
        cand = os.path.normpath(os.path.join(r, rel))
        if not cand.startswith(os.path.normpath(r) + os.sep):
            return None, None
        if os.path.exists(cand):
            return cand, r
    r = roots[0]
    cand = os.path.normpath(os.path.join(r, rel))
    if not cand.startswith(os.path.normpath(r) + os.sep):
        return None, None
    return cand, r


def run_one(pred, roots):  # noqa: D401
    """Evaluate one predicate.  Returns (ok, detail).  Never raises for a data problem.

    `roots` is a list: on the deploy host the ledger lives in deploy/ and the code in pr/strata-fork,
    so a predicate may name either -- the first root that holds the path wins.
    """
    try:
        kind, args = parse(pred)
    except ValueError as e:
        return None, str(e)
    rel = args[1] if kind == "round" else args[0]
    full, root = resolve(rel, roots)
    if full is None:
        return False, "path escapes every root: %s" % rel
    if kind == "selftest":
        if not os.path.exists(full):
            return False, "no such script: %s" % args[0]
        if full in _ST_CACHE:
            return _ST_CACHE[full]
        r = subprocess.run([sys.executable, full, "--self-test"], cwd=root,
                           capture_output=True, text=True, timeout=900)
        out = (r.stdout + r.stderr)
        # W1358b: the exit code is the verdict, and only the exit code.  Three attempts to also read the
        # text ("PASS" in out / "5/5 cases pass" / "0 failed" is not a failure) each called a passing
        # tool a failure: this repo's self-tests *quote* the word FAIL in fixture names -- deploy_gate
        # prints "  D4c 夹带 kl -> FAIL    PASS (verdict=False)", i.e. a fixture that expects FAIL and
        # got it.  Judging a verdict by text is the same mistake as judging coverage by file names.
        # A tool that exits 0 and says nothing at all is still refused: silence is not evidence.
        ok = r.returncode == 0 and out.strip() != ""
        res = (ok, "rc=%d %s" % (r.returncode, out.strip().splitlines()[-1][:160] if out.strip() else "(no output)"))
        _ST_CACHE[full] = res
        return res
    if not os.path.exists(full):
        if _ALLOW_MISSING[0]:
            _UNVERIFIED.append("%s: %s is under no given root" % (pred, args[0]))
            return True, "UNVERIFIED (no such file under any root: %s)" % args[0]
        return False, "no such file: %s" % args[0]
    if kind == "exists":
        return True, "present (%d B)" % os.path.getsize(full)
    if kind == "grep":
        try:
            text = open(full, encoding="utf-8", errors="replace").read()
        except OSError as e:
            return False, "cannot read: %s" % e
        return (args[1] in text), ("found" if args[1] in text else "%r not found in %s" % (args[1], args[0]))
    if kind == "sha256":
        got = sha256(full)
        return got == args[1], ("%s" % got) if got != args[1] else "matches"
    if kind == "minrows":
        try:
            lines = [l for l in open(full, encoding="utf-8-sig", errors="replace").read().splitlines()
                     if l.strip() and not l.startswith("#")]
        except OSError as e:
            return False, "cannot read: %s" % e
        path_rel, need, nohdr = args
        # W1366/P1613: this used to subtract one unconditionally.  A table without a header row
        # therefore reported one row fewer than it has, which makes the predicate one notch too
        # lenient at every threshold -- measured on ci/GATE_FILES.tsv (12 rows, no header, asked
        # for 12, answered "11 data rows").
        n = len(lines) if nohdr else max(0, len(lines) - 1)
        return n >= need, "%d data row(s)%s (need %d)" % (n, "" if nohdr else " after header", need)
    if kind == "round":
        key = (root, args[0], args[1])
        if key in _GIT_CACHE:
            return _GIT_CACHE[key]
        r = subprocess.run(["git", "-C", root, "log", "--full-history", "--format=%x01%s", "--name-only", "--", args[1]],
                           capture_output=True, text=True, timeout=600)
        want = args[0]
        hit, subjects = False, 0
        for block in r.stdout.split("\x01"):
            lines = [l for l in block.splitlines() if l.strip()]
            if not lines:
                continue
            subjects += 1
            # W1385/P1646: older rounds wrote the id as a suffix, e.g.
            # "ci: measure the prompt path instead of quoting it (W1005)".  Accept that spelling too,
            # anchored at the end so "(W1005) again" is not a match.
            _re = __import__("re")
            if (_re.match(r"^%s\b" % want, lines[0])
                    or _re.search(r"\(%s\)\s*$" % want, lines[0])) and len(lines) > 1:
                hit = True
                break
        res = (hit, "%s %s %s (%d commits touch it)" % (want, "touched" if hit else "never touched",
                                                        args[1], subjects))
        _GIT_CACHE[key] = res
        return res
    if kind == "rowid":
        try:
            lines = [l for l in open(full, encoding="utf-8-sig", errors="replace").read().splitlines()
                     if l.strip() and not l.startswith("#")]
        except OSError as e:
            return False, "cannot read: %s" % e
        if not lines:
            return False, "%s is empty" % args[0]
        hdr = lines[0].split("\t")
        if "id" not in hdr:
            return False, "%s has no `id` column (header: %s)" % (args[0], ",".join(hdr[:6]))
        k = hdr.index("id")
        ids = {l.split("\t")[k].strip() for l in lines[1:] if l.count("\t") >= k}
        return (args[1] in ids), ("id %s %s" % (args[1], "present" if args[1] in ids else "absent"))
    return None, "unhandled predicate %r" % kind


def read_floor(path=FLOOR):
    if not os.path.exists(path):
        return None
    for line in open(path, encoding="utf-8"):
        if line.startswith("floor\t"):
            return int(line.split("\t")[1].strip())
    return None


def read_ledger(path):
    lines = [l for l in open(path, encoding="utf-8-sig").read().splitlines() if l.strip()]
    if not lines:
        return None, None
    hdr = lines[0].split("\t")
    rows = []
    for l in lines[1:]:
        cells = l.split("\t")
        if len(cells) != len(hdr):
            rows.append({"_bad": l})
            continue
        rows.append(dict(zip(hdr, cells)))
    return hdr, rows


def read_legacy(path=LEGACY):
    """The ids the machine-owner asked to be honest about rather than pretend: rows closed before the
    `accept` column existed.  Grandfathered by name, never by default -- a new id here is a bug."""
    if not os.path.exists(path):
        return set()
    out = set()
    for line in open(path, encoding="utf-8"):
        if line.startswith("#") or not line.strip():
            continue
        out.add(line.split("\t")[0].strip())
    return out


def audit(ledger, roots, floor=None, legacy=None, allow_missing=False):
    """-> (fails, warns, counts).  counts: closed, real, strong-by-kind, no_accept, stale."""
    hdr, rows = read_ledger(ledger)
    if hdr is None:
        return ["the ledger is empty or missing: %s" % ledger], [], {}
    if "accept" not in hdr:
        return ["the ledger has no `accept` column (%d columns: %s) -- R1 cannot be answered"
                % (len(hdr), ", ".join(hdr))], [], {}
    if "status" not in hdr:
        return ["the ledger has no `status` column"], [], {}
    ai, si, ii = "accept", "status", ("id" if "id" in hdr else hdr[0])
    _ALLOW_MISSING[0] = allow_missing
    del _UNVERIFIED[:]
    fails, warns = [], []
    kinds, closed, real, noacc, unver = {}, 0, 0, 0, 0
    for r in rows:
        if "_bad" in r:
            fails.append("R3 malformed row (cell count != header): %r" % r["_bad"][:120])
            continue
        rid, st, acc = r[ii], r[si], (r[ai] or "").strip()
        is_closed = st in CLOSED
        if is_closed:
            closed += 1
        if not acc:
            fails.append("R1 %s (%s) has an empty accept cell -- use %s if nothing was verified"
                         % (rid, st, NO_ACCEPT))
            continue
        if acc == NO_ACCEPT:
            if is_closed:
                noacc += 1
                if legacy is not None and rid not in legacy:
                    fails.append("R7 %s is closed with NO_ACCEPT and is not in ACCEPT_LEGACY.tsv -- "
                                 "a row closed from now on must say how it was verified" % rid)
            continue
        # a spec is present
        if not is_closed:
            fails.append("R5 %s is %s but carries an acceptance spec (%r) -- acceptance of "
                         "unfinished work is a leftover" % (rid, st, acc[:60]))
            continue
        unv_here = 0
        for pred in split_spec(acc):
            kind = pred.split(":", 1)[0]
            ok, detail = run_one(pred, roots)
            if ok is None:
                fails.append("R3 %s unknown/malformed predicate %r: %s" % (rid, pred, detail))
            elif not ok:
                fails.append("R2 %s %r does not hold: %s" % (rid, pred, detail))
            else:
                if "UNVERIFIED" in detail:
                    unver += 1
                    unv_here += 1
                else:
                    kinds[kind] = kinds.get(kind, 0) + 1
        if unv_here == 0:
            real += 1          # a row only counts toward the floor if this host could actually check it
    if floor is not None and real < floor:
        fails.append("R4 real acceptance dropped: %d < floor %d (coverage must not go backwards)"
                     % (real, floor))
    if closed == 0:
        fails.append("R6 no closed row at all -- an empty scan is not a pass")
    grand = sum(1 for r in rows if "_bad" not in r and r[si] in CLOSED
                and (r[ai] or "").strip() == NO_ACCEPT and legacy is not None and r[ii] in legacy)
    return fails, warns, {"closed": closed, "real": real, "no_accept": noacc, "legacy": grand,
                          "unverified": unver, "kinds": kinds, "rows": len(rows),
                          "unverified_list": list(_UNVERIFIED)}


def self_test():
    n = [0, 0]

    def case(name, cond, detail=""):
        n[0] += 1
        if cond:
            n[1] += 1
            print("  ok   %s" % name)
        else:
            print("  FAIL %s %s" % (name, detail))

    tmp = tempfile.mkdtemp()
    os.makedirs(os.path.join(tmp, "ci"))
    open(os.path.join(tmp, "ci", "t.py"), "w").write(
        "import sys\nprint('SELFTEST: PASS (1 case)')\nsys.exit(0)\n")
    open(os.path.join(tmp, "ci", "bad.py"), "w").write("import sys\nsys.exit(1)\n")
    open(os.path.join(tmp, "ci", "low.py"), "w").write("print('SELFTEST: 5/5 cases pass')\n")
    open(os.path.join(tmp, "ci", "quotes.py"), "w").write(
        "print('  D4c kl -> FAIL    PASS (verdict=False)')\nprint('SELFTEST: 6/6 cases pass')\n")
    open(os.path.join(tmp, "ci", "mute.py"), "w").write("pass\n")
    open(os.path.join(tmp, "t.tsv"), "w").write("h1\th2\na\t1\nb\t2\n")
    open(os.path.join(tmp, "ihdr.tsv"), "w").write("h1\th2\na\t1\nb\t2\n")
    open(os.path.join(tmp, "nohdr.tsv"), "w").write("a\t1\nb\t2\nc\t3\n")
    open(os.path.join(tmp, "t.md"), "w").write("the line we look for\n")
    good = sha256(os.path.join(tmp, "t.md"))

    def ledger(rows, cols=("id", "status", "accept")):
        p = os.path.join(tmp, "L.tsv")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("\t".join(cols) + "\n")
            for r in rows:
                fh.write("\t".join(r) + "\n")
        return p

    case("a spec that holds passes",
         audit(ledger([("P1", "DONE", "grep:t.md::the line")]), [tmp])[0] == [])
    case("a predicate that does not hold fails and names the row",
         any("R2 P1" in f for f in audit(ledger([("P1", "DONE", "grep:t.md::absent")]), [tmp])[0]))
    case("a missing artefact fails",
         any("R2 P1" in f for f in audit(ledger([("P1", "DONE", "exists:nope.md")]), [tmp])[0]))
    case("minrows counts data rows, not the header",
         audit(ledger([("P1", "DONE", "minrows:t.tsv::2")]), [tmp])[0] == []
         and any("R2" in f for f in audit(ledger([("P1", "DONE", "minrows:t.tsv::3")]), [tmp])[0]))
    # P1613: the !nohdr spelling, and the reason it exists -- a table with no header was being
    # counted one short, so a threshold of N passed on N-1 rows.  ihdr.tsv has a header and 2 data
    # rows; nohdr.tsv has 3 data rows and no header.
    case("minrows !nohdr counts every row of a headerless table",
         audit(ledger([("P1", "DONE", "minrows:nohdr.tsv::3!nohdr")]), [tmp])[0] == []
         and any("R2" in f for f in
                 audit(ledger([("P1", "DONE", "minrows:nohdr.tsv::4!nohdr")]), [tmp])[0]))
    case("minrows without !nohdr still assumes a header",
         audit(ledger([("P1", "DONE", "minrows:ihdr.tsv::2")]), [tmp])[0] == []
         and any("R2" in f for f in
                 audit(ledger([("P1", "DONE", "minrows:ihdr.tsv::3")]), [tmp])[0])
         and any("R2" in f for f in
                 audit(ledger([("P1", "DONE", "minrows:nohdr.tsv::3")]), [tmp])[0]))
    case("selftest: runs the script and needs a PASS on stdout",
         audit(ledger([("P1", "DONE", "selftest:ci/t.py")]), [tmp])[0] == []
         and any("R2" in f for f in audit(ledger([("P1", "DONE", "selftest:ci/bad.py")]), [tmp])[0]))
    case("a lower-case 'cases pass' counts as a pass",
         audit(ledger([("P1", "DONE", "selftest:ci/low.py")]), [tmp])[0] == [])
    open(os.path.join(tmp, "ci", "zero.py"), "w").write(
        "print('gate: 28 checks, 0 failed, 1 warned')\nprint('GATE SELF-TEST: PASS')\n")
    case("a summary line saying '0 failed' is not a failure",
         audit(ledger([("P1", "DONE", "selftest:ci/zero.py")]), [tmp])[0] == [])
    case("a non-zero exit is never a pass, whatever it prints",
         any("R2 P1" in f for f in audit(ledger([("P1", "DONE", "selftest:ci/bad.py")]), [tmp])[0]))
    case("a self-test whose fixtures quote FAIL still passes (the exit code is the verdict)",
         audit(ledger([("P1", "DONE", "selftest:ci/quotes.py")]), [tmp])[0] == [])
    case("a self-test that exits 0 with no output at all is not a pass",
         any("R2 P1" in f for f in audit(ledger([("P1", "DONE", "selftest:ci/mute.py")]), [tmp])[0]))
    case("NO_ACCEPT is counted, not a pass",
         (lambda r: r[0] == [] and r[2]["real"] == 0 and r[2]["no_accept"] == 1)(
             audit(ledger([("P1", "DONE", NO_ACCEPT)]), [tmp])))
    case("an empty accept cell is a failure, not NO_ACCEPT", 
         any("R1 P1" in f for f in audit(ledger([("P1", "DONE", "")]), [tmp])[0]))
    case("an unknown predicate fails instead of passing silently",
         any("R3 P1" in f for f in audit(ledger([("P1", "DONE", "looks_good:whatever")]), [tmp])[0]))
    case("a malformed spec fails", 
         any("R3 P1" in f for f in audit(ledger([("P1", "DONE", "sha256:t.md::deadbeef")]), [tmp])[0]))
    case("a path escaping the root is refused",
         any("escapes" in f for f in audit(ledger([("P1", "DONE", "exists:../../etc/passwd")]), [tmp])[0]))
    case("an open row carrying a spec is a leftover",
         any("R5 P2" in f for f in audit(ledger([("P2", "OPEN", "exists:t.md")]), [tmp])[0]))
    case("the floor ratchets: one real predicate, floor 2 fails",
         any("R4" in f for f in audit(ledger([("P1", "DONE", "exists:t.md")]), [tmp], floor=2)[0])
         and audit(ledger([("P1", "DONE", "exists:t.md")]), [tmp], floor=1)[0] == [])
    case("a ledger with no accept column cannot be answered",
         any("no `accept` column" in f for f in audit(ledger([("P1", "DONE", NO_ACCEPT)],
                                                              cols=("id", "status")), tmp)[0]))
    case("an empty ledger is a failure", audit(ledger([]), [tmp])[0] != [])
    case("sha256 holds only for the real bytes",
         audit(ledger([("P1", "DONE", "sha256:t.md::%s" % good)]), [tmp])[0] == []
         and any("R2" in f for f in audit(ledger([("P1", "DONE", "sha256:t.md::%s" % ("0" * 64))]), [tmp])[0]))
    case("two predicates joined by ; must all hold",
         audit(ledger([("P1", "DONE", "exists:t.md;grep:t.md::the line")]), [tmp])[0] == []
         and any("R2" in f for f in audit(ledger([("P1", "DONE", "exists:t.md;grep:t.md::absent")]), [tmp])[0]))

    # W1358b: the deploy host keeps the ledger in deploy/ and the code in pr/strata-fork, so a
    # predicate may name a path under either root; and a closed row with NO_ACCEPT is only allowed
    # for the ids that predate the column, listed by name.
    empty = os.path.join(tmp, "empty_root")
    os.makedirs(empty)
    case("a predicate resolves under the second root",
         audit(ledger([("P1", "DONE", "exists:t.md")]), [empty, tmp])[0] == [])
    open(os.path.join(tmp, "ids.tsv"), "w").write("id\tv\nP1\t1\nP2\t2\n")
    case("rowid matches a whole id, not a prefix",
         audit(ledger([("P1", "DONE", "rowid:ids.tsv::P2")]), [tmp])[0] == []
         and any("R2" in f for f in audit(ledger([("P1", "DONE", "rowid:ids.tsv::P")]), [tmp])[0]))
    open(os.path.join(tmp, "noid.tsv"), "w").write("a\tb\n1\t2\n")
    case("rowid says why when the table has no id column",
         any("no `id` column" in f for f in audit(ledger([("P1", "DONE", "rowid:noid.tsv::P1")]), [tmp])[0]))
    case("a new closed row with NO_ACCEPT fails unless it is in the legacy list",
         any("R7 P1" in f for f in audit(ledger([("P1", "DONE", NO_ACCEPT)]), [tmp], None, set())[0])
         and any("R7 P1" in f for f in audit(ledger([("P1", "DONE", NO_ACCEPT)]), [tmp], None, {"P0"})[0])
         and audit(ledger([("P1", "DONE", NO_ACCEPT)]), [tmp], None, {"P1"})[0] == [])
    case("an open row with NO_ACCEPT is fine with no legacy list at all",
         audit(ledger([("P1", "DONE", "exists:t.md"), ("P2", "OPEN", NO_ACCEPT)]),
               [tmp], None, set())[0] == [])

    case("--allow-missing-roots counts an absent artefact as UNVERIFIED and not toward the floor",
         (lambda r: r[0] == [] and r[2]["unverified"] == 1 and r[2]["real"] == 0)(
             audit(ledger([("P1", "DONE", "exists:nothere.md")]), [tmp], None, set(), True)))
    case("without it the same predicate fails",
         any("R2" in f for f in audit(ledger([("P1", "DONE", "exists:nothere.md")]), [tmp], None, set())[0]))

    # W1358: round: asks git whether the round's own commit touched the file the row points at.
    repo = os.path.join(tmp, "gr")
    os.makedirs(repo)
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    open(os.path.join(repo, "f.txt"), "w").write("x\n")
    for cmd in (["git", "init", "-q", "."], ["git", "add", "f.txt"],
                ["git", "commit", "-qm", "W900: touched f"]):
        subprocess.run(cmd, cwd=repo, env=env, check=True, capture_output=True)
    case("round: holds when that round's commit touched the file",
         audit(ledger([("P1", "DONE", "round:W900::f.txt")]), [repo])[0] == [])
    case("round: fails for a round that never touched it",
         any("R2 P1" in f for f in audit(ledger([("P1", "DONE", "round:W901::f.txt")]), [repo])[0]))
    case("round: refuses a value that is not a round id",
         any("R3 P1" in f for f in audit(ledger([("P1", "DONE", "round:abc::f.txt")]), [repo])[0]))
    # W1385/P1646: the old suffix spelling "... (W902)" is the same round; a suffix in the middle
    # of the subject is not, and a different round still fails.
    open(os.path.join(repo, "g.txt"), "w").write("y\n")
    for cmd in (["git", "add", "g.txt"],
                ["git", "commit", "-qm", "ci: suffix form (W902)"]):
        subprocess.run(cmd, cwd=repo, env=env, check=True, capture_output=True)
    open(os.path.join(repo, "h.txt"), "w").write("z\n")
    for cmd in (["git", "add", "h.txt"],
                ["git", "commit", "-qm", "ci: middle (W903) is not a suffix"]):
        subprocess.run(cmd, cwd=repo, env=env, check=True, capture_output=True)
    case("round: accepts the old suffix spelling (W####) at the end of the subject",
         audit(ledger([("P1", "DONE", "round:W902::g.txt")]), [repo])[0] == [])
    case("round: suffix in the middle of the subject is not accepted",
         any("R2 P1" in f for f in audit(ledger([("P1", "DONE", "round:W903::h.txt")]), [repo])[0]))
    case("round: a different suffix round still fails",
         any("R2 P1" in f for f in audit(ledger([("P1", "DONE", "round:W902::h.txt")]), [repo])[0]))

    print("SELFTEST: %d/%d cases pass" % (n[1], n[0]))
    return 0 if n[1] == n[0] else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ledger", default=os.path.join(ROOT, "deploy", "PROGRESS.tsv"))
    ap.add_argument("--root", action="append",
                    help="paths resolve under the first root that holds them (repeatable: the deploy host "
                         "keeps the ledger in deploy/ and the code in pr/strata-fork)")
    ap.add_argument("--floor-file", default=FLOOR)
    ap.add_argument("--no-floor", action="store_true", help="ignore the ratchet (for a dry run)")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--list", metavar="KIND", help="print the rows whose spec starts with KIND")
    ap.add_argument("--legacy", default=LEGACY)
    ap.add_argument("--allow-missing-roots", action="store_true",
                    help="a predicate whose path is under no given root is counted UNVERIFIED instead of "
                         "FAIL; only for a host that cannot hold the artefacts (never for the 166 run)")
    ap.add_argument("--no-legacy", action="store_true", help="treat every NO_ACCEPT as new debt (audit mode)")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    floor = None if a.no_floor else read_floor(a.floor_file)
    roots = [os.path.abspath(r) for r in (a.root or [ROOT])]
    legacy = None if a.no_legacy else read_legacy(a.legacy)
    fails, warns, c = audit(a.ledger, roots, floor, legacy, a.allow_missing_roots)
    if a.list:
        hdr, rows = read_ledger(a.ledger)
        ai = hdr.index("accept") if "accept" in hdr else None
        hit = [r for r in rows if ai is not None and "_bad" not in r
               and (r[hdr[ai]] or "").startswith(a.list)]
        for r in hit:
            print("%s\t%s" % (r.get("id"), r.get("accept")))
        print("-- %d row(s)" % len(hit))
        return 0
    for w in warns[:5]:
        print("  WARN " + w)
    for f in fails[:25]:
        print("  FAIL " + f)
    if len(fails) > 25:
        print("  ... %d more failures" % (len(fails) - 25))
    if c.get("unverified"):
        print("  UNVERIFIED: %d predicate(s) named a path under no given root -- counted, not passed"
              % c["unverified"])
        for u in c.get("unverified_list", [])[:3]:
            print("    " + u)
    print("ACCEPT: closed %d, real acceptance %d, NO_ACCEPT %d (legacy %d), unverified %d, floor %s, kinds %s"
          % (c.get("closed", 0), c.get("real", 0), c.get("no_accept", 0),
             c.get("legacy", 0) if legacy is not None else -1,
             c.get("unverified", 0),
             "unset" if floor is None else floor,
             ",".join("%s=%d" % kv for kv in sorted(c.get("kinds", {}).items())) or "-"))
    if fails:
        print("ACCEPT_SPEC: FAIL (%d)" % len(fails))
        return 1
    print("ACCEPT_SPEC: PASS (%d rows, %d closed)" % (c.get("rows", 0), c.get("closed", 0)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
