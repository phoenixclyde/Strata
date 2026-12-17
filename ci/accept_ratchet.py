#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""accept_ratchet -- the accept-coverage ratchet has to be checked against its own history.

W1358 added two files that turn "is this closed row really done" into coverage:

  ci/ACCEPT_FLOOR.tsv    R4: the number of closed rows carrying a real predicate may not fall
                         below `floor`
  ci/ACCEPT_LEGACY.tsv   R7: a closed row with NO_ACCEPT must be named here; the header says
                         "this file may only shrink"

Both files ride in the same commit as the rule they constrain, and nothing compared them with
their own history.  Two one-line bypasses therefore passed the gate green:

  * append a new closed row with NO_ACCEPT and add its id to ACCEPT_LEGACY.tsv -- R7 asks only
    "is the id in the legacy set", so the grandfather clause is self-served;
  * lower the number in ACCEPT_FLOOR.tsv -- R4 asks only "real >= floor" of the same file.

And a stale legacy entry (row since given a real predicate, or removed) stayed invisible forever.

This tool reads both files at every revision that touched them (history of --repo HEAD) and then
checks the working tree against the ledger:

  F1  floor is non-decreasing across every revision touching ci/ACCEPT_FLOOR.tsv
  F2  the floor at HEAD is an integer and <= the closed rows carrying a real predicate
  L1  the legacy id set can only shrink: every revision's ids are a subset of the previous one
  L2  every legacy id is a ledger row, closed, with accept exactly NO_ACCEPT -- and the legacy
      status column matches the ledger status
  L3  every legacy line carries a non-empty reason in its third column
  L4  every closed NO_ACCEPT row in the ledger is named in legacy (R7, restated so this checker
      stands alone)
  L5  every closed row has a non-empty accept cell (R1, same reason)
  L6  the ledger has at least one closed row and the two ratchet files exist

Usage:
    python3 ci/accept_ratchet.py --self-test
    python3 ci/accept_ratchet.py --repo <checkout> --ledger <deploy/PROGRESS.tsv>
"""
import argparse
import io
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FLOOR_REL = "ci/ACCEPT_FLOOR.tsv"
LEGACY_REL = "ci/ACCEPT_LEGACY.tsv"
CLOSED = ("DONE", "DONE_NEG")
NO_ACCEPT = "NO_ACCEPT"


def _git_env():
    """A gate may itself be called from a git hook: GIT_DIR there points at the bare gate repo.
    Drop every GIT_* so `git -C <path>` always talks to the repository named by the path."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["LC_ALL"] = "C"
    return env


def git(repo, *args):
    return subprocess.run(["git", "-C", repo] + list(args), capture_output=True, text=True,
                          env=_git_env(), timeout=600)


def parse_floor_text(text):
    for line in text.splitlines():
        if line.startswith("floor\t"):
            return int(line.split("\t")[1].strip())
    raise ValueError("no floor<TAB>N line")


def parse_legacy_text(text):
    """-> list of (id, status, why); comments and the `id\tstatus\twhy` header are skipped."""
    out = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip("\ufeff").startswith("#"):
            continue
        c = line.split("\t")
        if c[0].strip() == "id":
            continue
        rid = c[0].strip()
        if not rid:
            continue
        st = c[1].strip() if len(c) > 1 else ""
        why = c[2].strip() if len(c) > 2 else ""
        out.append((rid, st, why))
    return out


def read_ledger(path):
    lines = [l for l in io.open(path, encoding="utf-8-sig", errors="replace").read().splitlines()
             if l.strip()]
    if not lines:
        return None, None
    hdr = lines[0].split("\t")
    rows = []
    for l in lines[1:]:
        c = l.split("\t")
        if len(c) != len(hdr):
            rows.append({"_bad": l})
            continue
        rows.append(dict(zip(hdr, c)))
    return hdr, rows


