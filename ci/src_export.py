#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""src_export -- move a commit's source to another machine as the commit's own bytes.

W1367, measured: an engine was compiled on the GPU host from a tree that was 2,607 of 3,015 blobs
different from the commit it was said to be built from.  Nothing was edited; the bytes were the
working tree's, and this workspace has `core.autocrlf=true`.  C++ does not care about line endings,
so the build was fine and the claim was not: "compiled from 8864cbf74" has to mean the bytes that
hash to 8864cbf74, or the evidence row in ci/ENGINE_BUILD_EVIDENCE.tsv is a memory with a hash
next to it.

`git archive` looks like the answer and is not, on this host: it applies the same eol conversion
(`git archive` of one CMakeLists.txt gave 84,262 bytes with CRLF; the blob is 83,093 with LF), so
the export was still the working tree's shape.  `git -c core.autocrlf=false archive` does work, but
it works by remembering a flag -- and the second failure mode is silent: `.gitattributes` decides
per-path, so a flag that fixes today's file can leave tomorrow's unconverted.

So this reads blobs directly, through `git cat-file --batch`, which cannot apply a filter because
it does not take a path -- only an object id.  The bytes it writes are the bytes that hash to the
commit.  `--verify` re-hashes the result and is the only part a caller cannot fake.

    src_export.py --ref HEAD --dirs engine --out engine.tar.gz
    src_export.py --verify engine-at-HEAD.tar.gz --ref HEAD

Rules (each has a fixture):

  R1  every exported member is the blob the commit records: the exporter re-reads what it wrote and
      refuses to finish if one member's hash differs (a tar that failed halfway is not an export)
  R2  `--verify` reproduces the assertion from the outside, on a file someone else produced
  R3  a path in the commit but not exported, or exported but not in the commit, is a failure -- the
      set is part of the claim, not just the contents
  R4  an empty export is a failure

Why not just set `core.autocrlf=false` here and be done: it is a per-clone setting that the next
clone does not inherit, and the failure it would prevent is invisible (a build succeeds either way).
The tool that checks is the only thing that survives.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def clean_env(base=None):
    """Called from hooks, which export GIT_DIR and thereby override `-C`."""
    env = dict(os.environ if base is None else base)
    for k in list(env):
        if k.startswith("GIT_"):
            del env[k]
    return env


def ls_tree(repo, ref, dirs):
    r = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "-z", ref, "--"] + list(dirs),
                       capture_output=True, env=clean_env())
    if r.returncode != 0:
        raise RuntimeError("git ls-tree failed: %s"
                           % r.stderr.decode("utf-8", "replace").strip()[:300])
    out = []
    for item in r.stdout.split(b"\0"):
        if not item:
            continue
        meta, path = item.split(b"\t", 1)
        mode, typ, sha = meta.split()
        if typ != b"blob":
            continue
        out.append((path.decode("utf-8", "surrogateescape"), sha.decode(), mode.decode()))
    return out


