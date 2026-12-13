#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""engine_build_gate -- "is the tree that is committed actually compilable", as a data check.

W1365, measured: the v0.2.30 merge (56eef88f4) produced a mainline that does **not** compile.
20 errors, the first being `qsa_decode_attn.cu:1866: use of undeclared identifier 'pdl_trigger'`.
At the moment that commit was made, all four gates were green -- ROUND_GATE, backend_guard_audit,
test_inventory and ci_wiring -- because **not one of them compiles the engine**.  A merge that
brings in 321 lines of upstream kernel code whose header block git awarded to our side is a
perfectly clean textual merge, a perfectly green gate run, and a broken tree.

So this gate does not ask "did you run a build".  It asks the only question that survives a
rewritten history: **does a compiled artefact exist whose source tree is the engine surface of
HEAD**.  That is a fact about two hashes, so it belongs in a table:

    ci/ENGINE_BUILD_EVIDENCE.tsv
      round  src_sha  ggml_sha  ggml_alias  recipe  rc  artifact_bytes  artifact_md5  log  note

One row per build.  `src_sha` is a commit in *this* repository (that is what makes the row
checkable later, by anyone, with no host access), `ggml_sha`/`ggml_alias` name the llama.cpp
tree it was built against, `recipe` is the full `-D...` string, and `artifact_md5` is the binary.

The verdict on HEAD:

  * the engine surface of HEAD is the set of paths under these faces
        engine/src  engine/include  engine/sycl  engine/metal  engine/cmake
        engine/CMakeLists.txt  engine/third_party
  * a row *covers* HEAD when its `src_sha` is HEAD or an ancestor of HEAD **and**
    `git diff src_sha HEAD -- <faces>` is empty.  Later documentation commits therefore do not
    invalidate a build; a later engine commit does, which is the point.
  * HEAD is a PASS when at least one covering row has rc=0, a positive artefact size, a 64-hex
    digest, and a recipe that carries the three switches measured on 2026-12-13 (see R5).
  * HEAD is a FAIL when the engine surface changed since `--base` and no row covers it.

Rules (each has a fixture):

  R1  the table's header names every column; a missing column is a failure, not an empty cell
  R2  the engine surface of HEAD must be covered by a row with rc=0 (silence is not a pass)
  R3  `src_sha` must be a real commit object in this repository
  R4  the artefact must be non-empty and its digest 32 hex characters (md5 -- the same digest the
      production engine is identified by, `strata-0.1.77-w1322-1eecfa29`)
  R5  the recipe must carry `-DSTRATA_HIP_GFX906=ON`, `-DSTRATA_ENABLE_HIP=OFF` and
      `-DSTRATA_GGML_DIR=`.  Measured 2026-12-13: the first is the only switch that makes this
      tree build for gfx906 at all (upstream's own `engine/cmake/hip_backend.cmake:31` accepts
      only wave32 gfx11xx/gfx12xx), and it is mutually exclusive with the second --
      `engine/CMakeLists.txt:168` makes both-on a FATAL error.  Three configuration attempts
      were spent learning that; the check is how the fourth round does not repeat it.
  R6  `--verify-artifacts --artifact-root DIR` re-hashes the binary on disk and reads the compile
      log.  This is the only check that cannot be satisfied by editing a table, so it runs where
      the artefacts are (the GPU host), and says SKIP elsewhere -- never a quiet pass.  What the
      log must contain was measured, not guessed: the successful W1365 log ends
      `[127/127] Linking HIP executable strata` and has zero `error:`, while the *failed* log in
      the same directory (`outA/build.log`) is the only one that carries an error -- so the check
      reads the file named in the row and not the directory.
      An `artifact_path` beginning with `!` means the row is history: its binary was overwritten by
      a later build of the same tree (W1367 rebuilt the control arm in the directory an earlier row
      named, and the old md5 stopped matching).  Declared rather than deleted, because the numbers
      are still what happened; skipped rather than failed, because a file that was deliberately
      reused is not a missing file.  New rows put their binary under a directory named for the
      commit, so this does not happen again.
  R7  an unreadable table, an empty table with a changed engine surface, or a run with no
      repository is a failure with a named reason.

Nothing here compiles anything.  Compiling takes four minutes and a GPU host; the gate is the
bookkeeping that makes a compile a claim instead of a memory.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TABLE = os.path.join(HERE, "ENGINE_BUILD_EVIDENCE.tsv")

COLUMNS = ("round", "src_sha", "ggml_sha", "ggml_alias", "recipe", "rc",
           "artifact_bytes", "artifact_md5", "artifact_path", "log", "note")

# The surface whose change makes a previous build unrepresentative of HEAD.  Kept narrow on
# purpose: touching docs/ or ci/ must not force a rebuild, or the gate gets switched off.
FACES = ("engine/src", "engine/include", "engine/sycl", "engine/metal",
         "engine/cmake", "engine/CMakeLists.txt", "engine/third_party")

# R5.  Measured, not assumed -- see the docstring.
REQUIRED_RECIPE = ("-DSTRATA_HIP_GFX906=ON", "-DSTRATA_ENABLE_HIP=OFF", "-DSTRATA_GGML_DIR=")

HEX32 = re.compile(r"^[0-9a-f]{32}$")
SHA = re.compile(r"^[0-9a-f]{7,40}$")