def _history_file(repo, rel, ref):
    r = git(repo, "rev-list", "--reverse", ref, "--", rel)
    if r.returncode != 0:
        raise RuntimeError("git rev-list failed: " + (r.stderr or r.stdout).strip()[:200])
    out = []
    for sha in [x for x in r.stdout.split() if x]:
        s = git(repo, "show", "%s:%s" % (sha, rel))
        out.append((sha, s.stdout if s.returncode == 0 else None))
    return out


def _worktree_text(repo, rel):
    p = os.path.join(repo, rel)
    if not os.path.isfile(p):
        return None
    return io.open(p, encoding="utf-8-sig", errors="replace").read()


def verify(repo, ledger, ref="HEAD"):
    """-> (fails, stats).  Never raises for a data problem."""
    fails = []
    stats = {}
    if not os.path.isdir(os.path.join(repo, ".git")):
        return ["repo is not a git checkout: %s" % repo], stats
    if not os.path.isfile(ledger):
        return ["ledger is missing: %s" % ledger], stats

    # ---- floor history (F1) and legacy history (L1)
    fseq = []          # (label, value)
    lseq = []          # (label, list of (id,status,why))
    try:
        for sha, text in _history_file(repo, FLOOR_REL, ref):
            if text is None:
                fails.append("F1 floor file unreadable at %s" % sha[:10])
                continue
            try:
                fseq.append((sha[:10], parse_floor_text(text)))
            except ValueError as e:
                fails.append("F1 floor file malformed at %s: %s" % (sha[:10], e))
        for sha, text in _history_file(repo, LEGACY_REL, ref):
            if text is None:
                fails.append("L1 legacy file unreadable at %s" % sha[:10])
                continue
            lseq.append((sha[:10], parse_legacy_text(text)))
    except RuntimeError as e:
        return [str(e)], stats

    wf = _worktree_text(repo, FLOOR_REL)
    wl = _worktree_text(repo, LEGACY_REL)
    if wf is None:
        fails.append("F2 %s is missing from the working tree" % FLOOR_REL)
    else:
        try:
            fv = parse_floor_text(wf)
            # append the working tree as an extra step when it differs from the last revision
            if not fseq or fseq[-1][1] != fv or _worktree_text(repo, FLOOR_REL) != _last_text(repo, FLOOR_REL, ref):
                fseq.append(("ext::worktree", fv))
        except ValueError as e:
            fails.append("F2 %s in the working tree is malformed: %s" % (FLOOR_REL, e))
    if wl is None:
        fails.append("L1 %s is missing from the working tree" % LEGACY_REL)
    else:
        wl_rows = parse_legacy_text(wl)
        if not lseq or wl_rows != lseq[-1][1] or wl != _last_text(repo, LEGACY_REL, ref):
            lseq.append(("ext::worktree", wl_rows))

    if not fseq:
        fails.append("F1 no committed history for %s" % FLOOR_REL)
    drops = 0
    for (pa, pv), (ca, cv) in zip(fseq, fseq[1:]):
        if cv < pv:
            drops += 1
            fails.append("F1 floor dropped %d -> %d at %s (previous %s)" % (pv, cv, ca, pa))
    adds = 0
    for (pa, pv), (ca, cv) in zip(lseq, lseq[1:]):
        prev_ids = {x[0] for x in pv}
        cur_ids = {x[0] for x in cv}
        extra = sorted(cur_ids - prev_ids)
        if extra:
            adds += len(extra)
            fails.append("L1 legacy grew at %s (previous %s): added %s -- appending an id bypasses R7"
                         % (ca, pa, ", ".join(extra[:8]) + (" ..." if len(extra) > 8 else "")))

    # ---- current state vs ledger
    hdr, rows = read_ledger(ledger)
    if not hdr:
        return fails + ["L6 ledger is empty: %s" % ledger], stats
    for need in ("id", "status", "accept"):
        if need not in hdr:
            return fails + ["L6 ledger has no `%s` column" % need], stats

    closed = real = noacc = 0
    closed_noacc = set()
    status_of = {}
    accept_of = {}
    for r in rows:
        if "_bad" in r:
            fails.append("L6 malformed ledger row: %s" % r["_bad"][:100])
            continue
        rid, st, acc = r["id"].strip(), r["status"].strip(), (r["accept"] or "").strip()
        status_of[rid] = st
        accept_of[rid] = acc
        if st in CLOSED:
            closed += 1
            if not acc:
                fails.append("L5 %s (%s) has an empty accept cell" % (rid, st))
            elif acc == NO_ACCEPT:
                noacc += 1
                closed_noacc.add(rid)
            else:
                real += 1
    if closed == 0:
        fails.append("L6 ledger has no closed row -- an empty scan is not a pass")

    legacy_rows = parse_legacy_text(wl) if wl is not None else []
    legacy_ids = {x[0] for x in legacy_rows}
    if len(legacy_ids) != len(legacy_rows):
        fails.append("L2 legacy file names an id more than once")
    for rid, st, why in legacy_rows:
        if not why:
            fails.append("L3 legacy id %s has no reason in column 3" % rid)
        if rid not in status_of:
            fails.append("L2 stale legacy id %s: not a row in the ledger" % rid)
            continue
        if status_of[rid] not in CLOSED:
            fails.append("L2 legacy id %s row status is %s, not closed" % (rid, status_of[rid]))
        if accept_of[rid] != NO_ACCEPT:
            fails.append("L2 stale legacy id %s: row now carries accept %r -- drop it from legacy"
                         % (rid, accept_of[rid][:60]))
        if st and st != status_of[rid]:
            fails.append("L2 legacy id %s status column says %s but ledger says %s"
                         % (rid, st, status_of[rid]))
    for rid in sorted(closed_noacc - legacy_ids):
        fails.append("L4 %s is closed with NO_ACCEPT and is not in legacy (R7)" % rid)

    floor_val = None
    if wf is not None:
        try:
            floor_val = parse_floor_text(wf)
            if floor_val > real:
                fails.append("F2 floor %d exceeds the closed rows carrying a real predicate (%d)"
                             % (floor_val, real))
        except ValueError:
            pass

    stats = {
        "rows": len(rows), "closed": closed, "real": real, "no_accept": noacc,
        "legacy_rows": len(legacy_rows), "legacy_closed_noacc": len(closed_noacc),
        "stale": len(legacy_ids - closed_noacc),
        "floor": floor_val,
        "floor_first": fseq[0][1] if fseq else None, "floor_last": fseq[-1][1] if fseq else None,
        "floor_revs": len(fseq), "floor_drops": drops,
        "legacy_first": len(lseq[0][1]) if lseq else None,
        "legacy_last": len(lseq[-1][1]) if lseq else None,
        "legacy_revs": len(lseq), "legacy_added": adds,
    }
    return fails, stats


