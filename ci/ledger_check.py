#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ledger_check -- the completeness gate the ledger never had.

W1315, machine-owner's question: "整个项目中还有没有类似情况了".  The inventory found four
shapes of the same defect, and one cause for all of them: `PROGRESS.tsv` is both the only
denominator and the only record.  A round that never gets written in does not make the total
grow, so the completion rate stays self-consistent and *nothing* fails.  That is why the gap
could survive twelve rounds (W1303-W1314: every round tagged, none of the tags recorded).

This gate makes the five statements checkable:

  C1 rounds   every round that left a commit in this repo has a row of its own in the ledger
              ("own row" = the `source` column names that round, which is stricter than
              "some note mentions it" -- the looser reading is how "149 missing rounds"
              turned out to be 6)
  C2 tags     every release tag is either named in the ledger or indexed in RELEASE_TAGS.tsv
              with the commit it actually points at (a stale index is worse than no index)
  C3 ids      no id appears in the parameter register and in the ledger with two meanings
  C4 refs     every path in the `ref` column resolves under one of the known roots, and the
              number of rows carrying no path at all does not grow
  C5 totals   the ledger's own arithmetic holds: a closed row counted everything it counted, and
              no id is used by two rows

Known debt is grandfathered in `ci/ledger_check_baseline.tsv` so the gate is red on *new*
debt only.  A gate that is red from day one gets bypassed, and a bypassed gate is worse than
none.  Baseline lines can only be removed, never added without a reason in the file.

Where it runs: wherever the ledger exists (166, or the archive mirror).  `--self-test` runs
everywhere, including the GitHub runner, on synthetic fixtures.

  python3 ci/ledger_check.py --self-test
  python3 ci/ledger_check.py --ledger /home/albus/strata166/deploy/PROGRESS.tsv \
      --register /home/albus/strata166/deploy/params/PARAM_REGISTER.tsv \
      --repo /home/albus/strata166 --tags-tsv /home/albus/strata166/deploy/RELEASE_TAGS.tsv
