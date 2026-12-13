#!/usr/bin/env python3
"""A deploy needs a receipt saying an independent gate run saw this exact commit.

The gate is a pre-receive hook in the 166 gate repo (`/home/albus/strata166/gate/strata-gate.git`):
it unpacks the pushed tree, runs `ci/round_gate.py --ci` there, and writes
`receipts/<sha>.json`.  Nothing in a working copy can forge one, which is the point -- the
local run has been the only run twice (W1018: evidence files not in git; W1027: Actions
disabled and nobody noticed for five pushes).

Two things this refuses:

  * no receipt for the sha          -> the commit was never pushed to the gate repo;
  * receipt but gate scripts differ -> the gate was edited after the receipt was written, so
                                       the green does not describe the gate we have now.

Usage: gate_receipt.py [--sha SHA] [--receipts DIR] [--quiet]
Exit: 0 ok, 3 no receipt, 4 stale receipt (gate changed), 5 malformed
"""
import argparse
import hashlib
import json
import os
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULT_RECEIPTS = "/home/albus/strata166/gate/strata-gate.git/receipts"

# The gate files a receipt must vouch for.  Read from ci/GATE_FILES.tsv, not hard-coded: the hook
# has its own copy of nothing now, it reads the same file out of the pushed tree, so a component
# added to the gate cannot be left unsigned.  A missing file falls back to the seven that existed
# before W1366, so an older tree still gets an answer instead of a crash.
GATE_FILES_TSV = HERE / "GATE_FILES.tsv"
FALLBACK_GATE_FILES = ["ci/round_gate.py", "ci/report_lint.py", "ci/bundle_budget/bundle.py",
                       "ci/test_cfg_verdict.py", "ci/selftest_pin.py", "ci/repack_ab/verify.py",
                       "ci/prefill_phases/phases.py"]


def gate_files():
    if GATE_FILES_TSV.is_file():
        out = []
        with open(GATE_FILES_TSV, encoding="utf-8-sig") as f:
            for line in f.read().splitlines():
                if not line.strip() or line.startswith("#"):
                    continue
                path = line.split("\t")[0].strip()
                if path:
                    out.append(path)
        if out:
            return out
    return list(FALLBACK_GATE_FILES)


GATE_FILES = gate_files()


def _git(args, root):
    """`git -C` is not enough on its own: inside a hook GIT_DIR overrides it (the pre-receive
    comment says so, and it cost a push when `git describe` talked to the bare repo instead of the
    unpacked tree).  Scrubbed here so this file behaves the same in a hook and out of one."""
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("GIT_"):
            del env[k]
    return subprocess.run(["git", "-C", str(root)] + list(args), capture_output=True, env=env)


def head(root):
    r = _git(["rev-parse", "HEAD"], root)
    return r.stdout.strip().decode() if r.returncode == 0 else ""


def current_hashes(root):
    """The gate scripts as the *commit* has them, not as this working copy has them.

    The receipt is written from a `git archive` of the pushed commit, so its hashes are hashes of
    blobs in the repository.  Reading the working tree compares two different byte streams and the
    answer is decided by the checkout, not by the gate: measured W1366, `core.autocrlf=true` on the
    Windows host makes ci/round_gate.py 34,319 bytes with CRLF while the blob is 33,771 bytes with
    LF -- `74cb38ef…` against `6bc96106…`, and the receipt for 3362f9516 carries the latter.  The
    verdict was "stale -- gate changed after the receipt" for a gate nobody had changed, and it
    would say it for every commit, because the mismatch belongs to the checkout.

    A path that is not in HEAD falls back to the working tree -- that is a gate file added but not
    yet committed, and pretending it is "missing" would be the other kind of wrong answer.
    """
    out = {}
    for f in GATE_FILES:
        r = _git(["show", "HEAD:%s" % f], root)
        if r.returncode == 0:
            out[f] = hashlib.md5(r.stdout).hexdigest()
            continue
        p = pathlib.Path(root) / f
        out[f] = hashlib.md5(p.read_bytes()).hexdigest() if p.exists() else "missing"
    return out


def self_test():
    """Two fixtures, both about which bytes the answer comes from."""
    import shutil
    import tempfile

    tmp = tempfile.mkdtemp(prefix="gr-")
    bad = 0
    try:
        root = pathlib.Path(tmp) / "r"
        root.mkdir()
        _git(["init", "-q", "."], root)
        f = GATE_FILES[0]
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_bytes(b"line one\nline two\n")
        _git(["-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], root)
        _git(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"], root)
        blob_md5 = hashlib.md5(b"line one\nline two\n").hexdigest()

        # the checkout rewrites the line endings; the answer must not move with it
        (root / f).write_bytes(b"line one\r\nline two\r\n")
        got = current_hashes(root)[f]
        ok = got == blob_md5
        print("  %-34s %-5s blob=%s tree-CRLF md5=%s" % ("hashes come from the commit", "ok" if ok else "MISS",
                                                         blob_md5[:8], got[:8]))
        bad += 0 if ok else 1

        # a gate file that is not committed yet falls back to the tree instead of "missing"
        f2 = GATE_FILES[1]
        (root / f2).parent.mkdir(parents=True, exist_ok=True)
        (root / f2).write_bytes(b"new gate\n")
        got2 = current_hashes(root)[f2]
        ok2 = got2 == hashlib.md5(b"new gate\n").hexdigest()
        print("  %-34s %-5s uncommitted file read from the tree" % ("uncommitted falls back", "ok" if ok2 else "MISS"))
        bad += 0 if ok2 else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("GATE_RECEIPT SELF-TEST: %s" % ("PASS (2/2)" if not bad else "FAIL (%d/2)" % (2 - bad)))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sha", default=None, help="commit to check (default: repo HEAD)")
    ap.add_argument("--receipts", default=os.environ.get("STRATA_GATE_RECEIPTS", DEFAULT_RECEIPTS))
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()

    sha = a.sha or head(ROOT)
    if not sha:
        print("GATE_RECEIPT: FAIL (no sha, not a git tree?)")
        return 5

    path = pathlib.Path(a.receipts) / (sha + ".json")
    if not path.is_file():
        print("GATE_RECEIPT: FAIL %s has no receipt in %s" % (sha[:12], a.receipts))
        print("  -> push it through the gate first:  git push gate %s" % sha[:12])
        return 3

    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:                                        # noqa: BLE001
        print("GATE_RECEIPT: FAIL malformed receipt (%s)" % exc)
        return 5
    if doc.get("sha") != sha or doc.get("result") != "pass":
        print("GATE_RECEIPT: FAIL receipt does not describe a pass for %s" % sha[:12])
        return 5

    now = current_hashes(ROOT)
    was = doc.get("gate_files") or {}
    changed = sorted(k for k in GATE_FILES if was.get(k) != now[k])
    if changed:
        print("GATE_RECEIPT: FAIL stale -- gate changed after the receipt: %s" % ", ".join(changed))
        return 4

    if not a.quiet:
        print("GATE_RECEIPT: PASS %s (receipt %s, runner %s, %s)"
              % (sha[:12], doc.get("at"), doc.get("runner"), doc.get("python")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
