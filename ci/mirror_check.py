#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mirror_check.py -- 同一棵树在两个主机上必须给出同一个答案。

W1376 现场（P1632）：166 上的 `ci/gate.py` 是 31,730 B 的旧版（检出 40,770 B，缺 P1561 的
flag/value 配对），于是两条本该 PASS 的检查恒 FAIL（`args[25]='16' is not a flag`、
`--conversation-cache-slots` 未知），而新版又因为 `engine_paths.py` 没镜像过去直接
ModuleNotFoundError —— **同一道门，在检出差绿的，在部署机上该停的停不下来**。
更贵的一次是 `ci/argface.py` 从没被镜像过：`deploy.sh --apply` 走到 6.5/8 才停，
那时二进制、config、重启都已完成、账本还没写。

这个工具只回答一个问题：**检出的 ci/ 与部署机的 ci/ 差哪些文件**。
  --check   逐文件比 md5，分类 OK / DRIFT / MISSING / EXTRA，有漂移即非零退出
  --sync    只把 DRIFT / MISSING 里**非白名单**的文件推过去（不删任何东西），再复核一遍
  --list    只打印清单

白名单（宿主局部，按设计两边不同，永不比较、永不推）：
  host.local.sh    每台机器的差异都在这里（W1379：配置拆出去后 config.sh 两边一致，可比）
  state/**         运行期产物（账本、备份、ab/ 窗口）
  __pycache__/**   pyc
  *.bak* / *.log / *.out / *.tmp  备份与日志

口径：源 = 检出（git ls-files ci；无 .git 时退化为 walk），目标 = 部署机。
EXTRA（部署机有、检出没有）只报告不清理 —— 「删」不是本工具的职责。
"""
import argparse
import hashlib
import io
import os
import shutil
import sys

ALLOW_EXACT = {"host.local.sh"}
ALLOW_PREFIX = ("state/", "__pycache__/")
ALLOW_SUFFIX = (".bak", ".log", ".out", ".tmp", ".pyc")


def is_allowed(rel):
    r = rel.replace("\\", "/")
    if r in ALLOW_EXACT:
        return True
    if any(r.startswith(p) for p in ALLOW_PREFIX):
        return True
    if any(r.endswith(s) for s in ALLOW_SUFFIX):
        return True
    if ".bak_" in r or "/_bak" in r:
        return True
    return False


def md5_file(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def md5_norm(p):
    """比较用：CRLF 先归一成 LF 再哈希。

    检出在 Windows 上是 CRLF（git 的 autocrlf 把 LF 换成 CRLF），而我推到 166 的文件是 LF，
    于是同一份内容在两侧 md5 不同 —— W1377 实测：26 条 DRIFT 里绝大多数是这一种。按字节比会把
    「换行风格」和「判据真的不同」混成同一个红灯，而这两种的处置完全不一样。
    例外：目标机上的 shell 脚本必须是 LF（CRLF 会让 bash 报 bad interpreter），那种仍算 DRIFT。
    """
    h = hashlib.md5()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c.replace(b"\r\n", b"\n"))
    return h.hexdigest()


def has_crlf(p):
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            if b"\r\n" in c:
                return True
    return False


def source_files(repo):
    """返回 ci/ 下的相对路径（posix 风格）。有 .git 用 ls-files（只算被跟踪的），否则 walk。"""
    ci = os.path.join(repo, "ci")
    import subprocess
    if os.path.isdir(os.path.join(repo, ".git")):
        p = subprocess.run(["git", "-C", repo, "ls-files", "ci"], capture_output=True, text=True)
        if p.returncode == 0:
            return sorted(x[3:] for x in p.stdout.splitlines() if x.startswith("ci/"))
    out = []
    for root, _d, files in os.walk(ci):
        for f in files:
            full = os.path.join(root, f)
            out.append(os.path.relpath(full, ci).replace("\\", "/"))
    return sorted(out)


def compare(repo, dest):
    rows = []
    src_ci = os.path.join(repo, "ci")
    for rel in source_files(repo):
        s = os.path.join(src_ci, rel)
        d = os.path.join(dest, rel)
        if not os.path.isfile(s):
            continue          # 已删除但仍在索引里：不是镜像问题
        if is_allowed(rel):
            rows.append(("ALLOW", rel, "host-local by design"))
        elif not os.path.isfile(d):
            rows.append(("MISSING", rel, "部署机没有这个文件"))
        else:
            a, b = md5_norm(s), md5_norm(d)
            if a != b:
                rows.append(("DRIFT", rel, "src=%s dst=%s" % (a[:12], b[:12])))
            elif rel.endswith(".sh") and has_crlf(d):
                # 内容相同但目标机上带了 CRLF：bash 会 bad interpreter，这不是风格问题
                rows.append(("DRIFT", rel, "dest 含 CRLF（bash 会 bad interpreter）"))
            elif md5_file(s) != md5_file(d):
                rows.append(("EOL", rel, "仅换行风格不同（内容逐行相同）"))
            else:
                rows.append(("OK", rel, ""))
    seen = {r[1] for r in rows}
    if os.path.isdir(dest):
        for root, dirs, files in os.walk(dest):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for f in files:
                full = os.path.join(root, f)
                rel = os.path.relpath(full, dest).replace("\\", "/")
                if rel in seen or is_allowed(rel):
                    continue
                rows.append(("EXTRA", rel, "部署机有、检出没有（不清理，只报告）"))
    return rows


def sync(repo, dest, rows, backup=True):
    """把 DRIFT/MISSING 从检出推到部署机。

    覆盖前先把**将被覆盖的那一份**原样收进 dest/_mirror_bak_<stamp>/（W765「改长件先备份」）。
    部署机上的 ci/ 是历史上被手改过的地方，直接覆盖而不留原件，等于把「它原来为什么不同」
    这条线索一起删了。
    """
    import time
    moved, stamp = [], time.strftime("%Y%m%d_%H%M%S")
    bak = os.path.join(dest, "_mirror_bak_" + stamp)
    os.makedirs(dest, exist_ok=True)
    for kind, rel, _d in rows:
        if kind not in ("DRIFT", "MISSING"):
            continue
        s = os.path.join(repo, "ci", rel)
        d = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(d) or dest, exist_ok=True)
        if backup and os.path.isfile(d):
            bp = os.path.join(bak, rel)
            os.makedirs(os.path.dirname(bp) or bak, exist_ok=True)
            shutil.copy2(d, bp)
        tmp = d + ".new"
        shutil.copy2(s, tmp)
        os.replace(tmp, d)
        moved.append(rel)
    if moved and backup and os.path.isdir(bak):
        print("MIRROR: 被覆盖的原件 -> %s" % bak)
    return moved


def report(rows, quiet=False):
    order = {"DRIFT": 0, "MISSING": 1, "EXTRA": 2, "EOL": 3, "OK": 4, "ALLOW": 5}
    rows = sorted(rows, key=lambda r: (order.get(r[0], 9), r[1]))
    counts = {}
    for kind, rel, detail in rows:
        counts[kind] = counts.get(kind, 0) + 1
        if quiet and kind in ("OK", "ALLOW"):
            continue
        print("%-8s %-46s %s" % (kind, rel, detail))
    print("MIRROR: ok=%d drift=%d missing=%d extra=%d eol=%d allow=%d"
          % (counts.get("OK", 0), counts.get("DRIFT", 0), counts.get("MISSING", 0),
             counts.get("EXTRA", 0), counts.get("EOL", 0), counts.get("ALLOW", 0)))
    bad = counts.get("DRIFT", 0) + counts.get("MISSING", 0)
    print("MIRROR: %s" % ("CLEAN" if bad == 0 else "DRIFT (%d)" % bad))
    return 0 if bad == 0 else 1


def self_test():
    import tempfile
    cases = []

    def eq(name, got, want):
        cases.append((name, got == want, got, want))

    eq("config.sh 不再白名单（W1379 拆出 host.local.sh）", is_allowed("config.sh"), False)
    eq("host.local.sh 白名单", is_allowed("host.local.sh"), True)
    eq("state 前缀", is_allowed("state/ab/latest.json"), True)
    eq("bak 后缀", is_allowed("gate.py.bak_w1376"), True)
    eq("普通 py 不在白名单", is_allowed("gate.py"), False)

    d = tempfile.mkdtemp()
    repo = os.path.join(d, "repo")
    dest = os.path.join(d, "dest")
    os.makedirs(os.path.join(repo, "ci", "lcpp_picks"))
    os.makedirs(os.path.join(dest, "lcpp_picks"))
    io.open(os.path.join(repo, "ci", "same.py"), "w").write("a")
    io.open(os.path.join(dest, "same.py"), "w").write("a")
    io.open(os.path.join(repo, "ci", "drift.py"), "w").write("new")
    io.open(os.path.join(dest, "drift.py"), "w").write("old")
    io.open(os.path.join(repo, "ci", "only_src.py"), "w").write("x")
    io.open(os.path.join(dest, "only_dest.py"), "w").write("y")
    io.open(os.path.join(repo, "ci", "config.sh"), "w").write("REPO=/src")
    io.open(os.path.join(dest, "config.sh"), "w").write("REPO=/home/albus")
    io.open(os.path.join(dest, "host.local.sh"), "w").write("REPO=/home/albus/w1376/repo")
    io.open(os.path.join(repo, "ci", "lcpp_picks", "PIN.toml"), "w").write("pin")
    io.open(os.path.join(dest, "lcpp_picks", "PIN.toml"), "w").write("pin")

    rows = compare(repo, dest)
    k = {rel: kind for kind, rel, _ in rows}
    eq("同字节判 OK", k.get("same.py"), "OK")
    eq("不同字节判 DRIFT", k.get("drift.py"), "DRIFT")
    eq("只在源判 MISSING", k.get("only_src.py"), "MISSING")
    eq("只在目标判 EXTRA", k.get("only_dest.py"), "EXTRA")
    eq("config.sh 现在被比较（宿主差异在 host.local.sh）", k.get("config.sh"), "DRIFT")
    # host.local.sh 只在部署机存在、不在 git 索引里：compare 只走源清单，所以它的白名单效果
    # 体现在「不报 EXTRA」，而不是一条 ALLOW 行
    eq("host.local.sh 不在 EXTRA（白名单）", [r[0] for r in rows if r[1] == "host.local.sh"], [])
    eq("子目录也覆盖", k.get("lcpp_picks/PIN.toml"), "OK")

    moved = sync(repo, dest, rows)
    eq("sync 只推 DRIFT+MISSING（config.sh 现在也算漂移）", sorted(moved),
       ["config.sh", "drift.py", "only_src.py"])
    rows2 = compare(repo, dest)
    k2 = {rel: kind for kind, rel, _ in rows2}
    eq("sync 后 drift 没了", k2.get("drift.py"), "OK")
    eq("sync 后 missing 没了", k2.get("only_src.py"), "OK")
    eq("sync 同步了 config.sh", io.open(os.path.join(dest, "config.sh")).read(), "REPO=/src")
    eq("sync 没碰 host.local.sh",
       io.open(os.path.join(dest, "host.local.sh")).read(), "REPO=/home/albus/w1376/repo")

    # W1377: 换行风格与内容漂移必须分开（实测 26 条 DRIFT 里绝大多数只是 CRLF）
    io.open(os.path.join(repo, "ci", "eol.py"), "wb").write(b"a\nb\n")
    io.open(os.path.join(dest, "eol.py"), "wb").write(b"a\r\nb\r\n")
    io.open(os.path.join(repo, "ci", "run.sh"), "wb").write(b"#!/bin/sh\necho hi\n")
    io.open(os.path.join(dest, "run.sh"), "wb").write(b"#!/bin/sh\r\necho hi\r\n")
    k3 = {rel: kind for kind, rel, _ in compare(repo, dest)}
    eq("只差换行判 EOL（py 能跑）", k3.get("eol.py"), "EOL")
    eq("sh 带 CRLF 仍判 DRIFT（bash 会炸）", k3.get("run.sh"), "DRIFT")

    bad = [n for n, o, g, w in cases if not o]
    for n, o, g, w in cases:
        print("%s %-38s got=%r" % ("ok  " if o else "FAIL", n, g))
    print("MIRROR_SELF_TEST: %s (%d/%d)" % ("PASS" if not bad else "FAIL",
                                            len(cases) - len(bad), len(cases)))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--dest", default="/home/albus/strata166/ci")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--sync", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not os.path.isdir(os.path.join(a.repo, "ci")):
        print("MIRROR: 源没有 ci/：%s" % a.repo)
        return 2
    if not os.path.isdir(a.dest):
        print("MIRROR: 目标没有 ci/：%s（镜像目录不存在时不做判断，也不创建）" % a.dest)
        return 2
    rows = compare(a.repo, a.dest)
    rc = report(rows, quiet=a.quiet and not a.list)
    if a.sync:
        moved = sync(a.repo, a.dest, rows)
        print("MIRROR: synced %d file(s): %s" % (len(moved), ", ".join(moved[:8]) + (" …" if len(moved) > 8 else "")))
        rows = compare(a.repo, a.dest)
        rc = report(rows, quiet=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
