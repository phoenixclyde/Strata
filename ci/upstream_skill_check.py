#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""upstream_skill_check -- W1381/P1629: the upstream-sync skill must describe THIS tree.

The skill had been rewritten once (W1374) but only its header/constraint 2: sections 2-5
still told the reader to `git rebase upstream/main`, to grep `src/kernels/...` and
`serve/telemetry.py` (paths that do not exist in this tree), and to execute
`/home/albus/strata166/ci/strata-ci` directly (no +x bit on 166).  `ci/strata-ci watch`
itself printed `rebase: git rebase upstream/main`, undoing the rewrite in one line.

What this checks (read-only; facts from the repo, never from the skill's own words):
  K1 fenced code blocks contain no superseded instruction: `git rebase ...`, old layout
     paths (`src/kernels/`, `serve/telemetry.py`), or direct execution of strata-ci
  K2 every path the skill names (docs/, engine/, terminal/, app/, tools/, ci/, .github/)
     exists in the tree at HEAD
  K3 required current invariants are present: merge-tree, merge --no-ff, never push
     upstream, tag-anchored
  K4 the two recorded upstream merges are really 2-parent merges whose second parent is
     the named upstream commit (56eef88f4 <- 68d642db5, e70ee4cc1 <- 53f58154d), and both
     upstream commits are ancestors of HEAD
  K5 the tool the skill tells you to run (`ci/strata-ci`) contains no `git rebase` and
     does contain `merge-tree`

Usage:
  python3 ci/upstream_skill_check.py --check [--skill PATH] [--repo ROOT]
  python3 ci/upstream_skill_check.py --self-test

`--check` exits 0 PASS/ SKIP when the skill file is not on this host (166 has no
.workbuddy/skills); `--self-test` is pure and runs in the round gate everywhere.
"""
import argparse
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEF_SKILL = os.path.join(ROOT, ".workbuddy", "skills", "strata-upstream-sync", "SKILL.md")

MERGE_FACTS = (("56eef88f4", "68d642db5"), ("e70ee4cc1", "53f58154d"))
PATH_RE = re.compile(r"(?<![\w/.-])((?:docs|engine|terminal|app|tools|ci|\.github)/[A-Za-z0-9_./-]+)")
STALE_BLOCK = (
    (re.compile(r"(?m)^\s*(?:\$\s*)?git\s+rebase\b"), "fenced command runs git rebase (superseded by merge)"),
    (re.compile(r"(?<!engine/)(?<!terminal/)src/kernels/"), "old-layout path src/kernels/ (engine/src/kernels/)"),
    (re.compile(r"(?<!terminal/)serve/telemetry\.py"), "old-layout path serve/telemetry.py (terminal/serve/telemetry.py)"),
    (re.compile(r"(?m)^\s*(?:\$\s*)?/home/albus/strata166/ci/strata-ci\b"), "direct exec of strata-ci (no +x on 166; use bash)"),
)


HOST_LOCAL = {"ci/host.local.sh"}      # untracked on 166 by design; named in the skill there
STALE_TEXT = (
    (re.compile(r"(?<!engine/)(?<!terminal/)src/kernels/"), "old-layout path src/kernels/ (engine/src/kernels/)"),
    (re.compile(r"(?<!terminal/)serve/telemetry\.py"), "old-layout path serve/telemetry.py (terminal/serve/telemetry.py)"),
)


def fenced_blocks(text):
    return re.findall(r"```[^\n]*\n(.*?)```", text, flags=re.S)


def lint_skill(text, path_exists):
    """Pure text+facts check; returns a list of failure strings."""
    fails = []
    blocks = "\n".join(fenced_blocks(text))
    for pat, why in STALE_BLOCK:
        if pat.search(blocks):
            fails.append("K1 " + why)
    for pat, why in STALE_TEXT:
        if pat.search(text):
            fails.append("K1 " + why)
    if re.search(r"(?m)^\s*(?:\$\s*)?git\s+rebase\b", text):
        fails.append("K1 instruction line runs git rebase")
    for tok in sorted(set(PATH_RE.findall(text))):
        cleaned = tok.rstrip(".,:;")
        if cleaned in HOST_LOCAL:
            continue
        if not path_exists(cleaned):
            fails.append("K2 path named in skill does not exist at HEAD: %s" % cleaned)
    for phrase, why in (("git merge-tree", "merge-tree measurement"),
                        ("git merge --no-ff", "merge command"),
                        ("永不 push 上游", "never push upstream"),
                        ("以 tag 为锚", "anchor on tag")):
        if phrase not in text:
            fails.append("K3 missing invariant: %s (%s)" % (why, phrase))
    for merge_sha, up_sha in MERGE_FACTS:
        if merge_sha not in text or up_sha not in text:
            fails.append("K4 skill no longer names the measured merge %s/%s" % (merge_sha, up_sha))
    return fails


def git(root, *args):
    r = subprocess.run(["git", "-C", root] + list(args), capture_output=True, text=True)
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def repo_path_exists(root, rel):
    return git(root, "cat-file", "-e", "HEAD:%s" % rel)[0] == 0


def check_facts(root):
    fails = []
    for merge_sha, up_sha in MERGE_FACTS:
        rc, out, err = git(root, "rev-list", "--parents", "-n1", merge_sha)
        parts = out.split() if rc == 0 else []
        if len(parts) != 3:
            fails.append("K4 %s is not a 2-parent merge (got %r)" % (merge_sha, out or err))
            continue
        if not any(p.startswith(up_sha) for p in parts[1:]):
            fails.append("K4 %s parents %s do not include upstream %s" % (merge_sha, parts[1:], up_sha))
        if git(root, "merge-base", "--is-ancestor", up_sha, "HEAD")[0] != 0:
            fails.append("K4 upstream %s is not an ancestor of HEAD" % up_sha)
    tool = os.path.join(root, "ci", "strata-ci")
    if os.path.isfile(tool):
        out = open(tool, encoding="utf-8", errors="replace").read()
        rc, err = 0, ""
    else:
        rc, out, err = git(root, "show", "HEAD:ci/strata-ci")
    if rc != 0:
        fails.append("K5 ci/strata-ci missing at HEAD: %s" % err)
    else:
        if "git rebase" in out:
            fails.append("K5 ci/strata-ci still contains `git rebase`")
        if "merge-tree" not in out:
            fails.append("K5 ci/strata-ci watch does not teach merge-tree")
    return fails


def self_test():
    good = (
        "# skill\n"
        "永不 push 上游；以 tag 为锚；先量：`git merge-tree --write-tree --name-only HEAD \"$SHA\"`，"
        "再 `git merge --no-ff \"$SHA\" -m msg`。\n"
        "`docs/DOWNSTREAM.md` `engine/src/kernels/cuda/native_mmvq.cu` `terminal/serve/telemetry.py`\n"
        "merge 例：`56eef88f4` (父 `68d642db5`) 与 `e70ee4cc1` (父 `53f58154d`)。\n"
        "```bash\ngit fetch upstream --tags\nbash /home/albus/strata166/ci/strata-ci watch\n```\n"
    )
    cases = []
    cases.append(("valid skill passes", lint_skill(good, lambda p: True) == []))
    bad_rebase = good.replace("git fetch upstream --tags", "git rebase upstream/main")
    cases.append(("fenced git rebase fails", any(x.startswith("K1") for x in lint_skill(bad_rebase, lambda p: True))))
    bad_path = good.replace("engine/src/kernels/cuda/native_mmvq.cu", "src/kernels/cuda/native_mmvq.cu")
    cases.append(("old layout path fails", any("src/kernels" in x for x in lint_skill(bad_path, lambda p: True))))
    bad_exec = good.replace("bash /home/albus/strata166/ci/strata-ci watch",
                            "/home/albus/strata166/ci/strata-ci watch")
    cases.append(("direct strata-ci exec fails", any("strata-ci" in x for x in lint_skill(bad_exec, lambda p: True))))
    cases.append(("missing path fails",
                  any(x.startswith("K2") for x in lint_skill(good + "\n`docs/NOPE.md`\n", lambda p: p != "docs/NOPE.md"))))
    cases.append(("missing invariant fails",
                  any(x.startswith("K3") for x in lint_skill(good.replace("永不 push 上游", "别推"), lambda p: True))))
    fails = [n for n, ok in cases if not ok]
    for n, ok in cases:
        if not ok:
            print("  FAIL fixture:", n)
    if fails:
        print("UPSTREAM_SKILL_CHECK SELF-TEST: FAIL (%d/%d)" % (len(fails), len(cases)))
        return 1
    print("UPSTREAM_SKILL_CHECK SELF-TEST: PASS (%d/%d)" % (len(cases), len(cases)))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--skill", default=os.environ.get("STRATA_UPSTREAM_SKILL") or DEF_SKILL)
    ap.add_argument("--repo", default=ROOT)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if not os.path.isfile(a.skill):
        print("UPSTREAM_SKILL_CHECK: SKIP (skill not on this host: %s)" % a.skill)
        return 0
    text = open(a.skill, encoding="utf-8").read()
    fails = lint_skill(text, lambda p: repo_path_exists(a.repo, p))
    fails.extend(check_facts(a.repo))
    if fails:
        print("UPSTREAM_SKILL_CHECK: FAIL (%d)" % len(fails))
        for f in fails:
            print("  - " + f)
        return 1
    print("UPSTREAM_SKILL_CHECK: PASS (K1-K5, %d merge facts, %d path tokens)"
          % (len(MERGE_FACTS), len(set(PATH_RE.findall(text)))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