# What a successful build log looks like.  Measured on the W1365 outA build; the failing log next
# to it (outA/build.log) is distinguished by `error:` alone, so both halves are checked.
LINKED = re.compile(r"^\[\d+/\d+\] Linking HIP executable\b", re.M)


def clean_env(base=None):
    """The gate may be called from a git hook, which exports GIT_DIR/GIT_WORK_TREE and thereby
    overrides `-C` and the working directory.  W1362 measured what that costs: a fixture wrote
    four commits and three blobs into the repository it was checking.  Every subprocess here
    starts from a scrubbed environment."""
    env = dict(os.environ if base is None else base)
    for k in list(env):
        if k.startswith("GIT_"):
            del env[k]
    return env


def git(args, cwd, check=False):
    r = subprocess.run(["git"] + list(args), cwd=str(cwd), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=clean_env())
    if check and r.returncode != 0:
        raise RuntimeError("git %s failed in %s: %s" % (" ".join(args), cwd,
                                                        (r.stdout + r.stderr).strip()[:300]))
    return r


def read_table(path):
    """Returns (rows, error).  A missing table is not an error at the file level -- the caller
    decides whether an empty table is fatal (it is, once the engine surface moved)."""
    if not os.path.exists(path):
        return [], None
    try:
        # utf-8-sig, not utf-8: this file was created on Windows, where the default is BOM, and a
        # BOM makes the first line start with \ufeff instead of '#'.  The comment line then reads
        # as the header and the real header as a 10-cell data row -- which is exactly how this
        # tool's first real run failed.  Strip it rather than asking editors to be careful.
        with open(path, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except OSError as e:
        return [], "cannot read %s: %s" % (path, e)
    header = None
    rows = []
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.startswith("#"):
            continue
        cells = line.split("\t")
        if header is None:
            header = cells
            continue
        if len(cells) != len(header):
            return [], "%s:%d has %d cells, header names %d" % (path, n, len(cells), len(header))
        rows.append(dict(zip(header, cells)))
    if header is None:
        return [], None
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        return [], "%s header is missing %s (a missing column is a failure, never an empty cell)" % (
            path, ", ".join(missing))
    return rows, None


def engine_surface_changed(repo, base, head):
    r = git(["diff", "--name-only", base, head, "--"] + list(FACES), repo)
    if r.returncode != 0:
        return None, (r.stdout + r.stderr).strip()[:300]
    return [p for p in r.stdout.split() if p], None


def is_ancestor(repo, older, newer):
    return git(["merge-base", "--is-ancestor", older, newer], repo).returncode == 0


def covers(repo, row, head):
    """A row covers HEAD when its source tree is HEAD's engine surface."""
    sha = (row.get("src_sha") or "").strip()
    if not SHA.match(sha):
        return False, "src_sha %r is not a commit id" % sha
    if git(["cat-file", "-e", sha + "^{commit}"], repo).returncode != 0:
        return False, "src_sha %s is not a commit in this repository" % sha
    if not is_ancestor(repo, sha, head):
        return False, "src_sha %s is not an ancestor of HEAD (%s)" % (sha[:9], head[:9])
    diff, err = engine_surface_changed(repo, sha, head)
    if diff is None:
        return False, "cannot diff %s..HEAD: %s" % (sha[:9], err)
    if diff:
        return False, "engine surface changed after %s: %s%s" % (
            sha[:9], ", ".join(diff[:3]), "" if len(diff) <= 3 else " (+%d more)" % (len(diff) - 3))
    return True, "covers HEAD's engine surface"


def audit(repo, table, base=None, artifact_root=None, ggml_proof=None):
    """Returns (fails, oks, info).  Never raises for a data problem."""
    fails, oks, info = [], [], {}
    head_r = git(["rev-parse", "HEAD"], repo)
    if head_r.returncode != 0:
        return (["%s is not a git work tree (%s)" % (repo, (head_r.stdout + head_r.stderr).strip()[:160])],
                [], {})
    head = head_r.stdout.strip()
    info["head"] = head

    rows, err = read_table(table)
    if err:
        return [err], [], info
    info["rows"] = len(rows)

    if base:
        br = git(["rev-parse", "--verify", base + "^{commit}"], repo)
        if br.returncode != 0:
            fails.append("--base %s is not a commit" % base)
            base = None
        else:
            base = br.stdout.strip()
    info["base"] = base

    changed = None
    if base:
        changed, err = engine_surface_changed(repo, base, head)
        if changed is None:
            fails.append("cannot diff %s..HEAD: %s" % (base[:9], err))
            changed = []
        else:
            info["changed"] = len(changed)

    covering, reasons = [], []
    for row in rows:
        ok, why = covers(repo, row, head)
        if ok:
            covering.append(row)
        elif row.get("src_sha"):
            reasons.append("%s: %s" % ((row.get("src_sha") or "")[:9], why))
    info["covering"] = len(covering)

    if not covering:
        if changed is not None and not changed:
            oks.append("engine surface unchanged since %s; %d row(s), none covering -- nothing to "
                       "build" % (base[:9], len(rows)))
            return fails, oks, info
        if changed is None and not rows:
            return (["no build evidence at all (%s absent or empty) and no --base to bound the "
                     "question; pass --base <ref> or write a row" % os.path.basename(table)],
                    oks, info)
        detail = ("engine surface changed in %d path(s) since %s" % (len(changed), base[:9])
                  if changed is not None else "the table has %d row(s)" % len(rows))
        fails.append("no build evidence covers HEAD (%s); %s%s" % (
            head[:9], detail,
            "; " + "; ".join(reasons[:2]) if reasons else ""))
        return fails, oks, info

    # The table is a ledger, not a certificate: a build that failed is a fact worth recording
    # (W1365's b13235 arm is exactly that, and it is why P1604 is blocked rather than open).  So a
    # row that covers HEAD but ends rc!=0 is a WARN, and it only becomes a FAIL when nothing
    # better covers HEAD -- otherwise one honest failure would keep the gate red forever, and the
    # next round would "fix" it by deleting the row.
    good, warns = [], []
    for row in covering:
        tag = "%s %s" % (row.get("round", "?"), (row.get("src_sha") or "")[:9])
        rc = (row.get("rc") or "").strip()
        if rc != "0":
            warns.append("%s: build exited rc=%r, a failed build proves nothing on its own" % (tag, rc))
            continue
        size = (row.get("artifact_bytes") or "").strip()
        if not size.isdigit() or int(size) <= 0:
            warns.append("%s: artifact_bytes %r is not a positive size" % (tag, size))
            continue
        digest = (row.get("artifact_md5") or "").strip().lower()
        if not HEX32.match(digest):
            warns.append("%s: artifact_md5 %r is not an md5" % (tag, digest))
            continue
        recipe = row.get("recipe") or ""
        absent = [s for s in REQUIRED_RECIPE if s not in recipe]
        if absent:
            warns.append("%s: recipe is missing %s -- that is a build of a different tree than the "
                         "one that ships" % (tag, ", ".join(absent)))
            continue
        if not (row.get("ggml_sha") or "").strip() or not SHA.match((row.get("ggml_sha") or "").strip()):
            warns.append("%s: ggml_sha %r is not a commit id, so the build's other half is unnamed"
                         % (tag, row.get("ggml_sha")))
            continue
        good.append(row)

    info["warns"] = warns
    if not good:
        fails.append("%d row(s) cover HEAD and none of them is usable: %s"
                     % (len(covering), "; ".join(warns[:2])))
        return fails, oks, info

    best = good[0]
    oks.append("HEAD %s is covered by %s: rc=0, %s B, md5 %s, ggml %s" % (
        head[:9], best.get("round") or best.get("src_sha", "")[:9],
        best.get("artifact_bytes"), (best.get("artifact_md5") or "")[:12],
        (best.get("ggml_alias") or best.get("ggml_sha", "")[:9])))

    # R6: the one check a table edit cannot fake.  Runs when a root is given, or when a row
    # names an absolute artefact path (that path can be checked wherever it exists).
    if artifact_root or any((r.get("artifact_path") or "").strip() for r in good):
        f2, o2, s2 = verify_artifacts(good, artifact_root, ggml_proof)
        fails += f2
        oks += o2
        info["skips"] = s2
    return fails, oks, info


def verify_artifacts(rows, artifact_root=None, ggml_proof=None):
    """R6, alone: does each claimed binary actually hash to what the row says, and does its log
    record a finished link?  Split out because the two halves of this gate live on two machines --
    the history is in the source checkout, the binaries are on the GPU host, and neither machine
    can answer the other's question.  Returns (fails, oks, skips)."""
    fails, oks, skips = [], [], []
    for row in rows:
        tag = "%s %s" % (row.get("round", "?"), (row.get("src_sha") or "")[:9])
        art = (row.get("artifact_path") or "").strip()
        if art.startswith("!"):
            # A historical row whose binary was overwritten by a later build of the same tree (W1367:
            # the control arm was rebuilt in the directory the earlier row pointed at, so the old
            # md5 stopped matching).  Declared, not silent: the row keeps its place and its numbers
            # stay on the record, but it cannot be re-hashed and says so.
            skips.append("%s: artefact declared gone (%s) -- a later build reused that directory; "
                         "the row is history, not evidence" % (tag, art[1:]))
            continue
        if not art:
            art = os.path.join(artifact_root or "", "%s-strata" % (row.get("src_sha") or "")[:9])
        # An absolute path whose directory is not on this machine is a SKIP, not a failure: the
        # same table is read on the workspace host and on the GPU host, and a check that is red
        # for "you are on the wrong machine" gets switched off.  A directory that IS here but does
        # not hold the binary is a failure -- that is a file that went missing.
        parent = os.path.dirname(art)
        if parent and not os.path.isdir(parent) and not artifact_root:
            skips.append("%s: %s is not on this host; run where the build happened to verify the "
                         "bytes" % (tag, parent))
            continue
        if not os.path.exists(art):
            cand = _find_artifact(artifact_root, row) if artifact_root else None
            if cand is None:
                fails.append("%s: no artefact at %s, and none named for %s under %s (a row whose "
                             "binary is absent is a claim, not evidence)"
                             % (tag, art, (row.get("src_sha") or "")[:9],
                                artifact_root or "no --artifact-root"))
                continue
            art = cand
        h = hashlib.md5()
        with open(art, "rb") as f:
            for blk in iter(lambda: f.read(1 << 20), b""):
                h.update(blk)
        got_md5 = h.hexdigest()
        size = os.path.getsize(art)
        if got_md5 != (row.get("artifact_md5") or "").strip().lower():
            fails.append("%s: %s hashes to %s, the row says %s"
                         % (tag, art, got_md5, (row.get("artifact_md5") or "").strip().lower()))
            continue
        if str(size) != (row.get("artifact_bytes") or "").strip():
            fails.append("%s: %s is %d B, the row says %s B"
                         % (tag, art, size, row.get("artifact_bytes")))
            continue
        log = (row.get("log") or "").strip()
        if not log or not os.path.exists(log):
            fails.append("%s: log %r is absent -- the compile cannot be audited without it"
                         % (tag, log))
            continue
        with open(log, encoding="utf-8", errors="replace") as f:
            text = f.read()
        errs = text.count("error:")
        if errs:
            fails.append("%s: %s carries %d `error:` line(s); this is the log of a failed build"
                         % (tag, log, errs))
            continue
        if not LINKED.search(text):
            fails.append("%s: %s has no `[n/n] Linking HIP executable` line, so it does not "
                         "record a completed link" % (tag, log))
            continue
        # W1368/P1608: the row's ggml_sha was, until now, the cloner's word.  It can be checked when
        # the mounted tree has a usable .git -- cmake prints `-- ggml commit: <sha>` and both W1367
        # arms recorded it.  Measured: /home/albus/w1365/ggml13235 (a clone) prints 6790357, while
        # /home/albus/w1322/ggml13085 prints `unknown` because its .git exists but HEAD does not
        # resolve (`git rev-parse HEAD` -> "ambiguous argument 'HEAD'", a partial repository).  So a
        # missing line is not a failure of the tree under test -- but it must not read as a pass
        # either, and it is counted.
        cfg = os.path.join(os.path.dirname(log), "cfg.log")
        proved = False
        if os.path.exists(cfg):
            with open(cfg, encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = re.search(r"ggml commit:\s*([0-9a-f]{7,40})", line)
                    if m:
                        want = (row.get("ggml_sha") or "").strip().lower()
                        seen = m.group(1).lower()
                        if not want.startswith(seen) and not seen.startswith(want[:len(seen)]):
                            fails.append("%s: the build says ggml commit %s, the row says %s"
                                         % (tag, seen, want[:12]))
                        else:
                            proved = True
                        break
        # W1373/P1627: asking a tree to attest itself only works if it can answer, and the tree that
        # ships cannot (`git rev-parse HEAD` -> ambiguous).  Accept a second proof of the same claim:
        # the commit's own file listing against the tree's bytes, by blob hash (ci/ggml_identity.py).
        # Not a weaker check -- it is the one that answered P1615, 5012 of 5012 -- but it must name
        # itself in the output, manifest sha256 included, or the row rests on an un-fingerprinted file.
        note = "self-proved" if proved else None
        if not proved and ggml_proof:
            commit = (ggml_proof.get("commit") or "").lower()
            want = (row.get("ggml_sha") or "").strip().lower()
            if commit and want.startswith(commit[:12]):
                sys.path.insert(0, HERE)
                import ggml_identity as GI  # noqa: E402
                man, tree = ggml_proof.get("manifest"), ggml_proof.get("tree")
                if not (man and os.path.isfile(man) and tree and os.path.isdir(tree)):
                    skips.append("%s: --ggml-manifest / --ggml-tree not usable; identity not proved" % tag)
                else:
                    want_files = GI.load_manifest(man)
                    res = GI.compare(tree, want_files)
                    msum = hashlib.sha256(open(man, "rb").read()).hexdigest()
                    if res["differ"] == 0 and res["missing"] == 0 and res["extra"] == 0:
                        note = ("self-proved by blob hash against %s (%d/%d files identical; manifest "
                                "sha256 %s)" % (commit[:12], res["same"], len(want_files), msum[:16]))
                    else:
                        first = (res["differ_paths"] + res["missing_paths"] + res["extra_paths"] or ["?"])[0]
                        fails.append("%s: the tree is not %s by content -- %d differ, %d missing, %d extra "
                                     "(first: %s)" % (tag, commit[:12], res["differ"], res["missing"],
                                                      res["extra"], first))
                        note = "identity REFUTED by blob hash"
        oks.append("verified on disk: %s %d B md5 %s, log clean (0 error, link step present), "
                   "ggml identity %s" % (os.path.basename(art), size, got_md5,
                                         note or "NOT self-proved (no usable .git in the mounted tree)"))
    return fails, oks, skips


def _find_artifact(root, row):
    """The host keeps builds in per-round directories, so accept any file named `strata` in a
    tree whose path names the row's src_sha or round -- never a wildcard guess across rounds."""
    keys = [k for k in ((row.get("src_sha") or "")[:9], row.get("round") or "") if k]
    for dirpath, _dirnames, filenames in os.walk(root):
        if "strata" not in filenames:
            continue
        if any(k and k in dirpath for k in keys):
            return os.path.join(dirpath, "strata")
    return None


# ---------------------------------------------------------------- fixtures

def _repo(tmp):
    root = os.path.join(tmp, "r")
    os.makedirs(os.path.join(root, "engine", "src"), exist_ok=True)
    os.makedirs(os.path.join(root, "docs"), exist_ok=True)
    git(["init", "-q", "."], root)
    with open(os.path.join(root, "engine", "src", "a.cu"), "w", encoding="utf-8") as f:
        f.write("// one\n")
    with open(os.path.join(root, "docs", "x.md"), "w", encoding="utf-8") as f:
        f.write("# x\n")
    return root


def _commit(root, msg, touch=None, body=None):
    if touch:
        with open(os.path.join(root, touch), "w", encoding="utf-8") as f:
            f.write(body if body is not None else "# %s\n" % msg)
    git(["-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], root, check=True)
    git(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", msg], root, check=True)
    return git(["rev-parse", "HEAD"], root).stdout.strip()


RECIPE_OK = ("-DCMAKE_BUILD_TYPE=Release -DSTRATA_ENABLE_HIP=OFF -DSTRATA_HIP_GFX906=ON "
             "-DSTRATA_ENABLE_CUDA=OFF -DSTRATA_BUILD_TESTS=OFF -DSTRATA_GGML_DIR=/ggml")


def _row(sha, **kw):
    base = {"round": "W1365", "src_sha": sha, "ggml_sha": "aa16847d7c49c1094d076dc8e1cdd2413b485a98",
            "ggml_alias": "b13085", "recipe": RECIPE_OK, "rc": "0",
            "artifact_bytes": "54894616",
            "artifact_md5": "98068b3284181e74e696e401e45f8c2e", "artifact_path": "",
            "log": "/tmp/build.log", "note": "fixture"}
    base.update(kw)
    return base


def _write_table(path, rows, columns=COLUMNS):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\t".join(columns) + "\n")
        for r in rows:
            f.write("\t".join(str(r.get(c, "")) for c in columns) + "\n")


def self_test():
    tmp = tempfile.mkdtemp(prefix="ebg-")
    cases, bad = [], 0
    try:
        def run_case(name, fn):
            nonlocal bad
            sub = tempfile.mkdtemp(dir=tmp)
            try:
                ok, detail = fn(sub)
            except Exception as e:  # a fixture that crashes is a fixture that proves nothing
                ok, detail = False, "%s: %s" % (type(e).__name__, e)
            cases.append((name, ok))
            if not ok:
                bad += 1
            print("  %-30s %-5s %s" % (name, "ok" if ok else "MISS", detail))

        def no_change(sub):
            r = _repo(sub)
            first = _commit(r, "one")
            _commit(r, "docs only", "docs/x.md", "# y\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [])
            f, o, i = audit(r, t, base=first)
            return (not f and i.get("changed") == 0,
                    "%d fail / changed=%s" % (len(f), i.get("changed")))

        def change_no_evidence(sub):
            r = _repo(sub)
            first = _commit(r, "one")
            _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [])
            f, _, _ = audit(r, t, base=first)
            return (len(f) == 1 and "no build evidence covers HEAD" in f[0], f[0][:110] if f else "no fail")

        def covered(sub):
            r = _repo(sub)
            head = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(head)])
            f, o, _ = audit(r, t)
            return (not f and any("is covered by" in x for x in o), (f[0][:110] if f else o[0][:110]))

        def stale(sub):
            r = _repo(sub)
            a = _commit(r, "engine one", "engine/src/a.cu", "// one\n")
            _commit(r, "engine two", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(a)])
            f, _, _ = audit(r, t)
            return (len(f) == 1 and "engine surface changed after" in f[0],
                    f[0][:120] if f else "no fail")

        def docs_after(sub):
            r = _repo(sub)
            a = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            _commit(r, "docs", "docs/x.md", "# z\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(a)])
            f, o, _ = audit(r, t)
            return (not f and o, "docs commit did not invalidate the build" if not f else f[0][:110])

        def rc_nonzero(sub):
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, rc="1")])
            f, _, _ = audit(r, t)
            return (len(f) == 1 and "rc='1'" in f[0], f[0][:110] if f else "no fail")

        def recipe_short(sub):
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, recipe="-DCMAKE_BUILD_TYPE=Release -DSTRATA_GGML_DIR=/ggml")])
            f, _, _ = audit(r, t)
            return (len(f) == 1 and "-DSTRATA_HIP_GFX906=ON" in f[0], f[0][:120] if f else "no fail")

        def zero_artifact(sub):
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_bytes="0")])
            f, _, _ = audit(r, t)
            return (len(f) == 1 and "not a positive size" in f[0], f[0][:110] if f else "no fail")

        def bad_digest(sub):
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_md5="deadbeef")])
            f, _, _ = audit(r, t)
            return (len(f) == 1 and "is not an md5" in f[0], f[0][:110] if f else "no fail")

        def unknown_sha(sub):
            r = _repo(sub)
            _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row("0" * 40)])
            f, _, _ = audit(r, t)
            return (len(f) == 1 and "not a commit in this repository" in f[0],
                    f[0][:120] if f else "no fail")

        def missing_column(sub):
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            cols = tuple(c for c in COLUMNS if c != "artifact_md5")
            _write_table(t, [_row(h)], columns=cols)
            f, _, _ = audit(r, t)
            return (len(f) == 1 and "missing artifact_md5" in f[0], f[0][:120] if f else "no fail")

        def artifact_ok(sub):
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            artdir = os.path.join(sub, "out", "b-" + h[:9])
            os.makedirs(artdir)
            art = os.path.join(artdir, "strata")
            payload = b"engine binary " * 1000
            with open(art, "wb") as f2:
                f2.write(payload)
            log = os.path.join(artdir, "build2.log")
            with open(log, "w", encoding="utf-8") as f2:
                f2.write("[126/127] Linking HIP static library libstrata_engine.a\n"
                         "[127/127] Linking HIP executable strata\n")
            digest = hashlib.md5(payload).hexdigest()
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_bytes=str(len(payload)), artifact_md5=digest, log=log)])
            f, o, _ = audit(r, t, artifact_root=os.path.join(sub, "out"))
            return (not f and any("verified on disk" in x for x in o),
                    (f[0][:130] if f else o[-1][:130]))

        def log_has_errors(sub):
            # Measured shape: outA/ holds both build.log (the pdl_trigger failure) and
            # build2.log (the success).  Naming the wrong one must not read as a pass.
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            artdir = os.path.join(sub, "out", "b-" + h[:9])
            os.makedirs(artdir)
            payload = b"x" * 64
            with open(os.path.join(artdir, "strata"), "wb") as f2:
                f2.write(payload)
            log = os.path.join(artdir, "build.log")
            with open(log, "w", encoding="utf-8") as f2:
                f2.write("qsa_decode_attn.cu:1866:5: error: use of undeclared identifier "
                         "'pdl_trigger'\nfailed to execute an external command\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_bytes="64", log=log,
                                  artifact_md5=hashlib.md5(payload).hexdigest())])
            f, _, _ = audit(r, t, artifact_root=os.path.join(sub, "out"))
            return (len(f) == 1 and "log of a failed build" in f[0], f[0][:120] if f else "no fail")

        def log_unlinked(sub):
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            artdir = os.path.join(sub, "out", "b-" + h[:9])
            os.makedirs(artdir)
            payload = b"x" * 64
            with open(os.path.join(artdir, "strata"), "wb") as f2:
                f2.write(payload)
            log = os.path.join(artdir, "build.log")
            with open(log, "w", encoding="utf-8") as f2:
                f2.write("[12/127] Building HIP object\n")  # no error, but the link never happened
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_bytes="64", log=log,
                                  artifact_md5=hashlib.md5(payload).hexdigest())])
            f, _, _ = audit(r, t, artifact_root=os.path.join(sub, "out"))
            return (len(f) == 1 and "does not record a completed link" in f[0],
                    f[0][:120] if f else "no fail")

        def artifact_mismatch(sub):
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            artdir = os.path.join(sub, "out", "b-" + h[:9])
            os.makedirs(artdir)
            with open(os.path.join(artdir, "strata"), "wb") as f2:
                f2.write(b"different bytes")
            log = os.path.join(artdir, "build.log")
            with open(log, "w", encoding="utf-8") as f2:
                f2.write("build_rc=0\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_bytes="15",
                                  artifact_md5="a" * 32, log=log)])
            f, _, _ = audit(r, t, artifact_root=os.path.join(sub, "out"))
            return (len(f) == 1 and "hashes to" in f[0], f[0][:120] if f else "no fail")

        def bom_header(sub):
            # The failure this tool actually had on its first real run: written on Windows, the
            # file's first line began with a BOM, so the '#' comment was read as the header and
            # the header as a data row.  A table that cannot be read must not be a pass.
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            with open(t, "wb") as f:
                f.write(b"\xef\xbb\xbf# a comment line\n")
                f.write(("\t".join(COLUMNS) + "\n").encode())
                f.write(("\t".join(str(_row(h).get(c, "")) for c in COLUMNS) + "\n").encode())
            f, o, _ = audit(r, t)
            return (not f and o, (f[0][:120] if f else "BOM tolerated"))

        def artifact_path_missing(sub):
            # An absolute path in the row is checked even with no --artifact-root: the point of
            # naming the binary is that someone can go and look at it.  The directory exists here
            # and the file does not -- that is a binary that went missing, not a foreign host.
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            gone = os.path.join(sub, "gone")
            os.makedirs(gone)
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_path=os.path.join(gone, "strata"))])
            f, _, _ = audit(r, t)
            return (len(f) == 1 and "no artefact at" in f[0], f[0][:120] if f else "no fail")

        def named_path_offhost(sub):
            # The same table is read on two hosts.  A path that is simply not here is a SKIP with a
            # reason; it must not read as "the build is verified" and must not read as "broken".
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_path="/nonexistent-host/w1365/outA/b/strata")])
            f, _, i = audit(r, t)
            return (not f and len(i.get("skips") or []) == 1,
                    (i.get("skips") or [""])[0][:110])

        def artifact_declared_gone(sub):
            # A historical row whose binary a later build overwrote.  It must be a SKIP with a
            # reason, not a failure and not a silent pass.
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_path="!/old/outA/b/strata")])
            f, o, i = audit(r, t)
            return (not f and len(i.get("skips") or []) == 1,
                    (i.get("skips") or [""])[0][:100])

        def _art(sub, h, cfg_line=None):
            artdir = os.path.join(sub, "out", "b-" + h[:9])
            os.makedirs(artdir)
            payload = b"y" * 64
            with open(os.path.join(artdir, "strata"), "wb") as f:
                f.write(payload)
            log = os.path.join(artdir, "build.log")
            with open(log, "w", encoding="utf-8") as f:
                f.write("[127/127] Linking HIP executable strata\n")
            if cfg_line is not None:
                with open(os.path.join(artdir, "cfg.log"), "w", encoding="utf-8") as f:
                    f.write(cfg_line + "\n")
            return artdir, log, hashlib.md5(payload).hexdigest()

        def ggml_proved(sub):
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            artdir, log, md5 = _art(sub, h, "-- ggml commit:  aa16847d7c49")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_bytes="64", artifact_md5=md5, log=log)])
            f, o, _ = audit(r, t, artifact_root=os.path.join(sub, "out"))
            return (not f and any("ggml identity self-proved" in x for x in o),
                    (o[-1][-40:] if o else ""))

        def ggml_disagrees(sub):
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            artdir, log, md5 = _art(sub, h, "-- ggml commit:  6790357d4f99")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_bytes="64", artifact_md5=md5, log=log)])
            f, _, _ = audit(r, t, artifact_root=os.path.join(sub, "out"))
            return (len(f) == 1 and "the build says ggml commit" in f[0], f[0][:110] if f else "")

        def ggml_unknown(sub):
            # The production tree's state: cfg.log says unknown.  Not a pass, not a failure.
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            artdir, log, md5 = _art(sub, h, "-- ggml commit:  unknown")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_bytes="64", artifact_md5=md5, log=log)])
            f, o, _ = audit(r, t, artifact_root=os.path.join(sub, "out"))
            return (not f and any("NOT self-proved" in x for x in o),
                    (o[-1][-46:] if o else ""))

        def _manifest_pair(sub, mutate=False):
            """A tree with one file and the manifest that describes it (or does not, after mutate)."""
            tree = os.path.join(sub, "gtree")
            os.makedirs(tree, exist_ok=True)
            data = b"int x;\n"
            with open(os.path.join(tree, "a.cu"), "wb") as f:
                f.write(data)
            h = hashlib.sha1(b"blob %d\0" % len(data))
            h.update(data)
            man = os.path.join(sub, "m.tsv")
            with open(man, "w", encoding="utf-8") as f:
                f.write("%s\ta.cu\n" % h.hexdigest())
            if mutate:
                with open(os.path.join(tree, "a.cu"), "wb") as f:
                    f.write(b"int y;\n")
            return man, tree

        def ggml_proved_by_manifest(sub):
            # P1627: the production tree's situation -- cfg.log says unknown, and the bytes prove it.
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            artdir, log, md5 = _art(sub, h, "-- ggml commit:  unknown")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_bytes="64", artifact_md5=md5, log=log)])
            man, tree = _manifest_pair(sub)
            f, o, _ = audit(r, t, artifact_root=os.path.join(sub, "out"),
                            ggml_proof={"manifest": man, "tree": tree,
                                        "commit": "aa16847d7c49c1094d076dc8e1cdd2413b485a98"})
            return (not f and any("by blob hash against" in x for x in o),
                    next((x[-60:] for x in o if "blob hash" in x), ""))

        def ggml_refuted_by_manifest(sub):
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            artdir, log, md5 = _art(sub, h, "-- ggml commit:  unknown")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, artifact_bytes="64", artifact_md5=md5, log=log)])
            man, tree = _manifest_pair(sub, mutate=True)
            f, _, _ = audit(r, t, artifact_root=os.path.join(sub, "out"),
                            ggml_proof={"manifest": man, "tree": tree,
                                        "commit": "aa16847d7c49c1094d076dc8e1cdd2413b485a98"})
            return (len(f) == 1 and "is not" in f[0] and "by content" in f[0], f[0][:120] if f else "")

        def not_a_repo(sub):
            d = os.path.join(sub, "plain")
            os.makedirs(d)
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [])
            f, _, _ = audit(d, t)
            return (len(f) == 1 and "not a git work tree" in f[0], f[0][:110] if f else "no fail")

        def good_and_failed(sub):
            # The reason the table is a ledger: a failed arm must be recordable without turning
            # the gate red for every round after it.  A good row wins; the failed one is a WARN.
            r = _repo(sub)
            h = _commit(r, "engine", "engine/src/a.cu", "// two\n")
            t = os.path.join(sub, "t.tsv")
            _write_table(t, [_row(h, round="W1365b", ggml_alias="b13235", rc="1",
                                  artifact_bytes="0", artifact_md5=""),
                             _row(h, round="W1365a")])
            f, o, i = audit(r, t)
            return (not f and o and len(i.get("warns") or []) == 1,
                    "%d fail / %d warn" % (len(f), len(i.get("warns") or [])))

        for name, fn in (("no engine change", no_change),
                         ("engine change, no evidence", change_no_evidence),
                         ("evidence covers HEAD", covered),
                         ("evidence is stale", stale),
                         ("docs commit after build", docs_after),
                         ("rc != 0", rc_nonzero),
                         ("recipe missing gfx906", recipe_short),
                         ("zero-byte artefact", zero_artifact),
                         ("digest not md5", bad_digest),
                         ("src_sha unknown", unknown_sha),
                         ("missing column", missing_column),
                         ("artefact verified on disk", artifact_ok),
                         ("artefact digest mismatch", artifact_mismatch),
                         ("log is the failed one", log_has_errors),
                         ("log shows no link", log_unlinked),
                         ("good row beside a failed arm", good_and_failed),
                         ("header with a BOM", bom_header),
                         ("named artefact is absent", artifact_path_missing),
                         ("named path not on this host", named_path_offhost),
                         ("artefact declared gone", artifact_declared_gone),
                         ("ggml identity proved", ggml_proved),
                         ("ggml identity disagrees", ggml_disagrees),
                         ("ggml identity unknown", ggml_unknown),
                         ("ggml proved by manifest", ggml_proved_by_manifest),
                         ("ggml refuted by manifest", ggml_refuted_by_manifest),
                         ("not a git work tree", not_a_repo)):
            run_case(name, fn)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    total = len(cases) + 1
    print("ENGINE_BUILD_GATE SELF-TEST: %s"
          % ("PASS (%d/%d)" % (total - bad, total) if not bad
             else "FAIL (%d/%d)" % (total - bad, total)))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=ROOT)
    ap.add_argument("--table", default=TABLE)
    ap.add_argument("--base", default=None,
                    help="bound the question: the engine surface is compared from this ref.  "
                         "Without it a missing table means 'never built', which fails.")
    ap.add_argument("--artifact-root", default=None,
                    help="R6: re-hash the binaries under this directory (the GPU host path)")
    ap.add_argument("--ggml-manifest", default=None,
                    help="W1373: a tsv of `<blob sha>\t<path>` for the row's ggml commit; with "
                         "--ggml-tree it proves a tree whose .git cannot answer (P1615/P1627)")
    ap.add_argument("--ggml-tree", default=None)
    ap.add_argument("--ggml-commit", default=None)
    ap.add_argument("--artifact-only", action="store_true",
                    help="the GPU host has the binaries but not the history: verify the bytes and "
                         "the logs and say so, without pretending the covers question was asked")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--allow-no-repo", action="store_true",
                    help="the deploy host runs the gate too, and its checkout is not the mainline "
                         "history: a machine that cannot answer says SKIP instead of failing.  "
                         "Only round_gate --status passes this; a bare run still fails, because "
                         "'I could not look' must not be the default.")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.artifact_only:
        rows, err = read_table(a.table)
        if err:
            print("  FAIL " + err)
            print("ENGINE_BUILD_GATE: FAIL (1)")
            return 1
        claimed = [r for r in rows if (r.get("rc") or "").strip() == "0"]
        if not claimed:
            print("  FAIL %s names no successful build to verify" % a.table)
            print("ENGINE_BUILD_GATE: FAIL (1)")
            return 1
        proof = None
        if a.ggml_manifest and a.ggml_tree and a.ggml_commit:
            proof = {"manifest": a.ggml_manifest, "tree": a.ggml_tree, "commit": a.ggml_commit}
        fails, oks, skips = verify_artifacts(claimed, a.artifact_root, proof)
        for line in oks:
            print("  " + line)
        for line in skips:
            print("  SKIP " + line)
        for line in fails:
            print("  FAIL " + line)
        if fails:
            print("ENGINE_BUILD_GATE: FAIL (%d)" % len(fails))
            return 1
        verified = len(oks)
        if verified == 0:
            # Nothing was checked.  Saying "OK" here would be the exact failure this project keeps
            # finding -- a check that cannot answer being read as a pass.
            print("ENGINE_BUILD_GATE: SKIP (0 of %d claimed build(s) verified on this host; "
                  "run it on the machine that holds the binaries)" % len(claimed))
            return 0
        if verified < len(claimed):
            print("ENGINE_BUILD_GATE: ARTIFACTS PARTIAL (%d of %d verified here, %d skipped: "
                  "off-host or declared gone)" % (verified, len(claimed), len(claimed) - verified))
            return 0
        print("ENGINE_BUILD_GATE: ARTIFACTS OK (%d of %d claimed build(s) verified on this host; "
              "covers-HEAD is answered where the history is)" % (verified, len(claimed)))
        return 0
    fails, oks, info = audit(a.repo, a.table, base=a.base, artifact_root=a.artifact_root)
    if a.allow_no_repo and fails and all("is not a git work tree" in f for f in fails):
        print("  SKIP %s has no history to compare against; the covers question is answered on "
              "the workspace host" % a.repo)
        print("ENGINE_BUILD_GATE: SKIP (no git history on this host)")
        return 0
    for line in oks:
        print("  " + line)
    for line in info.get("warns") or []:
        print("  WARN " + line)
    for line in info.get("skips") or []:
        print("  SKIP " + line)
    for line in fails:
        print("  FAIL " + line)
    if fails:
        print("ENGINE_BUILD_GATE: FAIL (%d)" % len(fails))
        return 1
    print("ENGINE_BUILD_GATE: PASS (%d row(s), %d covering HEAD %s)"
          % (info.get("rows", 0), info.get("covering", 0), (info.get("head") or "")[:9]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
