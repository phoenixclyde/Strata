#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ci/ggml_home.py -- W1320: where does the engine's ggml actually come from, and do the
markers inside `third_party/` tell the truth about it?

Why this exists: llama.cpp is not a library the engine calls, it is a tree the engine is
*compiled against* (ggml-base/ggml-cpu link as static libs; ggml-cuda's MMQ kernel is
#included into ten a1b_inst_*.cu and instantiated there).  So "which tree" is a compile-time
fact with no runtime trace -- and it had drifted out of the repository entirely: production
builds passed -DSTRATA_GGML_DIR=/ggml, a read-only bind of /home/albus/w1303/ggml13032, while
`engine/third_party/` carried two markers that describe a *different* tree (b11062) nobody
builds the engine from.  A reader of third_party/ would conclude ggml is vendored; a reader of
the binary would find 726 ggml_* symbols.  Both are true and neither is the answer.

What it checks (all read-only; the docker engine count is optional):
  G1  the tree the build cache points at has the commit PIN.toml declares (build_pin)
  G2  the two markers in engine/third_party/ agree with each other (they describe one tree)
  G3  the engine binary really carries ggml (ggml_* symbols, MMQ instantiations present)
  G4  the vendored tree stays upstream's CPU/test pin: no second copy of ggml-cuda under
      engine/third_party/strata-ggml, and no path upstream does not have

G4 used to ask "is the build tree inside the repository?" (R101).  W1321 retired that target: upstream
keeps engine/third_party/strata-ggml at b11062 as the CPU/test pin and a CUDA/HIP build must name its
tree (`strata_ggml_require_mmq_abi()` refuses to guess), so pushing the vendored copy to the build pin
would only diverge from upstream.  What was actually wrong was 68 files r63 added back -- a parallel,
unreferenced copy of ggml-cuda and ggml-cuda-tq, 1768 commits behind the tree that compiles.  They are
gone; G4 now fails if they come back.

Usage:
  python ci/ggml_home.py --build /home/albus/w1425/out/b \
      --ggml-host /home/albus/w1425/ggml13467 \
      --engine /home/albus/strata166/data/bin/strata-0.1.84-w1425-1867b32f [--json]
Exit 0 = PASS, 1 = FAIL.  Run it on 166 (it reads paths that exist there).
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys


def sh(cmd, timeout=120):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def read(path):
    try:
        with io.open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def pin_block(repo):
    """build_pin from ci/lcpp_picks/PIN.toml: alias / sha / tree."""
    txt = read(os.path.join(repo, "ci", "lcpp_picks", "PIN.toml"))
    blocks, blk = [], None
    for line in txt.splitlines():
        t = line.strip()
        if t.startswith("[[pin]]"):
            blk = {}
            blocks.append(blk)
        elif blk is not None and "=" in t and not t.startswith("#"):
            k = t.split("=")[0].strip()
            if k in ("role", "alias", "sha", "tree"):
                blk[k] = t.split("=", 1)[1].strip().strip('"')
    for b in blocks:
        if b.get("role") == "build_pin":
            return b
    return {}


def build_graph_ggml(build):
    """The ggml root the build graph actually used, read out of build.ninja.

    W1320: not the cache.  This build dir's CMakeCache.txt says
    `STRATA_GGML_DIR=${GG:-/home/albus/w1302/llama77}` -- a literal, unexpanded shell default that
    cannot name any directory -- while build.ninja's compile lines say `-I/ggml/ggml/src/../include`.
    So the cache was overwritten by a reconfigure that never produced a graph; the graph is the
    only record of what the 51 MB binary was actually compiled against.
    """
    txt = read(os.path.join(build, "build.ninja"))
    m = re.search(r"-I(\S+?)/ggml/src/\.\./include", txt)
    if m:
        return m.group(1)
    m2 = re.search(r"(\S+?)/ggml/src/CMakeFiles/", txt)
    return m2.group(1) if m2 else ""


def cache_value(build, key):
    txt = read(os.path.join(build, "CMakeCache.txt"))
    m = re.search(r"^%s:[A-Z]+=(.*)$" % re.escape(key), txt, re.M)
    return m.group(1).strip() if m else ""


def tree_head(path):
    """(sha, describe) of a checkout / worktree, else ('','')."""
    if not path:
        return "", ""
    rc, sha, _ = sh("git -C %s rev-parse HEAD 2>/dev/null" % path)
    if rc != 0 or not re.match(r"^[0-9a-f]{40}$", sha):
        return "", ""
    rc2, desc, _ = sh("git -C %s describe --tags --always 2>/dev/null" % path)
    return sha, (desc if rc2 == 0 else "")


def marker_pins(repo):
    """The two markers inside engine/third_party: what they say, as raw strings."""
    ver = read(os.path.join(repo, "engine", "third_party", "ggml", "VERSION.txt"))
    m_sha = re.search(r"\b([0-9a-f]{40})\b", ver)
    m_ver = ver.strip().splitlines()[0] if ver.strip() else ""
    up = read(os.path.join(repo, "engine", "third_party", "strata-ggml", "UPSTREAM.md"))
    m_up = re.search(r"pin:\s*([0-9a-f]{40})\s*\(?\s*(b\d+)?", up)
    return {
        "version_txt_sha": m_sha.group(1) if m_sha else "",
        "version_txt_line": m_ver[:120],
        "upstream_md_sha": (m_up.group(1) if m_up else ""),
        "upstream_md_alias": (m_up.group(2) if m_up and m_up.group(2) else ""),
    }


def tree_files(root):
    """Every file under `root`, as paths relative to it (forward slashes)."""
    out = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d != ".git"]
        for f in fns:
            out.append(os.path.relpath(os.path.join(dp, f), root).replace("\\", "/"))
    return sorted(out)


