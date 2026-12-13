#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ci_wiring -- every workflow that guards a push must actually fire on the branch we push.

Why this exists (W1326).  `.github/workflows/*.yml` were written upstream for `main`.  This fork has
no `main` branch at all: its default and only development branch is `gfx906/mi50`.  A workflow whose
`on.push.branches` names a branch that does not exist never runs and never says so -- GitHub shows an
empty run list, which reads exactly like "nothing to do".  Measured 2026-12-09: "Checks" and "Backend
compile checks" had 0 runs ever, while their filter said `branches: [main]`.

The rule is a register, not a heuristic: `ci/CI_WIRING.tsv` says, per workflow, either the branch it
must fire on (`required`) or that it is opt-in by design (`opt_in`, with the reason).  A workflow that
is not in the register fails the check, so a new gate cannot be born dead either.

Usage
  python3 ci/ci_wiring.py                       # check the tree against the register
  python3 ci/ci_wiring.py --branch gfx906/mi50  # pretend to be that branch
  python3 ci/ci_wiring.py --self-test           # fixtures, no files
Exit 0 = wired, 1 = a required workflow cannot fire, 2 = the register itself is wrong.
"""
import argparse
import io
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REGISTER = os.path.join(HERE, "CI_WIRING.tsv")


def read(p):
    try:
        with io.open(p, encoding="utf-8-sig", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def parse_on(text):
    """Return {'push': {'branches': [...] or None}, 'pull_request': {...}, 'workflow_dispatch': {}}."""
    out = {}
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.match(r'^on:\s*$', line) and start is None:
            start = i
            break
        m = re.match(r'^on:\s*(\[.*\]|\S.*)$', line)
        if m and start is None:
            # inline form: on: [push, pull_request]
            names = [x.strip().strip("'\"") for x in m.group(1).strip("[]").split(",")]
            return {n: {"branches": None} for n in names if n}
    if start is None:
        return out
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if re.match(r'^\S', lines[i]):
            end = i
            break
    sub = None
    for line in lines[start + 1:end]:
        m = re.match(r'^  ([A-Za-z_]+):\s*$', line)
        if m:
            sub = m.group(1)
            out[sub] = {"branches": None}
            continue
        if sub is None:
            continue
        m = re.match(r'^    branches:\s*(.+?)\s*$', line)
        if m:
            v = m.group(1)
            if v.startswith("["):
                out[sub]["branches"] = [x.strip().strip("'\"") for x in v.strip("[]").split(",") if x.strip()]
            else:
                out[sub]["branches"] = [v.strip("'\"")]
    return out


def glob_match(pattern, branch):
    """GitHub branch pattern: `**` crosses `/`, `*` does not, `?` is one char."""
    rx = ""
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 2] == "**":
                rx += ".*"
                i += 2
                continue
            rx += "[^/]*"
        elif c == "?":
            rx += "[^/]"
        else:
            rx += re.escape(c)
        i += 1
    return re.fullmatch(rx, branch) is not None


def fires_on(on_block, branch):
    """(bool, why). A push trigger with no branches filter fires on every branch."""
    push = on_block.get("push")
    if push is None:
        return False, "no push trigger"
    brs = push.get("branches")
    if not brs:
        return True, "push on every branch"
    for pat in brs:
        if glob_match(pat, branch):
            return True, "push branches %s matches %s" % (brs, branch)
    return False, "push branches %s excludes %s" % (brs, branch)


def read_register(path):
    text = read(path)
    if text is None:
        return None, "register missing"
    rows = []
    lines = text.splitlines()
    if not lines:
        return None, "register empty"
    hdr = lines[0].split("\t")
    need = ["workflow", "must_fire_on", "kind", "why"]
    if hdr[:4] != need:
        return None, "register header is %s, want %s" % (hdr[:4], need)
    for n, line in enumerate(lines[1:], 2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        f = line.split("\t")
        if len(f) < 4:
            return None, "register line %d has %d columns" % (n, len(f))
        if f[2] not in ("required", "opt_in"):
            return None, "register line %d kind=%r" % (n, f[2])
        rows.append({"workflow": f[0].strip(), "must_fire_on": f[1].strip(),
                     "kind": f[2].strip(), "why": f[3].strip(), "line": n})
    return rows, None


def unpinned_actions(wf_dir, opt_in=()):
    """Every `uses:` must name a 40-hex commit.  The repo's Actions policy refuses anything else,
    and it refuses it at "Set up job" -- before any step of ours runs -- so a workflow whose actions
    are tags is dead in a way that looks like an infrastructure hiccup (measured 2026-12-09: Config
    snapshot and Docs both failed in 0 s with 'all actions must be pinned to a full-length commit
    SHA' because they said actions/checkout@v4).

    W1363: a workflow registered `opt_in` is reported instead of failed.  The two that arrive with
    upstream (intel-runner.yml, and whatever else it ships next) are upstream's own files, kept
    byte-identical on purpose so a merge does not conflict on them every time; they carry tag refs
    because upstream's policy allows it, and they need hardware we do not have anyway.  Failing on
    mean either editing an upstream file (a conflict in every future merge) or deleting a workflow
    that is not ours to delete.  Reported, so it is visible, never silent: the line lands in `skip`."""
    bad, lenient = [], []
    for f in sorted(os.listdir(wf_dir)):
        if not f.endswith((".yml", ".yaml")):
            continue
        for n, line in enumerate((read(os.path.join(wf_dir, f)) or "").splitlines(), 1):
            m = re.match(r'\s*(?:- )?uses:\s*(\S+)\s*$', line)
            if not m:
                continue
            ref = m.group(1)
            if ref.startswith("./") or ref.startswith("docker://"):
                continue
            if "@" not in ref:
                (lenient if f in opt_in else bad).append(
                    "%s:%d uses %s with no ref" % (f, n, ref))
                continue
            ver = ref.rsplit("@", 1)[1]
            if not re.fullmatch(r'[0-9a-f]{40}', ver):
                (lenient if f in opt_in else bad).append(
                    "%s:%d uses %s -- not a full commit SHA" % (f, n, ref))
    return bad, lenient


def check(wf_dir, register, branch):
    rows, err = read_register(register)
    if err:
        return None, err
    present = sorted(f for f in os.listdir(wf_dir) if f.endswith((".yml", ".yaml")))
    by_name = {r["workflow"]: r for r in rows}
    opt_in = {r["workflow"] for r in rows if r["kind"] == "opt_in"}
    fails, oks, skips = [], [], []
    for f in present:
        r = by_name.get(f)
        if r is None:
            fails.append("%s is not in ci/CI_WIRING.tsv -- say whether it must fire on %s or is opt_in"
                         % (f, branch))
            continue
        text = read(os.path.join(wf_dir, f)) or ""
        onb = parse_on(text)
        if r["kind"] == "opt_in":
            skips.append("%s opt_in (%s)" % (f, r["why"]))
            continue
        if r["must_fire_on"] != branch:
            fails.append("%s register says must_fire_on=%s but we are checking %s -- fix the register"
                         % (f, r["must_fire_on"], branch))
            continue
        ok, why = fires_on(onb, branch)
        (oks if ok else fails).append("%s %s" % (f, why))
    for r in rows:
        if r["workflow"] not in present:
            fails.append("register names %s but %s has no such file" % (r["workflow"], wf_dir))
    unpinned, lenient = unpinned_actions(wf_dir, opt_in)
    fails += unpinned
    for line in lenient:
        skips.append("unpinned in an opt_in workflow (W1363: an upstream file, not ours to edit): " + line)
    return {"ok": oks, "fail": fails, "skip": skips}, None


def self_test():
    def wf(on_text):
        return on_text
    cases = [
        ("glob **", glob_match("ci/**", "ci/w1326"), True),
        ("glob * does not cross /", glob_match("ci/*", "ci/w1326/x"), False),
        ("glob ** crosses /", glob_match("ci/**", "ci/w1326/x"), True),
        ("glob exact", glob_match("gfx906/mi50", "gfx906/mi50"), True),
        ("old filter excludes", fires_on(parse_on("on:\n  push:\n    branches: [main]\n"),
                                         "gfx906/mi50")[0], False),
        ("new filter includes", fires_on(parse_on("on:\n  push:\n    branches: [main, gfx906/mi50, 'ci/**']\n"),
                                         "gfx906/mi50")[0], True),
        ("no branches = all", fires_on(parse_on("on:\n  push:\n    paths:\n      - a\n"),
                                       "gfx906/mi50")[0], True),
        ("no push trigger", fires_on(parse_on("on:\n  workflow_dispatch:\n"), "gfx906/mi50")[0], False),
        ("inline on", fires_on(parse_on("on: [push, pull_request]\n"), "gfx906/mi50")[0], True),
    ]
    bad = 0
    for name, got, want in cases:
        hit = got == want
        bad += 0 if hit else 1
        print("  %-26s %-5s expected %s got %s" % (name, "ok" if hit else "MISS", want, got))
    # the action pin, on a throwaway workflow: a tag ref must be reported, a 40-hex sha must not
    import tempfile
    tmp = tempfile.mkdtemp(prefix="wiring_")
    io.open(os.path.join(tmp, "t.yml"), "w", encoding="utf-8", newline="\n").write(
        "steps:\n  - uses: actions/checkout@v4\n  - uses: actions/cache@"
        + "0" * 40 + "  # v4\n  - uses: ./local/action\n")
    found, lenient = unpinned_actions(tmp)
    hit = len(found) == 1 and "checkout@v4" in found[0] and lenient == []
    bad += 0 if hit else 1
    print("  %-26s %-5s one finding naming checkout@v4 (got %d: %s)"
          % ("action pin", "ok" if hit else "MISS", len(found), found[:1]))
    # W1363: the same tag ref inside a workflow registered opt_in is reported, not failed -- otherwise
    # every upstream merge that ships a workflow of its own breaks the gate on a file we must not edit.
    found2, lenient2 = unpinned_actions(tmp, {"t.yml"})
    hit2 = found2 == [] and len(lenient2) == 1 and "checkout@v4" in lenient2[0]
    bad += 0 if hit2 else 1
    print("  %-26s %-5s opt_in reports instead of failing (fail %d, reported %d)"
          % ("action pin / opt_in", "ok" if hit2 else "MISS", len(found2), len(lenient2)))
    total = len(cases) + 2
    print("CI_WIRING SELF-TEST: %s" % ("PASS (%d/%d)" % (total, total) if not bad else "FAIL"))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.path.dirname(HERE))
    ap.add_argument("--register", default=REGISTER)
    ap.add_argument("--branch", default="")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    branch = a.branch
    if not branch:
        p = subprocess.run(["git", "-C", a.repo, "rev-parse", "--abbrev-ref", "HEAD"],
                           capture_output=True, text=True)
        branch = p.stdout.strip()
    if not branch or branch == "HEAD":
        # a GitHub checkout is detached: the branch name only exists in the event payload
        branch = (os.environ.get("GITHUB_REF_NAME") or os.environ.get("GITHUB_HEAD_REF")
                  or os.environ.get("GITHUB_BASE_REF") or "")
    if not branch or branch == "HEAD":
        # The pre-receive gate unpacks a pushed commit into a temp dir with no .git at all.  There is
        # no branch to discover, but the register already says which branch the tree must be wired
        # for, and that is the question being asked -- so ask it of the declared branch.
        rows0, err0 = read_register(a.register)
        declared = sorted({r["must_fire_on"] for r in rows0 if r["kind"] == "required"}) if rows0 else []
        if len(declared) == 1:
            branch = declared[0]
            print("CI_WIRING: no git here; checking the register's declared branch %s" % branch)
        else:
            print("CI_WIRING: FAIL cannot tell which branch this is and the register declares %s "
                  "(pass --branch)" % (declared or "nothing"))
            return 2
    if not branch or branch == "HEAD":
        print("CI_WIRING: FAIL cannot tell which branch this is (pass --branch)")
        return 2
    rows, err = read_register(a.register)
    if err:
        print("CI_WIRING: FAIL register: %s" % err)
        return 2
    known = {r["must_fire_on"] for r in rows if r["kind"] == "required"}
    if branch not in known:
        # The register states the rules of the branch(es) we ship from.  A pull-request merge ref,
        # a ci/** probe branch or a typo is not one of them: say what the register covers rather
        # than inventing a verdict for a branch it never claimed anything about.
        print("CI_WIRING: NOT_APPLICABLE branch=%s (the register covers %s; event=%s)"
              % (branch, sorted(known), os.environ.get("GITHUB_EVENT_NAME", "-")))
        return 0
    res, err = check(os.path.join(a.repo, ".github", "workflows"), a.register, branch)
    if err:
        print("CI_WIRING: FAIL register: %s" % err)
        return 2
    for line in res["ok"]:
        print("  ok    %s" % line)
    for line in res["skip"]:
        print("  skip  %s" % line)
    for line in res["fail"]:
        print("  FAIL  %s" % line)
    print("CI_WIRING: %s branch=%s required=%d opt_in=%d" % (
        "PASS" if not res["fail"] else "FAIL", branch, len(res["ok"]), len(res["skip"])))
    return 0 if not res["fail"] else 1


if __name__ == "__main__":
    sys.exit(main())
