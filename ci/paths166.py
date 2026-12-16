#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""paths166.py -- 166 的权威路径单一出处 + 「说文件不存在之前先核对检出身份」的探针。

为什么存在（W1406/P1584）：W1355 先把 /home/albus/strata166/gfx906 当成下游检出，它是另一个仓
（分支 gfx906/0.2.8-mi50，5319 文件，没有 engine/），于是「文件不存在」被误读成「上游没这个测试」。
166 上还有 23 个 build* 历史树，生产引擎编在镜像内 /src（不是 git 仓）。路径散在各脚本与记忆里，
错一次就会得到假否定。单一出处是 ci/166_PATHS.tsv；本工具读它并提供探针：

  python3 ci/paths166.py --probe /path            # EXISTS / MISSING（已核对检出身份）/ WRONG_CHECKOUT / NOT_CHECKOUT
  python3 ci/paths166.py --check                   # 166 上核对登记项的实际情况（git 身份、engine/ 有无）
  python3 ci/paths166.py --list                    # 打印登记表
  python3 ci/paths166.py --self-test               # 临时仓夹具：错检出必须报 WRONG_CHECKOUT，不得报 MISSING

--probe 退出码：0 EXISTS；1 MISSING（根检出已核对：是 worktree 根、有 engine/）；2 WRONG_CHECKOUT / NOT_CHECKOUT。
规则：MISSING 只给「根是带 engine/ 的 worktree」的路径；在没有 engine/ 的 git 仓（陈旧 clone）或没有 git 的目录下，
不存在一律报 WRONG_CHECKOUT / NOT_CHECKOUT —— 「这里没有该文件」不能推出「树里没有」。
"""
import argparse
import glob
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_REGISTRY = os.path.join(HERE, "166_PATHS.tsv")
COLS = ("id", "path", "role", "authority", "expect", "note")
CANONICAL_FALLBACK = "/home/albus/strata166/pr/strata-fork"


def _norm(p):
    return os.path.normcase(os.path.realpath(p))


def load(registry=DEFAULT_REGISTRY):
    """Parse the TSV; comment lines start with #.  Raises ValueError on malformed or duplicate ids."""
    rows = []
    seen = set()
    with open(registry, encoding="utf-8-sig") as fh:
        header = None
        for n, raw in enumerate(fh.read().splitlines(), 1):
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            parts = raw.split("\t")
            if header is None:
                header = parts
                if tuple(header[:len(COLS)]) != COLS:
                    raise ValueError("registry header is %r, expected %r" % (header, list(COLS)))
                continue
            if len(parts) != len(COLS):
                raise ValueError("%s:%d has %d columns, expected %d" % (registry, n, len(parts), len(COLS)))
            row = dict(zip(COLS, parts))
            if row["id"] in seen:
                raise ValueError("duplicate id %s in %s" % (row["id"], registry))
            seen.add(row["id"])
            rows.append(row)
    if not rows:
        raise ValueError("no rows in %s" % registry)
    return rows


def git_identity(root):
    """Identity of the worktree under `root`, or None when it is not inside a git worktree."""
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        return None

    def g(*args):
        p = subprocess.run(["git", "-C", root] + list(args), capture_output=True, text=True)
        return p.stdout.strip() if p.returncode == 0 else None

    top = g("rev-parse", "--show-toplevel")
    if not top:
        return None
    files = g("ls-files")
    return {
        "root": root,
        "toplevel": top,
        "branch": g("rev-parse", "--abbrev-ref", "HEAD") or "?",
        "head": g("rev-parse", "--short=10", "HEAD") or "?",
        "describe": g("describe", "--tags", "--always") or "?",
        "files": len(files.splitlines()) if files is not None else 0,
        "engine": os.path.isdir(os.path.join(top, "engine")),
    }


def canonical_path(registry=None):
    try:
        rows = registry if registry is not None else load()
    except (OSError, ValueError):
        rows = []
    for r in rows:
        if r.get("authority") == "CANONICAL":
            return r["path"]
    return CANONICAL_FALLBACK


def nearest_git_root(path, registry=None):
    """The git root that owns `path` if it exists, else the nearest ancestor that is a git root.

    Walking stops at the first ancestor that exists and has a `.git` entry.  A non-existent path
    still resolves through its nearest existing ancestor, which is exactly the W1355 trap
    (gfx906/engine/tests/foo_test.cpp -> the gfx906 repo).
    """
    p = os.path.abspath(path)
    cur = p if os.path.isdir(p) else os.path.dirname(p)
    while True:
        if os.path.isdir(cur) and os.path.exists(os.path.join(cur, ".git")):
            return cur
        nxt = os.path.dirname(cur)
        if nxt == cur:
            break
        cur = nxt
    return None


