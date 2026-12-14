#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""evidence_mirror -- the ledger says a file proves the work; is that file on the deploy host?

W1378 / P1636.  `.gitignore:151` has claimed since W1323 that `albus/` is "mirrored to 166
(/home/albus/albus), referenced by ledger refs".  It was not: on 2026-12-15 the deploy host's
mirror held two round directories (w1321, w1323, 136 KB) while the checkout held 101, and the
ledger's `albus/w1373/ab_deploy_512.json` predicate could not be evaluated there at all --
`accept_spec` reported "under no given root" and, with `--allow-missing-roots`, counted the row
as *real acceptance 123 / unverified 1* instead of 124 / 0.  A predicate that only resolves on
the machine that wrote it is not a predicate; it is a memory of one.

Two legs, because the two failures are different:

  --check / --sync      run where the evidence is WRITTEN (the Windows checkout).  Enumerates
                        every `albus/...` path the ledger cites, compares md5 against the mirror
                        on the deploy host, and with --sync copies the difference over and
                        re-reads the hashes.  Needs ssh/scp; not part of any gate that must run
                        without a network.
  --dest-only           run where the evidence is READ (166).  Every cited path must exist under
                        the mirror root.  No comparison, no network -- this is the leg that goes
                        into `round_gate --status`, so the mirror cannot rot again silently.

The set to mirror is derived from the ledger, never from a directory listing: `albus/` is 432 MB
and 101 directories, and copying it wholesale would move someone's plan documents and scratch
runs to the deploy host to satisfy one predicate.  Only cited files move -- and a cited path that
does not exist locally is reported as a ledger defect, not as a missing copy.
"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

#: Top-level directories that are evidence rather than source.  Source trees (ci/, engine/,
#: terminal/, docs/, app/, tools/) resolve against the checkout on the deploy host and are not
#: this tool's business.
EVIDENCE_PREFIXES = ("albus",)

#: `accept` cell predicate grammar from accept_spec.py.  Path is the first argument for every
#: kind except `round`, whose first argument is the round id.
KINDS = ("exists", "grep", "sha256", "minrows", "rowid", "round", "selftest")


def md5_bytes(b):
    return hashlib.md5(b).hexdigest()


