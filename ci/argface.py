#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""argface.py -- 运行面口径门：**跑起来的命令行**必须逐字等于「config 的 args + 人手的 user_args + 草稿器的块」。

W1328 / P1518 由来：W1327 的 F3 写「config args 36」，而引擎实际 argv 是 46 个引擎参数（另加 --serve）。
差集不是漂移，是 `drafting: auto` 在 server 启动时**算出来**的（--draft dflash2 --draft-model …
--draft-fallback none --mtp-draft-vocab … --spec 6 --draft-conf 0.7），同时把 config 里的
`--mtp /data/mtp/rt` **摘掉**。于是：
  · 报告若只写 config 的 args，读者会以为 MTP 层在跑（其实没加载）；
  · 任何「config 改了没有」的对比都不覆盖真正生效的那 12 项；
  · 手写白名单会随 drafting.py 漂移 —— 白名单一旦过期，门就变成装饰。

做法（唯一可信的复算）：**在容器里跑容器自己的代码**——import serve.server，调
`server.engine_args(cfg, exe, announce=False)`（server.py 里 serve 启动前的同一个函数），
拿它的输出与 `/proc/<pid>/cmdline` 逐 token 比。因为用的是出厂代码而不是我抄的清单，
所以 drafting.py 一改，这条门自动跟着改；两者对不上就是「现场跑的不是这套代码决定的」。

判据：
  A 逐 token 相等（顺序也算）：live(after exe) == ["--serve"] + engine_args
  B 草稿器不变量（按 expect 里的草稿器判，**用整 token 比，不用子串**）：
      dflash2: 有 --draft dflash2；**没有** --mtp（注意 --mtp-draft-vocab 含 "--mtp" 子串，
               子串判会得出相反结论——W1328 实测踩到）
      mtp:     有 --mtp；没有 --draft
      off:     两个都没有
  C 数字面：config args / user_args / engine args / argv 四个数一起打印（报告 F3 直接抄）

用法：
  python3 ci/argface.py --live strata166-407 [--json out.json]
  python3 ci/argface.py --check expect.json live.txt
  python3 ci/argface.py --selftest