def upstream_vendored_files(repo):
    """The path set upstream keeps in engine/third_party/strata-ggml, or None when the ref is absent.

    W1321: the reference is upstream's own tree, not llama.cpp's -- the two questions ("is this file in
    llama.cpp b13032?" and "is this file in Strata upstream?") gave different answers for ggml-cpu/iqp.*
    and produced a 35-file "downstream additions" list that was wrong for two of them.
    """
    pre = "engine/third_party/strata-ggml/"
    try:
        r = subprocess.run(["git", "ls-tree", "-r", "upstream/main", "--name-only", "--", pre],
                           cwd=repo, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120)
    except OSError:
        return None
    if r.returncode != 0 or not (r.stdout or "").strip():
        return None
    return sorted(l[len(pre):] for l in r.stdout.splitlines() if l.startswith(pre))


def engine_symbols(engine):
    """(ggml_* defined, mmq instantiations, has mm_id_tile_spec)."""
    if not engine or not os.path.isfile(engine):
        return None
    rc, out, _ = sh("nm -C %s 2>/dev/null | grep -cE ' [TtWw] ggml_'" % engine, timeout=300)
    n_ggml = int(out) if rc == 0 and out.isdigit() else 0
    rc2, out2, _ = sh("nm -C %s 2>/dev/null | grep -ciE 'mul_mat_q|mmq'" % engine, timeout=300)
    n_mmq = int(out2) if rc2 == 0 and out2.isdigit() else 0
    rc3, out3, _ = sh("nm -C %s 2>/dev/null | grep -c 'ggml_cuda_mm_id_tile_spec'" % engine,
                      timeout=300)
    n_spec = int(out3) if rc3 == 0 and out3.isdigit() else 0
    return {"ggml_symbols": n_ggml, "mmq_symbols": n_mmq, "mm_id_tile_spec": n_spec}


