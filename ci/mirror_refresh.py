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
  python3 ci/mirror_refresh.py --apply --branch gfx906/mi50 [--sha <sha>]

The unit that moves is the BRANCH (`refs/heads/<branch>`), so the unit that is checked is the
branch tip, and `--sha` is only an assertion that the commit in hand is on it.  Checking one
object and fetching another is how a stale clone can move a mirror backwards.

The thin bundle is built against the mirror's CURRENT tip, so a normal round ships a few
hundred KB, not the whole repository.  If the local clone does not have that tip (a fresh
clone after a force-push), the script says so and falls back to a full branch bundle -- and
prints its size before sending.  After the fetch it requires the mirror's tip to EQUAL the
branch tip, not merely to contain it.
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


def local_mode(mirror, user):
    """W1358: is the mirror on THIS host?  Returns 'plain', 'sudo' or None.

    The 166 box *is* the GPU host: the mirror is at /home/ghrunner/mirror/Strata.git, owned by the
    runner account, and albus is in the sudo group.  Going out through ssh to reach a path that is
    on the same disk is how --check kept answering rc=2 ("not checkable from this host") on the one
    host where the answer was sitting right there -- and a check that cannot answer is read as a
    pass by every hook that calls it.
    """
    rc, _, _ = git("-C", mirror, "rev-parse", "--git-dir")
    if rc == 0:
        return "plain"
    p = subprocess.run(["sudo", "-n", "-u", user, "git", "-C", mirror, "rev-parse", "--git-dir"],
                       capture_output=True, text=True, timeout=60)
    if p.returncode == 0:
        return "sudo"
    return None


def local_run(mode, mirror, user, *args, timeout=900):
    cmd = ["git", "-C", mirror] + list(args)
    if mode == "sudo":
        cmd = ["sudo", "-n", "-u", user] + cmd
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def ask_local(mode, mirror, user, branch, sha=None):
    head = "none"
    p = local_run(mode, mirror, user, "rev-parse", "--verify", "refs/heads/%s" % branch, timeout=120)
    if p.returncode == 0:
        head = p.stdout.strip()
    contains = None
    if sha:
        a = local_run(mode, mirror, user, "cat-file", "-e", "%s^{commit}" % sha, timeout=120)
        b = local_run(mode, mirror, user, "merge-base", "--is-ancestor", sha,
                      "refs/heads/%s" % branch, timeout=120)
        contains = (a.returncode == 0 and b.returncode == 0)
    return head, contains, ""


def ask_mirror(host, mirror, user, branch, sha=None, mode=None):
    """Return (head, contains) for the mirror's branch. contains is None without sha."""
    if mode:
        return ask_local(mode, mirror, user, branch, sha)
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


