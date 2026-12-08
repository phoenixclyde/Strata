#!/usr/bin/env python3
"""Refresh the GPU runner's local mirror so a self-hosted run can see a pushed commit.

**THE PROBLEM THIS SOLVES (P1497, W1324)**

The runner on the GPU host has no GitHub egress.  A global `insteadOf` rule points
`https://github.com/phoenixclyde/Strata(.git)` at `/home/ghrunner/mirror/Strata.git`, so
`actions/checkout` reads the local mirror and nothing else.  The mirror is only ever updated
by hand, and when a push lands and nobody refreshes it, `.github/workflows/gpu-gate.yml`
step "Checkout source is canonical" spins for 300 s and fails with

    mirror does not contain <sha> after 300 s

That failure says nothing about what to do.  This script is the "what to do": it compares the
mirror's branch tip with a local commit, ships only the missing objects as a thin bundle, has
the mirror's owner (`ghrunner`) fetch it, and then re-asks the mirror the same question the
workflow asks.  It never touches the worktree, never rewrites history, and never force-pushes
to GitHub -- the only ref it moves is the mirror's copy of one branch.

Exit codes
  0  the mirror contains the commit (already, or after --apply)
  1  the mirror does not contain it and --apply was not given (or the refresh did not take)
  2  usage / environment problem (no ssh, no git, host unreachable, bundle too large)

Usage
  python3 ci/mirror_refresh.py --check                 # read only: am I stale?
  python3 ci/mirror_refresh.py --apply                 # push the missing objects, then verify
  python3 ci/mirror_refresh.py --apply --branch gfx906/mi50 --sha <sha>

The thin bundle is built against the mirror's CURRENT tip, so a normal round ships a few
hundred KB, not the whole repository.  If the local clone does not have that tip (a fresh
clone after a force-push), the script says so and falls back to a full branch bundle -- and
prints its size before sending.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

DEF_HOST = os.environ.get("STRATA_HOST", "192.168.50.166")
DEF_MIRROR = "/home/ghrunner/mirror/Strata.git"
DEF_BRANCH = "gfx906/mi50"
DEF_USER = "ghrunner"
MAX_MB = 512


def git(*args, **kw):
    p = subprocess.run(("git",) + args, capture_output=True, text=True, **kw)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def ssh(host, script, timeout=180):
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", host, "bash", "-s"]
    p = subprocess.run(cmd, input=script.encode("utf-8"), capture_output=True, timeout=timeout)
    return (p.returncode,
            p.stdout.decode("utf-8", "replace").strip(),
            p.stderr.decode("utf-8", "replace").strip())


def ask_mirror(host, mirror, user, branch, sha=None):
    """Return (head, contains) for the mirror's branch. contains is None without sha."""
    q = 'git -C %s rev-parse --verify refs/heads/%s 2>/dev/null || echo none' % (mirror, branch)
    if sha:
        q += '\ngit -C %s cat-file -e %s^{commit} 2>/dev/null && echo HAVE_OBJ || echo NO_OBJ' % (mirror, sha)
        q += '\ngit -C %s merge-base --is-ancestor %s refs/heads/%s 2>/dev/null && echo ANCESTOR || echo NOT_ANCESTOR' % (mirror, sha, branch)
    script = "M=%s\nsudo -n -u %s bash -s <<'EOS'\n%s\nEOS\n" % (mirror, user, q)
    rc, out, err = ssh(host, script)
    lines = [l for l in out.splitlines() if l.strip()]
    if rc != 0 and not lines:
        return None, None, err or ("ssh rc=%d" % rc)
    head = lines[0] if lines else "none"
    contains = None
    if sha and len(lines) >= 3:
        contains = (lines[1] == "HAVE_OBJ" and lines[2] == "ANCESTOR")
    return head, contains, err


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default=DEF_HOST)
    ap.add_argument("--mirror", default=DEF_MIRROR)
    ap.add_argument("--user", default=DEF_USER)
    ap.add_argument("--branch", default=DEF_BRANCH)
    ap.add_argument("--sha", default="HEAD")
    ap.add_argument("--check", action="store_true", help="read only (default)")
    ap.add_argument("--apply", action="store_true", help="ship the missing objects")
    a = ap.parse_args()
    if not a.apply:
        a.check = True

    for exe in ("git", "ssh", "scp"):
        if not shutil.which(exe):
            print("MIRROR: FAIL no %s on PATH" % exe)
            return 2
    rc, sha, err = git("rev-parse", "--verify", a.sha + "^{commit}")
    if rc != 0:
        print("MIRROR: FAIL cannot resolve %s locally: %s" % (a.sha, err))
        return 2
    short = sha[:9]

    head, contains, err = ask_mirror(a.host, a.mirror, a.user, a.branch, sha)
    if head is None:
        print("MIRROR: FAIL cannot read %s on %s: %s" % (a.mirror, a.host, err))
        return 2
    print("mirror %s @ %s   local %s @ %s" % (a.branch, head[:9], a.branch, short))
    if contains:
        print("MIRROR: OK the mirror already contains %s" % short)
        return 0
    print("MIRROR: STALE the mirror does not contain %s" % short)
    if a.check and not a.apply:
        print("        run with --apply to ship the missing objects")
        return 1

    # Build a thin bundle against the mirror's current tip when this clone has it.
    tmpdir = tempfile.mkdtemp(prefix="mirror_")
    bundle = os.path.join(tmpdir, "refresh.bundle")
    thin = head != "none"
    if thin:
        rc, _, _ = git("cat-file", "-e", head + "^{commit}")
        thin = rc == 0
    args = ["bundle", "create", bundle]
    if thin:
        args += ["^" + head]
    args += ["refs/heads/" + a.branch]
    rc, out, err = git(*args)
    if rc != 0:
        print("MIRROR: FAIL git bundle: %s" % err)
        return 2
    size_mb = os.path.getsize(bundle) / 1048576.0
    print("bundle %.2f MB (%s)" % (size_mb, "thin, against " + head[:9] if thin else "FULL, local clone lacks the mirror tip"))
    if size_mb > MAX_MB:
        print("MIRROR: FAIL bundle above %d MB -- refusing to copy it" % MAX_MB)
        return 2

    remote = "/tmp/strata-mirror-%s.bundle" % short
    p = subprocess.run(["scp", "-q", bundle, "%s:%s" % (a.host, remote)],
                       capture_output=True, text=True, timeout=600)
    if p.returncode != 0:
        print("MIRROR: FAIL scp: %s" % (p.stderr.strip() or p.returncode))
        return 2

    script = "\n".join([
        "chmod 644 %s" % remote,
        "sudo -n -u %s git -C %s fetch --no-tags --force %s '+refs/heads/%s:refs/heads/%s'"
        % (a.user, a.mirror, remote, a.branch, a.branch),
        "rc=$?",
        "rm -f %s" % remote,
        "exit $rc",
    ])
    rc2, out2, err2 = ssh(a.host, script, timeout=900)
    if rc2 != 0:
        print("MIRROR: FAIL fetch into the mirror: %s" % (err2 or out2))
        return 2
    if out2:
        print(out2)

    head2, contains2, err = ask_mirror(a.host, a.mirror, a.user, a.branch, sha)
    if head2 is None:
        print("MIRROR: FAIL cannot re-read the mirror: %s" % err)
        return 2
    print("mirror %s @ %s after refresh" % (a.branch, head2[:9]))
    if not contains2:
        print("MIRROR: FAIL the mirror still does not contain %s" % short)
        return 1
    print("MIRROR: OK the mirror contains %s" % short)
    return 0


if __name__ == "__main__":
    sys.exit(main())
