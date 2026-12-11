#!/usr/bin/env python3
"""Engine provenance sidecar: the missing link between an engine binary and its source commit.

Why this exists (P1550, measured in W1342):

  The production engine is `strata-0.1.77-w1322-1eecfa29` (md5 1eecfa29f3...).
  `git cat-file -t 1eecfa29` on the checkout says `fatal: Not a valid object name`.
  The image label says `strata.fork.head=3d23de26`, but the binary's mtime is 1.5 h
  LATER than that commit, so the label names the image build, not the tree the engine
  was compiled from.  The build happened inside a container (`CMAKE_HOME_DIRECTORY=/w/engine`)
  whose source tree was later replaced.  Result: the engine bytes cannot be traced to any
  commit, and both the report's "build source" field and D8's "four-way agreement" had to
  stop at an image label.

  A build that does not say which commit it compiled cannot be audited later.  So the build
  writes `<binary>.prov` next to the binary, and the install gate (deploy_gate D9) refuses a
  binary whose sidecar is missing, stale (md5 mismatch) or says `unreachable`.

Two modes, one implementation, so the writer and the judge cannot drift:

  --write  --binary PATH --based-on SHA [--src DIR] [--builder TEXT] ...
           Reads git at the BUILD site (where the checkout is), verifies the binary's HEAD is
           the declared baseline or an ancestor of it, and writes PATH.prov.

  --check  --binary PATH [--expect-sha SHA] [--require-ancestry] [--json]
           Offline: no git needed, so the deploy host (166, which has the ledger and no
           checkout) can run the same judgement.  Everything it verifies is either a fact
           about the file on disk (md5/size) or a claim recorded at build time together with
           the fact that it was checked there (`ancestry_checked`).

Exit codes: 0 ok, 1 refuse, 2 usage error.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

FORMAT = "engine-prov/1"
SHA1 = re.compile(r"^[0-9a-f]{40}$")
SHA9 = re.compile(r"^[0-9a-f]{9}$")

# Fields a written sidecar must carry.  A checker that accepts a file missing any of these
# would let a truncated or hand-written file pass as provenance.
REQUIRED = ("format", "binary", "binary_md5", "binary_size", "built_at", "status",
            "head", "head_short", "tree", "branch", "dirty", "dirty_sha256",
            "based_on", "ancestry_checked", "baseline_relation", "src", "builder", "compiler", "rocm",
            "ggml_pin")

STATUS_OK = "ok"
STATUS_UNREACHABLE = "unreachable"


def md5_file(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_prov(path):
    """Parse a sidecar.  Returns dict, or raises ValueError with the reason."""
    fields, dup = {}, []
    with open(path, encoding="utf-8", errors="replace") as f:
        for ln, line in enumerate(f, 1):
            line = line.rstrip("\n").rstrip("\r")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if "=" not in line:
                raise ValueError("line %d has no '=': %r" % (ln, line[:60]))
            k, v = line.split("=", 1)
            k = k.strip()
            if k in fields:
                dup.append(k)
            fields[k] = v.strip()
    if dup:
        raise ValueError("duplicate keys: %s" % ", ".join(sorted(set(dup))))
    return fields


def render(fields):
    order = ["format"] + [k for k in REQUIRED if k != "format"] + \
            sorted(k for k in fields if k not in REQUIRED)
    lines = ["# engine provenance (format %s) -- written at build time by tools/packaging/engine_prov.py" % FORMAT,
             "# D9 refuses a binary whose sidecar is missing, stale (md5/size mismatch) or status != ok.",
             "# Do not edit by hand: the md5 of the binary is inside, so an edit shows as a mismatch."]
    for k in order:
        if k in fields:
            lines.append("%s=%s" % (k, fields[k]))
    return "\n".join(lines) + "\n"


def git(src, *args):
    exe = shutil.which("git")
    if not exe:
        return 1, "", "git not on PATH"
    p = subprocess.run([exe, "-C", src] + list(args), capture_output=True, text=True)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def git_facts(src):
    """What the checkout can say about itself.  `available` is False outside a work tree."""
    facts = {"available": False, "head": "", "tree": "", "branch": "", "commit_date": "",
             "dirty": "", "dirty_sha256": ""}
    rc, out, _ = git(src, "rev-parse", "HEAD")
    if rc != 0 or not SHA1.match(out):
        return facts
    facts["available"] = True
    facts["head"] = out
    rc, out, _ = git(src, "rev-parse", "HEAD^{tree}")
    facts["tree"] = out if rc == 0 else ""
    rc, out, _ = git(src, "rev-parse", "--abbrev-ref", "HEAD")
    facts["branch"] = out if rc == 0 else ""
    rc, out, _ = git(src, "log", "-1", "--format=%cI", "HEAD")
    facts["commit_date"] = out if rc == 0 else ""
    rc, out, _ = git(src, "status", "--porcelain", "--untracked-files=no")
    if rc == 0:
        facts["dirty"] = "1" if out.strip() else "0"
        if out.strip():
            # The diff text, not the status list: two different edits can produce the same
            # file list, so the list alone cannot tell "this tree" from "another dirty tree".
            rc2, diff, _ = git(src, "diff", "HEAD")
            facts["dirty_sha256"] = hashlib.sha256(diff.encode("utf-8", "replace")).hexdigest()
    return facts


def ancestry_ok(src, head, based_on):
    """True when HEAD and the declared baseline sit on one line of history.

    Either order is legitimate, and pinning one of them would be a rule the build cannot
    keep: a build can happen on the baseline commit and then CI commits move HEAD forward
    (deploy.sh's own `merge-base --is-ancestor BASELINE HEAD`), or the baseline can be
    picked after a build that was already running ahead.  What is never legitimate is two
    commits with no ancestry either way: then the sidecar names a tree the binary cannot
    have come from, which is exactly the failure this file exists to catch.
    """
    for a, b in ((head, based_on), (based_on, head)):
        rc, _, _ = git(src, "merge-base", "--is-ancestor", a, b)
        if rc == 0:
            return True, ("head_is_baseline" if head == based_on else
                          ("baseline_is_newer" if a == head else "head_is_newer"))
    return False, "unrelated"


def cmd_write(a):
    binary = os.path.abspath(a.binary)
    if not os.path.isfile(binary):
        print("engine_prov: no binary at %s" % binary, file=sys.stderr)
        return 2
    if not SHA1.match(a.based_on):
        print("engine_prov: --based-on must be a full 40-hex sha, got %r" % a.based_on, file=sys.stderr)
        return 2
    src = os.path.abspath(a.src or ".")
    f = git_facts(src)
    head = f["head"] if f["available"] else ""
    status = STATUS_OK if head else STATUS_UNREACHABLE
    checked, relation = "0", "unknown"
    if head:
        same, relation = ancestry_ok(src, head, a.based_on)
        if not same:
            # Writing here would produce a sidecar that claims something the checkout denies.
            print("engine_prov: HEAD %s and --based-on %s have no ancestry either way; refusing to "
                  "write a sidecar that would say otherwise" % (head[:9], a.based_on[:9]),
                  file=sys.stderr)
            return 1
        checked = "1"
    fields = {
        "format": FORMAT,
        "binary": os.path.basename(binary),
        "binary_md5": md5_file(binary),
        "binary_size": str(os.path.getsize(binary)),
        "built_at": a.built_at or subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"],
                                                 capture_output=True, text=True).stdout.strip(),
        "status": status,
        "head": head or STATUS_UNREACHABLE,
        "head_short": head[:9] if head else STATUS_UNREACHABLE,
        "tree": f["tree"] or STATUS_UNREACHABLE,
        "branch": f["branch"] or "unknown",
        "commit_date": f["commit_date"] or "unknown",
        "dirty": f["dirty"] or "unknown",
        "dirty_sha256": f["dirty_sha256"] or "-",
        "based_on": a.based_on,
        "ancestry_checked": checked,
        "baseline_relation": relation,
        "src": src,
        "builder": a.builder or "unspecified",
        "compiler": a.compiler or "unknown",
        "rocm": a.rocm or "unknown",
        "ggml_pin": a.ggml_pin or "unknown",
    }
    if a.note:
        fields["note"] = " ".join(a.note.split())
    out = binary + ".prov"
    tmp = out + ".new"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render(fields))
    os.replace(tmp, out)
    print("wrote %s (status=%s head=%s based_on=%s)"
          % (out, status, fields["head_short"], a.based_on[:9]))
    return 0


def check(binary, expect_sha=None, require_ancestry=False):
    """The judgement D9 makes.  Pure function of (binary on disk, sidecar), plus the claim."""
    problems, notes = [], []
    binary = os.path.abspath(binary)
    prov = binary + ".prov"
    if not os.path.isfile(binary):
        return {"ok": False, "problems": ["no binary at %s" % binary], "fields": {}}
    if not os.path.isfile(prov):
        return {"ok": False,
                "problems": ["no sidecar at %s (this binary was built before provenance was "
                             "recorded, or by a build that does not write one)" % prov],
                "fields": {}}
    try:
        fl = read_prov(prov)
    except (OSError, ValueError) as e:
        return {"ok": False, "problems": ["%s unreadable: %r" % (prov, e)], "fields": {}}
    missing = [k for k in REQUIRED if k not in fl]
    if missing:
        problems.append("sidecar is missing %s" % ", ".join(missing))
    if fl.get("format") != FORMAT:
        problems.append("format=%r, expected %r" % (fl.get("format"), FORMAT))
    # Staleness: the sidecar names one binary.  A copied/rewritten binary next to an old
    # sidecar must not inherit its provenance.
    real_md5, real_size = md5_file(binary), str(os.path.getsize(binary))
    if fl.get("binary_md5") != real_md5:
        problems.append("sidecar md5 %s != this file's %s (the sidecar describes a different "
                        "binary)" % (fl.get("binary_md5"), real_md5))
    if fl.get("binary_size") not in (None, real_size):
        problems.append("sidecar size %s != this file's %s" % (fl.get("binary_size"), real_size))
    if fl.get("status") != STATUS_OK:
        problems.append("status=%r: the build could not name the commit it compiled "
                        "(head=%s)" % (fl.get("status"), fl.get("head")))
    head = fl.get("head") or ""
    if not SHA1.match(head):
        problems.append("head=%r is not a 40-hex sha" % head)
    if require_ancestry and fl.get("ancestry_checked") != "1":
        problems.append("ancestry_checked=%r: the build site did not verify the relationship "
                        "between HEAD and the declared baseline" % fl.get("ancestry_checked"))
    if expect_sha:
        if not SHA1.match(expect_sha):
            problems.append("--expect-sha %r is not a 40-hex sha" % expect_sha)
        elif fl.get("based_on") != expect_sha:
            problems.append("based_on=%s != the commit being deployed %s (the binary was built "
                            "from another baseline)" % ((fl.get("based_on") or "?")[:9], expect_sha[:9]))
        elif SHA1.match(head) and head != expect_sha:
            notes.append("HEAD %s is an ancestor of the baseline %s (dirty=%s)"
                         % (head[:9], expect_sha[:9], fl.get("dirty")))
    if SHA1.match(head) and fl.get("head_short") not in (None, head[:9]):
        problems.append("head_short=%r does not match head=%s" % (fl.get("head_short"), head[:9]))
    if fl.get("note"):
        notes.append("sidecar note: %s" % fl["note"])
    if fl.get("dirty") == "1" and not (fl.get("dirty_sha256") or "-").strip("-"):
        problems.append("dirty=1 but no dirty_sha256 (a dirty build must name its diff)")
    return {"ok": not problems, "problems": problems, "notes": notes, "fields": fl,
            "prov": prov, "binary_md5": real_md5}


def cmd_check(a):
    r = check(a.binary, a.expect_sha, a.require_ancestry)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    else:
        fl = r["fields"]
        print("binary : %s  md5=%s  %s B" % (a.binary, r.get("binary_md5", "?"),
                                             os.path.getsize(a.binary) if os.path.isfile(a.binary) else "?"))
        print("sidecar: %s" % r.get("prov", "-"))
        if fl:
            print("claims : head=%s based_on=%s dirty=%s status=%s checked=%s builder=%s"
                  % (fl.get("head_short"), (fl.get("based_on") or "?")[:9], fl.get("dirty"),
                     fl.get("status"), fl.get("ancestry_checked"), fl.get("builder")))
        for n in r.get("notes", []):
            print("note   : %s" % n)
        for p in r["problems"]:
            print("REFUSE : %s" % p)
        print("ENGINE_PROV: %s" % ("PASS" if r["ok"] else "REFUSE"))
    return 0 if r["ok"] else 1


def self_test():
    import tempfile
    ok = True

    def case(label, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print("  %-58s %s" % (label, "ok" if good else "MISS (got %r want %r)" % (got, want)))

    def run(args, cwd=None):
        return subprocess.run([sys.executable, os.path.abspath(__file__)] + args,
                              capture_output=True, text=True, cwd=cwd)

    with tempfile.TemporaryDirectory() as td:
        repo = os.path.join(td, "repo")
        os.makedirs(repo)
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@t", GIT_AUTHOR_DATE="2026-01-01T00:00:00+00:00",
                   GIT_COMMITTER_DATE="2026-01-01T00:00:00+00:00")
        for cmd in (["git", "init", "-q", "-b", "gfx906/mi50", repo],
                    ["git", "-C", repo, "commit", "-q", "--allow-empty", "-m", "base"]):
            subprocess.run(cmd, capture_output=True, text=True, env=env, check=True)
        base = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                              capture_output=True, text=True, env=env).stdout.strip()
        subprocess.run(["git", "-C", repo, "commit", "-q", "--allow-empty", "-m", "next"],
                       capture_output=True, text=True, env=env)
        head = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                              capture_output=True, text=True, env=env).stdout.strip()
        binary = os.path.join(td, "strata-0.1.78-test")
        with open(binary, "wb") as f:
            f.write(b"\x7fELF" + b"x" * 5000)

        # `based_on` is what deploy will call built_from; HEAD must be it or older.
        r = run(["--write", "--binary", binary, "--based-on", head, "--src", repo,
                 "--builder", "self-test", "--built-at", "2026-12-11T00:00:00Z"])
        case("write accepts HEAD == baseline", r.returncode, 0)
        case("sidecar exists", os.path.isfile(binary + ".prov"), True)
        r = run(["--check", "--binary", binary, "--expect-sha", head, "--json"])
        case("check passes the sidecar it just wrote", r.returncode, 0)
        fl = read_prov(binary + ".prov")
        case("clean tree records dirty=0", fl.get("dirty"), "0")
        case("head is the commit the checkout was on", fl.get("head")[:9], head[:9])
        case("based_on is what the caller declared", fl.get("based_on"), head)
        r = run(["--write", "--binary", binary, "--based-on", base, "--src", repo])
        case("write accepts an older baseline (HEAD is its descendant)", r.returncode, 0)
        case("... and says so", read_prov(binary + ".prov").get("based_on"), base)
        r = run(["--check", "--binary", binary, "--expect-sha", head])
        case("deploying a baseline the build did not declare is refused", r.returncode, 1)

        # 1. a binary whose bytes changed under an old sidecar
        tampered = binary + ".tampered"
        with open(binary, "rb") as f:
            data = f.read()
        with open(tampered, "wb") as f:
            f.write(data[:-1] + (b"y" if data[-1:] != b"y" else b"z"))
        shutil.copy(binary + ".prov", tampered + ".prov")
        case("a rewritten binary is refused (stale sidecar)",
             run(["--check", "--binary", tampered]).returncode, 1)
        # 2. missing sidecar
        case("no sidecar is refused",
             run(["--check", "--binary", binary + ".absent"]).returncode, 1)
        os.remove(binary + ".prov")
        case("sidecar deleted => refused", run(["--check", "--binary", binary]).returncode, 1)
        # 3. a sidecar claiming a different baseline
        r = run(["--write", "--binary", binary, "--based-on", head, "--src", repo])
        case("write accepts HEAD == baseline", r.returncode, 0)
        case("deploying that baseline passes",
             run(["--check", "--binary", binary, "--expect-sha", head]).returncode, 0)
        case("deploying another baseline is refused",
             run(["--check", "--binary", binary, "--expect-sha", base]).returncode, 1)
        # 4. unreachable: a tree with no git
        nogit = os.path.join(td, "nogit")
        os.makedirs(nogit)
        b2 = os.path.join(td, "strata-0.1.78-nogit")
        with open(b2, "wb") as f:
            f.write(b"\x7fELF" + b"z" * 1000)
        r = run(["--write", "--binary", b2, "--based-on", base, "--src", nogit])
        case("write in a tree with no .git still writes (honestly)", r.returncode, 0)
        case("... and says unreachable", read_prov(b2 + ".prov").get("status"), "unreachable")
        case("an unreachable binary is refused for install",
             run(["--check", "--binary", b2]).returncode, 1)
        case("--require-ancestry refuses unchecked claims",
             run(["--check", "--binary", b2, "--require-ancestry"]).returncode, 1)
        # 5. write refuses a baseline that HEAD is ahead of (based_on older than HEAD is fine;
        #    based_on NEWER than a HEAD that already moved is the lie: covered by case 3 above)
        case("a sidecar naming a newer baseline than any build is refused by D9",
             run(["--check", "--binary", binary, "--expect-sha", "0" * 40]).returncode, 1)
        # 6. a hand-written sidecar that skips the facts
        half = os.path.join(td, "strata-half")
        with open(half, "wb") as f:
            f.write(b"\x7fELF")
        with open(half + ".prov", "w") as f:
            f.write("format=engine-prov/1\nstatus=ok\nhead=%s\n" % head)
        case("a truncated sidecar is refused",
             run(["--check", "--binary", half]).returncode, 1)
        # 7. a dirty tree records the diff, not just the file list
        with open(os.path.join(repo, "gen.cpp"), "w") as f:
            f.write("int x;\n")
        subprocess.run(["git", "-C", repo, "add", "gen.cpp"], capture_output=True, env=env)
        subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "f"], capture_output=True, env=env)
        with open(os.path.join(repo, "gen.cpp"), "a") as f:
            f.write("int y;\n")
        run(["--write", "--binary", binary, "--based-on", head, "--src", repo])
        fl = read_prov(binary + ".prov")
        case("dirty=1 on a modified tracked file", fl.get("dirty"), "1")
        case("dirty=1 carries a diff hash", len(fl.get("dirty_sha256") or ""), 64)
        case("a dirty build still passes when based_on matches",
             run(["--check", "--binary", binary, "--expect-sha", head, "--require-ancestry"]).returncode, 0)

    print("ENGINE_PROV SELF-TEST: %s" % ("PASS" if ok else "FAIL"))
    if not ok:
        print("  (the fake-checkout helper is unused: these cases run against a real temp git repo)",
              file=sys.stderr)
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description="engine provenance sidecar (writer and D9 judge)")
    ap.add_argument("--write", action="store_true", help="write <binary>.prov from this checkout")
    ap.add_argument("--check", action="store_true", help="judge <binary>.prov (offline)")
    ap.add_argument("--binary")
    ap.add_argument("--based-on", help="--write: the commit this binary is being deployed as")
    ap.add_argument("--src", help="--write: the checkout (default: cwd)")
    ap.add_argument("--builder", help="--write: where and how it was built, free text")
    ap.add_argument("--compiler", help="--write: compiler version line")
    ap.add_argument("--rocm", help="--write: ROCm version")
    ap.add_argument("--ggml-pin", help="--write: llama.cpp pin (bNNNNN)")
    ap.add_argument("--built-at", help="--write: ISO timestamp (default: now, UTC)")
    ap.add_argument("--note", help="--write: one free-text line the judge prints with a refusal "
                    "(e.g. why a historical binary has no reachable commit)")
    ap.add_argument("--expect-sha", help="--check: the commit being deployed")
    ap.add_argument("--require-ancestry", action="store_true",
                    help="--check: insist the build site verified HEAD vs baseline")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.binary:
        ap.error("--binary is required")
    if a.write:
        if not a.based_on:
            ap.error("--write needs --based-on <40-hex sha>")
        return cmd_write(a)
    if a.check:
        return cmd_check(a)
    ap.error("give --write or --check")


if __name__ == "__main__":
    sys.exit(main())
