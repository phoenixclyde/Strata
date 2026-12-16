#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""backup_keep -- retention for *.bak* copies next to the ledger, the snapshots and state files.

P1577/W1405.  Every round copies a file before editing it (`PROGRESS.tsv.bak_w1404`,
`last_report.md.bak_w1402`, ...) and nothing ever removed the copies: on 2026-12-17 the deploy
host's `deploy/` held 531 such files / 235 MB and `ci/state/` 16 / 0.19 MB.  The rule applied
here (and by `ci/git_snapshot.py` after it writes a snapshot):

    for every original file, the newest KEEP (default 2) copies stay in place;
    older copies are packed into one .tar.gz with a MANIFEST.tsv (path, bytes, sha256);
    every member is read back and its sha256 compared with the file it came from;
    only then are the originals removed.

Nothing is removed before the archive holds a byte-identical copy.  The archive lives next to the
directory it came from (default `<parent>/archive/`), never inside it.

Usage:
    python3 ci/backup_keep.py --dir deploy --dir ci/state --keep 2 [--archive-dir archive] [--dry-run]
    python3 ci/backup_keep.py --dir deploy/_bak --archive-all [--archive-dir archive]
    python3 ci/backup_keep.py --self-test
"""
import argparse
import hashlib
import io
import os
import re
import shutil
import sys
import tarfile
import tempfile
import time

BAK_RE = re.compile(r"^(.+?)\.(?:bak|pre[-_])")
DEFAULT_KEEP = 2


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def base_name(name):
    """`PROGRESS.tsv.bak_w1404` -> `PROGRESS.tsv`; `.pre_w1097` / `.pre-w1277` count as backups too.

    The deploy host has two spellings from earlier rounds: *.bak* (still used) and the W1097-W1279
    *.pre_* / *.pre-* copies.  A file that is neither (the live ledger, a snapshot, a name with
    `.pre` in the middle) returns None and is never touched.
    """
    m = BAK_RE.match(name)
    return m.group(1) if m else None


def scan(dirpath, recursive=True):
    """-> {relpath: (mtime, name, dir)} for every *.bak* regular file below dirpath."""
    found = {}
    if recursive:
        for dp, dn, fn in os.walk(dirpath):
            dn.sort()
            for n in sorted(fn):
                if base_name(n) is None:
                    continue
                p = os.path.join(dp, n)
                if not os.path.isfile(p) or os.path.islink(p):
                    continue
                rel = os.path.relpath(p, dirpath).replace(os.sep, "/")
                found[rel] = (os.stat(p).st_mtime, n, dp)
    else:
        for n in sorted(os.listdir(dirpath)):
            if base_name(n) is None:
                continue
            p = os.path.join(dirpath, n)
            if not os.path.isfile(p) or os.path.islink(p):
                continue
            found[n] = (os.stat(p).st_mtime, n, dirpath)
    return found


def plan(dirpath, keep=DEFAULT_KEEP, recursive=True, archive_all=False):
    """Split the backups under dirpath into (keep, archive) lists of relpaths.

    Grouping is by (directory, original file name) so a copy in `params/` cannot displace the copy
    of the same name in the parent directory.  Newest first by mtime, then by name (the round ids
    in the names sort in round order: w1404 > w1403).
    """
    found = scan(dirpath, recursive=recursive)
    groups = {}
    for rel, (mt, n, dp) in found.items():
        key = (os.path.relpath(dp, dirpath).replace(os.sep, "/"), base_name(n))
        groups.setdefault(key, []).append((mt, rel))
    keep_list, arch_list = [], []
    for key in sorted(groups):
        lst = sorted(groups[key], key=lambda x: (x[0], x[1]), reverse=True)
        if archive_all:
            arch_list += [rel for _, rel in lst]
        else:
            keep_list += [rel for _, rel in lst[:keep]]
            arch_list += [rel for _, rel in lst[keep:]]
    return sorted(keep_list), sorted(arch_list)


def default_archive(dirpath, archive_dir=None):
    base = os.path.basename(os.path.abspath(dirpath)) or "backups"
    ad = archive_dir or os.path.join(os.path.dirname(os.path.abspath(dirpath)), "archive")
    return os.path.join(ad, "%s-backups-%s.tar.gz" % (base, time.strftime("%Y%m%d-%H%M%S")))


def unique_path(path):
    if not os.path.exists(path):
        return path
    stem = path[:-len(".tar.gz")] if path.endswith(".tar.gz") else path
    i = 2
    while True:
        cand = "%s-%d.tar.gz" % (stem, i)
        if not os.path.exists(cand):
            return cand
        i += 1


def prune_dir(dirpath, keep=DEFAULT_KEEP, archive=None, archive_dir=None, recursive=True,
              archive_all=False, dry_run=False):
    """Apply the retention rule to one directory.  Returns a summary dict (never removes on dry run)."""
    dirpath = os.path.abspath(dirpath)
    keep_list, arch_list = plan(dirpath, keep=keep, recursive=recursive, archive_all=archive_all)
    res = {"dir": dirpath, "keep": len(keep_list), "archived": 0, "bytes": 0,
           "archive": None, "manifest_sha256": None, "files": arch_list}
    if not arch_list:
        return res
    if dry_run:
        res["archived"] = len(arch_list)
        res["bytes"] = sum(os.path.getsize(os.path.join(dirpath, rel.replace("/", os.sep))) for rel in arch_list)
        return res
    arch_path = unique_path(archive or default_archive(dirpath, archive_dir))
    os.makedirs(os.path.dirname(arch_path), exist_ok=True)
    manifest = ["path\tbytes\tsha256"]
    total = 0
    for rel in arch_list:
        src = os.path.join(dirpath, rel.replace("/", os.sep))
        sz = os.path.getsize(src)
        total += sz
        manifest.append("%s\t%d\t%s" % (rel, sz, sha256_file(src)))
    manifest_bytes = ("\n".join(manifest) + "\n").encode("utf-8")
    tmp = arch_path + ".part"
    with tarfile.open(tmp, "w:gz") as tf:
        for rel in arch_list:
            src = os.path.join(dirpath, rel.replace("/", os.sep))
            ti = tf.gettarinfo(src, arcname=rel)
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            with open(src, "rb") as f:
                tf.addfile(ti, f)
        info = tarfile.TarInfo("MANIFEST.tsv")
        info.size = len(manifest_bytes)
        info.mtime = int(time.time())
        info.mode = 0o644
        tf.addfile(info, io.BytesIO(manifest_bytes))
    # Read the archive back before anything is removed: every member's bytes must match the file
    # it came from (size and sha256), and the member set must be exactly what the plan named.
    want = {}
    for rel in arch_list:
        src = os.path.join(dirpath, rel.replace("/", os.sep))
        want[rel] = (os.path.getsize(src), sha256_file(src))
    got = {}
    manifest_got = None
    with tarfile.open(tmp, "r:gz") as tf:
        for ti in tf.getmembers():
            if not ti.isfile():
                continue
            f = tf.extractfile(ti)
            h = hashlib.sha256()
            n = 0
            while True:
                b = f.read(1 << 20)
                if not b:
                    break
                n += len(b)
                h.update(b)
            if ti.name == "MANIFEST.tsv":
                manifest_got = (ti.size, h.hexdigest())
                continue
            got[ti.name] = (ti.size, h.hexdigest())
    assert got == want, ("archive verify failed: %s" % sorted(set(got) ^ set(want))[:5])
    assert manifest_got == (len(manifest_bytes), hashlib.sha256(manifest_bytes).hexdigest()), "manifest mismatch"
    os.replace(tmp, arch_path)
    mpath = arch_path[:-len(".tar.gz")] + "_manifest.tsv"
    with open(mpath, "wb") as f:
        f.write(manifest_bytes)
    for rel in arch_list:
        os.remove(os.path.join(dirpath, rel.replace("/", os.sep)))
    res.update({"archived": len(arch_list), "bytes": total, "archive": arch_path,
                "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest()})
    return res


def _self_test():
    tmp = tempfile.mkdtemp(prefix="backup_keep_st_")
    try:
        calls = []

        def case(name, cond, detail=""):
            calls.append((name, bool(cond), detail))

        d = os.path.join(tmp, "deploy")
        os.makedirs(os.path.join(d, "params"))
        for name, body, mt in [("PROGRESS.tsv.bak_w1402", b"old-1\n", 100),
                               ("PROGRESS.tsv.bak_w1403", b"old-2\n", 200),
                               ("PROGRESS.tsv.bak_w1404", b"new-3\n", 300),
                               ("PROGRESS.tsv", b"live\n", 400),
                               ("AUDIT_INDEX.md.bak_20261121", b"a0", 50),
                               ("AUDIT_INDEX.md.bak_20261122", b"a1", 100),
                               ("AUDIT_INDEX.md.bak_20261123", b"a2", 200),
                               ("params/PARAM_REGISTER.tsv.bak_w1308", b"p1", 100),
                               ("params/PARAM_REGISTER.tsv.bak_w1309", b"p2", 200),
                               ("params/PARAM_REGISTER.tsv.bak_w1310", b"p3", 300),
                               ("PROGRESS.tsv.pre_w1097", b"ancient", 10),
                               ("PREVIEW.md", b"live-not-a-copy", 20)]:
            p = os.path.join(d, name.replace("/", os.sep))
            with open(p, "wb") as f:
                f.write(body)
            os.utime(p, (mt, mt))
        live_before = open(os.path.join(d, "PROGRESS.tsv"), "rb").read()

        k, a = plan(d, keep=2)
        case("plan keeps newest two per file", k == ["AUDIT_INDEX.md.bak_20261122", "AUDIT_INDEX.md.bak_20261123",
                                                     "PROGRESS.tsv.bak_w1403", "PROGRESS.tsv.bak_w1404",
                                                     "params/PARAM_REGISTER.tsv.bak_w1309",
                                                     "params/PARAM_REGISTER.tsv.bak_w1310"], repr(k))
        case("plan archives the rest", a == ["AUDIT_INDEX.md.bak_20261121", "PROGRESS.tsv.bak_w1402",
                                             "PROGRESS.tsv.pre_w1097",
                                             "params/PARAM_REGISTER.tsv.bak_w1308"], repr(a))
        dry = prune_dir(d, keep=2, archive=os.path.join(tmp, "archive", "dry.tar.gz"), dry_run=True)
        case("dry run removes nothing and writes no archive",
             dry["archived"] == 4 and not os.path.exists(os.path.join(tmp, "archive", "dry.tar.gz"))
             and os.path.exists(os.path.join(d, "PROGRESS.tsv.bak_w1402")), repr(dry))

        arch = os.path.join(tmp, "archive", "deploy-backups-202612.tar.gz")
        r = prune_dir(d, keep=2, archive=arch)
        case("prune archived exactly the planned files", r["archived"] == 4 and r["bytes"] > 0, repr(r))
        case("archive exists and old copies are gone", os.path.exists(arch)
             and not os.path.exists(os.path.join(d, "PROGRESS.tsv.bak_w1402")), "")
        case("newest two stay in place", os.path.exists(os.path.join(d, "PROGRESS.tsv.bak_w1404"))
             and os.path.exists(os.path.join(d, "params", "PARAM_REGISTER.tsv.bak_w1310")), "")
        case("non-backup files untouched", open(os.path.join(d, "PROGRESS.tsv"), "rb").read() == live_before
             and open(os.path.join(d, "PREVIEW.md"), "rb").read() == b"live-not-a-copy", "")
        with tarfile.open(arch, "r:gz") as tf:
            names = sorted(tf.getnames())
            body = {n: tf.extractfile(n).read() for n in names}
        case("archive holds manifest + the old copies",
             names == ["AUDIT_INDEX.md.bak_20261121", "MANIFEST.tsv", "PROGRESS.tsv.bak_w1402",
                       "PROGRESS.tsv.pre_w1097",
                       "params/PARAM_REGISTER.tsv.bak_w1308"] and body["PROGRESS.tsv.bak_w1402"] == b"old-1\n",
             repr(names))
        case("manifest sidecar is the exact bytes inside the archive",
             open(arch[:-len(".tar.gz")] + "_manifest.tsv", "rb").read() == body["MANIFEST.tsv"]
             and r["manifest_sha256"] == hashlib.sha256(body["MANIFEST.tsv"]).hexdigest(), "")
        r2 = prune_dir(d, keep=2, archive=os.path.join(tmp, "archive", "again.tar.gz"))
        case("second run archives nothing", r2["archived"] == 0 and not os.path.exists(r2["archive"] or ""), repr(r2))

        b = os.path.join(tmp, "_bak")
        os.makedirs(b)
        for i in range(3):
            open(os.path.join(b, "X.md.bak_202611%02d" % (i + 1)), "w").write("x%d" % i)
        r3 = prune_dir(b, archive_all=True, archive=os.path.join(tmp, "archive", "old.tar.gz"))
        case("archive_all takes every backup", r3["archived"] == 3 and not any(
            ".bak" in n for n in os.listdir(b)), repr(r3))

        bad = [c for c in calls if not c[1]]
        for name, ok, detail in calls:
            print("  %s %s%s" % ("ok  " if ok else "FAIL", name, "" if ok or not detail else "  " + str(detail)[:120]))
        print("SELFTEST: %d/%d cases pass" % (len(calls) - len(bad), len(calls)))
        return 0 if not bad else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description="keep the newest N *.bak* copies per file; archive the rest (P1577)")
    ap.add_argument("--dir", action="append", default=[], help="directory holding *.bak* copies (repeatable)")
    ap.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    ap.add_argument("--archive", default=None, help="archive path for this run (default: <parent>/archive/<name>-backups-<stamp>.tar.gz)")
    ap.add_argument("--archive-dir", default=None, help="directory for the default archive path")
    ap.add_argument("--no-recursive", action="store_true")
    ap.add_argument("--archive-all", action="store_true", help="archive every backup under --dir (legacy _bak folders)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return _self_test()
    if not a.dir:
        ap.error("--dir is required (or --self-test)")
    n = 0
    for d in a.dir:
        r = prune_dir(d, keep=a.keep, archive=a.archive, archive_dir=a.archive_dir,
                      recursive=not a.no_recursive, archive_all=a.archive_all, dry_run=a.dry_run)
        if r["archived"] == 0 and a.dry_run:
            print("BACKUP_KEEP: %s keep=%d archive=0 (nothing older than keep=%d)" % (r["dir"], r["keep"], r["keep"]))
        else:
            print("BACKUP_KEEP: %s keep=%d archive=%d bytes=%d archive_path=%s manifest_sha256=%s" % (
                r["dir"], r["keep"], r["archived"], r["bytes"], r["archive"] or "(dry-run)", r["manifest_sha256"] or "-"))
        n += r["archived"]
    return 0


if __name__ == "__main__":
    sys.exit(main())