"""
import argparse
import collections
import os
import pathlib
import re
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULT_LEDGER = os.environ.get("STRATA_LEDGER", "/home/albus/strata166/deploy/PROGRESS.tsv")
DEFAULT_REGISTER = os.environ.get("STRATA_REGISTER",
                                  "/home/albus/strata166/deploy/params/PARAM_REGISTER.tsv")
DEFAULT_TAGS = os.environ.get("STRATA_RELEASE_TAGS",
                              "/home/albus/strata166/deploy/RELEASE_TAGS.tsv")
BASELINE = HERE / "ledger_check_baseline.tsv"
# W1325/P1472: a copy of the deploy root says so in this file.  See run_checks.
SNAPSHOT_MARKER = "ARCHIVE_SNAPSHOT.txt"

ROUND_RE = re.compile(r"^\s*W(\d{3,4})\b", re.M)
# W1320: engine/ was missing from this list, so a ref to engine/third_party/... was counted as
# "no path pointer" even though it is the most resolvable kind of pointer there is.
PATH_RE = re.compile(r"(?:^|[\s(（])((?:deploy|docs|ci|albus|tools|pr|engine|terminal|app)/[\w./-]+\.\w+)")


# ---------------------------------------------------------------- reading

def read_ledger(path):
    text = pathlib.Path(path).read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    if not lines:
        raise SystemExit("ledger is empty: %s" % path)
    hdr = lines[0].split("\t")
    if len(hdr) not in (10, 11):
        # W1314: the note column carries tabs.  split("\t", n-1) is required, not optional.
        # W1358: an eleventh column `accept` (ci/accept_spec.py) is allowed and must be the last
        # one, named.  Anything else is refused rather than guessed at.
        raise SystemExit("ledger header is %d columns, expected 10 or 11: %r" % (len(hdr), hdr))
    if len(hdr) == 11 and hdr[10] != "accept":
        raise SystemExit("an eleventh column must be named `accept`, got %r" % hdr[10])
    n = len(hdr)
    rows = [ln.split("\t", n - 1) for ln in lines[1:] if ln.strip()]
    for r in rows:
        if len(r) != n:
            raise SystemExit("row with %d columns: %r" % (len(r), r[:3]))
    return hdr, rows, text


def read_baseline(path=BASELINE):
    if not pathlib.Path(path).is_file():
        return set(), {}
    keep, why = set(), {}
    for ln in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        parts = ln.split("\t")
        key = parts[0].strip()
        keep.add(key)
        why[key] = parts[1].strip() if len(parts) > 1 else ""
    return keep, why


#: Git hands a hook a GIT_INDEX_FILE when it is using a temporary index (`git commit -a` does), and a fixture
#: repository that inherits it reads the *caller's* index: the self-test died with "invalid object ... for
#: '.githooks/pre-commit'" the first time this ran from a `commit -a` (W1341) -- it had passed from `add` + `commit`
#: for years' worth of rounds before that.  Inside a fixture, git must see only its own repository.
GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX")


def clean_git_env(base=None):
    e = dict(os.environ if base is None else base)
    for k in GIT_ENV_DROP:
        e.pop(k, None)
    return e


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo)] + list(args), env=clean_git_env(),
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode, r.stdout, r.stderr


# ---------------------------------------------------------------- checks

def check_rounds(repo, rounds_dir, rows, hdr, baseline, git_log_text=None):
    """C1: a round with a commit here must have its own ledger row.

    W1342/P1548: the ledger lives on 166, which has no source checkout (`git log` there is
    `fatal: not a git repository`), while the checkout lives on the Windows box, which has no
    `deploy/`.  `--git-log FILE` takes `git log --format=%s` from the checkout so the deploy host
    can still answer this question; without it the behaviour is unchanged.
    """
    if git_log_text is not None:
        rc, out, err = 0, git_log_text, ""
    else:
        rc, out, err = git(repo, "log", "--format=%s")
    if rc != 0:
        # W1321: this branch used to return ([], [msg]) -- a 2-tuple where every other path returns a
        # list of (key, message).  run_checks unpacks `for k, _ in findings`, so the gate died with
        # "ValueError: not enough values to unpack (expected 2, got 0)" on the first --status run where
        # --repo was not a git checkout.  A gate that crashes reports nothing at all.
        return [("c1:git", "C1 cannot read git history at %s: %s" % (repo, err.strip()[:120]))]
    committed = set(ROUND_RE.findall(out + "\n"))
    if rounds_dir and pathlib.Path(rounds_dir).is_dir():
        for d in os.listdir(rounds_dir):
            m = re.match(r"w(\d{3,4})", d.lower())
            if m:
                committed.add(m.group(1))
    si = hdr.index("source")
    own = collections.defaultdict(list)
    for r in rows:
        for m in re.findall(r"W(\d{3,4})", r[si]):
            own[m].append(r[1])
    # W1342/P1548: the ledger covers a period, and the repository is older than it.  On 166 the
    # 12,084-subject history carries W7xx-W9xx commits from before the ledger existed, so judging
    # every W number the checkout ever used reports history as debt (95 findings that no commit can
    # close).  The check is "a round the ledger claims to cover must have its row", so the floor is
    # the oldest round the ledger itself names; anything newer must still be there.
    floor = min((int(w) for w in own), default=0)
    return sorted(("round:W%s" % w, "W%s has a commit but no ledger row" % w)
                  for w in committed if w not in own and int(w) >= floor)


def check_tags(repo, tags_tsv, ledger_text, baseline, tags_from_git=None):
    """C2: every tag is indexed, and the index agrees with git.

    The index is the source of truth, not the ledger: a tag name in a note proves nothing about
    which commit a release binary came from. Whether a tag is *named* in the ledger is reported
    as a count (it is real debt, see P1443) but it is not what this check fails on.
    """
    if tags_from_git is not None:
        tags = set(tags_from_git)
    else:
        rc, out, err = git(repo, "tag", "-l", "mi50-*")
        if rc != 0:
            return [("git:tags", "C2 cannot list tags at %s: %s" % (repo, err.strip()[:120]))]
        tags = {t.strip() for t in out.splitlines() if t.strip()}
    index = {}
    p = pathlib.Path(tags_tsv)
    if p.is_file():
        lines = p.read_text(encoding="utf-8-sig").splitlines()
        # W1325/P1472: an EMPTY index is a shape that exists -- the governance archive carries a
        # 0-byte RELEASE_TAGS.tsv -- and this used to be an IndexError, i.e. the gate died instead
        # of reporting.  An empty file cannot index anything, so every tag is unindexed: say that,
        # do not crash.  (Same class as the C1 crash W1321 fixed; the fixture never had an empty
        # file, so the fixture could not catch it.)
        if not lines or "tag" not in lines[0].split("\t"):
            return [(("tagindex:empty") if not lines else ("tagindex:header"),
                     "C2 cannot read RELEASE_TAGS.tsv at %s (%s): %s"
                     % (tags_tsv, "empty file" if not lines else "no 'tag' column",
                        "every tag is unindexed" if not lines else lines[0][:60]))]
        hdr = lines[0].split("\t")
        ti = hdr.index("tag")
        si = hdr.index("sha_full") if "sha_full" in hdr else hdr.index("sha")
        for ln in lines[1:]:
            if ln.strip():
                c = ln.split("\t")
                index[c[ti]] = c[si]
    problems = []
    for t in sorted(tags):
        if t not in index:
            problems.append(("tag:%s" % t,
                             "tag %s is not in RELEASE_TAGS.tsv" % t))
            continue
        if tags_from_git is not None:
            sha = tags_from_git[t]
            if index[t] != sha.strip():
                problems.append(("tag:%s" % t,
                                 "RELEASE_TAGS.tsv has %s for %s but the git snapshot says %s"
                                 % (index[t][:12], t, sha.strip()[:12])))
            continue
        rc2, sha, _ = git(repo, "rev-parse", "%s^{commit}" % t)
        if rc2 == 0 and index[t] != sha.strip():
            problems.append(("tag:%s" % t,
                             "RELEASE_TAGS.tsv has %s for %s but git says %s"
                             % (index[t][:12], t, sha.strip()[:12])))
    # Deliberately NOT a failure: a tag in the index but not in this clone is either a deleted tag
    # or a clone that was never fetched with --tags.  This box cannot tell the two apart, and a
    # gate that guesses turns into a gate that gets bypassed.  It is printed as a count instead.
    return problems


def tag_named(p, ledger_text):
    """How many indexed tags the ledger never names -- a count, not a failure."""
    p = pathlib.Path(p)
    if not p.is_file():
        return 0, 0
    lines = p.read_text(encoding="utf-8-sig").splitlines()
    hdr = lines[0].split("\t")
    ti, hi = hdr.index("tag"), hdr.index("ledger_tag_hit") if "ledger_tag_hit" in hdr else None
    named = total = 0
    for ln in lines[1:]:
        if not ln.strip():
            continue
        c = ln.split("\t")
        total += 1
        if hi is not None:
            named += (c[hi].strip() == "Y")
        else:
            short = re.sub(r"^mi50-[0-9.]+-", "", c[ti])
            named += bool(re.search(r"(?<![0-9a-zA-Z])%s(?![0-9])" % re.escape(short), ledger_text))
    return named, total


def check_ids(register, rows, baseline):
    """C3: one letter, one meaning."""
    p = pathlib.Path(register)
    if not p.is_file():
        return [], ["C3 register missing: %s" % register]
    lines = p.read_text(encoding="utf-8-sig").splitlines()
    reg_ids = set()
    for ln in lines[1:]:
        if ln.strip():
            reg_ids.add(ln.split("\t")[0].strip())
    led_ids = {r[1] for r in rows}
    return [("id:%s" % i,
             "id %s means one thing in PARAM_REGISTER.tsv and another in PROGRESS.tsv" % i)
            for i in sorted(reg_ids & led_ids)]


#: A row in one of these states says its own line is finished, so `done` must equal `count`: the two
#: numbers are the completion rate's numerator and denominator, and a closed row that says 1 of 28
#: understates the rate by 27 (W1339/P1539: 28 of those; W1341: four rows said CLOSED with done 0).
#: Rows with count 0 are not part of the denominator and are left alone -- six DONE rows use that on
#: purpose (P1504-P1509).  REJECTED and WITHDRAWN are *not* judged: whether a refused proposal counts
#: as settled is the ledger owner's call, not this gate's, and WITHDRAWN already says done=count.
CLOSED_STATES = {"DONE", "DONE_NEG", "NA", "CORRECTION", "CLOSED", "REFERENCE", "WITHDRAWN"}


def check_totals(rows, hdr, baseline):
    """C5: the ledger's own arithmetic.  Two failures used to be invisible here.

    A closed row whose `done` is not its `count` (W1339/P1539: 28 of them, D28 saying 1 of 28), and an
    id used twice -- which makes the completion rate count the same item twice, and makes every
    "look it up by id" answer ambiguous.  Both are arithmetic on columns this file already reads, so
    both are cheap to check and expensive to find by hand."""
    ci, di, si = hdr.index("count"), hdr.index("done"), hdr.index("status")
    problems, seen = [], {}
    for n, r in enumerate(rows, start=2):
        rid = r[1].strip()
        if rid in seen:
            problems.append(("dupid:%s" % rid, "id %s is on two rows (lines %d and %d), so it counts twice"
                             % (rid, seen[rid], n)))
        else:
            seen[rid] = n
        try:
            count, done = int(r[ci].strip()), int(r[di].strip())
        except ValueError:
            problems.append(("num:%s" % rid, "row %s (line %d) has count %r and done %r, which are not numbers"
                             % (rid, n, r[ci].strip(), r[di].strip())))
            continue
        state = r[si].strip()
        if state in CLOSED_STATES and count > 0 and done != count:
            problems.append(("total:%s" % rid, "row %s is %s but says done %d of %d, understating the rate by %d"
                             % (rid, state, done, count, count - done)))
    return problems


def check_refs(ledger_path, rows, hdr, roots, archive, baseline, tree_set=None):
    """C4: every path pointer opens somewhere; the number of pointer-less rows does not grow."""
    refs = [r[hdr.index("ref")] for r in rows]
    ids = [r[1] for r in rows]
    nopath = sum(1 for x in refs if not x.strip() or not PATH_RE.search(x))
    ceiling = None
    for k in baseline:
        if k.startswith("nopath:"):
            tail = k.split(":", 1)[1]
            if tail.isdigit():
                ceiling = int(tail)
    problems = []
    if ceiling is None:
        problems.append(("nopath:none", "baseline has no nopath: ceiling -- run --write-baseline"))
    elif nopath > ceiling:
        problems.append(("nopath:over", "%d rows carry no path pointer, baseline ceiling is %d"
                         % (nopath, ceiling)))
    missing = []
    for i, ref in zip(ids, refs):
        for path in PATH_RE.findall(ref or ""):
            cands = [path, "deploy/" + path]
            if path.startswith("albus/"):
                cands.append(path[len("albus/"):])
            ok = False
            for c in cands:
                for root in roots:
                    if root and os.path.exists(os.path.join(root, c)):
                        ok = True
                        break
                if ok:
                    break
            # W1342/P1548: the ledger lives where the source checkout is not.  `--tree-list`
            # (`git ls-tree -r --name-only HEAD`) lets this host answer "is that path in the tree"
            # without a working copy, which is the other half of the split evidence tree.
            if not ok and tree_set is not None:
                for c in cands:
                    if c.replace("\\", "/") in tree_set:
                        ok = True
                        break
            if not ok and archive and os.path.exists(os.path.join(archive, path)):
                ok = True
            if not ok:
                missing.append(("ref:%s" % i, "row %s points at %s, which opens in no known root"
                                % (i, path)))
    problems += missing
    return problems, nopath, len(missing)


def read_git_snapshot(a):
    """W1342/P1548: the two facts C1 and C2 need from git, read from files exported by the checkout.

    --git-log         `git log --format=%s` output (one subject per line)
    --tags-from-git   `tag<TAB>full sha of tag^{commit}` per line
    Neither is allowed to be silently half-present: asking for one without the other leaves that
    check reading a repository this host does not have, which is the failure this flag exists to fix.
    """
    log_path = getattr(a, "git_log", None)
    tags_path = getattr(a, "tags_from_git", None)
    log_text = None
    tags = None
    if log_path:
        p = pathlib.Path(log_path)
        if not p.is_file():
            raise SystemExit("--git-log %s does not exist" % log_path)
        log_text = p.read_text(encoding="utf-8", errors="replace")
    if tags_path:
        p = pathlib.Path(tags_path)
        if not p.is_file():
            raise SystemExit("--tags-from-git %s does not exist" % tags_path)
        tags = {}
        for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln.strip():
                continue
            c = ln.split("\t")
            if len(c) < 2:
                raise SystemExit("--tags-from-git line has no tab: %r" % ln[:80])
            tags[c[0].strip()] = c[1].strip()
    return log_text, tags


def read_tree_list(a):
    """W1342/P1548: `git ls-tree -r --name-only HEAD`, so a host without a checkout can resolve C4."""
    p = getattr(a, "tree_list", None)
    if not p:
        return None
    fp = pathlib.Path(p)
    if not fp.is_file():
        raise SystemExit("--tree-list %s does not exist" % p)
    return {ln.strip().replace("\\", "/") for ln in fp.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip()}


def run_checks(a):
    ledger = pathlib.Path(a.ledger)
    if not ledger.is_file():
        return None
    # W1341: a relative --ledger is a path a person types ("deploy/PROGRESS.tsv" from the deploy root).
    # `.parent.parent` on that spells ".", so the deploy root silently became the working directory and
    # every `deploy/albus/...` ref read as a dangling one.  Resolve first: the roots come from the file.
    ledger = ledger.resolve()
    hdr, rows, text = read_ledger(ledger)
    roots = [a.repo, str(ledger.parent.parent)]
    if a.extras:
        roots += [x for x in a.extras.split(os.pathsep) if x]
    base, _ = read_baseline(a.baseline)
    git_log_text, tags_from_git = read_git_snapshot(a)
    rounds_dir = a.rounds_dir
    raw = {
        "C1": check_rounds(a.repo, rounds_dir, rows, hdr, base, git_log_text),
        "C2": check_tags(a.repo, a.tags_tsv, text, base, tags_from_git),
        "C3": check_ids(a.register, rows, base),
        "C5": check_totals(rows, hdr, base),
    }
    # W1325/P1472: an archive branch of the governance repo carries a 2026-11-29 copy of this very
    # directory.  Read as a ledger it answers every question with that date's numbers; nothing in the
    # file says so.  A copy declares itself with ARCHIVE_SNAPSHOT.txt; without --require-live it is
    # still usable for history, with --require-live it cannot satisfy the live gate.
    snap_file = ledger.parent / SNAPSHOT_MARKER
    snapshot = ""
    if snap_file.is_file():
        snapshot = snap_file.read_text(encoding="utf-8", errors="replace").strip()
    if snapshot and getattr(a, "require_live", False):
        first = snapshot.splitlines()[0] if snapshot.splitlines() else SNAPSHOT_MARKER
        raw["C0"] = [("live", "this ledger is an archived snapshot, not the live one (%s)" % first)]
    tree_set = read_tree_list(a)
    c4, nopath, nmiss = check_refs(ledger, rows, hdr, roots, a.archive, base, tree_set)
    unseen = 0
    tp = pathlib.Path(a.tags_tsv)
    if tp.is_file():
        tlines = tp.read_text(encoding="utf-8-sig").splitlines()
        tset = {l.split("\t")[0] for l in tlines[1:] if l.strip()}
        if tags_from_git is not None:
            unseen = len(tset - set(tags_from_git))
        else:
            rc, out, _ = git(a.repo, "tag", "-l", "mi50-*")
            unseen = len(tset - {x.strip() for x in out.splitlines()}) if rc == 0 else 0
    raw["C4"] = c4
    nopath_key = "nopath:%d" % nopath
    res, keys = {}, set()
    for name, findings in raw.items():
        kept = [k for k, _ in findings if k in base or k == nopath_key]
        fresh = [m for k, m in findings if not (k in base or k == nopath_key)]
        res[name] = (kept, fresh)
        keys |= {k for k, _ in findings}
    return {"rows": len(rows), "res": res, "nopath": nopath, "refmiss": nmiss, "keys": keys,
            "unseen": unseen, "snapshot": snapshot}


def summarise_inputs(a):
    """A stale mirror is the quietest way this gate can lie: print what it read, with counts."""
    import hashlib
    out = []
    for label, path in (("ledger", a.ledger), ("register", a.register), ("tags", a.tags_tsv)):
        p = pathlib.Path(path)
        if not p.is_file():
            out.append("%s=MISSING" % label)
            continue
        raw = p.read_bytes()
        n = raw.count(b"\n")
        out.append("%s=%d rows %s" % (label, max(n - 1, 0), hashlib.md5(raw).hexdigest()[:8]))
    return "  inputs: " + " | ".join(out)


def report(r, quiet=False):
    fails = []
    for name, (kept, fresh) in sorted(r["res"].items()):
        label = {"C0": "live copy", "C1": "rounds", "C2": "tags", "C3": "id spaces",
                 "C4": "ref pointers", "C5": "totals"}[name]
        if fresh:
            fails += ["%s %s: %s" % (name, label, m) for m in fresh]
        if not quiet:
            state = "FAIL" if fresh else "ok"
            print("  %s %-12s %-4s  (%d grandfathered)" % (name, label, state, len(kept)))
    if r.get("snapshot") and not quiet:
        first = r["snapshot"].splitlines()[0]
        print("  SNAPSHOT: %s -- numbers below describe that snapshot, not today" % first)
    if fails:
        print("LEDGER_CHECK: FAIL (%d new)" % len(fails))
        for f in fails:
            print("  -", f)
        return 1
    print("LEDGER_CHECK: PASS (%d rows, %d baselined, %d rows with no path pointer%s)"
          % (r["rows"], sum(len(k) for k, _ in r["res"].values()), r["nopath"],
             ", %d tags not fetched here" % r["unseen"] if r.get("unseen") else ""))
    return 0


# ---------------------------------------------------------------- self test

SELF_LEDGER = "\n".join([
    "block\tid\titem\tsource\tkind\tcount\tdone\tstatus\tnote\tref",
    "B8\tP1\tone\tW100\tcount\t1\t1\tDONE\tfine\tdeploy/PROGRESS.tsv",
    "B8\tP2\ttwo\tW101\tcount\t1\t0\tOPEN\tnodeploy\tdeploy/MISSING_FILE.md",
    "B8\tP3\tthree\tW102\tcount\t1\t0\tOPEN\tnoref\t",
    "B8\tP4\tfour\tW102\tcount\t3\t1\tDONE\tclosed but still says one of three\tdeploy/PROGRESS.tsv",
    "B8\tP3\tthree again\tW102\tcount\t1\t0\tOPEN\tthe same id twice\tdeploy/PROGRESS.tsv",
])

SELF_REG = "\n".join([
    "id\tscope\tname\tvalue\tfamily\tstatus\trequires\tconflicts_with\tsynergizes_with\tevidence\tverdict",
    "P1\tENV\tSTRATA_A\t1\tx\tADOPTED\t\t\t\t\t",
    "P900\tCLI\t--foo\t1\tx\tADOPTED\t\t\t\t\t",
])


def self_test():
    """Positive and negative cases for each check -- a gate that cannot fail is a decoration."""
    ok = True
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="lc_"))
    repo = tmp / "repo"
    repo.mkdir()
    env = clean_git_env(dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                             GIT_COMMITTER_EMAIL="t@t"))
    subprocess.run(["git", "init", "-q", str(repo)], env=env, check=True)
    (repo / "deploy").mkdir()
    (repo / "deploy" / "PROGRESS.tsv").write_text(SELF_LEDGER, encoding="utf-8")
    (repo / "deploy" / "params").mkdir()
    (repo / "deploy" / "params" / "PARAM_REGISTER.tsv").write_text(SELF_REG, encoding="utf-8")
    for msg in ("W100: a", "W101: b", "W102: c", "W103: the unreported round"):
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", msg],
                       env=env, check=True)
    for t in ("mi50-0.2.23-r10", "mi50-0.2.23-r11"):
        subprocess.run(["git", "-C", str(repo), "tag", t], env=env, check=True)
    (repo / "deploy" / "RELEASE_TAGS.tsv").write_text(
        "tag\tsha\tsha_full\tdate\tround\nmi50-0.2.23-r10\tx\t%s\t-\t-\n"
        % subprocess.run(["git", "-C", str(repo), "rev-parse", "mi50-0.2.23-r10"],
                         capture_output=True, text=True).stdout.strip(),
        encoding="utf-8")
    ledger = repo / "deploy" / "PROGRESS.tsv"

    # every check must fire on the fixture
    cases = [
        ("C1 catches a round with a commit and no row", "rounds", "W103"),
        ("C2 catches a tag in neither place", "tags", "r11"),
        ("C3 catches an id with two meanings", "ids", "P1"),
        ("C4 catches a dangling ref", "refs", "MISSING_FILE"),
        ("C5 catches a closed row that counts one of its three", "totals", "says done 1 of 3"),
        ("C5 catches an id used by two rows", "totals", "id P3 is on two rows"),
    ]
    base = tmp / "empty_baseline.tsv"
    base.write_text("nopath:1\n", encoding="utf-8")
    for label, want, needle in cases:
        a = argparse.Namespace(ledger=str(ledger), register=str(repo / "deploy/params/PARAM_REGISTER.tsv"),
                               repo=str(repo), tags_tsv=str(repo / "deploy/RELEASE_TAGS.tsv"),
                               baseline=str(base), archive=None, extras=None, rounds_dir=None)
        r = run_checks(a)
        flat = " ".join(m for _, fresh in r["res"].values() for m in fresh)
        hit = needle in flat
        print("  %-52s %s" % (label, "ok" if hit else "MISS"))
        ok = ok and hit

    # with everything grandfathered it must pass -- that is the only way the gate can be trusted
    grand = tmp / "grand.tsv"
    grand.write_text("\n".join(["round:W103", "tag:mi50-0.2.23-r11", "id:P1",
                                "ref:P2", "nopath:1", "total:P4", "dupid:P3"]) + "\n", encoding="utf-8")
    a = argparse.Namespace(ledger=str(ledger), register=str(repo / "deploy/params/PARAM_REGISTER.tsv"),
                           repo=str(repo), tags_tsv=str(repo / "deploy/RELEASE_TAGS.tsv"),
                           baseline=str(grand), archive=None, extras=None, rounds_dir=None)
    rc = report(run_checks(a), quiet=True)
    print("  %-52s %s" % ("grandfathered fixture passes", "ok" if rc == 0 else "MISS"))
    ok = ok and rc == 0

    # a moved tag must not pass: the index has to agree with git, not just exist
    subprocess.run(["git", "-C", str(repo), "tag", "-f", "mi50-0.2.23-r10", "HEAD~1"], env=env,
                   check=True)
    a.baseline = str(grand)
    r = run_checks(a)
    moved = " ".join(m for _, fresh in r["res"].values() for m in fresh)
    hit = "git says" in moved
    print("  %-52s %s" % ("a moved tag is caught (stale index)", "ok" if hit else "MISS"))
    ok = ok and hit

    # W1358: an eleventh column `accept` must be tolerated (it is the "is it really done" answer the
    # ledger never had), and an eleventh column called anything else must be refused rather than read
    # as if the last two were ref.  Both directions, because a reader that assumes its own width is
    # how the note-with-tabs bug got in.
    eleven = tmp / "eleven.tsv"
    _lines = SELF_LEDGER.splitlines()
    eleven.write_text("\n".join([_lines[0] + "\taccept"] + [l + "\tNO_ACCEPT" for l in _lines[1:]]) + "\n",
                      encoding="utf-8")
    try:
        h11, r11, _ = read_ledger(eleven)
        hit11 = (len(h11) == 11 and h11[10] == "accept" and len(r11) == 5
                 and r11[0][9] == "deploy/PROGRESS.tsv" and r11[0][10] == "NO_ACCEPT")
        label11 = "an 11-column ledger with `accept` last reads"
    except SystemExit as exc:                                    # noqa: BLE001
        hit11, label11 = False, "an 11-column ledger with `accept` last reads (%s)" % exc
    print("  %-52s %s" % (label11, "ok" if hit11 else "MISS"))
    ok = ok and hit11

    wrong = tmp / "wrong11.tsv"
    wrong.write_text(eleven.read_text(encoding="utf-8").replace("ref\taccept", "ref\tverdict"),
                     encoding="utf-8")
    try:
        read_ledger(wrong)
        hitw = False
    except SystemExit as exc:                                    # noqa: BLE001
        hitw = "must be named `accept`" in str(exc)
    print("  %-52s %s" % ("an 11th column with another name is refused", "ok" if hitw else "MISS"))
    ok = ok and hitw

    # W1321: a --repo that is not a git checkout must FAIL cleanly, not raise.  This is the shape of
    # the crash that took the whole --status run down: check_rounds returned ([], [msg]) in its error
    # branch while every other path returns a list of (key, message), and run_checks unpacks pairs.
    notgit = tmp / "notgit"
    notgit.mkdir()
    a2 = argparse.Namespace(ledger=str(ledger), register=str(repo / "deploy/params/PARAM_REGISTER.tsv"),
                            repo=str(notgit), tags_tsv=str(repo / "deploy/RELEASE_TAGS.tsv"),
                            baseline=str(base), archive=None, extras=None, rounds_dir=None)
    try:
        r2 = run_checks(a2)
        flat2 = " ".join(m for _, fresh in r2["res"].values() for m in fresh)
        hit2 = "cannot read git history" in flat2
        label2 = "a non-git --repo fails instead of crashing"
    except Exception as exc:                                    # noqa: BLE001 - the point of the case
        hit2, label2 = False, "a non-git --repo fails instead of crashing (%r)" % (exc,)
    print("  %-52s %s" % (label2, "ok" if hit2 else "MISS"))
    ok = ok and hit2

    # W1342/P1548: on the host that owns the ledger there is no checkout, so C1/C2 read exported
    # snapshots instead.  The fixture proves both directions: the snapshot answers the same
    # questions, and a snapshot that disagrees with the index is still caught.
    glog = tmp / "gitlog.txt"
    gsub = subprocess.run(["git", "-C", str(repo), "log", "--format=%s"], capture_output=True, text=True)
    glog.write_text(gsub.stdout, encoding="utf-8")
    sha10 = subprocess.run(["git", "-C", str(repo), "rev-parse", "mi50-0.2.23-r10"],
                           capture_output=True, text=True).stdout.strip()
    sha11 = subprocess.run(["git", "-C", str(repo), "rev-parse", "mi50-0.2.23-r11"],
                           capture_output=True, text=True).stdout.strip()
    gtags = tmp / "tags_from_git.tsv"
    gtags.write_text("mi50-0.2.23-r10\t%s\nmi50-0.2.23-r11\t%s\n" % (sha10, sha11), encoding="utf-8")
    a5 = argparse.Namespace(ledger=str(ledger), register=str(repo / "deploy/params/PARAM_REGISTER.tsv"),
                            repo=str(notgit), tags_tsv=str(repo / "deploy/RELEASE_TAGS.tsv"),
                            baseline=str(base), archive=None, extras=None, rounds_dir=None,
                            git_log=str(glog), tags_from_git=str(gtags))
    r5 = run_checks(a5)
    flat5 = " ".join(m for _, fresh in r5["res"].values() for m in fresh)
    hit5 = ("round:W103" in " ".join(k for _, fresh in r5["res"].values() for k in [])
            or "W103 has a commit but no ledger row" in flat5) and "cannot read git history" not in flat5
    print("  %-52s %s" % ("--git-log answers C1 on a host with no checkout", "ok" if hit5 else "MISS"))
    ok = ok and hit5
    bad = tmp / "tags_moved.tsv"
    bad.write_text("mi50-0.2.23-r10\t%s\nmi50-0.2.23-r11\t%s\n" % ("0" * 40, sha11), encoding="utf-8")
    a6 = argparse.Namespace(ledger=str(ledger), register=str(repo / "deploy/params/PARAM_REGISTER.tsv"),
                            repo=str(notgit), tags_tsv=str(repo / "deploy/RELEASE_TAGS.tsv"),
                            baseline=str(base), archive=None, extras=None, rounds_dir=None,
                            git_log=str(glog), tags_from_git=str(bad))
    r6 = run_checks(a6)
    flat6 = " ".join(m for _, fresh in r6["res"].values() for m in fresh)
    hit6 = "but the git snapshot says" in flat6
    print("  %-52s %s" % ("a snapshot that disagrees with the index is caught", "ok" if hit6 else "MISS"))
    ok = ok and hit6

    # W1325: a 0-byte RELEASE_TAGS.tsv is not hypothetical -- the governance archive carries one.
    # It used to be an IndexError on lines[0], i.e. the gate died instead of reporting.
    empty_tags = tmp / "empty_tags.tsv"
    empty_tags.write_text("", encoding="utf-8")
    a4 = argparse.Namespace(ledger=str(ledger), register=str(repo / "deploy/params/PARAM_REGISTER.tsv"),
                            repo=str(repo), tags_tsv=str(empty_tags), baseline=str(base),
                            archive=None, extras=None, rounds_dir=None, require_live=False)
    try:
        r4 = run_checks(a4)
        flat4 = " ".join(m for _, fresh in r4["res"].values() for m in fresh)
        hit4, label4 = "empty file" in flat4, "an empty RELEASE_TAGS.tsv is reported, not a crash"
    except Exception as exc:                                    # noqa: BLE001 - the point of the case
        hit4, label4 = False, "an empty RELEASE_TAGS.tsv crashes the gate (%r)" % (exc,)
    print("  %-52s %s" % (label4, "ok" if hit4 else "MISS"))
    ok = ok and hit4

    # W1325/P1472: a copy of the deploy root declares itself, and --require-live refuses it.  Both
    # directions are tested: without the flag the history stays readable, with it the copy cannot
    # stand in for the live ledger.
    snap = tmp / "snap"
    (snap / "params").mkdir(parents=True)
    (snap / "PROGRESS.tsv").write_text(SELF_LEDGER, encoding="utf-8")
    (snap / "params" / "PARAM_REGISTER.tsv").write_text(SELF_REG, encoding="utf-8")
    (snap / SNAPSHOT_MARKER).write_text(
        "snapshot_taken=2026-11-29T19:14:58+08:00\n"
        "superseded_by=/home/albus/strata166/deploy\n"
        "note=this directory is a frozen copy; do not point STRATA_LEDGER_REPO here\n",
        encoding="utf-8")
    for want_live, expect_c0 in ((False, False), (True, True)):
        a3 = argparse.Namespace(ledger=str(snap / "PROGRESS.tsv"),
                                register=str(snap / "params/PARAM_REGISTER.tsv"),
                                repo=str(repo), tags_tsv=str(repo / "deploy/RELEASE_TAGS.tsv"),
                                baseline=str(base), archive=None, extras=None, rounds_dir=None,
                                require_live=want_live)
        r3 = run_checks(a3)
        got = "C0" in r3["res"]
        hit3 = got == expect_c0
        print("  %-52s %s" % ("a snapshot %s --require-live" % ("fails under" if expect_c0 else "reads without"),
                              "ok" if hit3 else "MISS"))
        ok = ok and hit3
        ok = ok and bool(r3.get("snapshot"))

    print("LEDGER_CHECK SELF-TEST: %s" % ("PASS (11/11)" if ok else "FAIL"))
    return 0 if ok else 1


# ---------------------------------------------------------------- main

def write_baseline(a):
    a.baseline = "/nonexistent"
    print(summarise_inputs(a)) if not a.quiet else None
    r = run_checks(a)
    if r is None:
        raise SystemExit("no ledger at %s" % a.ledger)
    lines = ["# W1315: debt the gate found on its first run, plus debt that only exists on the other",
             "# host (a ref that lives on 166 is not visible from the archive mirror). Keys may be",
             "# removed as the debt is paid; a NEW key needs a reason on the same line.",
             "# nopath:<N> is the ceiling on rows carrying no path pointer: it may fall, never rise."]
    for k in sorted(r["keys"]):
        if k.startswith("nopath:"):
            continue
        lines.append(k)
    lines.append("nopath:%d" % r["nopath"])
    BASELINE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("wrote %s (%d keys)" % (BASELINE, len(lines) - 4))


def emit_keys(a, path):
    print(summarise_inputs(a)) if not a.quiet else None
    r = run_checks(a)
    if r is None:
        raise SystemExit("no ledger at %s" % a.ledger)
    pathlib.Path(path).write_text("\n".join(sorted(r["keys"])) + "\n", encoding="utf-8")
    print("emitted %d keys to %s" % (len(r["keys"]), path))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", default=DEFAULT_LEDGER)
    ap.add_argument("--register", default=DEFAULT_REGISTER)
    ap.add_argument("--tags-tsv", default=DEFAULT_TAGS)
    ap.add_argument("--repo", default=str(ROOT))
    ap.add_argument("--rounds-dir", default=None,
                    help="per-round output directories to count as claimed rounds; default ROOT/albus "
                         "unless --git-log is given (the snapshot is then the only source)")
    ap.add_argument("--archive")
    ap.add_argument("--extras", help="extra roots, separated by os.pathsep")
    ap.add_argument("--baseline", default=str(BASELINE))
    ap.add_argument("--git-log", help="`git log --format=%%s` exported from the source checkout "
                    "(for hosts that have the ledger but no checkout, e.g. 166)")
    ap.add_argument("--tags-from-git", help="`tag<TAB>sha` for `git tag -l 'mi50-*'`, exported likewise")
    ap.add_argument("--tree-list", help="`git ls-tree -r --name-only HEAD` exported from the checkout, "
                    "so C4 can resolve source refs on a host that has no working copy")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--write-baseline", action="store_true")
    ap.add_argument("--emit-keys", help="write the current finding keys here (for merging hosts)")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--require", action="store_true",
                    help="fail when the ledger is absent (166 / round close); default is a loud SKIP")
    ap.add_argument("--require-live", action="store_true",
                    help="fail when the ledger directory is an ARCHIVE_SNAPSHOT (a copy, not the live one)")
    a = ap.parse_args()
    # The snapshot already lists every round the checkout knows.  The deploy host's albus/ also holds
    # per-round output directories for rounds older than the ledger (history, not missing rows), so
    # with --git-log the directories are not consulted unless the caller names one.
    if a.rounds_dir is None and not a.git_log:
        a.rounds_dir = str(ROOT / "albus")
    if a.self_test:
        return self_test()
    if a.emit_keys:
        emit_keys(a, a.emit_keys)
        return 0
    if a.write_baseline:
        write_baseline(a)
        return 0
    print(summarise_inputs(a)) if not a.quiet else None
    r = run_checks(a)
    if r is None:
        msg = "LEDGER_CHECK: SKIP -- no ledger at %s" % a.ledger
        if a.require:
            print(msg + " (required)")
            return 1
        print(msg)
        return 0
    return report(r)


if __name__ == "__main__":
    sys.exit(main())