def probe(path, registry=None):
    """Classify a path WITHOUT ever calling a non-checkout "missing".

    Returns {"verdict", "path", "reason", ...}; verdict is one of EXISTS / MISSING / WRONG_CHECKOUT / NOT_CHECKOUT.
    """
    ap = os.path.abspath(path)
    if os.path.exists(ap):
        return {"verdict": "EXISTS", "path": ap, "reason": "path exists on disk"}
    canon = canonical_path(registry)
    root = nearest_git_root(ap)
    if root is None:
        return {"verdict": "NOT_CHECKOUT", "path": ap,
                "reason": "no git checkout at or above %s; a missing path under a plain directory says "
                          "nothing about the canonical checkout (%s)" % (ap, canon)}
    ident = git_identity(root)
    if ident is None:
        return {"verdict": "WRONG_CHECKOUT", "path": ap, "root": root,
                "reason": "%s has .git but git cannot read it; not a verified checkout (canonical: %s)" % (root, canon)}
    if _norm(ident["toplevel"]) != _norm(root):
        return {"verdict": "WRONG_CHECKOUT", "path": ap, "root": root, "identity": ident,
                "reason": "%s is not a worktree root (toplevel=%s); canonical: %s" % (root, ident["toplevel"], canon)}
    if not ident["engine"]:
        return {"verdict": "WRONG_CHECKOUT", "path": ap, "root": root, "identity": ident,
                "reason": "%s is a git checkout on %s (%s) WITHOUT engine/ -- not the repository tree; "
                          "canonical checkout is %s" % (root, ident["branch"], ident["describe"], canon)}
    return {"verdict": "MISSING", "path": ap, "root": root, "identity": ident,
            "reason": "verified checkout %s (branch %s, %s) has no such path" % (root, ident["branch"], ident["head"])}