def _last_text(repo, rel, ref):
    s = git(repo, "show", "%s:%s" % (ref, rel))
    return s.stdout if s.returncode == 0 else None


def self_test():
    n = [0, 0]

    def case(name, cond, detail=""):
        n[0] += 1
        if cond:
            n[1] += 1
            print("  ok   %s" % name)
        else:
            print("  FAIL %s %s" % (name, detail))

    def mk(floors, legacies, ledger_rows, ledger_header="block\tid\tstatus\taccept"):
        repo = tempfile.mkdtemp()
        git(repo, "init", "-q")
        with io.open(os.path.join(repo, "t.md"), "w", encoding="utf-8", newline="\n") as f:
            f.write("ok\n")
        assert len(floors) == len(legacies)
        for i, (fl, lg) in enumerate(zip(floors, legacies)):
            p = os.path.join(repo, "ci")
            os.makedirs(p, exist_ok=True)
            with io.open(os.path.join(p, "ACCEPT_FLOOR.tsv"), "w", encoding="utf-8", newline="\n") as f:
                f.write("# floor ratchet\nfloor\t%d\n" % fl)
            with io.open(os.path.join(p, "ACCEPT_LEGACY.tsv"), "w", encoding="utf-8", newline="\n") as f:
                f.write("# legacy\nid\tstatus\twhy\n")
                for rid, st, why in lg:
                    f.write("%s\t%s\t%s\n" % (rid, st, why))
            git(repo, "add", "-A")
            c = git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "fixture %d" % (i + 1))
            if c.returncode != 0:
                raise RuntimeError(c.stderr)
        led = os.path.join(repo, "ledger.tsv")
        with io.open(led, "w", encoding="utf-8", newline="\n") as f:
            f.write(ledger_header + "\n")
            for r in ledger_rows:
                f.write("\t".join(r) + "\n")
        return repo, led

    GOOD_LEDGER = [("x", "A", "DONE", "NO_ACCEPT"), ("x", "B", "DONE", "grep:t.md::ok"),
                   ("x", "C", "DONE_NEG", "grep:t.md::ok"), ("x", "O", "OPEN", "NO_ACCEPT")]

    repo, led = mk([1, 2], [[("A", "DONE", "lost"), ("B", "DONE", "lost")],
                            [("A", "DONE", "lost")]], GOOD_LEDGER)
    f, s = verify(repo, led)
    case("clean history passes (floor rises, legacy shrinks, legacy matches closed NO_ACCEPT)",
         f == [] and s.get("real") == 2 and s.get("floor") == 2 and s.get("stale") == 0, (f, s))

    repo, led = mk([2, 2], [[("A", "DONE", "lost")], [("A", "DONE", "lost")]], GOOD_LEDGER)
    f, _ = verify(repo, led)
    case("a flat floor is allowed (non-decreasing)", f == [], f)

    repo, led = mk([2, 1], [[("A", "DONE", "lost")], [("A", "DONE", "lost")]], GOOD_LEDGER)
    f, _ = verify(repo, led)
    case("a floor drop fails and names F1", any("F1" in x and "dropped" in x for x in f), f)

    repo, led = mk([1, 2], [[("A", "DONE", "lost")], [("A", "DONE", "lost"), ("B", "DONE", "lost")]],
                   [("x", "A", "DONE", "NO_ACCEPT"), ("x", "B", "DONE", "NO_ACCEPT"),
                    ("x", "C", "DONE", "grep:t.md::ok")])
    f, _ = verify(repo, led)
    case("a legacy id appended later fails L1 and names the id",
         any("L1" in x and "B" in x for x in f), f)

    repo, led = mk([1, 1], [[("A", "DONE", "lost")], [("A", "DONE", "lost")]],
                   [("x", "A", "DONE", "grep:t.md::ok"), ("x", "B", "DONE", "grep:t.md::ok"),
                    ("x", "C", "DONE_NEG", "grep:t.md::ok"), ("x", "O", "OPEN", "NO_ACCEPT")])
    f, _ = verify(repo, led)
    case("a legacy id whose row now has a real predicate is stale (L2)",
         any("L2" in x and "stale" in x and "A" in x for x in f), f)

    repo, led = mk([1, 1], [[("X", "DONE", "lost")], [("X", "DONE", "lost")]], GOOD_LEDGER)
    f, _ = verify(repo, led)
    case("a legacy id that is not a ledger row fails L2", any("L2" in x and "X" in x for x in f), f)

    repo, led = mk([0, 0], [[], [("A", "DONE", "lost")]],
                   [("x", "A", "OPEN", "NO_ACCEPT"), ("x", "B", "DONE", "grep:t.md::ok")])
    f, _ = verify(repo, led)
    case("a legacy id whose row is not closed fails L2",
         any("L2" in x and "not closed" in x for x in f), f)

    repo, led = mk([0, 0], [[("A", "DONE", "lost")], [("A", "DONE", "")]],
                   [("x", "A", "DONE", "NO_ACCEPT"), ("x", "B", "DONE", "grep:t.md::ok")])
    f, _ = verify(repo, led)
    case("a legacy line whose reason was emptied fails L3",
         any("L3" in x and "A" in x for x in f), f)

    repo, led = mk([0, 1], [[], []],
                   [("x", "A", "DONE", "NO_ACCEPT"), ("x", "B", "DONE", "grep:t.md::ok")])
    f, _ = verify(repo, led)
    case("a closed NO_ACCEPT row missing from legacy fails L4", any("L4" in x and "A" in x for x in f), f)

    repo, led = mk([0, 0], [[], []], [("x", "A", "DONE", "")])
    f, _ = verify(repo, led)
    case("a closed row with an empty accept cell fails L5", any("L5" in x and "A" in x for x in f), f)

    repo, led = mk([2, 2], [[("A", "DONE", "lost")], [("A", "DONE", "lost")]], GOOD_LEDGER)
    f, _ = verify(repo, led)
    case("floor above the real predicate count fails F2 (fixture floors 2 vs 2 ok)",
         f == [], f)
    repo, led = mk([3, 3], [[("A", "DONE", "lost")], [("A", "DONE", "lost")]], GOOD_LEDGER)
    f, _ = verify(repo, led)
    case("floor above real fails F2", any("F2" in x and "3" in x for x in f), f)

    repo, led = mk([2, 2], [[("A", "DONE", "lost")], [("A", "DONE", "lost")]], GOOD_LEDGER)
    # working tree floor edited without a commit: still checked as the final step
    with io.open(os.path.join(repo, "ci", "ACCEPT_FLOOR.tsv"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# floor ratchet\nfloor\t1\n")
    f, _ = verify(repo, led)
    case("an uncommitted floor drop in the worktree is caught too",
         any("F1" in x and "dropped" in x for x in f), f)

    repo, led = mk([0, 0], [[("A", "DONE", "lost")], [("A", "DONE", "lost")]], [])
    f, _ = verify(repo, led)
    case("a ledger with no closed row fails L6", any("L6" in x for x in f), f)

    repo, led = mk([0, 0], [[("A", "DONE", "lost")], [("A", "DONE", "lost")]], GOOD_LEDGER)
    f, _ = verify(repo, os.path.join(repo, "no-such-ledger.tsv"))
    case("a missing ledger fails", any("missing" in x for x in f), f)

    ng = tempfile.mkdtemp()
    f, _ = verify(ng, os.path.join(ng, "x.tsv"))
    case("a directory that is not a git checkout fails instead of passing",
         any("not a git checkout" in x for x in f), f)

    print("SELFTEST: %d/%d cases pass" % (n[1], n[0]))
    return 0 if n[1] == n[0] else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=ROOT, help="git checkout holding ci/ACCEPT_FLOOR.tsv and ci/ACCEPT_LEGACY.tsv")
    ap.add_argument("--ledger", default=os.path.join(ROOT, "deploy", "PROGRESS.tsv"))
    ap.add_argument("--ref", default="HEAD")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    fails, s = verify(os.path.abspath(a.repo), os.path.abspath(a.ledger), a.ref)
    for f in fails[:25]:
        print("  FAIL " + f)
    if len(fails) > 25:
        print("  ... %d more failures" % (len(fails) - 25))
    if fails:
        print("ACCEPT_RATCHET: FAIL (%d)" % len(fails))
        return 1
    pct = (100.0 * s["real"] / s["closed"]) if s.get("closed") else 0.0
    print("ACCEPT_RATCHET: PASS (floor %s->%s over %d revs monotonic, drops=%d; legacy %s->%s over %d "
          "revs, added=%d; legacy entries %d all closed NO_ACCEPT=%d stale=%d; closed %d real %d "
          "(%.1f pct of closed))"
          % (s["floor_first"], s["floor_last"], s["floor_revs"], s["floor_drops"],
             s["legacy_first"], s["legacy_last"], s["legacy_revs"], s["legacy_added"],
             s["legacy_rows"], s["legacy_closed_noacc"], s["stale"], s["closed"], s["real"], pct))
    return 0


if __name__ == "__main__":
    sys.exit(main())
