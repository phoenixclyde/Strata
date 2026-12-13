#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""recipe_k10 -- the verifier `ci/lcpp_picks/PIN.toml` already claimed to have.

The header of PIN.toml said: "The four pins below are read by recipe_k10.sh --verify".  Measured
(W1371/P1606): the script did not exist, the file holds **six** pins, and the `where` of the first
pin named `CMakeLists.txt FetchContent GIT_TAG` -- a construction this tree no longer contains (the
ggml tree is passed in as -DSTRATA_GGML_DIR, and the only in-tree record of the declared tag is
`engine/third_party/ggml/VERSION.txt`).  A document that names a checker which is not there is the
same failure as a ledger row naming a verifier that is not there: nobody can say whether the thing
was ever checked.

What this can prove from the repository alone (no llama.cpp checkout, no GPU):

  C1  the number of pins the header states is the number of pins in the file
  C2  every pin: 40-hex sha, a status in the allowed set, an explicit k10_production
  C3  the declared cmake tag equals the first field of engine/third_party/ggml/VERSION.txt
  C4  a `where`/note that cites `CMakeLists.txt ... GIT_TAG` is only allowed if the tree still has
      such a tag; else the pointer is stale and that is a failure, not a warning
  C5  `PICKS.tsv` names the overlay pin (its short sha) and its evidence cites this verifier, so the
      "applied by recipe_k10.sh" claim has a row that says so

What it cannot prove, and says so instead of passing: whether the tree a build actually used contains
those commits.  That needs a usable .git in that tree -- `git cat-file -e <sha>` -- and the production
tree cannot answer it today (P1615).  The message names the command to run there.