def check(registry=None, host=True):
    """Check the registry entries against reality.  Returns (ok, lines)."""
    rows = registry if registry is not None else load()
    canon = canonical_path(rows)
    ok = True
    lines = []
    for r in rows:
        pid, path, auth = r["id"], r["path"], r["authority"]
        if "<" in path:
            lines.append("SKIP %-20s template %s" % (pid, path))
            continue
        if "*" in path:
            hits = sorted(glob.glob(path))
            lines.append("INFO %-20s %s -> %d match(es)" % (pid, path, len(hits)))
            continue
        exists = os.path.exists(path)
        if auth == "IMAGE":
            lines.append("SKIP %-20s %s (container path, not a host path; see the image's BUILD-IMAGE.json)" % (pid, path))
            continue
        if auth == "CANONICAL":
            ident = git_identity(path)
            if ident is None:
                ok = False
                lines.append("FAIL %-20s %s is not a git worktree" % (pid, path))
            elif not ident["engine"]:
                ok = False
                lines.append("FAIL %-20s %s has no engine/ (branch %s)" % (pid, path, ident["branch"]))
            else:
                lines.append("PASS %-20s %s branch=%s head=%s files=%d engine=yes"
                             % (pid, path, ident["branch"], ident["head"], ident["files"]))
        elif auth == "STALE":
            if not exists:
                lines.append("PASS %-20s %s absent (stale clone already gone)" % (pid, path))
            else:
                ident = git_identity(path)
                if ident is not None and ident["engine"]:
                    ok = False
                    lines.append("FAIL %-20s %s is marked STALE but has engine/ (an authoritative tree?)" % (pid, path))
                else:
                    desc = "non-git" if ident is None else "branch=%s files=%d engine=no" % (ident["branch"], ident["files"])
                    lines.append("PASS %-20s %s stale as registered (%s)" % (pid, path, desc))
        else:
            if exists:
                lines.append("PASS %-20s %s %s" % (pid, path, "dir" if os.path.isdir(path) else "file"))
            else:
                if host:
                    ok = False
                    lines.append("FAIL %-20s %s is missing" % (pid, path))
                else:
                    lines.append("SKIP %-20s %s not on this host" % (pid, path))
    lines.append("PATHS166: %s (%d entries, canonical=%s)" % ("PASS" if ok else "FAIL", len(rows), canon))
    return ok, lines


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def self_test():
    import tempfile
    ok = []

    def case(name, cond, detail=""):
        ok.append((name, bool(cond), detail))

    def git(root, *args):
        p = subprocess.run(["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                            "-c", "core.hooksPath=/nonexistent", *args], capture_output=True, text=True)
        return p.returncode == 0, (p.stdout + p.stderr)

    with tempfile.TemporaryDirectory() as tmp:
        good = os.path.join(tmp, "canonical")
        stale = os.path.join(tmp, "stale")
        plain = os.path.join(tmp, "plain")
        os.makedirs(os.path.join(good, "engine"))
        os.makedirs(os.path.join(stale, "somewhere"))
        os.makedirs(plain)
        _write(os.path.join(good, "engine", "kernel.cpp"), "int k(){return 0;}\n")
        _write(os.path.join(stale, "somewhere", "old.cpp"), "int o(){return 0;}\n")
        git(good, "init", "-q")
        git(good, "add", ".")
        git(good, "commit", "-q", "-m", "init")
        git(stale, "init", "-q")
        git(stale, "add", ".")
        git(stale, "commit", "-q", "-m", "init")

        reg = [
            {"id": "canonical_checkout", "path": good, "role": "r", "authority": "CANONICAL",
             "expect": "", "note": ""},
            {"id": "stale_clone", "path": stale, "role": "r", "authority": "STALE", "expect": "", "note": ""},
        ]
        case("existing file under canonical -> EXISTS",
             probe(os.path.join(good, "engine", "kernel.cpp"), reg)["verdict"] == "EXISTS")
        p = probe(os.path.join(good, "engine", "missing.cpp"), reg)
        case("missing file under canonical (has engine/) -> MISSING",
             p["verdict"] == "MISSING", str(p))
        p = probe(os.path.join(stale, "engine", "tests", "x_test.cpp"), reg)
        case("missing file under a git checkout WITHOUT engine/ -> WRONG_CHECKOUT, never MISSING",
             p["verdict"] == "WRONG_CHECKOUT" and "canonical" in p["reason"], str(p))
        p = probe(os.path.join(plain, "nothing.here"), reg)
        case("missing path under a plain directory -> NOT_CHECKOUT",
             p["verdict"] == "NOT_CHECKOUT", str(p))
        p = probe(os.path.join(tmp, "no-such-root", "deep", "file.txt"), reg)
        case("missing path with no existing ancestor checkout -> NOT_CHECKOUT",
             p["verdict"] == "NOT_CHECKOUT", str(p))
        # registry parsing: header + rows; duplicate id refused
        tsv = os.path.join(tmp, "p.tsv")
        _write(tsv, "# c\n" + "\t".join(COLS) + "\n" + "\n".join("\t".join(r[c] for c in COLS) for r in reg) + "\n")
        loaded = load(tsv)
        case("registry parses and counts", len(loaded) == 2 and loaded[0]["id"] == "canonical_checkout", str(len(loaded)))
        _write(tsv + ".dup", "\t".join(COLS) + "\n" + "\n".join("\t".join(r[c] for c in COLS) for r in reg + reg) + "\n")
        try:
            load(tsv + ".dup")
            dup = False
        except ValueError:
            dup = True
        case("duplicate id in registry is refused", dup)
        okc, lines = check(reg, host=True)
        case("check passes on a canonical (+engine) and a stale (no engine) fixture", okc, " | ".join(lines))
        # make stale grow an engine/ -> check must fail (it would be an unregistered authority)
        os.makedirs(os.path.join(stale, "engine"))
        okc2, lines2 = check(reg, host=True)
        case("check refuses a STALE tree that has engine/", not okc2, " | ".join(lines2))

    bad = [n for n, c, _ in ok if not c]
    for n, c, d in ok:
        print("  %s %s%s" % ("PASS" if c else "FAIL", n, "" if c else "  <- " + str(d)[:200]))
    print("self-test: %d/%d" % (len(ok) - len(bad), len(ok)))
    return 0 if not bad else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--registry", default=DEFAULT_REGISTRY)
    ap.add_argument("--probe", metavar="PATH", help="classify PATH without calling a non-checkout 'missing'")
    ap.add_argument("--check", action="store_true", help="verify the registry against the paths on this host")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--no-host", action="store_true", help="with --check: skip entries absent on this host")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    try:
        reg = load(a.registry)
    except (OSError, ValueError) as exc:
        print("PATHS166: registry error: %s" % exc)
        return 2
    if a.list:
        for r in reg:
            print("%-20s %-8s %s" % (r["id"], r["authority"], r["path"]))
        return 0
    if a.probe:
        res = probe(a.probe, reg)
        print("%s %s -- %s" % (res["verdict"], res["path"], res["reason"]))
        if res["verdict"] == "EXISTS":
            return 0
        return 1 if res["verdict"] == "MISSING" else 2
    if a.check:
        ok, lines = check(reg, host=not a.no_host)
        print("\n".join(lines))
        return 0 if ok else 1
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