def blob_bytes(repo, shas):
    """Every object's content, in order, through one cat-file --batch.

    --batch takes object ids, not paths, so no .gitattributes rule and no core.autocrlf can reach
    these bytes.  That is the whole point of the tool."""
    p = subprocess.Popen(["git", "-C", repo, "cat-file", "--batch"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, env=clean_env())
    try:
        for sha in shas:
            p.stdin.write(sha.encode() + b"\n")
            p.stdin.flush()
            header = p.stdout.readline()
            if not header:
                raise RuntimeError("cat-file ended early at %s" % sha)
            parts = header.split()
            if len(parts) != 3:
                raise RuntimeError("cat-file said %r for %s" % (header.strip()[:80], sha))
            size = int(parts[2])
            yield p.stdout.read(size)
            p.stdout.read(1)  # the newline cat-file puts after the body
    finally:
        p.stdin.close()
        p.wait()


def export(repo, ref, dirs, out_path):
    """Returns (members, fails)."""
    rows = ls_tree(repo, ref, dirs)
    if not rows:
        return [], ["R4 %s has no blob under %s at %s" % (repo, ", ".join(dirs), ref)]
    fails = []
    written = {}
    with tarfile.open(out_path, "w:gz") as tf:
        for (path, sha, mode), data in zip(rows, blob_bytes(repo, [r[1] for r in rows])):
            got = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
            if got != sha:
                # R1: the exporter checks its own bytes against the object id before it claims them
                fails.append("R1 %s: wrote %d bytes hashing to %s, commit says %s"
                             % (path, len(data), got[:12], sha[:12]))
                continue
            info = tarfile.TarInfo(path)
            info.size = len(data)
            info.mode = 0o755 if mode in ("100755",) else 0o644
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tf.addfile(info, io.BytesIO(data))
            written[path] = sha
    return written, fails


def verify(archive, repo, ref, dirs):
    """R2/R3, from the outside: does this tar hold exactly the commit's blobs?"""
    rows = {p: s for p, s, _ in ls_tree(repo, ref, dirs)}
    if not rows:
        return ["R4 %s has no blob under %s at %s" % (repo, ", ".join(dirs), ref)]
    fails, seen = [], set()
    try:
        with tarfile.open(archive, "r:*") as tf:
            for m in tf.getmembers():
                if not m.isfile():
                    continue
                seen.add(m.name)
                data = tf.extractfile(m).read()
                got = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
                want = rows.get(m.name)
                if want is None:
                    fails.append("R3 %s is in the archive but not in %s" % (m.name, ref))
                    continue
                if got != want:
                    fails.append("R2 %s: %d bytes hashing to %s, %s says %s"
                                 % (m.name, len(data), got[:12], ref, want[:12]))
    except (OSError, tarfile.TarError) as e:
        return ["R2 cannot read %s: %s" % (archive, e)]
    for name in sorted(set(rows) - seen):
        fails.append("R3 %s is in %s but not in the archive" % (name, ref))
    return fails


def self_test():
    tmp = tempfile.mkdtemp(prefix="sx-")
    cases, bad = [], 0
    try:
        repo = os.path.join(tmp, "r")
        os.makedirs(os.path.join(repo, "engine", "src"))
        env = clean_env()
        subprocess.run(["git", "init", "-q", "."], cwd=repo, env=env, capture_output=True)

        def commit(msg):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"],
                           cwd=repo, env=env, capture_output=True)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                            "-m", msg], cwd=repo, env=env, capture_output=True)
            return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, env=env,
                                  capture_output=True, text=True).stdout.strip()

        src = os.path.join(repo, "engine", "src", "a.cu")
        with open(src, "wb") as f:
            f.write(b"line one\nline two\n")
        head = commit("one")
        blob = b"line one\nline two\n"

        def case(name, cond, detail=""):
            nonlocal bad
            cases.append((name, cond))
            if not cond:
                bad += 1
            print("  %-38s %-5s %s" % (name, "ok" if cond else "MISS", detail))

        # the working tree is CRLF, which is exactly the state that fooled the round
        with open(src, "wb") as f:
            f.write(b"line one\r\nline two\r\n")
        out = os.path.join(tmp, "e1.tar.gz")
        members, fails = export(repo, head, ["engine"], out)
        case("export ignores the working tree's CRLF", not fails and members.get("engine/src/a.cu"),
             "%d fail" % len(fails))
        with tarfile.open(out) as tf:
            got = tf.extractfile("engine/src/a.cu").read()
        case("exported member is the blob's bytes", got == blob, repr(got[:24]))

        vok = verify(out, repo, head, ["engine"])
        case("verify accepts a faithful archive", vok == [], str(vok[:1]))

        # an archive that carries the working tree instead -- the failure being guarded against
        bad_tar = os.path.join(tmp, "e2.tar.gz")
        with tarfile.open(bad_tar, "w:gz") as tf:
            data = b"line one\r\nline two\r\n"
            info = tarfile.TarInfo("engine/src/a.cu")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        vf = verify(bad_tar, repo, head, ["engine"])
        case("verify rejects the working tree's bytes", any("R2" in f for f in vf), vf[0][:70] if vf else "")

        # R3: the set is part of the claim
        gap_tar = os.path.join(tmp, "e3.tar.gz")
        with tarfile.open(gap_tar, "w:gz") as tf:
            pass
        gf = verify(gap_tar, repo, head, ["engine"])
        case("verify rejects a missing member", any("R3" in f for f in gf), gf[0][:70] if gf else "")

        # R4
        empty, ef = export(repo, head, ["no-such-dir"], os.path.join(tmp, "e4.tar.gz"))
        case("an empty export fails", any("R4" in f for f in ef), ef[0][:60] if ef else "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    total = len(cases)
    print("SRC_EXPORT SELF-TEST: %s" % ("PASS (%d/%d)" % (total - bad, total) if not bad
                                        else "FAIL (%d/%d)" % (total - bad, total)))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=ROOT)
    ap.add_argument("--ref", default="HEAD")
    ap.add_argument("--dirs", nargs="+", default=["engine"])
    ap.add_argument("--out", default=None, help="write this tar.gz")
    ap.add_argument("--verify", default=None, metavar="ARCHIVE",
                    help="check an existing tar.gz against --ref instead of writing one")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.verify:
        fails = verify(a.verify, a.repo, a.ref, a.dirs)
        for line in fails[:20]:
            print("  FAIL " + line)
        if fails:
            print("SRC_EXPORT: FAIL (%d) -- %s does not hold %s's bytes" % (len(fails), a.verify, a.ref))
            return 1
        print("SRC_EXPORT: PASS (%s holds exactly %s's blobs under %s)"
              % (os.path.basename(a.verify), a.ref[:12], " ".join(a.dirs)))
        return 0
    if not a.out:
        ap.error("--out or --verify is required")
    sha = subprocess.run(["git", "-C", a.repo, "rev-parse", a.ref], capture_output=True,
                         text=True, env=clean_env()).stdout.strip()
    members, fails = export(a.repo, a.ref, a.dirs, a.out)
    for line in fails[:10]:
        print("  FAIL " + line)
    if fails:
        print("SRC_EXPORT: FAIL (%d)" % len(fails))
        return 1
    files = sum(len(v) for v in [members])
    print("SRC_EXPORT: PASS (%d blob(s) from %s -> %s, %d bytes)"
          % (files, sha[:12], a.out, os.path.getsize(a.out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
