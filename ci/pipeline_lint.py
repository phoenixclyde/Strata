#!/usr/bin/env python3
"""ci/pipeline_lint.py — 流水线禁令 lint（三条造假绿 + 阶段定义完整性）。

立：2026-11-14（机主总纲令：三条造假绿禁令长期有效并写进流水线 lint）
语义：本脚本是 fail-closed 检查，不是建议。命中即 FAIL，禁止部署。

检查项：
  FG-1 把 int32 expert_bounds 指针强转成 ggml_cuda_mm_id_tile_spec*
  FG-2 构造伪造的 tile_spec 数组
  FG-3 故意让 overlay 锚点失效以降级走 FP16 冒充通过
  FG-4 stdout 报成功但产物可能 0 字节（成功消息只判 FILE* 非空，写站点可能从未执行）
  PL-1 ci/pipeline.yml 存在且含 stages 0..5
  PL-2 三条禁令文本仍在 pipeline.yml 中
  PL-3 Stage 3 的 forbidden_shortcuts 至少 8 条
用法：python3 ci/pipeline_lint.py [--root .]
退出码：0 PASS / 1 FAIL
"""
import argparse
import os
import re
import sys

FG_PATTERNS = [
    ("FG-1", re.compile(
        r"\(\s*(?:const\s+)?ggml_cuda_mm_id_tile_spec\s*\*\s*\)\s*"
        r"[A-Za-z_][A-Za-z0-9_]*\s*(?:bounds|expert_bounds)", re.I)),
    ("FG-1b", re.compile(
        r"reinterpret_cast\s*<\s*(?:const\s+)?ggml_cuda_mm_id_tile_spec\s*\*\s*>\s*"
        r"\(\s*[A-Za-z_][A-Za-z0-9_]*\s*(?:bounds|expert_bounds)", re.I)),
    ("FG-2", re.compile(
        r"(?:make_|build_|fake_|fabricat)\w*\s*tile_spec|"
        r"tile_spec\s*\[\s*\w+\s*\]\s*\.\s*(?:expert|col_low|col_high)\s*=", re.I)),
    ("FG-3", re.compile(
        r"(?:disable|break|invalidate|corrupt)\w*\s*(?:the\s*)?overlay\w*\s*anchor|"
        r"STRATA_TQ_OVERLAY_SOFT\s*=\s*ON.*(?:pass|green)|"
        r"anchor\w*\s*(?:missing|absent).*(?:fallback|fp16)\s*(?:path)?\s*(?:as\s*)?pass", re.I)),
]
# FG-4：成功消息只由 FILE* 非空把关。写站点可能在早退分支之后（D22 实测：native pack 在
# 写日志的 per-token 循环前就 break，文件 fopen 后被 fclose，仍是 0 字节，却打印 "logits dumped"）。
FG4 = re.compile(
    r'if\s*\(\s*([A-Za-z_]\w*)\s*!=\s*nullptr\s*\)\s*'
    r'(?:std::)?(?:printf|fprintf)\s*\(\s*(?:stdout\s*,\s*)?[^;]*?'
    r'"([^"]*(?:dumped|saved|written)[^"]*)"')
# 已登记豁免：(相对 **仓库根** 的路径, 消息片段) -> 缺陷号。修掉后删行；新增命中一律 FAIL。
# W1342：这两个键原先写成 "src/program/generate.cpp" / "sycl/..."，而 iter_sources 给出的 rel 是
# "engine/src/..."（root 永远是仓库根，不是 engine/）⇒ 豁免从立起 **一次也没命中过**：真代码命中被
# 当成新违规（5 条里 2 条是真代码、3 条是 albus/ 下的源码副本）。键写错方向的豁免 = 假豁免。
FG4_ALLOW = {("engine/src/program/generate.cpp", "logits dumped"): "D22",
             ("engine/sycl/src/program/generate.cpp", "logits dumped"): "D22"}

# 白名单：本脚本自身、pipeline.yml（文本定义）、文档里的「禁令」描述
# albus/ is the workspace for analysis output and backups (owner rule: deliverables live there), so it holds
# copies of engine sources; scanning them turns every historical copy into a "new" finding (W1342: 3 of 5).
SKIP_DIRS = {".git", "albus", "build-r28", "build-r29", "build-r29b", "build-w1093-fix5", "__pycache__"}
SKIP_EXT = {".md", ".txt", ".tsv", ".json", ".yml", ".yaml", ".log", ".patch", ".diff", ".html"}