def md5_file(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cited_paths(ledger, prefixes=EVIDENCE_PREFIXES):
    """Every evidence path the ledger's `accept` column cites, deduplicated and sorted.

    Reads the column by *header name* when the ledger has one, falling back to position 11: the
    W1376 and W1377 rounds both wrote rows by appending, and one of them got the column count
    wrong, which a positional read would have hidden.
    """
    rows = []
    with io.open(ledger, encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            if not line.strip() or line.startswith("#"):
                continue
            rows.append(line.rstrip("\n").split("\t"))
    if not rows:
        return []
    head = rows[0]
    col = head.index("accept") if "accept" in head else (10 if len(head) > 10 else None)
    if col is None:
        return []
    out = set()
    for r in rows[1:]:
        if len(r) <= col:
            continue
        cell = r[col].strip()
        if not cell or cell == "NO_ACCEPT":
            continue
        for pred in cell.split(";"):
            pred = pred.strip()
            if ":" not in pred:
                continue
            kind, rest = pred.split(":", 1)
            if kind not in KINDS:
                continue
            args = rest.split("::")
            path = args[1] if kind == "round" and len(args) > 1 else args[0]
            path = path.split("!")[0].strip()
            if not path or path.startswith("/") or "\\" in path:
                continue
            if path.split("/")[0] in prefixes:
                out.add(path)
    return sorted(out)


def ref_paths(ledger, prefixes=EVIDENCE_PREFIXES):
    """Evidence paths named by the ledger's `ref` column (where the work lives).

    W1379/P1637: ledger_check C4 asks that every ref open in some known root, and on 166 the
    refs into albus/ failed ("opens in no known root") because the mirror only carried files the
    accept column cited.  Only paths that EXIST in the checkout are returned: 585 of 597 ref
    paths are historical and absent everywhere (they are grandfathered in ledger_check's
    baseline), and asking the deploy host to hold a file nobody has is not a criterion.
    """
    rows = [l.rstrip("\n").split("\t") for l in
            io.open(ledger, encoding="utf-8-sig", errors="replace")
            if l.strip() and not l.startswith("#")]
    if not rows:
        return []
    head = rows[0]
    col = head.index("ref") if "ref" in head else (9 if len(head) > 9 else None)
    if col is None:
        return []
    out = set()
    for r in rows[1:]:
        if len(r) <= col:
            continue
        for tok in re.split(r"[;,\s]+", r[col]):
            t = tok.strip().rstrip("/")
            if t and not t.startswith("/") and "\\" not in t and t.split("/")[0] in prefixes:
                out.add(t)
    return sorted(out)


def compare(local_root, dest_root, rels):
    """[(status, rel, detail)] with status in OK / MISSING / DRIFT / NO_LOCAL.

    NO_LOCAL is a ledger defect (the row cites a file nobody wrote), kept separate from MISSING
    (the file exists but was never copied) because the fixes differ: one is a new row, the other
    is `--sync`.
    """
    out = []
    for rel in rels:
        lp = os.path.join(local_root, rel)
        dp = os.path.join(dest_root, rel)
        if not os.path.isfile(lp):
            out.append(("NO_LOCAL", rel, "cited by the ledger but absent from the checkout"))
            continue
        a = md5_file(lp)
        if not os.path.isfile(dp):
            out.append(("MISSING", rel, "local %s" % a[:12]))
            continue
        b = md5_file(dp)
        out.append(("OK" if a == b else "DRIFT", rel,
                    "" if a == b else "local=%s dest=%s" % (a[:12], b[:12])))
    return out


def dest_only(dest_root, rels):
    """[(status, rel, detail)] -- existence only, for the deploy host."""
    out = []
    for rel in rels:
        dp = os.path.join(dest_root, rel)
        out.append(("OK", rel, "%d B" % os.path.getsize(dp)) if os.path.isfile(dp)
                   else ("MISSING", rel, "not under %s" % dest_root))
    return out


def compare_remote(local_root, dest, rels):
    """compare() against a `host:/path` dest -- the deploy host is not a local filesystem."""
    got = remote_md5(dest, rels)
    out = []
    for rel in rels:
        lp = os.path.join(local_root, rel)
        if not os.path.isfile(lp):
            out.append(("NO_LOCAL", rel, "cited by the ledger but absent from the checkout"))
            continue
        a = md5_file(lp)
        b = got.get(rel)
        if b is None:
            out.append(("MISSING", rel, "local %s" % a[:12]))
        elif a == b:
            out.append(("OK", rel, "matches %s" % a[:12]))
        else:
            out.append(("DRIFT", rel, "local=%s dest=%s" % (a[:12], b[:12])))
    return out


# ------------------------------------------------------------------ transport

def _is_remote(dest):
    """`host:/path` is remote; `C:/x` and `C:////x` are not.  The first version tested
    `len(dest) == 2 and dest[1] == ":"`, which only matched the bare drive letter "C:" and sent
    every other Windows path to ssh as a hostname -- the self-test caught it on the first run."""
    if re.match(r"^[A-Za-z]:[\\/]", dest):
        return False
    return re.match(r"^[^\\/:]+:", dest) is not None


def split_remote(dest):
    host, path = dest.split(":", 1)
    return host, path


def remote_md5(dest, rels):
    """{rel: md5 or None} for every rel, in one ssh call."""
    host, root = split_remote(dest)
    if not rels:
        return {}
    script = "\n".join(
        'p=%s; if [ -f "$p" ]; then md5sum "$p" | cut -d" " -f1; else echo MISSING; fi'
        % _shq(root.rstrip("/") + "/" + rel) for rel in rels)
    r = _ssh_script(host, script)
    if r.returncode != 0:
        raise RuntimeError("ssh %s: %s" % (host, (r.stderr or r.stdout).decode("utf-8", "replace").strip()[:300]))
    got = [l.strip() for l in r.stdout.decode("utf-8", "replace").splitlines() if l.strip()]
    if len(got) != len(rels):
        raise RuntimeError("md5 reply has %d lines for %d paths" % (len(got), len(rels)))
    return {rel: (None if v == "MISSING" else v) for rel, v in zip(rels, got)}


def _ssh_script(host, script, timeout=600):
    """Run `script` on host through `bash -s`, as bytes.

    Two measured facts, both of which look like a quoting bug and are not:
      1. the script must end with a newline -- `bash -s` reads until EOF and a two-line script
         without a terminator dies with "line 3: syntax error: unexpected end of file";
      2. the stdin must be BYTES.  subprocess text=True on Windows turns every \n into \r\n,
         so the remote bash receives `fi\r`, does not recognise the keyword, runs off the end
         and reports the same "unexpected end of file" -- a CRLF on the wire, not in the script.
    """
    if not script.endswith("\n"):
        script += "\n"
    return subprocess.run(["ssh", "-o", "ConnectTimeout=8", host, "bash -s"],
                          input=script.encode("utf-8"), capture_output=True, timeout=timeout)


def _shq(s):
    return "'" + s.replace("'", "'\\''") + "'"


def sync(local_root, dest, rels, backup=True):
    """Copy the given rels to dest (local dir or host:dir).  Returns [(rel, how)].

    Overwrites are backed up first (W765): the deploy host's copy of an evidence file is what a
    previous round *verified against*, so replacing it without keeping the old bytes destroys the
    only record of what that round actually judged.
    """
    moved = []
    remote = _is_remote(dest)
    host, droot = split_remote(dest) if remote else (None, dest)
    stamp = __import__("time").strftime("%Y%m%d_%H%M%S")
    for rel in rels:
        lp = os.path.join(local_root, rel)
        if not os.path.isfile(lp):
            moved.append((rel, "skipped: no local file"))
            continue
        if remote:
            ddir = os.path.dirname(droot.rstrip("/") + "/" + rel)
            subprocess.run(["ssh", "-o", "ConnectTimeout=8", host,
                            "mkdir -p %s" % _shq(ddir)], check=True,
                           capture_output=True, text=True, timeout=120)
            if backup:
                cur = os.path.dirname(rel)
                subprocess.run(["ssh", "-o", "ConnectTimeout=8", host,
                                "p=%s; [ -f \"$p\" ] && { mkdir -p %s; cp -p \"$p\" %s; }; true"
                                % (_shq(droot.rstrip("/") + "/" + rel),
                                   _shq(droot.rstrip("/") + "/_bak_" + stamp + ("/" + cur if cur else "")),
                                   _shq(droot.rstrip("/") + "/_bak_" + stamp + "/" + rel))],
                               capture_output=True, text=True, timeout=120)
            r = subprocess.run(["scp", "-o", "ConnectTimeout=8", "-p", lp,
                                "%s:%s" % (host, droot.rstrip("/") + "/" + rel)],
                               capture_output=True, text=True, timeout=600)
            if r.returncode != 0:
                raise RuntimeError("scp %s: %s" % (rel, (r.stderr or r.stdout).strip()[:300]))
            moved.append((rel, "copied to %s:%s" % (host, droot)))
        else:
            dp = os.path.join(droot, rel)
            os.makedirs(os.path.dirname(dp) or droot, exist_ok=True)
            if backup and os.path.isfile(dp):
                bp = os.path.join(droot, "_bak_" + stamp, rel)
                os.makedirs(os.path.dirname(bp), exist_ok=True)
                shutil.copy2(dp, bp)
            tmp = dp + ".new"
            shutil.copy2(lp, tmp)
            os.replace(tmp, dp)
            moved.append((rel, "copied to %s" % dp))
    return moved


# ------------------------------------------------------------------ self-test

def _selftest():
    n = 0

    def eq(what, got, want):
        nonlocal n
        n += 1
        if got != want:
            raise SystemExit("SELFTEST FAIL %s: got %r want %r" % (what, got, want))

    tmp = tempfile.mkdtemp(prefix="evmir_")
    try:
        local = os.path.join(tmp, "local")
        dest = os.path.join(tmp, "dest")
        for d in (os.path.join(local, "albus", "w1"), os.path.join(dest, "albus")):
            os.makedirs(d)

        # a ledger with a header, one evidence pred, one source pred, one NO_ACCEPT row
        led = os.path.join(tmp, "PROGRESS.tsv")
        cols = ["round", "id", "problem", "round_done", "kind", "n1", "n2", "status",
                "note", "ref", "accept"]
        with io.open(led, "w", encoding="utf-8", newline="\n") as f:
            f.write("\t".join(cols) + "\n")
            f.write("\t".join(["W1", "P1", "x", "W1", "工作", "1", "1", "DONE", "n",
                               "ci/x.py", "grep:albus/w1/a.json::\"target\""]) + "\n")
            f.write("\t".join(["W1", "P2", "y", "W1", "工作", "1", "1", "DONE", "n",
                               "ci/y.py", "exists:ci/y.py;minrows:albus/w1/t.tsv::3"]) + "\n")
            f.write("\t".join(["W1", "P3", "z", "W1", "工作", "1", "0", "OPEN", "n",
                               "albus/w9/b.json", "NO_ACCEPT"]) + "\n")
        eq("only evidence prefixes, deduplicated", cited_paths(led),
           ["albus/w1/a.json", "albus/w1/t.tsv"])

        with io.open(os.path.join(local, "albus", "w1", "a.json"), "w", encoding="utf-8", newline="") as f:
            f.write('{"target": 1}\n')
        with io.open(os.path.join(local, "albus", "w1", "t.tsv"), "w", encoding="utf-8", newline="") as f:
            f.write("h\n1\n2\n3\n")

        c = {rel: s for s, rel, _ in compare(local, dest, cited_paths(led))}
        eq("never copied -> MISSING", (c["albus/w1/a.json"], c["albus/w1/t.tsv"]),
           ("MISSING", "MISSING"))

        sync(local, dest, ["albus/w1/a.json", "albus/w1/t.tsv"], backup=False)
        c = {rel: s for s, rel, _ in compare(local, dest, cited_paths(led))}
        eq("after sync -> OK", set(c.values()), {"OK"})

        with io.open(os.path.join(local, "albus", "w1", "a.json"), "a", encoding="utf-8", newline="") as f:
            f.write(" ")          # one byte is a different claim
        c = {rel: s for s, rel, _ in compare(local, dest, cited_paths(led))}
        eq("one byte changed -> DRIFT", c["albus/w1/a.json"], "DRIFT")

        # a cited file nobody wrote is a ledger defect, not a missing copy
        rels = cited_paths(led) + ["albus/w9/b.json"]
        c = {rel: s for s, rel, _ in compare(local, dest, rels)}
        eq("cited but never written -> NO_LOCAL", c["albus/w9/b.json"], "NO_LOCAL")

        # overwrite keeps the old bytes (W765)
        sync(local, dest, ["albus/w1/a.json"], backup=True)
        baks = [d for d in os.listdir(dest) if d.startswith("_bak_")]
        eq("overwrite leaves a backup dir", len(baks), 1)
        kept = os.path.join(dest, baks[0], "albus", "w1", "a.json")
        eq("backup holds the previous bytes",
           md5_file(kept), md5_bytes(b'{"target": 1}\n'))

        # deploy-host leg: existence only, and it does not need the local file
        eq("dest-only sees the synced file",
           [s for s, _, _ in dest_only(dest, ["albus/w1/a.json"])], ["OK"])
        eq("dest-only flags a hole",
           [s for s, _, _ in dest_only(dest, ["albus/w9/b.json"])], ["MISSING"])

        # a path escaping the root must not be mirrored at all
        eq("absolute paths ignored", cited_paths(led), ["albus/w1/a.json", "albus/w1/t.tsv"])
        with io.open(led, "a", encoding="utf-8") as f:
            f.write("\t".join(["W1", "P4", "q", "W1", "工作", "1", "1", "DONE", "n",
                               "x", "exists:/etc/passwd"]) + "\n")
        eq("absolute evidence path never enters the set", cited_paths(led),
           ["albus/w1/a.json", "albus/w1/t.tsv"])

        # transport classification: "C:/x" is a drive, not a host.  Getting this wrong sent every
        # Windows path to ssh as a hostname (caught on the first real run, 2026-12-15).
        eq("windows drive path is local", _is_remote("C:/Users/x"), False)
        eq("bare drive is local", _is_remote("C:/"), False)
        eq("host:/root is remote", _is_remote("albus@192.168.50.166:/home/albus"), True)
        eq("ssh alias is remote", _is_remote("gate166:/home/albus"), True)

        # a ledger whose rows are short (the W1376/W1377 append hazard) must not crash
        with io.open(os.path.join(tmp, "short.tsv"), "w", encoding="utf-8") as f:
            f.write("\t".join(cols) + "\n")
            f.write("W1\tP5\tshort\n")
        eq("short row skipped, not fatal", cited_paths(os.path.join(tmp, "short.tsv")), [])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("SELFTEST ok %d/%d" % (n, n))
    return 0


# ------------------------------------------------------------------ cli

def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ledger", default="deploy/PROGRESS.tsv")
    ap.add_argument("--local", default=".", help="checkout root the ledger paths are relative to")
    ap.add_argument("--dest", default="albus@192.168.50.166:/home/albus",
                    help="the root that mirrors the checkout (`albus/` lives under it), as "
                         "`host:/path` or a plain directory; the same root accept_spec takes")
    ap.add_argument("--prefix", action="append", default=None,
                    help="evidence prefix to mirror (default: albus)")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--sync", action="store_true")
    ap.add_argument("--dest-only", action="store_true",
                    help="deploy host leg: existence under --dest, no comparison, no network")
    ap.add_argument("--json", default=None)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--self-test", dest="selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        return _selftest()

    prefixes = tuple(a.prefix) if a.prefix else EVIDENCE_PREFIXES
    if not os.path.isfile(a.ledger):
        print("EVIDENCE_MIRROR: FAIL no ledger at %s" % a.ledger)
        return 2
    rels = cited_paths(a.ledger, prefixes)
    # W1379/P1637: refs that exist in the checkout join the compare/sync set; absent refs are
    # history (see ref_paths).  The dest-only leg keeps to the cited set: it has no checkout to
    # filter by, and ledger_check C4 is the check that owns refs on that host.
    refs = [r for r in ref_paths(a.ledger, prefixes)
            if os.path.isfile(os.path.join(a.local, r))]
    checked = rels if a.dest_only else sorted(set(rels) | set(refs))
    if not checked:
        print("EVIDENCE_MIRROR: PASS (no evidence path cited by %s)" % a.ledger)
        return 0

    if a.dest_only:
        rows = dest_only(a.dest, checked)
    else:
        def _cmp():
            return (compare_remote(a.local, a.dest, checked) if _is_remote(a.dest)
                    else compare(a.local, a.dest, checked))
        rows = _cmp()
        if a.sync:
            todo = [rel for st, rel, _ in rows if st in ("MISSING", "DRIFT")]
            if todo:
                for rel, how in sync(a.local, a.dest, todo):
                    print("  sync: %s -- %s" % (rel, how))
                # re-read through the same comparison instead of trusting the copy (and instead of
                # a second code path that could disagree about what OK means)
                rows = _cmp()

    bad = [r for r in rows if r[0] != "OK"]
    for st, rel, det in bad:
        print("%-9s %s  %s" % (st, rel, det))
    if not a.quiet:
        for st, rel, det in rows:
            if st == "OK":
                print("%-9s %s  %s" % (st, rel, det))
    counts = {}
    for st, _, _ in rows:
        counts[st] = counts.get(st, 0) + 1
    print("EVIDENCE_MIRROR: ok=%d missing=%d drift=%d no_local=%d (%d cited)" % (
        counts.get("OK", 0), counts.get("MISSING", 0), counts.get("DRIFT", 0),
        counts.get("NO_LOCAL", 0), len(rows)))
    if a.json:
        with io.open(a.json, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"ledger": a.ledger, "dest": a.dest, "rows": [
                {"status": s, "path": p, "detail": d} for s, p, d in rows]}, f, indent=1)
    if any(s == "NO_LOCAL" for s, _, _ in rows):
        print("  a cited path that does not exist in the checkout is a ledger defect: "
              "fix the row or write the artefact")
        return 3
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
