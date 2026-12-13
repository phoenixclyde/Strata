#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ggml_identity -- what a llama.cpp tree contains, without asking that tree's .git.

Why this exists (P1615 / W1372): the production build tree `/home/albus/w1322/ggml13085` cannot
attest itself.  `git rev-parse HEAD` answers "ambiguous argument 'HEAD'" -- the directory and the
.git are there, the refs are not -- so `engine_build_gate` marks the engine built from it
`NOT self-proved` on every run, and the pin's identity rests on documents instead of on bytes.

Asking a tree what it is only works if it can answer.  This asks a different question that has an
answer: take the commit's own listing (`git ls-tree -r <sha>`, from any clone of llama.cpp) and
compare it to the tree on disk, file by file, by the blob SHA the bytes have in git

    sha1(b"blob %d\\0" % size + bytes)

That hash needs no repository on either side, so a damaged .git stops mattering: a path whose bytes
hash to the commit's blob *is* that file.  Run on the production tree it printed 5012 of 5012 files
identical, 0 differing, 0 missing, 0 extra -- and the commit's tree OID (94863d4d...) matched the one
PIN.toml had recorded for `build_pin`, which is the first time those two agreed from evidence rather
than from transcription.

Usage:
    ggml_identity.py --tree DIR --manifest FILE.tsv      compare (manifest lines: "<blob sha>\\t<path>")
    ggml_identity.py --repo CLONE --commit SHA --write FILE.tsv
                                                        write the manifest from a local clone
    ggml_identity.py --self-test

Exit 0 only on a clean identity; 2 when an input is missing.
"""
import argparse
import hashlib
import io
import os
import pathlib
import subprocess
import sys


def blob_sha(path):
    h = hashlib.sha1()
    h.update(b"blob %d\0" % os.path.getsize(path))
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(path):
    want = []
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            sha, _, p = line.partition("\t")
            want.append((p, sha))
    return want


def compare(tree, want):
    same = differ = missing = 0
    bad, gone = [], []
    for path, sha in want:
        p = os.path.join(tree, path)
        if not os.path.isfile(p):
            missing += 1
            gone.append(path)
            continue
        if blob_sha(p) == sha:
            same += 1
        else:
            differ += 1
            bad.append(path)
    have = set()
    for root, dirs, files in os.walk(tree):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            have.add(os.path.relpath(os.path.join(root, f), tree).replace(os.sep, "/"))
    extra = sorted(have - {p for p, _ in want})
    return {"same": same, "differ": differ, "missing": missing, "extra": len(extra),
            "differ_paths": bad, "missing_paths": gone, "extra_paths": extra}


def report(tree, res, want):
    print("manifest %d files   same %d   differ %d   missing %d   extra %d"
          % (len(want), res["same"], res["differ"], res["missing"], res["extra"]))
    for p in res["differ_paths"][:12]:
        print("  DIFFER  " + p)
    for p in res["missing_paths"][:12]:
        print("  MISSING " + p)
    for p in res["extra_paths"][:12]:
        print("  EXTRA   " + p)
    clean = res["differ"] == 0 and res["missing"] == 0 and res["extra"] == 0
    print("GGML_IDENTITY: %s" % ("IDENTICAL" if clean else "NOT IDENTICAL"))
    return 0 if clean else 1


# ---------------------------------------------------------------------------------------------- selftest
def selftest():
    import tempfile
    bad = 0
    cases = []

    def case(name, mutate, want_rc):
        cases.append((name, mutate, want_rc))

    case("identical", lambda files: None, 0)
    case("one differ", lambda files: files.__setitem__("ggml/x.cu", b"changed\n"), 1)
    case("one missing", lambda files: files.pop("include/a.h"), 1)
    case("one extra", lambda files: files.__setitem__("extra.cu", b"new\n"), 1)

    for name, mutate, want_rc in cases:
        with tempfile.TemporaryDirectory() as tmp:
            files = {"ggml/x.cu": b"int x;\n", "include/a.h": b"#pragma once\n", "README.md": b"hi\n"}
            tree = pathlib.Path(tmp) / "tree"
            for rel, data in files.items():
                p = tree / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            man = pathlib.Path(tmp) / "m.tsv"
            with io.open(man, "w", encoding="utf-8") as f:
                for rel, data in files.items():
                    hh = hashlib.sha1(b"blob %d\0" % len(data))
                    hh.update(data)
                    h = hh.hexdigest()
                    f.write("%s\t%s\n" % (h, rel))
            mutate(files)
            if name == "one differ":
                (tree / "ggml/x.cu").write_bytes(files["ggml/x.cu"])
            elif name == "one missing":
                (tree / "include/a.h").unlink()
            elif name == "one extra":
                (tree / "extra.cu").write_bytes(files["extra.cu"])
            rc = report(str(tree), compare(str(tree), load_manifest(man)), load_manifest(man))
            if rc != want_rc:
                bad += 1
                print("FAIL %-14s want rc=%d got %d" % (name, want_rc, rc))
    print("%d fixtures, %d failed" % (len(cases), bad))
    return 1 if bad else 0


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tree")
    ap.add_argument("--manifest")
    ap.add_argument("--repo")
    ap.add_argument("--commit")
    ap.add_argument("--write")
    ap.add_argument("--self-test", action="store_true", dest="selftest")
    a = ap.parse_args(argv[1:])
    if a.selftest:
        return selftest()
    if a.repo and a.commit and a.write:
        r = subprocess.run(["git", "-C", a.repo, "ls-tree", "-r", a.commit], capture_output=True, text=True)
        if r.returncode != 0:
            print("GGML_IDENTITY: cannot list %s in %s: %s" % (a.commit, a.repo, r.stderr.strip()[:200]))
            return 2
        n = 0
        with io.open(a.write, "w", encoding="utf-8", newline="\n") as f:
            for line in r.stdout.splitlines():
                meta, _, path = line.partition("\t")
                parts = meta.split()
                if len(parts) == 3 and parts[1] == "blob":
                    f.write("%s\t%s\n" % (parts[2], path))
                    n += 1
        tree = subprocess.run(["git", "-C", a.repo, "rev-parse", a.commit + "^{tree}"],
                              capture_output=True, text=True).stdout.strip()
        print("wrote %s: %d blobs, tree OID %s" % (a.write, n, tree))
        return 0
    if not (a.tree and a.manifest):
        print(__doc__.strip().splitlines()[0])
        print("usage: --tree DIR --manifest FILE | --repo CLONE --commit SHA --write FILE | --self-test")
        return 2
    if not os.path.isdir(a.tree) or not os.path.isfile(a.manifest):
        print("GGML_IDENTITY: missing tree or manifest")
        return 2
    want = load_manifest(a.manifest)
    return report(a.tree, compare(a.tree, want), want)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