def iter_sources(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            ext = os.path.splitext(fn)[1].lower()
            if ext in SKIP_EXT:
                continue
            if ext not in (".c", ".cc", ".cpp", ".cu", ".cuh", ".h", ".hpp"):
                continue
            yield os.path.join(dirpath, fn)


def fg4_scan(root):
    """Return (known, fresh) FG-4 hits; the keys are relative to `root`, which main() passes as the repo root."""
    known, fresh = [], []
    for p in iter_sources(root):
        try:
            txt = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        rel = os.path.relpath(p, root).replace("\\", "/")
        for m in FG4.finditer(txt):
            line = txt[:m.start()].count("\n") + 1
            msg = m.group(2)
            (known if (rel, msg) in FG4_ALLOW else fresh).append((rel, line, msg))
    return known, fresh


def self_test():
    """W1342: the allow keys were dead for months, so the fixture pins the direction of the path."""
    import tempfile
    ok = True
    body = 'if (f != nullptr) printf("logits dumped");\n'
    with tempfile.TemporaryDirectory() as d:
        for rel in ("engine/src/program/generate.cpp", "engine/src/program/other.cpp",
                    "albus/w1342/copy/generate.cpp"):
            p = os.path.join(d, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w", encoding="utf-8").write(body)
        known, fresh = fg4_scan(d)
        got_known = {k[0] for k in known}
        got_fresh = {k[0] for k in fresh}
        want_known = {"engine/src/program/generate.cpp"}
        want_fresh = {"engine/src/program/other.cpp"}
        for label, got, want in (("allow key hits the real file", got_known, want_known),
                                 ("only the unregistered file fails", got_fresh, want_fresh)):
            good = got == want
            ok = ok and good
            print("  %-40s %s (got %s)" % (label, "ok" if good else "MISS", sorted(got)))
        if not any(k[0] == "albus/w1342/copy/generate.cpp" for k in known + fresh):
            print("  %-40s ok (albus/ skipped)" % "albus/ is not scanned")
        else:
            ok = False
            print("  %-40s MISS" % "albus/ is not scanned")
    print("PIPELINE_LINT SELF-TEST: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--self-test", action="store_true", help="pins the FG-4 allow-key direction and the albus/ skip")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    root = a.root
    fails, checks = [], 0

    # ---- FG-1/2/3 源码扫描 ----
    hits = []
    for p in iter_sources(root):
        try:
            txt = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for name, pat in FG_PATTERNS:
            for m in pat.finditer(txt):
                line = txt[:m.start()].count("\n") + 1
                hits.append((name, os.path.relpath(p, root), line, m.group(0)[:80]))
    checks += 1
    if hits:
        fails.append("FG: %d hit(s)" % len(hits))
        for h in hits[:20]:
            print("  FAIL %s %s:%d  %r" % h)
    else:
        print("  PASS FG-1/2/3: no fake-green pattern in C/C++/CUDA sources")

    # ---- FG-4：stdout 报成功但产物 0 字节（第 4 种假绿形态）----
    checks += 1
    known, fg4 = fg4_scan(root)
    for rel, line, msg in known:
        print("  KNOWN FG-4 %s:%d %r -> %s（登记豁免，修掉后删行）"
              % (rel, line, msg, FG4_ALLOW[(rel, msg)]))
    if fg4:
        fails.append("FG-4: %d unregistered success-print(s)" % len(fg4))
        for h in fg4[:10]:
            print("  FAIL FG-4 %s:%d  %r" % h)
    else:
        print("  PASS FG-4: no unregistered success-print (%d registered)" % len(FG4_ALLOW))

    # ---- PL-1/2/3 pipeline.yml ----
    yml = os.path.join(root, "ci", "pipeline.yml")
    checks += 1
    if not os.path.isfile(yml):
        fails.append("PL-1: ci/pipeline.yml missing")
    else:
        t = open(yml, encoding="utf-8").read()
        missing = [s for s in ("  - id: 0", "  - id: 1", "  - id: 2", "  - id: 3", "  - id: 4", "  - id: 5")
                   if s not in t]
        checks += 1
        if missing:
            fails.append("PL-1: stages missing %s" % missing)
        else:
            print("  PASS PL-1: stages 0..5 present")
        checks += 1
        for tag in ("FG-1", "FG-2", "FG-3", "FG-4"):
            if tag not in t:
                fails.append("PL-2: %s not listed in pipeline.yml" % tag)
                break
        else:
            print("  PASS PL-2: FG-1/2/3/4 listed")
        checks += 1
        m = re.search(r"forbidden_shortcuts:\n((?:\s+- .*\n)+)", t)
        n = len(re.findall(r"^\s+- ", m.group(1), re.M)) if m else 0
        if n < 8:
            fails.append("PL-3: forbidden_shortcuts=%d (<8)" % n)
        else:
            print("  PASS PL-3: forbidden_shortcuts=%d" % n)

    print("")
    if fails:
        for f in fails:
            print("FAIL " + f)
        print("PIPELINE_LINT: FAIL (%d checks)" % checks)
        return 1
    print("PIPELINE_LINT: PASS (%d checks)" % checks)
    return 0


if __name__ == "__main__":
    sys.exit(main())
