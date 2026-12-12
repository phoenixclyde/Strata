#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""engine_paths.py -- 哪些改动会让「现在跑着的引擎二进制」不再代表 HEAD。

为什么独立成一个件（W1348/P1564）：这规则原来有两份手抄副本 —— `ci/gate.py` 的
`NON_ENGINE_PREFIXES` 与 `ci/deploy.sh` 第 2 步里的那条 `grep -vE` —— 两份都停在
「ci/ docs/ serve/ tools/ tests/ bench/ history/ albus/ .workbuddy/ .github/ assets/」，
**都没有 `app/`**。于是：
  · 只改了 `app/host/server/visual-browser.mjs`、`app/host/tests/...` 的一批提交，
    `prov/3 T3` 照样报「baseline..HEAD 有 36 处引擎路径改动 ⇒ 二进制不再代表 HEAD」；
  · `deploy.sh` step 2 同样会以「engine paths changed」拒绝一次安全的部署。
它报的错是真的红，但指向的不是引擎 —— 和 P1561 的假红同一种病：**红得没法治，就会被跳过**。

判据方向：fail-closed。认不出来的路径算引擎路径（宁可多拦一次），只有明确列出的非引擎前缀才放过。
新增顶层目录时默认落在「算引擎」，不会静默放过 —— 那才是危险的方向。

用法
  python3 ci/engine_paths.py --repo DIR --base SHA --head SHA     # 打印会动引擎的路径，一行一个
  python3 ci/engine_paths.py --self-test                          # 夹具，不碰仓库
退出码：0 = 能判（无论是否打印路径）；1 = 判不了（git 失败）；2 = 自测失败
"""
import argparse
import os
import subprocess
import sys

# 明确不影响引擎二进制的路径前缀。加一项之前先问：改这里会让 build.ninja 编出不同的二进制吗？
NON_ENGINE_PREFIXES = (
    "ci/", "docs/", "serve/", "tools/", "tests/", "bench/", "history/", "albus/",
    ".workbuddy/", ".github/", "assets/",
    "app/",          # W1348/P1564: the Tauri shell and the Node host -- no C++ anywhere under it
    ".githooks/",    # git hooks run before a push; they never reach a compiler
    ".devcontainer/",
)
# 根目录下按后缀判断的说明书 / 包装脚本
NON_ENGINE_ROOT_SUFFIX = (".md", ".txt", ".bat", ".gitignore", ".gitattributes")
# 根目录下这些名字**是**引擎（它们是构建入口，不是说明）
ENGINE_FILES = ("CMakeLists.txt", "CMakePresets.json", "Makefile", "Dockerfile")


def is_engine_path(p):
    """True when changing `p` can change the engine binary. Fail-closed: unknown paths are engine."""
    p = (p or "").replace("\\", "/")
    if p in ENGINE_FILES:
        return True
    if p.startswith(NON_ENGINE_PREFIXES):
        return False
    if "/" not in p:
        return not p.endswith(NON_ENGINE_ROOT_SUFFIX)
    return True


def changed_engine_paths(repo, base, head):
    """The engine paths git says differ between `base` and `head` (empty when the two are equal)."""
    if not base or not head or base == head:
        return []
    out = subprocess.run(["git", "-C", repo, "diff", "--name-only", "%s..%s" % (base, head)],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(1)
    return [f for f in out.stdout.splitlines() if f.strip() and is_engine_path(f)]


def self_test():
    ok = True

    def want(path, expect):
        got = is_engine_path(path)
        if got != expect:
            print("SELF-TEST: %-42s expected engine=%s got %s" % (path, expect, got))
            return False
        return True

    cases = [
        ("engine/src/kernels/cuda/native_mmvq.cu", True),
        ("engine/include/strata/core/tensor.h", True),
        ("sycl/kernels/q8.cu", True),
        ("metal/moe.mm", True),
        ("CMakeLists.txt", True),
        ("CMakePresets.json", True),
        ("something-new/deep/file.cc", True),      # fail-closed: an unknown top-level dir is engine
        ("README.md", False),
        ("CHANGELOG.txt", False),
        ("START-HERE.bat", False),
        ("ci/gate.py", False),
        ("docs/DETAILS.md", False),
        ("serve/server.py", False),
        ("tools/check", False),
        # terminal/ is NOT safely non-engine: its third_party/llama.cpp pin decides the C++ that is
        # compiled.  Fail-closed keeps it on the engine side; the shared list below says why.
        ("terminal/tests/terminal/test_procs.py", True),
        ("app/host/server/visual-browser.mjs", False),      # P1564: the one that produced the false red
        ("app/desktop/src-tauri/Cargo.toml", False),
        (".githooks/pre-push", False),
        (".github/workflows/check.yml", False),
        ("assets/logo.svg", False),
        ("albus/w1347/reply.md", False),
    ]
    for path, expect in cases:
        ok = want(path, expect) and ok
    print("ENGINE_PATHS SELF-TEST: %s (%d cases)" % ("PASS" if ok else "FAIL", len(cases)))
    return 0 if ok else 2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base")
    ap.add_argument("--head")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.base or not a.head:
        ap.error("--base and --head are both required")
    try:
        paths = changed_engine_paths(a.repo, a.base, a.head)
    except SystemExit:
        return 1
    for p in paths:
        print(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