退出码：0 PASS / 1 FAIL / 2 取数失败（容器、/proc、import 任一不成立）
"""
import json
import os
import subprocess
import sys

MARK = "ARGFACE_JSON:"

# 在容器里执行：只用标准库 + 容器的 /src/terminal。输出一行 MARK + JSON。
EMIT = r'''
import json, os, sys, hashlib
sys.path.insert(0, "/src/terminal")
sys.path.insert(0, "/src/terminal/serve")

def md5(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()

out = {}
try:
    import server
except Exception as e:                                    # noqa: BLE001
    print("ARGFACE_JSON:" + json.dumps({"error": "import server: %s" % e}))
    raise SystemExit(0)

cmd = open("/proc/1/cmdline", "rb").read().split(b"\0")
cmd = [x.decode("utf-8", "replace") for x in cmd if x]
cfg_path = None
for i, t in enumerate(cmd):
    if t == "--config" and i + 1 < len(cmd):
        cfg_path = cmd[i + 1]
out["pid1_cmd"] = cmd
out["config_path"] = cfg_path
if not cfg_path:
    print("ARGFACE_JSON:" + json.dumps({"error": "no --config on pid 1 cmdline: %r" % (cmd,)}))
    raise SystemExit(0)
cfg = json.load(open(cfg_path))
out["config_md5"] = md5(cfg_path)
out["config_args"] = list(cfg.get("args") or [])
out["user_args"] = list(cfg.get("user_args") or [])
out["drafting"] = cfg.get("drafting")
out["exe"] = cfg.get("exe")
try:
    a = server.engine_args(cfg, cfg.get("exe"), announce=False)
except Exception as e:                                    # noqa: BLE001
    print("ARGFACE_JSON:" + json.dumps({"error": "engine_args: %s" % e}))
    raise SystemExit(0)
out["engine_args"] = list(a)

pid = None
for p in sorted(os.listdir("/proc"), key=lambda x: (len(x), x)):
    if not p.isdigit():
        continue
    try:
        exe = os.readlink("/proc/%s/exe" % p)
    except OSError:
        continue
    base = os.path.basename(exe)
    if base.startswith("strata-") and "vision" not in base:
        pid = p
if pid is None:
    out["error"] = "no strata engine process"
else:
    raw = open("/proc/%s/cmdline" % pid, "rb").read().split(b"\0")
    out["pid"] = int(pid)
    out["argv"] = [x.decode("utf-8", "replace") for x in raw if x]
    out["exe_md5"] = md5("/proc/%s/exe" % pid)
for m in ("strata_control/drafting.py", "serve/server.py", "strata_control/user_args.py"):
    p = os.path.join("/src/terminal", m)
    try:
        out.setdefault("modules", {})[m] = md5(p)
    except OSError:
        out.setdefault("modules", {})[m] = None
print("ARGFACE_JSON:" + json.dumps(out, ensure_ascii=False))
'''


def drafter_of(args):
    """Which drafter a list of engine args starts. Exact tokens only: --mtp-draft-vocab is not --mtp."""
    d = None
    for i, t in enumerate(args):
        if t == "--draft" and i + 1 < len(args):
            d = args[i + 1]
    if d:
        return d
    if "--mtp" in args:
        return "mtp"
    return "off"


def compare(expect, live):
    """Ordered comparison + multiset diff for the message. Returns (ok, lines)."""
    lines = []
    if expect == live:
        return True, ["  argv 逐 token 相同（%d 项）" % len(live)]
    from collections import Counter
    ce, cl = Counter(expect), Counter(live)
    miss = list((ce - cl).elements())
    extra = list((cl - ce).elements())
    if miss:
        lines.append("  期望有、现场没有（%d）: %s" % (len(miss), " ".join(miss[:12])))
    if extra:
        lines.append("  现场有、期望没有（%d）: %s" % (len(extra), " ".join(extra[:12])))
    if not miss and not extra:
        # same multiset, different order: name the first index that differs
        for i, (a, b) in enumerate(zip(expect, live)):
            if a != b:
                lines.append("  顺序不同：第一处 index %d，期望 %r 现场 %r" % (i, a, b))
                break
    return False, lines


def invariants(expect, live):
    """Drafter invariant on the LIVE argv, judged by the drafter the EXPECTED argv starts."""
    want = drafter_of(expect)
    lines = []
    ok = True
    has_mtp = "--mtp" in live
    if want == "dflash2":
        good = ("--draft" in live) and ("dflash2" in live) and not has_mtp
        lines.append("  草稿器不变量：expect=dflash2，live 有 --draft dflash2=%s，无整 token --mtp=%s"
                     % ("--draft" in live and "dflash2" in live, not has_mtp))
    elif want == "mtp":
        good = has_mtp and ("--draft" not in live)
        lines.append("  草稿器不变量：expect=mtp，live 有 --mtp=%s，无 --draft=%s" % (has_mtp, "--draft" not in live))
    else:
        good = (not has_mtp) and ("--draft" not in live)
        lines.append("  草稿器不变量：expect=off，live 无 --mtp 且无 --draft=%s" % good)
    if not good:
        ok = False
    if "--mtp-draft-vocab" in live:
        lines.append("  （--mtp-draft-vocab 在跑：它只是词表文件，不是 MTP 层；整 token 判据见上）")
    return ok, lines


def report(d, serve=True):
    """Render the four numbers + verdict from the container's JSON."""
    if d.get("error"):
        print("ARGFACE: FAIL (取数) %s" % d["error"])
        return 1
    cfg_args = d["config_args"]
    user = d["user_args"]
    exp = d["engine_args"]
    argv = d.get("argv") or []
    live = argv[1:] if argv else []
    prefixed = ["--serve"] + exp
    ok, lines = compare(prefixed, live)
    print("ARGFACE: config args %d / user_args %d / engine args %d / argv %d（含 exe）"
          % (len(cfg_args), len(user), len(exp), len(argv)))
    print("  config %s md5 %s" % (d.get("config_path"), d.get("config_md5")))
    print("  engine pid %s exe %s md5 %s" % (d.get("pid"), d.get("exe"), (d.get("exe_md5") or "")[:12]))
    print("  modules: %s" % json.dumps(d.get("modules") or {}, ensure_ascii=False))
    print("  drafting=%s → 整 token 判为 %s" % (d.get("drafting"), drafter_of(exp)))
    for l in lines:
        print(l)
    iok, ilines = invariants(exp, live)
    for l in ilines:
        print(l)
    if ok and iok:
        print("ARGFACE: PASS")
        return 0
    print("ARGFACE: FAIL")
    return 1