def self_test():
    """No fixtures existed here, so 'the mirror is fine' was never tested either way."""
    import tempfile
    n = [0, 0]

    def case(name, cond, detail=""):
        n[0] += 1
        if cond:
            n[1] += 1
            print("  ok   %s" % name)
        else:
            print("  FAIL %s %s" % (name, detail))

    tmp = tempfile.mkdtemp(prefix="mirror_st_")
    bare = os.path.join(tmp, "m.git")
    src = os.path.join(tmp, "src")
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", "init", "-q", "--bare", bare], check=True)
    os.makedirs(src)
    for cmd in (["git", "init", "-q", "-b", "b", "."],):
        subprocess.run(cmd, cwd=src, check=True)
    open(os.path.join(src, "f"), "w").write("1\n")
    for cmd in (["git", "add", "f"], ["git", "commit", "-qm", "one"]):
        subprocess.run(cmd, cwd=src, env=env, check=True, capture_output=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=src, capture_output=True,
                          text=True).stdout.strip()
    subprocess.run(["git", "-C", bare, "fetch", "-q", src, "b:b"], check=True)
    case("local_mode finds a mirror on this host", local_mode(bare, "nobody") == "plain")
    case("local_mode gives up on a path that is not a repo",
         local_mode(os.path.join(tmp, "nope.git"), "no-such-user-xyz") is None)
    h, c, _ = ask_local("plain", bare, "x", "b", head)
    case("ask_local reports the branch tip", h == head and c is True, "%r/%r" % (h[:9], c))
    h2, _, _ = ask_local("plain", bare, "x", "absent-branch")
    case("ask_local says none for a branch the mirror lacks", h2 == "none", repr(h2))
    # a stale case: the mirror is one commit behind, and that must read as STALE, not OK
    open(os.path.join(src, "f"), "w").write("2\n")
    subprocess.run(["git", "commit", "-qam", "two"], cwd=src, env=env, check=True)
    new = subprocess.run(["git", "rev-parse", "HEAD"], cwd=src, capture_output=True,
                         text=True).stdout.strip()
    h3, c3, _ = ask_local("plain", bare, "x", "b", new)
    case("a mirror behind the branch reads as not-containing it", h3 == head and c3 is False)
    print("SELFTEST: %d/%d cases pass" % (n[1], n[0]))
    return 0 if n[1] == n[0] else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default=DEF_HOST)
    ap.add_argument("--mirror", default=DEF_MIRROR)
    ap.add_argument("--user", default=DEF_USER)
    ap.add_argument("--branch", default=DEF_BRANCH)
    ap.add_argument("--sha", default=None,
                    help="optional: also require this commit to be on the branch (default: the branch tip)")
    ap.add_argument("--check", action="store_true", help="read only (default)")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--no-local", action="store_true",
                    help="force the ssh path even when the mirror is on this host (for the main box, "
                         "which reaches the mirror over ssh)")
    ap.add_argument("--apply", action="store_true", help="ship the missing objects")
    a = ap.parse_args()
    if not a.apply:
        a.check = True

    if a.self_test:
        return self_test()
    mode = None if a.no_local else local_mode(a.mirror, a.user)
    if mode:
        print("MIRROR: the mirror is on this host -- reading it %s, not over ssh"
              % ("directly" if mode == "plain" else "as " + a.user))
    for exe in (("git",) if mode else ("git", "ssh", "scp")):
        if not shutil.which(exe):
            print("MIRROR: FAIL no %s on PATH" % exe)
            return 2
    # W1324 (review): the unit that moves is the BRANCH, so the unit that is checked must be the
    # branch too.  An earlier version verified whatever --sha named (the hook passed HEAD) and then
    # fetched refs/heads/<branch> -- two different objects whenever HEAD sits on another branch, and
    # a bundle built from a branch that is BEHIND the mirror would move the mirror backwards and
    # delete commits the runner still needs.  Resolve the branch tip; --sha is only an assertion.
    rc, tip, err = git("rev-parse", "--verify", "refs/heads/" + a.branch + "^{commit}")
    if rc != 0:
        print("MIRROR: FAIL no local branch %s: %s" % (a.branch, err))
        return 2
    if a.sha:
        rc, want, err = git("rev-parse", "--verify", a.sha + "^{commit}")
        if rc != 0:
            print("MIRROR: FAIL cannot resolve %s locally: %s" % (a.sha, err))
            return 2
        rc, _, _ = git("merge-base", "--is-ancestor", want, tip)
        if rc != 0:
            print("MIRROR: FAIL %s is not on %s -- refreshing that branch cannot put it there"
                  % (want[:9], a.branch))
            return 2
    short = tip[:9]

    head, contains, err = ask_mirror(a.host, a.mirror, a.user, a.branch, tip, mode)
    if head is None:
        print("MIRROR: FAIL cannot read %s on %s: %s" % (a.mirror, a.host, err))
        return 2
    print("mirror %s @ %s   local %s @ %s" % (a.branch, head[:9], a.branch, short))
    if contains:
        print("MIRROR: OK the mirror already has %s" % short)
        return 0
    print("MIRROR: STALE the mirror does not have %s" % short)
    if a.check and not a.apply:
        print("        run with --apply to ship the missing objects")
        return 1

    # Build a thin bundle against the mirror's current tip when this clone has it.
    tmpdir = tempfile.mkdtemp(prefix="mirror_")
    bundle = os.path.join(tmpdir, "refresh.bundle")
    remote = "/tmp/strata-mirror-%s.bundle" % short
    try:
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
            # An empty bundle is not a failure to report as one: it means the objects and the ref
            # are already identical, which the containment check above would have caught.  Say what
            # happened instead of shipping git's 128 to a pre-push hook as "the mirror is stale".
            print("MIRROR: nothing to ship (git bundle: %s)" % (err.splitlines()[0] if err else rc))
            return 1
        size_mb = os.path.getsize(bundle) / 1048576.0
        print("bundle %.2f MB (%s)" % (size_mb, "thin, against " + head[:9] if thin
                                       else "FULL, local clone lacks the mirror tip"))
        if size_mb > MAX_MB:
            print("MIRROR: FAIL bundle above %d MB -- refusing to copy it" % MAX_MB)
            return 2

        if mode:
            os.chmod(bundle, 0o644)
            # W1428: the local fetch runs as the mirror user (sudo -u ghrunner); mkdtemp gives 0700 to
            # this user, so ghrunner could not even stat the bundle ("does not appear to be a git
            # repository").  The file mode alone is not enough; the directory has to be traversable.
            os.chmod(tmpdir, 0o755)
            try:
                p = local_run(mode, a.mirror, a.user, "fetch", "--no-tags", bundle,
                              "+refs/heads/%s:refs/heads/%s" % (a.branch, a.branch))
            except subprocess.TimeoutExpired:
                print("MIRROR: FAIL the local fetch timed out")
                return 2
            if p.returncode != 0:
                print("MIRROR: FAIL fetch into the mirror: %s" % (p.stderr.strip() or p.returncode))
                return 2
            print("MIRROR: shipped %.2f MB locally" % size_mb)
            head2, contains2, err = ask_mirror(a.host, a.mirror, a.user, a.branch, tip, mode)
            if head2 is None or head2 != tip:
                print("MIRROR: FAIL the mirror is at %s, the branch at %s"
                      % ((head2 or "?")[:9], short))
                return 1
            print("MIRROR: OK the mirror is at %s" % short)
            return 0
        p = subprocess.run(["scp", "-q", bundle, "%s:%s" % (a.host, remote)],
                           capture_output=True, text=True, timeout=600)
        if p.returncode != 0:
            print("MIRROR: FAIL scp: %s" % (p.stderr.strip() or p.returncode))
            return 2

        script = "\n".join([
            "chmod 644 %s" % remote,
            "sudo -n -u %s git -C %s fetch --no-tags %s '+refs/heads/%s:refs/heads/%s'"
            % (a.user, a.mirror, remote, a.branch, a.branch),
            "rc=$?",
            "rm -f %s" % remote,
            "exit $rc",
        ])
        try:
            rc2, out2, err2 = ssh(a.host, script, timeout=900)
        except subprocess.TimeoutExpired:
            print("MIRROR: FAIL the fetch on %s timed out after 900 s" % a.host)
            return 2
        if rc2 != 0:
            print("MIRROR: FAIL fetch into the mirror: %s" % (err2 or out2))
            return 2
        if out2:
            print(out2)

        head2, contains2, err = ask_mirror(a.host, a.mirror, a.user, a.branch, tip, mode)
        if head2 is None:
            print("MIRROR: FAIL cannot re-read the mirror: %s" % err)
            return 2
        print("mirror %s @ %s after refresh" % (a.branch, head2[:9]))
        # Equality, not containment: the point of the refresh is that the mirror now carries
        # exactly what this branch carries.  Containment would also pass for a mirror that moved
        # somewhere else while keeping our commit reachable.
        if head2 != tip:
            print("MIRROR: FAIL the mirror is at %s, the branch at %s" % (head2[:9], short))
            return 1
        print("MIRROR: OK the mirror is at %s" % short)
        return 0
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        # Best effort: if anything failed before the remote fetch ran, the bundle is still there.
        if not mode:
            try:
                ssh(a.host, "rm -f %s" % remote, timeout=60)
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