def engine_is_dsv41(engine):
    """W1490: dsv41 is an independent cleanroom engine (engine/src/dsv41/CMakeLists.txt links no
    ggml).  Same rule as release_check.py's is_dsv41 (W1458/P1734): exe basename strata-dsv41*."""
    return bool(engine) and os.path.basename(engine).startswith("strata-dsv41")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.environ.get("STRATA_REPO", "/home/albus/strata166/pr/strata-fork"))
    ap.add_argument("--build", default="/home/albus/w1425/out/b")
    ap.add_argument("--engine", default="")
    # The cache records the path *inside the build container* (/ggml), which does not exist on the
    # host.  W1320: without this mapping the gate reports "not a git tree" and the one thing it
    # exists to answer -- which tree -- stays unanswered.
    ap.add_argument("--ggml-host", default="", help="host path behind the cache's STRATA_GGML_DIR")
    ap.add_argument("--built", default="", help="the engine binary that build dir produced")
    ap.add_argument("--recipe", default="", help="build.sh that carries the -v host:container mount")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    pin = pin_block(a.repo)
    gdir = build_graph_ggml(a.build)
    cached = cache_value(a.build, "STRATA_GGML_DIR")
    host = a.ggml_host
    if not host and a.recipe and gdir:
        rec = read(a.recipe)
        mgg = re.search(r"^\s*GG=(\S+)", rec, re.M)
        mmount = ("-v" in rec and (":%s" % gdir) in rec)
        if mgg and mmount:
            host = mgg.group(1).strip('"')
    probe = host or gdir
    head, desc = tree_head(probe)
    mk = marker_pins(a.repo)
    sym = engine_symbols(a.engine) if a.engine else None

    rows, fails = [], []

    def add(ok, name, detail, fatal=True):
        rows.append({"ok": bool(ok), "name": name, "detail": detail, "fatal": fatal})
        if not ok and fatal:
            fails.append("%s: %s" % (name, detail))

    # G1 the build cache must point at the tree PIN.toml declares
    if not gdir:
        add(False, "G1 实建树", "build.ninja 里读不到 ggml 根（%s/build.ninja）" % a.build)
    elif not head:
        # W1323: the build tree is a plain directory (a tar'd checkout) with no history, so there is no
        # HEAD to compare -- but a git tree OID is a function of content *and* modes, and the tree can be
        # made to answer for itself: `git add -A && git write-tree` inside it recomputes the OID that its
        # content would have in git.  That must equal the pin's tree, or this is a FAIL exactly as before.
        # Recomputed here rather than read from a marker file, because a file that only asserts an OID is
        # not evidence.  The tree needs `.git` (an empty `git init` is enough) and one `git add -A`.
        if not os.path.isdir(os.path.join(host or gdir, ".git")):
            add(False, "G1 实建树", "STRATA_GGML_DIR=%s 在宿主上不是 git 树（读不到 HEAD，也没有 .git 可重算）；"
                                    "用 --ggml-host 或 --recipe 给出宿主机路径" % (host or gdir))
        else:
            # -f: a tracked-but-ignored file (llama.cpp tracks run-*.log under benches/) is part of the
            # tree, and `git add -A` alone drops it, which makes the OID wrong for a reason nobody would
            # guess from the message.
            rc1, _, _ = sh("git -C '%s' add -A -f" % (host or gdir))
            rc2, oid, _ = sh("git -C '%s' write-tree" % (host or gdir))
            oid = oid.strip()
            if rc1 == 0 and rc2 == 0 and pin.get("tree") and oid == pin["tree"]:
                add(True, "G1 实建树", "%s (宿主 %s) 是纯目录，重算的树 OID %s == PIN.toml build_pin.tree/%s"
                                       "（内容+权限同一，比 ref 名更强）"
                    % (gdir, host or gdir, oid[:12], pin.get("alias", "-")))
            else:
                add(False, "G1 实建树", "纯目录重算的树 OID %s != PIN.toml build_pin.tree %s"
                    % ((oid or "?")[:12], str(pin.get("tree"))[:12]))
    elif not pin.get("sha"):
        add(False, "G1 实建树", "PIN.toml 读不到 build_pin.sha")
    elif head != pin["sha"]:
        add(False, "G1 实建树", "不一致：缓存 %s (宿主 %s) 指向 %s(%s)，PIN.toml 声明 %s(%s)"
            % (gdir, host or "-", head[:12], desc or "-", pin["sha"][:12], pin.get("alias", "-")))
    else:
        add(True, "G1 实建树", "%s (宿主 %s) -> %s (%s) == PIN.toml build_pin/%s"
            % (gdir, host or gdir, head[:12], desc or "-", pin.get("alias", "-")))

    # G1c the decisive link: the engine in production must be the binary that tree built.
    # W1320: this is how the ambiguity "which of two candidate trees was mounted" was settled --
    # build_13032/strata md5 == the installed engine, while build1 (default GG=/home/albus/w1302/
    # llama77) produced 833c2ae4, same size, different bytes.
    # W1490: dsv41 builds produce <build>/strata-dsv41; the Qwen engine produces <build>/strata.
    built_name = "strata-dsv41" if engine_is_dsv41(a.engine) else "strata"
    built = a.built or os.path.join(a.build, built_name)
    if not a.built and not os.path.isfile(built):
        alt = os.path.join(a.build, "strata" if built_name != "strata" else "strata-dsv41")
        if os.path.isfile(alt):
            built = alt
    if os.path.isfile(built) and a.engine and os.path.isfile(a.engine):
        rc1, h1, _ = sh("md5sum %s" % built)
        rc2, h2, _ = sh("md5sum %s" % a.engine)
        m1 = h1.split()[0] if rc1 == 0 and h1 else ""
        m2 = h2.split()[0] if rc2 == 0 and h2 else ""
        if not m1 or not m2:
            add(True, "G1c 产物一致", "md5 读不到（%s / %s），跳过" % (built, a.engine), fatal=False)
        elif m1 == m2:
            add(True, "G1c 产物一致", "%s md5 == 生产件 %s -> 这棵树就是产出它的那棵" % (built, m1[:12]))
        else:
            add(False, "G1c 产物一致", "构建目录的产物 %s(%s) != 生产件(%s)：生产件不是这个目录产的"
                % (built, m1[:12], m2[:12]))

    # G1b the cache and the graph should describe the same tree; today they do not, and the cache
    # is the file a person reads first.  Reported, not fatal: the binary came from the graph.
    if cached and gdir and cached.strip() != gdir.strip():
        add(False, "G1b 缓存一致", "CMakeCache 说 STRATA_GGML_DIR=%s，build.ninja 说 %s（缓存被一次没出图的 configure 覆盖过；"
            "以构建图为准）" % (cached[:60], gdir), fatal=False)
    elif cached:
        add(True, "G1b 缓存一致", "缓存与构建图同指 %s" % gdir)

    # G2 the two markers inside third_party must describe ONE tree (whatever it is)
    v_sha, u_sha = mk["version_txt_sha"], mk["upstream_md_sha"]
    if not v_sha or not u_sha:
        add(False, "G2 标记一致", "engine/third_party 两个标记里有一个读不到 sha（VERSION.txt=%r UPSTREAM.md=%r）"
            % (v_sha[:12], u_sha[:12]))
    elif v_sha != u_sha:
        add(False, "G2 标记一致", "两个标记说两棵不同的树：VERSION.txt %s vs UPSTREAM.md %s"
            % (v_sha[:12], u_sha[:12]))
    else:
        same_as_build = (v_sha == pin.get("sha"))
        add(True, "G2 标记一致", "两个标记同指 %s(%s)；与实建%s"
            % (v_sha[:12], mk["upstream_md_alias"] or "-",
               "相同（已刷新）" if same_as_build else "不同 -> vendored 不是引擎编的那棵"))

    # G3 the binary must really carry ggml
    if sym is None:
        add(True, "G3 引擎里的 ggml", "未给 --engine，跳过符号检查", fatal=False)
    elif sym["ggml_symbols"] <= 0 and engine_is_dsv41(a.engine):
        # W1490: dsv41 是 cleanroom 独立引擎（engine/src/dsv41/CMakeLists.txt 第 3 行：零 ggml），
        # 0 个 ggml_* 符号是预期；但 G3 不能因此变成橡皮章 —— 要求它至少带 100 个 dsv41 自己的
        # 符号（实测 dcada2d4 有 1137 个），这样换成空二进制/错引擎仍然会 FAIL。
        rc4, out4, _ = sh("nm -C %s 2>/dev/null | grep -cE 'strata::dsv41|strata::ds4|dsv41|ds4_'"
                          % a.engine, timeout=300)
        n_dsv41 = int(out4) if rc4 == 0 and out4.isdigit() else 0
        add(n_dsv41 >= 100, "G3 引擎里的 ggml",
            "%s 是 dsv41 cleanroom 引擎（strata-dsv41）：0 个 ggml_* 符号 = 预期；dsv41 符号 %d 个"
            % (a.engine, n_dsv41))
    elif sym["ggml_symbols"] <= 0:
        add(False, "G3 引擎里的 ggml", "%s 里 0 个 ggml_* 符号：引擎不是用这棵树编的" % a.engine)
    elif sym["mm_id_tile_spec"] <= 0:
        add(False, "G3 引擎里的 ggml", "有 %d 个 ggml_* 符号，但没有 ggml_cuda_mm_id_tile_spec：MMQ 桥没编进去"
            % sym["ggml_symbols"])
    else:
        add(True, "G3 引擎里的 ggml", "%d 个 ggml_* 符号 / %d 个 mul_mat_q|mmq / %d 处 mm_id_tile_spec"
            % (sym["ggml_symbols"], sym["mmq_symbols"], sym["mm_id_tile_spec"]))

    # G4 the vendored tree must stay upstream's CPU/test pin (W1321; replaces the old "build tree inside
    # the repo" target, withdrawn with R101).  Two things are checked, and the first one is the one that
    # was actually wrong: a parallel copy of ggml-cuda/ggml-cuda-tq under the vendored root.  Those 68
    # files were 0-reference (the build graph's -I list never enters third_party/), 1768 commits behind
    # the tree that compiles, and one of them (strata-quant-common.h) a stale second copy of a generated
    # header whose canonical copy lives in engine/include/strata/quant.
    vend = os.path.join(a.repo, "engine", "third_party", "strata-ggml")
    if not os.path.isdir(vend):
        add(False, "G4 vendored 纯净", "缺 engine/third_party/strata-ggml")
    else:
        mine = tree_files(vend)
        para = [p for p in mine if p.startswith("ggml/src/ggml-cuda/")
                or p.startswith("ggml/src/ggml-cuda-tq/")]
        if para:
            add(False, "G4 vendored 纯净",
                "vendored 里又出现 mmq 平行副本（%d 个，首个 %s）：GPU 构建的头来自 -DSTRATA_GGML_DIR，"
                "这份没人编、且比实建树旧" % (len(para), para[0]))
        else:
            up = upstream_vendored_files(a.repo)
            if up is None:
                add(True, "G4 vendored 纯净",
                    "%d 文件，无 ggml-cuda* 平行副本；本仓库没有 upstream ref，路径集未比对（SKIP）"
                    % len(mine), fatal=False)
            else:
                extra = sorted(set(mine) - set(up))
                missing = sorted(set(up) - set(mine))
                if extra or missing:
                    add(False, "G4 vendored 纯净",
                        "与上游路径集不一致：多 %d 个（%s）、少 %d 个（%s）"
                        % (len(extra), extra[0] if extra else "-",
                           len(missing), missing[0] if missing else "-"))
                else:
                    add(True, "G4 vendored 纯净",
                        "%d 文件，路径集与 upstream/main 相同（多 0 / 少 0），无 ggml-cuda* 平行副本"
                        % len(mine))

    if a.json:
        print(json.dumps({"rows": rows, "fails": fails, "pin": pin,
                          "cache": {"STRATA_GGML_DIR": gdir, "head": head, "describe": desc},
                          "markers": mk, "engine": sym}, ensure_ascii=False, indent=1))
    else:
        for r in rows:
            print("  %-6s %-16s %s" % ("PASS" if r["ok"] else ("FAIL" if r["fatal"] else "WARN"),
                                       r["name"], r["detail"]))
    if fails:
        print("GGML_HOME: FAIL (%d)" % len(fails))
        return 1
    print("GGML_HOME: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