def live(container, out_json=None):
    try:
        p = subprocess.run(["docker", "exec", "-i", container, "python3", "-"],
                           input=EMIT.encode("utf-8"), capture_output=True, timeout=180)
    except Exception as e:                                # noqa: BLE001
        print("ARGFACE: FAIL (docker) %s" % e)
        return 2
    line = None
    for ln in p.stdout.decode("utf-8", "replace").splitlines():
        if ln.startswith(MARK):
            line = ln[len(MARK):]
    if line is None:
        print("ARGFACE: FAIL (no %s in container output; rc=%d)" % (MARK, p.returncode))
        print(p.stdout.decode("utf-8", "replace")[-1200:])
        print(p.stderr.decode("utf-8", "replace")[-1200:])
        return 2
    d = json.loads(line)
    if out_json:
        json.dump(d, open(out_json, "w"), indent=1, ensure_ascii=False)
    return report(d)


def selftest():
    cases = []
    base = ["--pack", "/p", "--max-context", "262144", "--spec", "6",
            "--draft", "dflash2", "--draft-model", "/m.pack", "--draft-fallback", "none",
            "--mtp-draft-vocab", "/v.bin", "--draft-conf", "0.7"]
    cases.append(("等值", base, ["--serve"] + base, True))
    cases.append(("多一个未知 flag", base, ["--serve"] + base + ["--kv-grow"], False))
    cases.append(("少一个 flag", base, ["--serve"] + base[:-2], False))
    cases.append(("值被改", base, ["--serve"] + base[:-1] + ["0.35"], False))
    cases.append(("顺序互换", ["--a", "1", "--b", "2"], ["--serve", "--b", "2", "--a", "1"], False))
    cases.append(("重复项计数不同", ["--a", "1"], ["--serve", "--a", "1", "--a", "1"], False))
    cases.append(("空 live", base, [], False))
    cases.append(("缺 --serve 也算不等", base, base, False))
    cases.append(("MTP 未被摘掉", base, ["--serve"] + base + ["--mtp", "/data/mtp/rt"], False))
    bad = 0
    for name, e, l, want in cases:
        ok, _ = compare(["--serve"] + e, l)
        if ok != want:
            print("SELFTEST FAIL: %s -> %s (want %s)" % (name, ok, want))
            bad += 1
    # drafter_of: exact token, not substring
    m = ["--mtp-draft-vocab", "/v.bin", "--draft", "dflash2"]
    if drafter_of(m) != "dflash2":
        print("SELFTEST FAIL: --mtp-draft-vocab 被当成 MTP 层")
        bad += 1
    if drafter_of(["--mtp-draft-vocab", "/v.bin"]) != "off":
        print("SELFTEST FAIL: 只有词表文件却判成 mtp")
        bad += 1
    if drafter_of(["--mtp", "/data/mtp/rt"]) != "mtp":
        print("SELFTEST FAIL: --mtp 没判成 mtp")
        bad += 1
    # invariants
    if not invariants(["x", "--draft", "dflash2"], ["x", "--draft", "dflash2", "--mtp-draft-vocab", "/v"])[0]:
        print("SELFTEST FAIL: dflash2 臂被 --mtp-draft-vocab 误伤")
        bad += 1
    if invariants(["x", "--draft", "dflash2"], ["x", "--draft", "dflash2", "--mtp", "/data/mtp"])[0]:
        print("SELFTEST FAIL: MTP 真被加载时门没拦住")
        bad += 1
    n = len(cases) + 6
    if bad:
        print("ARGFACE SELFTEST: FAIL %d/%d" % (bad, n))
        return 1
    print("ARGFACE SELFTEST: PASS %d/%d" % (n, n))
    return 0


def main(argv):
    if "-h" in argv or "--help" in argv:
        # W1353/P1578: `--help` used to fall through to "取数失败" and exit 2, so the tool could not be asked how to
        # be used -- and a tool that cannot say that is a tool people stop asking.
        print(__doc__.strip())
        return 0
    if "--selftest" in argv:
        return selftest()
    if "--live" in argv:
        i = argv.index("--live")
        c = argv[i + 1] if i + 1 < len(argv) else ""
        if not c:
            print("usage: argface.py --live <container> [--json out.json]")
            return 2
        out = None
        if "--json" in argv:
            out = argv[argv.index("--json") + 1]
        return live(c, out)
    if "--check" in argv:
        i = argv.index("--check")
        exp = json.load(open(argv[i + 1]))
        livev = [x for x in open(argv[i + 2], encoding="utf-8").read().split("\n") if x]
        ok, lines = compare(exp.get("engine_args") or exp, livev)
        iok, ilines = invariants(exp.get("engine_args") or exp, livev)
        for l in lines + ilines:
            print(l)
        print("ARGFACE: %s" % ("PASS" if ok and iok else "FAIL"))
        return 0 if ok and iok else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