Exit 0 = every check above holds; 1 = a check failed; 2 = the file or the tree is missing.
"""
import argparse
import os
import pathlib
import re
import subprocess
import sys

WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
STATUSES = {"ADOPTED", "INERT", "DECLARED", "RETIRED", "TRACKED"}
HEX40 = re.compile(r"^[0-9a-f]{40}$")
VERSION_REL = "engine/third_party/ggml/VERSION.txt"


# ---------------------------------------------------------------------------------------------- parse
def parse_pins(text):
    """-> list of dicts.  A deliberately small TOML subset: [[pin]] blocks of `k = "v"` / `k = true`."""
    pins, cur, in_block = [], None, False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip() if not raw.strip().startswith('note') else raw.strip()
        if raw.strip().startswith("[[pin]]"):
            if cur:
                pins.append(cur)
            cur, in_block = {}, True
            continue
        if not in_block or not line:
            continue
        m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$', line)
        if not m:
            continue
        k, v = m.group(1), m.group(2).strip()
        if v in ("true", "false"):
            cur[k] = v == "true"
        else:
            cur[k] = v.strip('"')
    if cur:
        pins.append(cur)
    return pins


def header_claim(text):
    """"The four pins below ..." -> 4 (or None)."""
    m = re.search(r"[Tt]he\s+(\w+)\s+pins\s+below", text)
    if not m:
        return None
    w = m.group(1).lower()
    if w in WORDS:
        return WORDS[w]
    if w.isdigit():
        return int(w)
    return None


# ---------------------------------------------------------------------------------------------- checks
def check(repo):
    fails, warns, notes = [], [], []
    repo = pathlib.Path(repo)
    pin_path = repo / "ci/lcpp_picks/PIN.toml"
    picks_path = repo / "ci/lcpp_picks/PICKS.tsv"
    if not pin_path.is_file():
        return ["C0 no such file: %s" % pin_path], warns, notes
    text = pin_path.read_text(encoding="utf-8")
    pins = parse_pins(text)
    if not pins:
        return ["C2 PIN.toml has no [[pin]] block"], warns, notes

    # C1 the prose and the data must agree
    n = header_claim(text)
    if n is None:
        fails.append("C1 the header does not state how many pins it lists (nothing to check the data against)")
    elif n != len(pins):
        fails.append("C1 the header says %d pins, the file holds %d" % (n, len(pins)))
    else:
        notes.append("C1 header says %d, file holds %d" % (n, len(pins)))

    # C2 shape of every pin
    for i, p in enumerate(pins, 1):
        role = p.get("role", "?")
        if not HEX40.match(p.get("sha", "")):
            fails.append("C2 pin %d (%s): sha %r is not 40 lowercase hex" % (i, role, p.get("sha")))
        if p.get("status") not in STATUSES:
            fails.append("C2 pin %d (%s): status %r not in %s" % (i, role, p.get("status"), sorted(STATUSES)))
        if "k10_production" not in p:
            fails.append("C2 pin %d (%s): no explicit k10_production" % (i, role))

    # C3 the declared tag and the in-tree record
    ver = repo / VERSION_REL
    declared = [p for p in pins if p.get("role") == "cmake_gittag"]
    if not declared:
        fails.append("C3 no pin with role cmake_gittag")
    elif not ver.is_file():
        fails.append("C3 C3 needs %s; it is not in the tree" % VERSION_REL)
    else:
        first = ver.read_text(encoding="utf-8").split()[0] if ver.read_text(encoding="utf-8").split() else ""
        if first != declared[0]["sha"]:
            fails.append("C3 %s says %s, pin cmake_gittag says %s" % (VERSION_REL, first, declared[0]["sha"]))
        else:
            notes.append("C3 %s = %s" % (VERSION_REL, first[:12]))

    # C4 a pointer to a CMakeLists GIT_TAG must still be a pointer to something.
    #
    # W1371: only `where` counts -- a `note` may *describe* a pointer that was retired, and treating that
    # description as a live promise made this check fire on a retirement it had itself prompted.  Also
    # only files the commit carries: the first version walked the disk, so on the author's machine it
    # counted four untracked CMakeLists and passed, while the 166 receive gate -- which unpacks the
    # commit with git archive -- counted none and refused the push.  Same lesson as W1355's bom_scan.
    cites = [p for p in pins if "GIT_TAG" in p.get("where", "")]
    if cites:
        hits, how = 0, "walk"
        gm = subprocess.run(["git", "-C", str(repo), "ls-files", "*CMakeLists.txt"],
                            capture_output=True, text=True)
        if (repo / ".git").exists() and gm.returncode == 0:
            how = "git ls-files"
            cands = [repo / x for x in gm.stdout.splitlines()]
        else:
            cands = [x for x in repo.rglob("CMakeLists.txt") if ".git" not in x.parts]
        for cand in cands:
            try:
                if "GIT_TAG" in cand.read_text(encoding="utf-8", errors="replace"):
                    hits += 1
            except OSError:
                pass
        if hits == 0:
            fails.append("C4 a pin cites `CMakeLists.txt ... GIT_TAG` in its `where`, and no CMakeLists.txt "
                         "%s carries one -- the pointer is stale (%d pin(s), via %s)"
                         % ("the commit" if how == "git ls-files" else "in the tree", len(cites), how))
        else:
            notes.append("C4 %d CMakeLists.txt still carry a GIT_TAG (via %s)" % (hits, how))
    else:
        notes.append("C4 no pin promises a CMakeLists GIT_TAG")

    # C5 the overlay pin has a row that says who applies it
    overlay = [p for p in pins if p.get("role") == "mmq_overlay"]
    if overlay:
        short = overlay[0]["sha"][:7]
        if not picks_path.is_file():
            fails.append("C5 %s is missing" % picks_path)
        else:
            row = [l for l in picks_path.read_text(encoding="utf-8").splitlines() if l.split("\t")[1:2] == [short]]
            if not row:
                fails.append("C5 PICKS.tsv has no row whose sha is %s (the overlay pin)" % short)
            elif "recipe_k10" not in row[0]:
                fails.append("C5 PICKS.tsv row for %s does not cite recipe_k10, so nothing says what applies it" % short)
            else:
                notes.append("C5 PICKS.tsv row %s cites recipe_k10" % short)
    return fails, warns, notes


def cannot_prove():
    print("SKIP the tree-side question (does the build tree contain these commits?). Two ways to answer it, "
          "and this file runs neither: `git -C <tree> cat-file -e <sha>^{commit}` where the tree has a "
          "usable .git, or -- for the production tree, whose .git is torn (P1615) -- the blob-hash route: "
          "`ci/engine_build_gate.py --ggml-manifest <tsv> --ggml-tree <tree> --ggml-commit <sha>`, where "
          "the manifest's sha256 is recorded next to `build_pin` in this file. Run it on the host that "
          "built the engine, not here.")


# ---------------------------------------------------------------------------------------------- selftest
def fixture(tmp, npins=6, claim="six", ver="3cf03257f219afbe7334045ff7c6a06ac68c627d",
            status="ADOPTED", with_git_tag=False, picks_cite=True, sha=None, cite_git_tag=False,
            git_init=False, commit=True):
    root = pathlib.Path(tmp)
    (root / "ci/lcpp_picks").mkdir(parents=True, exist_ok=True)
    (root / "engine/third_party/ggml").mkdir(parents=True, exist_ok=True)
    (root / VERSION_REL).write_text(ver + " Sun Sep 20 16:08:11 2026 +0800\n", encoding="utf-8")
    blocks = []
    for i in range(npins):
        role = "cmake_gittag" if i == 0 else ("mmq_overlay" if i == 1 else "other%d" % i)
        s = "4c1004c49221b07c3b8108977e3d1991fc9f45cc" if i == 1 else (sha or ver)
        where = ("CMakeLists.txt FetchContent GIT_TAG + engine/third_party/ggml/VERSION.txt"
                 if (i == 0 and cite_git_tag) else "engine/third_party/ggml/VERSION.txt")
        blocks.append('[[pin]]\nrole = "%s"\nsha = "%s"\nwhere = "%s"\nstatus = "%s"\nk10_production = false\n'
                      % (role, s, where, status))
    (root / "ci/lcpp_picks/PIN.toml").write_text(
        "# The %s pins below are read by recipe_k10.sh --verify\n" % claim + "\n".join(blocks), encoding="utf-8")
    (root / "ci/lcpp_picks/PICKS.tsv").write_text(
        "step\tsha\tpr\tsubject\tsurface\tapplies_alone\tstatus\tevidence\n"
        "10\t4c1004c\t30553\tStream-K\tggml-cuda/mmq.cuh\tyes\tINERT\t%s\n"
        % ("补 recipe_k10.sh 复现" if picks_cite else "no mention"), encoding="utf-8")
    if with_git_tag:
        (root / "CMakeLists.txt").write_text("FetchContent_Declare(ggml GIT_TAG abc)\n", encoding="utf-8")
    if git_init:
        subprocess.run(["git", "init", "-q", str(root)], capture_output=True)
        if commit:
            subprocess.run(["git", "-C", str(root), "add", "-A"], capture_output=True)
        subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-qm", "fixture"], capture_output=True)
    return root


def selftest():
    import tempfile
    bad = 0
    cases = [
        ("clean", dict(), set()),
        ("count_wrong", dict(claim="four"), {"C1"}),
        ("no_claim", dict(claim="many"), {"C1"}),
        ("version_mismatch", dict(sha="0" * 40), {"C3"}),
        ("stale_git_tag", dict(cite_git_tag=True), {"C4"}),
        ("good_git_tag", dict(with_git_tag=True), set()),
        ("bad_status", dict(status="MAYBE"), {"C2"}),
        ("picks_no_cite", dict(picks_cite=False), {"C5"}),
        # W1371: an untracked CMakeLists must not satisfy a promise the commit does not carry
        ("untracked_cmakelists", dict(cite_git_tag=True, with_git_tag=True, git_init=True, commit=False),
         {"C4"}),
        ("tracked_cmakelists_ok", dict(cite_git_tag=True, with_git_tag=True, git_init=True), set()),
    ]
    for name, kw, want in cases:
        with tempfile.TemporaryDirectory() as tmp:
            root = fixture(tmp, **kw)
            fails, _w, _n = check(root)
            got = {f.split()[0] for f in fails}
            # the two GIT_TAG cases differ only in whether the tree has a CMakeLists with GIT_TAG
            if name == "stale_git_tag":
                want = {"C4"}
            if got != want:
                bad += 1
                print("FAIL %-18s want %s got %s :: %s" % (name, sorted(want) or "clean", sorted(got) or "clean",
                                                           " | ".join(fails)[:160]))
    print("%d fixtures, %d failed" % (len(cases), bad))
    return 1 if bad else 0


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=str(pathlib.Path(__file__).resolve().parents[2]))
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--self-test", action="store_true", dest="selftest")
    a = ap.parse_args(argv[1:])
    if a.selftest:
        return selftest()
    fails, warns, notes = check(a.repo)
    for n in notes:
        print("  ok   " + n)
    for w in warns:
        print("  WARN " + w)
    for f in fails:
        print("  FAIL " + f)
    cannot_prove()
    print("RECIPE_K10: %s" % ("PASS (%d checks)" % (len(notes) + len(warns)) if not fails else "FAIL %d" % len(fails)))
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
