#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""deploy_gate.py -- 能不能落生产，由判据输出，不由人判断。

机主 2026-11-07 03:4x：「你正常能落生产不能落生产不应该以事实为依据吗？人决定是主观的。」
这条工具就是把「事实」写成可执行判据。**任何一条拿不出证据，就 REFUSE**——「没有证据」
本身就是拒绝理由，不是让人补一句话绕过。

七条判据（全部机械可判）：
  D1 身份      exe 存在，md5/大小记录在案；--live 时与 166 上 `docker exec md5sum` 一致
  D2 回滚件    166 上存在一个 md5 不同的上一版 exe（能回滚才允许前进）
  D3 性能      A/B 证据里每个点 n>=3，且 **|Δ| 与该次 run 自己的 2×CV 比较**（项目规则 B7）
               两种目标量：`target_kind=latency`（默认）Δ 必须 >= 2×CV；`target_kind=capacity`
               目标量是**整数计数**（槽数/槽位，零方差），只要严格变大；墙钟一律降级为护栏。
  D4 数值      bit-identical，或 W1487 v2 统计判据（ci/D4_GATE_V2.json；mode=stat）：
               L1 max|Δlogit|<=0.05 / 高 margin 翻转=0 / KL<=max(0.01,1.5*baseline_KL)；
               L2 McNemar/Mann-Whitney 单边 p>=0.05；top-1 只作 L3 诊断，不再是门槛
  D5 配置面    改参唯一道：新 config 相对上一份的**增量**必须逐项由本轮 ADOPTED 的 register 行解释
  D6 证据链    本轮 report + 账本行 + W832 §6.5 回写块（复用 round_ledger 的 E 规则）
  D7 CI 证据    本 exe 的构建 sha 在 deploy/CI_RUNS.tsv 里有 Downstream gate run=success，
               或 status=exempt 的显式豁免行（W1048：历史 43 件 UNTRACKED 就是反例）
  D8 镜像身份  镜像 tag == /src/BUILD-IMAGE.json.image_tag_standard == label strata.image.standard
  D9 引擎溯源  要装的二进制旁边有 .prov（构建现场写出），md5/size 与文件一致，status=ok，
               且 based_on == 本次部署的 built_from（P1550：引擎字节必须能追到一个 commit）
               **且 tag 尾段 == 镜像 /opt/rocm/.info/version 去点码（10.1 -> 101）**（W1168 机主：
               101 是 ROCm 版本号，不是构建序号）。
               （P873 立：tag 自报与内容不符、CMD 指已删 config 都是这门要拦的）。
               只在装「镜像」时适用：给了 --image 就必须三方一致，否则 REFUSE；
               不给 --image（引擎件装机）记 N/A，不算 SKIP、不拦。

A/B 证据文件（JSON，最小形状）：
{
  "target": "prefill_2k",
  "baseline": {"n": 3, "mean": 532.76, "cv_pct": 0.31},
  "candidate": {"n": 3, "mean": 534.83, "cv_pct": 0.26},
  "guard": [{"name": "decode", "n": 3, "mean_base": 36.32, "mean_cand": 36.30, "cv_pct": 1.2}],
  "numeric": {"mode": "bitident", "points": 20, "max_dlogit": 0, "build_floor_bitident": true}
                                              # 或 {"mode":"stat","positions":4995,
                                              #     "max_abs_logit_diff":0.012,"high_margin_flips":0,
                                              #     "kl":0.006,"baseline_kl":0.0,
                                              #     "mcnemar_p":0.4,"mannwhitney_p":0.3,
                                              #     "top1_agreement":0.9618,"top5_overlap":0.95}
                                              # （W1487 v2；旧 mode=kl/top1>=99 已退役）
                                              # W1371: bitident 不再是"说一句就过"，三件都要有
}
容量型证据再加：
  "target_kind": "capacity",
  "capacity": {"base_slots": 7463, "cand_slots": 8301, "base_line": "...", "cand_line": "..."}

  python tools/deploy_gate.py --exe strata-0.1.57-012 --ab albus/w1036/ab.json [--live]
  python tools/deploy_gate.py --exe X --ab ... --cfg-base old.json --cfg-new new.json --reg-ids P32
退出码 0 = 可以装；1 = REFUSE；SKIP 存在时 = INCOMPLETE（W1043：SKIP 不是证据）。

W1075/M11（G10 收敛）：本文件是 deploy_gate 的唯一实现——tools/ 与 ci/ 两份逐字节一致。
双主机自适应：166 上 live() 直接本地执行、数据在 /home/albus/strata166/{data/bin,ci/state}；
笔记本上 live() 走 ssh、数据在 deploy/。env 覆盖：STRATA_DATA_BIN / STRATA_STATE / STRATA_REGISTER。

D5 为什么是「增量」而不是「md5 等于 gen_config 的输出」（2026-11-07 实测）：
  `deploy/params/gen_config.py` 今天产出的 config 与在产 diff **9 处**——4 个生产在用的 env
  （`STRATA_GFX906_TUNED` / `STRATA_DECODE_TIMING` / `STRATA_SPEC_DEPTH` / `STRATA_PREFILL_TIMING`）
  在 register 里登记成了 MEASUREMENT/PARAM scope（不是 ENV），3 个 ENV 行的 name/value 里混进了注释文字
  （会生成 `STRATA_GFX906_ATTN_REDUCE12=1（attn 分块的另一种归约）` 这种垃圾键），
  tokenizer/model_name 还停在 IQ4_XS 时代。**照着它 --write 再推生产，会把 GFX906_TUNED=1 之类的
  调优总开关丢掉。** 所以本轮 D5 只做能机械判的那一半：新 config = 旧 config ⊕ 本轮 register 声明的增量，
  其余键逐字节不变；工具链对齐另立 `R106`。
"""
import argparse
import io
import json
import os
import re
import shlex
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# W1075/M11 (G10): single implementation for both hosts, byte-identical in
# tools/ and ci/. On 166 the production bin and state live under
# /home/albus/strata166; on the laptop they are workspace-relative.
ON166 = sys.platform.startswith("linux") and os.path.isdir("/home/albus/strata166")
# W1287: the platform half is not decoration.  On Windows, os.path.isdir() turns
# "/home/albus/strata166" into "<current drive>:\\home\\albus\\strata166"; a stray
# directory there made every live check run `docker` locally instead of over ssh,
# so D1/D2/D8 all refused for a reason that had nothing to do with the image.
BIN = os.environ.get("STRATA_DATA_BIN") or (
    "/home/albus/strata166/data/bin" if ON166 else os.path.join(ROOT, "deploy", "tmp"))
STATE = os.environ.get("STRATA_STATE") or (
    "/home/albus/strata166/ci/state" if ON166 else os.path.join(ROOT, "deploy"))


def local_bin(name):
    for p in (os.path.join(BIN, name), os.path.join(ROOT, "deploy", "tmp", name)):
        if os.path.isfile(p):
            return p
    return None


def md5(p):
    import hashlib
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def live(cmd):
    """--live checks reach the 166 host. On 166 run locally (no ssh-to-self);
    from the laptop ssh in. Read-only commands only."""
    if ON166:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    else:
        r = subprocess.run(["ssh", "-o", "ConnectTimeout=8", "192.168.50.166", cmd],
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    # W1168: 本机 Windows 上 ssh 回执可能是 None（stderr 未捕获）且控制台编码非 utf-8；
    # 旧实现 r.stdout + r.stderr 直接 TypeError，读中文表还会 UnicodeDecodeError。
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def latency_target_ok(delta, band):
    """D3b: no significant regression (机主 2026-11-14). In-band equivalence is a pass.
    The old `abs(delta) >= band` accepted a significant SLOWDOWN as a win.
    """
    # 机主 2026-11-14: 无显著负面即通过（带内等价=一致）；超带变慢才 FAIL
    return delta <= band


def guard_ok(gd, gb):
    """D3c: a guard may not get slower beyond its own 2xCV band.
    The old `abs(gd) <= gb` also rejected a large SPEED-UP: W1043 measured
    16K at -1.72% with a 0.36% band and the gate returned REFUSE.
    """
    return gd <= gb


def numeric_verdict(num):
    """D4 -- return (ok, detail). Three modes, because one absolute KL number
    cannot survive a change of instrument.

    W1041 measured the SAME pair of arms twice: the retired LOGPOS sampler read
    ~0.04, the fp32 full-vocabulary logits read 0.00345 at 8K. The 0.0139 gate
    belongs to the old sampler only. For arithmetic changes we therefore use a
    SELF-CARRIED ANCHOR (arm D = the KV precision we already run in production)
    and require the candidate's cost to stay inside that accepted budget at
    every length, plus a bit-identical build floor.
    """
    if num.get("mode") == "bitident":
        # W1371: this branch used to return True on the word alone -- {"mode": "bitident"} passed
        # D4 with no point count, no difference and no floor.  That is the shape this whole gate
        # exists to refuse: a claim, not a measurement (the same defect as a ledger row whose
        # "accept" cell names a verifier that is not there).  Bit-identity now has to carry the
        # same three things the anchor mode already demanded: how many points, the largest
        # difference (which is the claim itself), and a build floor that says the zero means
        # "the environment did not drift" rather than "nothing was compared".
        pts = num.get("points")
        mx = num.get("max_dlogit")
        ok_pts = isinstance(pts, int) and pts >= 4
        ok_mx = isinstance(mx, (int, float)) and mx == 0
        ok_floor = num.get("build_floor_bitident") is True
        return (ok_pts and ok_mx and ok_floor,
                "bit-identical：%s 点 / max|Δlogit|=%s / floor=%s%s"
                % (pts, mx, num.get("build_floor_bitident"),
                   "" if (ok_pts and ok_mx and ok_floor) else
                   "（要 >=4 点、max|Δlogit|=0、build_floor_bitident=true）"))
    if num.get("mode") == "stat":
        return stat_verdict(num)
    if num.get("mode") == "kl":
        # W1487: the fixed "KL<=0.0139 and top-1>=99%" line is retired.  It stays refused: an old
        # record cannot be re-labelled as the v2 verdict by keeping the legacy shape (which has no
        # max_abs / margin / baseline evidence), and top-1 is never a reject condition again.
        return (False,
                "mode=kl（固定 top-1>=99%% 硬线 / 绝对 KL 0.0139）已于 W1487 退役："
                "改用 mode=stat（ci/D4_GATE_V2.json，top-1 仅作 L3 诊断）；缺 v2 证据不得放行")
    if num.get("mode") == "anchor":
        pts = num.get("anchor") or []
        bad = [p for p in pts
               if not (isinstance(p.get("kl_cand"), (int, float))
                       and isinstance(p.get("kl_anchor"), (int, float))
                       and p["kl_cand"] <= p["kl_anchor"])]
        ok = len(pts) >= 4 and not bad and bool(num.get("build_floor_bitident"))
        detail = ("锚门 %d 点：%s；build_floor_bitident=%s；bad=%d；task_gate=%s"
                  % (len(pts),
                     " ".join("%s %.5f/%.5f" % (p.get("length"), p.get("kl_cand", -1),
                                                p.get("kl_anchor", -1)) for p in pts),
                     num.get("build_floor_bitident"), len(bad), num.get("task_gate")))
        return ok, detail
    if num.get("mode") == "contract":
        return contract_verdict(num)
    return False, "没有数值门结论（bitident / kl / anchor）"



def d4_v2_config():
    """W1487: load ci/D4_GATE_V2.json (fail closed: None when unreadable/wrong schema)."""
    path = os.environ.get("STRATA_D4_V2_CONFIG") or os.path.join(ROOT, "ci", "D4_GATE_V2.json")
    try:
        with io.open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(cfg, dict) or cfg.get("schema") != "strata-d4-gate-v2/1":
        return None
    for k in ("L1", "L2", "L3", "evidence"):
        if not isinstance(cfg.get(k), dict):
            return None
    return cfg


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def stat_verdict(num):
    """D4 mode=stat -- W1487 v2 (L1 hard rejects, L1/L2 review, L3 diagnostics only).

    Reads the thresholds from ci/D4_GATE_V2.json and re-derives the verdict from the measured
    numbers; a pre-filled verdict word in the record is not trusted.  Missing L1/L2 evidence
    is REVIEW (refused), never a quiet pass.  top1_agreement / top5_overlap are diagnostics
    only: they can neither reject nor pass on their own (the fixed top-1 >= 99% line is gone).
    """
    cfg = d4_v2_config()
    if cfg is None:
        return False, "D4 v2 配置读不到（ci/D4_GATE_V2.json 缺失或 schema 不符）-> REFUSE"
    l1, l2, ev = cfg["L1"], cfg["L2"], cfg["evidence"]
    need = ("positions", "max_abs_logit_diff", "high_margin_flips", "kl", "baseline_kl",
            "mcnemar_p", "mannwhitney_p")
    miss = [k for k in need if k not in num]
    if miss:
        return False, "D4 v2 REVIEW：缺字段 %s（证据不全，禁止自动放行）" % ",".join(miss)
    if not all(_num(num[k]) for k in need if k != "positions") or not isinstance(num["positions"], int):
        return False, "D4 v2 REVIEW：字段类型不对（证据不可用，禁止自动放行）"
    if num["positions"] < int(ev.get("min_positions", 4)):
        return False, "D4 v2 REJECT：positions=%s < %s" % (num["positions"], ev.get("min_positions", 4))
    fails, reviews = [], []
    mx, mx_lim = float(num["max_abs_logit_diff"]), float(l1["max_abs_logit_diff"])
    if mx > mx_lim:
        fails.append("max_abs_logit_diff %.6f > %.4f" % (mx, mx_lim))
    hm = num["high_margin_flips"]
    if not isinstance(hm, int) or hm < 0:
        reviews.append("high_margin_flips 非整数")
    elif hm > 0:
        fails.append("high_margin_flips %d > 0 (flip & margin > %.2f)" % (hm, float(l1["flip_margin_abs"])))
    kl_lim = max(float(l1["kl_floor"]), float(num["baseline_kl"]) * float(l1["kl_baseline_factor"]))
    if not (float(num["kl"]) <= kl_lim):
        reviews.append("KL %.6f > max(%.4f, %.2f*baseline_KL) %.6f"
                       % (float(num["kl"]), float(l1["kl_floor"]), float(l1["kl_baseline_factor"]), kl_lim))
    if not (float(num["mcnemar_p"]) >= float(l2["alpha"])):
        reviews.append("McNemar one-sided p=%.4g < %.3g" % (float(num["mcnemar_p"]), float(l2["alpha"])))
    if not (float(num["mannwhitney_p"]) >= float(l2["alpha"])):
        reviews.append("Mann-Whitney one-sided p=%.4g < %.3g" % (float(num["mannwhitney_p"]), float(l2["alpha"])))
    verdict = "REJECT" if fails else ("REVIEW" if reviews else "PASS")
    diag = []
    t1 = num.get("top1_agreement")
    if _num(t1) and float(t1) < float(cfg["L3"]["top1_agreement_warn"]):
        diag.append("top1_agreement %.4f 黄标(仅诊断)" % float(t1))
    t5 = num.get("top5_overlap")
    if _num(t5) and float(t5) < float(cfg["L3"]["top5_overlap_warn"]):
        diag.append("top5_overlap %.4f 黄标(仅诊断)" % float(t5))
    why = "; ".join(fails + reviews) if (fails or reviews) else "L1/L2 全过"
    if diag:
        why += "｜" + "，".join(diag)
    return (verdict == "PASS",
            "v2 %s：%s（max_abs=%.6f<=%.4f, high_margin_flips=%d, KL=%.6f<=%.6f, McNemar p=%.4g, "
            "Mann-Whitney p=%.4g, top1=%.4f 诊断）"
            % (verdict, why, mx, mx_lim, hm, float(num["kl"]), kl_lim,
               float(num["mcnemar_p"]), float(num["mannwhitney_p"]),
               float(t1) if _num(t1) else float("nan")))


CONTRACT_DECL = "not-applicable:cross-tree"
CONTRACT_FORBID = ("kl", "top1", "kl_max", "top1_min", "threshold")


def sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def resolve_gate_file(name, root=None):
    """Locate a file named in the contract block. Fail closed: no hit -> None."""
    st = root or STATE
    cands = []
    env = os.environ.get("STRATA_GATE_DIR")
    if env:
        cands.append(os.path.join(env, name))
    cands += [os.path.join(st, name),
              os.path.join(ROOT, "deploy", name),
              os.path.join(ROOT, "tools", name),
              os.path.join(os.path.dirname(os.path.abspath(ROOT)), "deploy", name)]
    if ON166:
        cands += ["/home/albus/strata166/deploy/" + name, "/home/albus/strata166/tools/" + name]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def contract_verdict(num, root=None):
    """D4 mode=contract: a *different question*, authorised as a boundary change.

    Basis (pinned by sha256, not by trust): albus/branch_recon/pipeline_r10/D4_FRAMEWORK.md
    -- leg A (max|dlogit| == 0) is structurally unreachable for any code change, and leg B
    (KL <= 0.0139) only ever measured "are these two binaries the same fast path", not
    "is the new code right".

    What this function refuses to do:
      * it never reads kl / top1 -- carrying either of them here is a FAIL, so a failing
        KL number cannot be laundered by switching modes;
      * it never accepts a threshold override (kl_max / top1_min / threshold) -- 0.0139
        and 99.0 stay exactly where they are, in the branch above, unread by this one;
      * it never trusts a declared verdict: G1/G2/G3 are recomputed by the pinned
        compensation gate at call time.
    """
    iss = []
    for k in CONTRACT_FORBID:
        if k in num:
            iss.append("contract 模式不接受 %s 字段 —— 那会把「换问题」变成「悄悄跳过 KL 门」" % k)
    c = num.get("contract")
    if not isinstance(c, dict):
        return False, "mode=contract 但缺 contract 块（没有判据，等于静默放行）"
    if c.get("kl_gate_applicability") != CONTRACT_DECL:
        return False, ("mode=contract 必须显式声明 kl_gate_applicability=%s（当前 %r）——"
                       "不声明就是静默跳过 KL 门" % (CONTRACT_DECL, c.get("kl_gate_applicability")))
    fw_name = c.get("framework") or "D4_FRAMEWORK.md"
    fw = resolve_gate_file(fw_name, root)
    if not fw:
        iss.append("找不到裁决依据 %r（无法复核边界变更的来源）" % fw_name)
    elif c.get("framework_sha256") != sha256_file(fw):
        iss.append("裁决依据 sha256 不符：声明 %s 实际 %s"
                   % (str(c.get("framework_sha256"))[:12], sha256_file(fw)[:12]))
    gp_name = c.get("gate") or "compensation_gate.py"
    gp = resolve_gate_file(gp_name, root)
    if not gp:
        iss.append("找不到补偿门实现 %r" % gp_name)
    elif c.get("gate_sha256") != sha256_file(gp):
        iss.append("补偿门实现 sha256 不符（实现被换过，判据不可复核）")
    else:
        r = None
        try:
            r = subprocess.run([sys.executable, gp, "--json-only"],
                               capture_output=True, text=True, timeout=1800)
        except (OSError, subprocess.SubprocessError) as e:
            iss.append("补偿门无法执行：%r" % e)
        if r is not None:
            j = None
            try:
                j = json.loads(r.stdout)
            except ValueError:
                iss.append("补偿门输出不是 JSON（rc=%d）：%s"
                           % (r.returncode, (r.stdout or r.stderr or "")[:120].replace("\n", " ")))
            if isinstance(j, dict):
                for g in ("G1", "G2", "G3"):
                    blk = j.get(g) or {}
                    if blk.get("verdict") != "PASS":
                        iss.append("%s=%s（%s）" % (g, blk.get("verdict"),
                                                   "；".join(blk.get("issues") or [])[:160]))
    ok = not iss
    detail = ("mode=contract（原 KL 门未适用：跨树 KL 对任何代码变更结构性不可达，"
              "依据 D4_FRAMEWORK.md §1 腿 A / §2 腿 B 只反映两条快路径不同；"
              "本模式改用 G1 provenance + S1 同模式自洽 + S2 任务级门槛 + S5 服务契约；"
              "阈值 0.0139/99.0 逐字未动、且本分支不读取）｜G1/G2/S1-S2/S5=%s%s"
              % ("全 PASS" if ok else "未全 PASS",
                 ("；" + "；".join(iss[:4])) if iss else ""))
    return ok, detail


def ci_run_ok(exe, runs_path=None, recipe_path=None):
    """D7: is this exe's build sha covered by a Downstream gate run or an exemption?"""
    import re
    def _state(fn):
        # W1097 D14: two ledgers existed (STATE=/home/albus/strata166/ci/state held stale copies that won
        # the lookup, while mirror_check synced /home/albus/strata166/deploy) -> D7 reported sha=None for a
        # brand-new exe that was in fact covered.  The mirrored deploy/ copy is the single authority now;
        # STATE stays for run-time artefacts (ab/, cfg/) only.
        for c in ("/home/albus/strata166/deploy/" + fn, os.path.join(ROOT, "deploy", fn),
                  os.path.join(STATE, fn)):
            if os.path.isfile(c):
                return c
        return os.path.join(STATE, fn)
    runs_path = runs_path or _state("CI_RUNS.tsv")
    recipe_path = recipe_path or _state("REBUILD_RECIPE.tsv")
    if not os.path.isfile(runs_path):
        return False, "deploy/CI_RUNS.tsv 不存在（无 CI 证据可核）"
    sha = None
    if os.path.isfile(recipe_path):
        for line in io.open(recipe_path, encoding="utf-8-sig", errors="replace"):
            f = line.rstrip("\n").split("\t")
            if f and f[0] == exe and len(f) > 3:
                m = re.search(r"([0-9a-f]{7,40})", f[3])
                if m:
                    sha = m.group(1)
                break
    # P1631: the table is written with a BOM (it is edited on Windows too).  Reading it as
    # plain utf-8 left the first data row prefixed with \ufeff, so a coverage row placed
    # there was invisible to this loop while `--verify` (which strips the BOM) saw it.
    for line in io.open(runs_path, encoding="utf-8-sig", errors="replace"):
        if not line.strip() or line.startswith("#"):
            continue
        f = line.rstrip("\n").split("\t")
        if len(f) < 4:
            continue
        key, ref, rid, status = f[0], f[1], f[2], f[3]
        hit = key == exe or (sha and (key == sha or
                (len(key) >= 7 and len(sha) >= 7 and (sha.startswith(key) or key.startswith(sha)))))
        if not hit:
            continue
        if status == "success":
            return True, "%s -> run %s success（%s）" % (key, rid, ref)
        if status == "exempt":
            return True, "%s -> 显式豁免（%s）" % (key, f[4][:60] if len(f) > 4 else "")
        return False, "%s -> status=%s 不是 success/exempt" % (key, status)
    return False, "CI_RUNS.tsv 没有 %s / sha=%s 的覆盖行" % (exe, sha)


def rocm_code(version):
    """W1168（机主定死）：镜像 tag 尾段 = ROCm 版本号去点，不是构建序号。
    ROCm 10.1.0 -> '101'；7.14.x -> '714'。构建序号式尾段（101->102->103 递增）是违规。
    """
    parts = (version or "").strip().split(".")
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    return parts[0] + parts[1]


def engine_prov_tool():
    """Where the sidecar writer/judge lives, on either side of the split evidence tree.

    The deploy host (166) carries a copy of ci/ next to the ledger and has no `tools/` tree,
    while the checkout has the writer but no ledger.  One function, used by both the verdict and
    its self-test: W1344 measured that when the self-test had its own copy of this path it passed
    on the checkout and failed 51/52 on 166 -- the self-test was testing the wrong layout.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    for t in (os.path.join(ROOT, "tools", "packaging", "engine_prov.py"),
              os.path.join(here, "engine_prov.py")):
        if os.path.isfile(t):
            return t
    return ""


def engine_prov_verdict(binary, based_on=None):
    """D9 (P1550): does this binary carry provenance the BUILD site wrote about itself?

    The question is deliberately not "does the report name a commit" -- a report naming a
    commit is a claim, and W1342 measured that the production engine's short sha is not a
    reachable commit at all while the image label named a different one.  So the fact has to
    come from the build: a sidecar next to the binary, whose md5 matches the bytes, whose
    status says the checkout could name its commit, and whose baseline == the one being
    deployed.  `--require-ancestry` additionally insists the build site checked that its
    HEAD and the baseline were on one line of history.
    """
    tool = engine_prov_tool()
    if not tool:
        return False, "找不到 engine_prov.py（找过 %s 与 %s；门缺失按不合格算，不按 N/A）" % (
            os.path.join(ROOT, "tools", "packaging"), os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isfile(binary):
        return False, "要装的二进制不存在：%s" % binary
    cmd = [sys.executable, tool, "--check", "--binary", binary, "--json", "--require-ancestry"]
    if based_on:
        cmd += ["--expect-sha", based_on]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.SubprocessError) as e:
        return False, "engine_prov 跑不起来：%r" % e
    try:
        r = json.loads(p.stdout)
    except ValueError:
        return False, ("engine_prov 没有给出 JSON（rc=%s）：%s"
                       % (p.returncode, ((p.stderr or "") + (p.stdout or "")).strip()[:140]))
    fl = r.get("fields") or {}
    if r.get("ok"):
        return True, ("%s  head=%s based_on=%s dirty=%s builder=%s"
                      % (os.path.basename(binary) + ".prov", fl.get("head_short"),
                         (fl.get("based_on") or "?")[:9], fl.get("dirty"), (fl.get("builder") or "?")[:28]))
    return False, "；".join((r.get("problems") or ["未知"])[:3])


def image_verdict(repo_tags, passed_image, label_std, bi_std):
    """D8 (P873): the image tag must equal /src/BUILD-IMAGE.json.image_tag_standard
    and the label strata.image.standard. Fail closed on any missing piece.

    repo_tags   -- list of tags the image carries (docker RepoTags), e.g. ["repo:tag"]
    passed_image-- the image ref being deployed (may include ":tag")
    label_std   -- label strata.image.standard (None if absent)
    bi_std      -- BUILD-IMAGE.json's image_tag_standard (None if absent/unreadable)
    """
    tag = passed_image.rsplit(":", 1)[-1] if passed_image else ""
    if not label_std:
        return False, "label strata.image.standard 缺失（P873：身份门四件套）"
    if not bi_std:
        return False, "BUILD-IMAGE.json.image_tag_standard 缺失或读不出（镜像里必须有 /src/BUILD-IMAGE.json）"
    if not tag:
        return False, "--image 没带 tag（无法与 image_tag_standard 对撞）"
    if repo_tags:
        rt = [t.rsplit(":", 1)[-1] for t in repo_tags]
        if tag not in rt:
            return False, "要装的 tag %s 不在镜像 RepoTags %s 里" % (tag, rt)
    if not (tag == bi_std == label_std):
        return False, "三方不一致：tag=%s｜json.image_tag_standard=%s｜label=%s（P873 反例）" % (tag, bi_std, label_std)
    return True, "tag == image_tag_standard == label = %s" % tag


def pin_block(pintoml):
    """The build_pin block of a PIN.toml: {alias, sha, tree}.  Empty dict if unreadable."""
    blocks, blk = [], None
    for line in (pintoml or "").splitlines():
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
            return {k: v for k, v in b.items() if k != "role"}
    return {}


def upstream_verdict(tag_u, label_u, json_u):
    """D8: the tag's u segment, the label and BUILD-IMAGE.json must name the same upstream release.

    W1324: three surfaces carry this claim and nothing compared them.  The image built on
    2026-12-08 said u0.2.29 in its tag, u0.2.29 in its JSON and u0.2.23 in its label -- the label
    was inherited from the r69 base because ci/build_image.sh never overwrote it.  Only a
    comparison can catch an inherited value, so the comparison is the gate.
    """
    label_u = label_u or ""
    json_u = json_u or ""
    if not tag_u:
        return False, "tag 里没有 u<上游> 段，无从对照（label=%s json=%s）" % (label_u or "缺失", json_u or "缺失")
    if label_u == tag_u and json_u == tag_u:
        return True, "tag == label == json == %s" % tag_u
    return False, ("tag 写 %s，label 写 %s，BUILD-IMAGE.json 写 %s —— 三者必须同一"
                   "（label 会被 docker commit 从 base 继承，build_image.sh W1324 起覆盖它）"
                   % (tag_u, label_u or "缺失", json_u or "缺失"))


def env_pin_verdict(env_list, pin):
    """D8: the image ENV triplet must equal PIN.toml's build_pin, field by field.

    W1319: until now docker commit inherited LLAMA_CPP_* from the base image, so an image could
    carry b13032 in its tag and b12830 in its ENV -- and nothing looked.  The ENV is the value a
    running container reports, so it is the one a person reads first.
    """
    if not pin:
        return False, "镜像内 PIN.toml 读不到 build_pin 块"
    want = {"LLAMA_CPP_BUILD": pin.get("alias", ""),
            "LLAMA_CPP_SHA": pin.get("sha", ""),
            "LLAMA_CPP_TREE": pin.get("tree", "")}
    bad = [(k, v) for k, v in want.items() if not v]
    if bad:
        return False, "PIN.toml 的 build_pin 缺字段: %s" % ", ".join(k for k, _ in bad)
    got = {}
    for e in (env_list or []):
        if "=" in e:
            k, v = e.split("=", 1)
            got[k] = v
    diff = ["%s 镜像=%s 册=%s" % (k, got.get(k, "(无)")[:16], v[:16])
            for k, v in want.items() if got.get(k) != v]
    if diff:
        return False, "ENV 与 PIN.toml 不符：" + "；".join(diff)
    return True, "ENV 三字段 == PIN.toml（%s / %s / %s）" % (
        want["LLAMA_CPP_BUILD"], want["LLAMA_CPP_SHA"][:12], want["LLAMA_CPP_TREE"][:12])


def _argv_part(x):
    if isinstance(x, list):
        return [str(i) for i in x]
    if x is None:
        return []
    try:
        v = json.loads(x or "[]")
    except (ValueError, TypeError):
        return None
    if v is None:
        return []
    return [str(i) for i in v] if isinstance(v, list) else None


def cmd_serves(cmd_json, ep_json=None):
    """D8: what a bare `docker run <img>` actually execs must start the server, not sleep.

    Every image built before W1319 inherited the build container's CMD -- `bash -c "sleep 3600"`.
    Such an image runs, stays up, passes `docker ps`, and serves nothing; the failure then looks
    like a broken engine at deploy time instead of a broken image at build time.

    W1319, ten minutes after writing the Cmd-only version: CMD is half the argv.  The build
    container was created with `--entrypoint bash`, commit inherits it, so the first candidate
    image shipped ENTRYPOINT=["bash"] + CMD=["bash","-lc","...serve/server.py..."] and every
    start ran `bash bash -lc ...` -> "cannot execute binary file", a restart loop, production
    down for seven minutes.  A check that reads one half of an argv is a check that can pass on
    a container that cannot start.
    """
    cmd = _argv_part(cmd_json)
    ep = _argv_part(ep_json) if ep_json is not None else []
    if cmd is None:
        return False, "Cmd 不可解析"
    if ep is None:
        return False, "Entrypoint 不可解析"
    argv = ep + cmd
    if not argv:
        return False, "ENTRYPOINT 与 CMD 都是空，裸跑什么都不做"
    joined = " ".join(argv)
    # Positional, not substring: `bash bash -lc "...serve/server.py..."` CONTAINS the string and
    # starts nothing.  The script has to be the argument of the first -c/-lc, in the argv that
    # docker will actually exec.
    SH = ("bash", "sh", "/bin/bash", "/bin/sh", "/usr/bin/bash", "/usr/bin/sh")
    if len(argv) >= 3 and argv[0] in SH and argv[1] in ("-c", "-lc", "-cl") \
            and "serve/server.py" in argv[2]:
        return True, "argv 启动服务（%s …）" % " ".join(argv[:2])[:40]
    if argv[0] in ("python3", "python") and any("serve/server.py" in a for a in argv):
        return True, "argv 直接起服务（exec form）"
    if "sleep" in joined:
        return False, ("argv 仍是构建产物（%s）—— 裸跑这个镜像会起来了但什么都不做"
                       % joined[:70])
    return False, ("argv 起不了服务：ENTRYPOINT=%s CMD=%s（脚本必须是第一个 -c/-lc 的参数）"
                   % (ep or "[]", cmd or "[]"))


def check_d8(image, add, add_na):
    """D8 镜像身份（W1167 P873 / P1323）：tag == /src/BUILD-IMAGE.json.image_tag_standard
    == label strata.image.standard，且 tag 尾段 == 镜像内 /opt/rocm/.info/version 的版本码。

    P1323：这段逻辑从 main() 里抽出来，是为了让装机脚本能在**动容器之前**单独跑一遍
    （`--only-image`），而不是只在引擎件装机时顺带检——那个路径永远不带 --image，
    于是 D8 恒 N/A，等于门画着但没接线。
    """
    q = shlex.quote(image)
    rc1, labs = live("docker inspect %s --format '{{json .Config.Labels}}'" % q)
    rc2, tags = live("docker inspect %s --format '{{json .RepoTags}}'" % q)
    rc3, bi = live("docker run --rm --entrypoint cat %s /src/BUILD-IMAGE.json" % q)
    rc4, rocmv = live("docker run --rm --entrypoint cat %s /opt/rocm/.info/version" % q)
    # W1318: the pin segment of the tag is the ONLY place the ggml tree is recorded -- the image
    # does not carry it (ci/lcpp_picks/PIN.toml says so in as many words).  So compare the tag to
    # the PIN.toml the image *does* carry: tag and hand-written label can both be wrong together,
    # the file inside the image cannot follow a flag.
    rc5, pintoml = live("docker run --rm --entrypoint cat %s /src/ci/lcpp_picks/PIN.toml" % q)
    # W1319: the two surfaces docker commit inherits silently -- ENV (the pin the container
    # reports) and CMD (what a bare run does).  Both were wrong in every image built so far.
    rc6, envjson = live("docker inspect %s --format '{{json .Config.Env}}'" % q)
    rc7, cmdjson = live("docker inspect %s --format '{{json .Config.Cmd}}'" % q)
    rc8, epjson = live("docker inspect %s --format '{{json .Config.Entrypoint}}'" % q)

    def _json(s):
        s = (s or "").strip()
        try:
            return json.loads(s)
        except ValueError:
            return None

    labels = _json(labs) or {}
    repo_tags = _json(tags) or []
    bi_obj = _json(bi) or {}
    if rc1 or rc2 or rc3:
        add(False, "D8 镜像身份", "docker inspect/run 失败 rc=%s/%s/%s（%s）" %
            (rc1, rc2, rc3, (labs + tags + bi)[:70]))
        return
    vok, vdet = image_verdict(repo_tags, image,
                              labels.get("strata.image.standard"),
                              bi_obj.get("image_tag_standard"))
    # W1168（机主钉死 2026-11-22）：tag 尾段 = ROCm 版本码（10.1 -> 101）。
    # 这是把「-102/-103 当构建序号」那类命名违规变成机器可拦的判据。
    code = rocm_code(rocmv) if rc4 == 0 else None
    mtail = re.search(r"-(\d+)$", image.rsplit(":", 1)[-1] if image else "")
    if rc4 != 0 or code is None:
        add(False, "D8 镜像身份", vdet + "；ROCm 码无法判：镜像 /opt/rocm/.info/version 读不到（rc=%s）" % rc4)
    elif mtail is None:
        add(False, "D8 镜像身份", vdet + "；tag 无数字尾段，ROCm 码无从表达（%s）" % image)
    elif mtail.group(1) != code:
        add(False, "D8 镜像身份", vdet + "；ROCm 码不符：tag 尾段 %s ≠ 镜像 ROCm %s（应写 %s）" %
            (mtail.group(1), rocmv.strip(), code))
    elif True:
        # r50 的 tag 第二段：mi50-u<上游>-<sha8>-<pin>-<rocm码>，pin 是倒数第二段。
        seg = image.rsplit(":", 1)[-1].split("-") if image else []
        tag_pin = seg[-2] if len(seg) >= 2 else ""
        declared = ""
        if rc5 == 0:
            f = False
            for line in (pintoml or "").splitlines():
                if line.strip().startswith('role = "build_pin"'):
                    f = True
                elif f and line.strip().startswith("alias ="):
                    declared = line.split("=", 1)[1].strip().strip('"')
                    break
        if not declared:
            add(False, "D8 镜像身份", vdet + "；tag 的 pin 段无从判：镜像内 /src/ci/lcpp_picks/PIN.toml "
                                          "读不到 build_pin（rc=%s）" % rc5)
        elif tag_pin != declared:
            add(False, "D8 镜像身份", vdet + "；tag pin 不符：tag 写 %s，镜像内 PIN.toml 声明 %s "
                                          "（镜像不带 ggml，tag 是它唯一的记录 —— 写错就无从追）"
                % (tag_pin, declared))
        else:
            add(vok, "D8 镜像身份", vdet + "；ROCm 码 %s == 镜像 %s；pin %s == 镜像内 PIN.toml"
                % (mtail.group(1), rocmv.strip(), tag_pin))
            # W1324: the tag's u segment (mi50-u<上游>-...) is the fourth claim about content, and
            # it was the one nothing read.  The image in production on 2026-12-08 said u0.2.29 in
            # its tag, u0.2.29 in BUILD-IMAGE.json, and u0.2.23 in label strata.upstream.base --
            # inherited from the r69 base because build_image.sh never overwrote that label.  A
            # label nobody compares is decoration; compare it to the two surfaces that carry it.
            tag_up = seg[1] if len(seg) >= 3 else ""
            ok_u, det_u = upstream_verdict(tag_up, labels.get("strata.upstream.base"),
                                           bi_obj.get("upstream_base"))
            add(ok_u, "D8 上游基线", det_u)
            ok_e, det_e = env_pin_verdict(_json(envjson) if rc6 == 0 else None, pin_block(pintoml))
            add(ok_e, "D8 pin 声明面", det_e)
            ok_c, det_c = cmd_serves(_json(cmdjson) if rc7 == 0 else None,
                                     _json(epjson) if rc8 == 0 else None)
            add(ok_c, "D8 镜像自解释", det_c)


def self_test():
    good = {"mode": "anchor", "build_floor_bitident": True,
            "anchor": [{"length": n, "kl_cand": 0.1, "kl_anchor": 0.2} for n in
                       ("1K", "8K", "16K", "20K")], "task_gate": "4/4"}
    cases = [
        ("正常锚门", good, True),
        ("某长度反超锚", dict(good, anchor=[dict(x) for x in good["anchor"]]) , False),
        ("只有三点", dict(good, anchor=good["anchor"][:3]), False),
        ("build floor 不逐位", dict(good, build_floor_bitident=False), False),
        ("缺 mode", {}, False),
    ]
    cases[1][1]["anchor"][2]["kl_cand"] = 0.9
    # D3 direction: W1043 caught both of these by running the real gate.
    cases += [
        ("D3b 显著变快", lambda: latency_target_ok(-2.72, 1.34), True),
        ("D3b 显著变慢", lambda: latency_target_ok(+2.72, 1.34), False),
        ("D3b 带内等价(略快)", lambda: latency_target_ok(-0.50, 1.34), True),
        ("D3b 带内等价(略慢)", lambda: latency_target_ok(+0.50, 1.34), True),
        ("D3b 超带变慢", lambda: latency_target_ok(+1.50, 1.34), False),
        ("D3c 大幅变快", lambda: guard_ok(-1.72, 0.36), True),
        ("D3c 变慢超带宽", lambda: guard_ok(+1.72, 0.36), False),
        ("D3c 变慢在带内", lambda: guard_ok(+0.10, 0.36), True),
    ]
    # W1048 D7: coverage table lookups, including the fail-closed path.
    import tempfile
    tmp = tempfile.NamedTemporaryFile("w", suffix=".tsv", delete=False, encoding="utf-8")
    tmp.write("key\tref\trun\tstatus\tnote\n")
    tmp.write("strata-x\tci/retro/x\t111\tsuccess\tok\n")
    tmp.write("deadbeef9999\t(exempt)\t-\texempt\twhy\n")
    tmp.close()
    cases += [
        ("D7 sha 命中 success", lambda: ci_run_ok("strata-x", runs_path=tmp.name,
          recipe_path=None)[0], True),
        ("D7 无覆盖行拒绝", lambda: ci_run_ok("strata-nope", runs_path=tmp.name,
          recipe_path=None)[0], False),
        ("D7 表缺失拒绝", lambda: ci_run_ok("strata-x", runs_path=tmp.name + ".absent",
          recipe_path=None)[0], False),
    ]
    # W1075 spec§四-4: register 缺表必须走空名单 REFUSE 而不是 traceback。
    def _reg_guard():
        old = os.environ.get("STRATA_REGISTER")
        os.environ["STRATA_REGISTER"] = "/nonexistent/PARAM_REGISTER.tsv"
        try:
            return reg_allowed("P000") == (set(), set(), [])
        finally:
            if old is None:
                os.environ.pop("STRATA_REGISTER", None)
            else:
                os.environ["STRATA_REGISTER"] = old
    cases += [("D5 缺表守卫空名单", _reg_guard, True)]

    # D4 mode=contract: 9 positives/negatives + 2 boundary probes that prove the ORIGINAL
    # kl branch still cuts at 0.0139 exactly (a shifted threshold would flip these two).
    import tempfile as _tf
    cd_ = _tf.mkdtemp(prefix="contract_")
    _fw = os.path.join(cd_, "D4_FRAMEWORK.md")
    io.open(_fw, "w", encoding="utf-8").write("# framework\nleg A unreachable\n")
    _gate = os.path.join(cd_, "compensation_gate.py")
    io.open(_gate, "w", encoding="utf-8").write(
        "import json,os\n"
        "v=os.environ.get('CG_FAKE','PASS')\n"
        "print(json.dumps({g:{'verdict':v,'issues':([] if v=='PASS' else ['forced'])}"
        " for g in ('G1','G2','G3')}))\n")
    _fwsha, _gsha = sha256_file(_fw), sha256_file(_gate)

    def _blk(**kw):
        b = {"framework": "D4_FRAMEWORK.md", "framework_sha256": _fwsha,
             "kl_gate_applicability": CONTRACT_DECL, "gate": "compensation_gate.py",
             "gate_sha256": _gsha}
        b.update(kw)
        return {"mode": "contract", "contract": b}

    def _cv(num, fake="PASS"):
        old = os.environ.get("CG_FAKE")
        os.environ["CG_FAKE"] = fake
        try:
            return contract_verdict(num, root=cd_)[0]
        finally:
            if old is None:
                os.environ.pop("CG_FAKE", None)
            else:
                os.environ["CG_FAKE"] = old

    cases += [
        ("D4c 正常 -> PASS", lambda: _cv(_blk()), True),
        ("D4c 夹带 kl -> FAIL", lambda: _cv(dict(_blk(), kl=0.299)), False),
        ("D4c 夹带 top1 -> FAIL", lambda: _cv(dict(_blk(), top1=100.0)), False),
        ("D4c 覆盖阈值 -> FAIL", lambda: _cv(dict(_blk(), kl_max=0.5)), False),
        ("D4c 未声明不适用 -> FAIL", lambda: _cv(_blk(kl_gate_applicability="applicable")), False),
        ("D4c 缺 contract 块 -> FAIL", lambda: _cv({"mode": "contract"}), False),
        ("D4c 依据 sha 不符 -> FAIL", lambda: _cv(_blk(framework_sha256="0" * 64)), False),
        ("D4c 实现 sha 不符 -> FAIL", lambda: _cv(_blk(gate_sha256="0" * 64)), False),
        ("D4c 补偿门 REFUSE -> FAIL", lambda: _cv(_blk(), fake="REFUSE"), False),
        ("D4d bitident 裸声明 -> FAIL", lambda: numeric_verdict({"mode": "bitident"})[0], False),
        ("D4d bitident 齐全 -> PASS", lambda: numeric_verdict(
            {"mode": "bitident", "points": 20, "max_dlogit": 0, "build_floor_bitident": True})[0], True),
        ("D4d bitident 差非零 -> FAIL", lambda: numeric_verdict(
            {"mode": "bitident", "points": 20, "max_dlogit": 5.98, "build_floor_bitident": True})[0], False),
        ("D4d bitident 点太少 -> FAIL", lambda: numeric_verdict(
            {"mode": "bitident", "points": 3, "max_dlogit": 0, "build_floor_bitident": True})[0], False),
        ("D4d bitident 无地板 -> FAIL", lambda: numeric_verdict(
            {"mode": "bitident", "points": 20, "max_dlogit": 0, "build_floor_bitident": False})[0], False),
        # W1487: D4 gate v2 (mode=stat) -- top-1 is a diagnostic, never a reject condition.
        ("D4s v2 全过且 top-1=0.9618 只黄标 -> PASS", lambda: numeric_verdict(
            {"mode": "stat", "positions": 4995, "max_abs_logit_diff": 0.012, "high_margin_flips": 0, "kl": 0.006, "baseline_kl": 0.0, "mcnemar_p": 0.4, "mannwhitney_p": 0.3, "top1_agreement": 0.9618, "top5_overlap": 0.95})[0], True),
        ("D4s v2 max_abs 0.06 > 0.05 -> REJECT", lambda: numeric_verdict(
            dict({"mode": "stat", "positions": 4995, "max_abs_logit_diff": 0.012, "high_margin_flips": 0, "kl": 0.006, "baseline_kl": 0.0, "mcnemar_p": 0.4, "mannwhitney_p": 0.3, "top1_agreement": 0.9618, "top5_overlap": 0.95}, max_abs_logit_diff=0.06))[0], False),
        ("D4s v2 高 margin 翻转 1 -> REJECT", lambda: numeric_verdict(
            dict({"mode": "stat", "positions": 4995, "max_abs_logit_diff": 0.012, "high_margin_flips": 0, "kl": 0.006, "baseline_kl": 0.0, "mcnemar_p": 0.4, "mannwhitney_p": 0.3, "top1_agreement": 0.9618, "top5_overlap": 0.95}, high_margin_flips=1))[0], False),
        ("D4s v2 KL 0.02 > 0.01 -> REVIEW（拒放行）", lambda: numeric_verdict(
            dict({"mode": "stat", "positions": 4995, "max_abs_logit_diff": 0.012, "high_margin_flips": 0, "kl": 0.006, "baseline_kl": 0.0, "mcnemar_p": 0.4, "mannwhitney_p": 0.3, "top1_agreement": 0.9618, "top5_overlap": 0.95}, kl=0.02))[0], False),
        ("D4s v2 KL 0.02 <= 1.5*baseline_kl=0.03 -> PASS", lambda: numeric_verdict(
            dict({"mode": "stat", "positions": 4995, "max_abs_logit_diff": 0.012, "high_margin_flips": 0, "kl": 0.006, "baseline_kl": 0.0, "mcnemar_p": 0.4, "mannwhitney_p": 0.3, "top1_agreement": 0.9618, "top5_overlap": 0.95}, kl=0.02, baseline_kl=0.02))[0], True),
        ("D4s v2 McNemar p=0.001 -> REVIEW", lambda: numeric_verdict(
            dict({"mode": "stat", "positions": 4995, "max_abs_logit_diff": 0.012, "high_margin_flips": 0, "kl": 0.006, "baseline_kl": 0.0, "mcnemar_p": 0.4, "mannwhitney_p": 0.3, "top1_agreement": 0.9618, "top5_overlap": 0.95}, mcnemar_p=0.001))[0], False),
        ("D4s v2 Mann-Whitney p=0.001 -> REVIEW", lambda: numeric_verdict(
            dict({"mode": "stat", "positions": 4995, "max_abs_logit_diff": 0.012, "high_margin_flips": 0, "kl": 0.006, "baseline_kl": 0.0, "mcnemar_p": 0.4, "mannwhitney_p": 0.3, "top1_agreement": 0.9618, "top5_overlap": 0.95}, mannwhitney_p=0.001))[0], False),
        ("D4s v2 缺 max_abs（证据不全）-> 拒放行", lambda: numeric_verdict(
            {k: v for k, v in ({"mode": "stat", "positions": 4995, "max_abs_logit_diff": 0.012, "high_margin_flips": 0, "kl": 0.006, "baseline_kl": 0.0, "mcnemar_p": 0.4, "mannwhitney_p": 0.3, "top1_agreement": 0.9618, "top5_overlap": 0.95}).items() if k != "max_abs_logit_diff"})[0], False),
        ("D4s 旧 mode=kl top-1=99 不再放行", lambda: numeric_verdict(
            {"mode": "kl", "kl": 0.0139, "top1": 99.0})[0], False),
        ("D4s 旧 mode=kl top-1=100 也不放行", lambda: numeric_verdict(
            {"mode": "kl", "kl": 0.0, "top1": 100.0})[0], False),
    ]
    # W1167 P873 D8: image identity (pure verdict; docker I/O lives in main).
    cases += [
        ("D8 三方一致", lambda: image_verdict(["img:std-103"], "img:std-103", "std-103", "std-103")[0], True),
        ("D8 tag 与 json 不符", lambda: image_verdict(["img:std-103"], "img:std-103", "std-103", "std-102")[0], False),
        # W1324: the u segment, read from three surfaces.  The positive is the honest image; the
        # negative is the exact image this round found in production (label said u0.2.23).
        ("D8 上游基线三方一致", lambda: upstream_verdict("u0.2.29", "u0.2.29", "u0.2.29")[0], True),
        ("D8 label 从 base 继承（u0.2.23）", lambda: upstream_verdict("u0.2.29", "u0.2.23", "u0.2.29")[0], False),
        ("D8 json 与 tag 不符", lambda: upstream_verdict("u0.2.29", "u0.2.29", "u0.2.28")[0], False),
        ("D8 label 缺失", lambda: upstream_verdict("u0.2.29", None, "u0.2.29")[0], False),
        # W1319: ENV and CMD are inherited by docker commit and were wrong in every image built
        # before this round, so both get a positive and a negative of their own.
        ("D8 ENV 三字段一致", lambda: env_pin_verdict(
            ["LLAMA_CPP_BUILD=b13032", "LLAMA_CPP_SHA=" + "a" * 40, "LLAMA_CPP_TREE=" + "b" * 40],
            {"alias": "b13032", "sha": "a" * 40, "tree": "b" * 40})[0], True),
        ("D8 ENV 抄了 base（tag 说 b13032、ENV 说 b12830）", lambda: env_pin_verdict(
            ["LLAMA_CPP_BUILD=b12830", "LLAMA_CPP_SHA=" + "a" * 40, "LLAMA_CPP_TREE=" + "b" * 40],
            {"alias": "b13032", "sha": "a" * 40, "tree": "b" * 40})[0], False),
        ("D8 CMD 起服务", lambda: cmd_serves('["bash","-lc","cd /src/terminal && exec python3 serve/server.py --port 8090"]')[0], True),
        ("D8 CMD 仍是 sleep 3600", lambda: cmd_serves('["-c","sleep 3600"]')[0], False),
        # the real failure of W1319: a good Cmd behind an inherited Entrypoint is a broken argv
        ("D8 ENTRYPOINT=bash 拼在 Cmd 前面", lambda: cmd_serves(
            '["bash","-lc","exec python3 serve/server.py --port 8090"]', '["bash"]')[0], False),
        # the parsed form is what check_d8 actually hands over; testing only the string form let a
        # TypeError through to production once (W1319).
        ("D8 CMD 传入已解析列表", lambda: cmd_serves(["bash", "-lc", "exec python3 serve/server.py"])[0], True),
        ("D8 label 缺失", lambda: image_verdict(["img:std-103"], "img:std-103", None, "std-103")[0], False),
        ("D8 json 缺失", lambda: image_verdict(["img:std-103"], "img:std-103", "std-103", None)[0], False),
        ("D8 tag 不在 RepoTags", lambda: image_verdict(["img:std-103"], "img:std-104", "std-104", "std-104")[0], False),
        ("D8 label 与 tag 不符", lambda: image_verdict(["img:std-103"], "img:std-103", "std-102", "std-103")[0], False),
        # W1168（机主：101 = ROCm 版本号）：尾段必须是 ROCm 码，不是构建序号
        ("R 10.1.0 -> 101", lambda: rocm_code("10.1.0"), "101"),
        ("R 10.2.0 -> 102", lambda: rocm_code("10.2.0"), "102"),
        ("R 7.14.3 -> 714", lambda: rocm_code("7.14.3"), "714"),
        ("R 垃圾输入 -> None", lambda: rocm_code("abc"), None),
    ]
    # D9 engine provenance (P1550).  The sidecar's own 25 cases live in engine_prov --self-test;
    # what is tested here is the wiring: does D9 read that verdict, and does "absent" or
    # "the build could not name its commit" actually stop an install.
    def _d9(kind):
        import tempfile
        d = tempfile.mkdtemp()
        b = os.path.join(d, "strata-0.1.78-t")
        with open(b, "wb") as f:
            f.write(b"\x7fELF" + b"q" * 2000)
        tool = engine_prov_tool()
        if not tool:
            return False
        if kind == "absent":
            return engine_prov_verdict(b)[0]
        if kind == "nogit":
            subprocess.run([sys.executable, tool, "--write", "--binary", b,
                            "--based-on", "a" * 40, "--src", d], capture_output=True, text=True)
            return engine_prov_verdict(b, "a" * 40)[0]
        repo = os.path.join(d, "repo")
        os.makedirs(repo)
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        subprocess.run(["git", "init", "-q", repo], capture_output=True, env=env)
        subprocess.run(["git", "-C", repo, "commit", "-q", "--allow-empty", "-m", "m"],
                       capture_output=True, env=env)
        sha = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                             capture_output=True, text=True, env=env).stdout.strip()
        subprocess.run([sys.executable, tool, "--write", "--binary", b, "--based-on", sha,
                        "--src", repo], capture_output=True, text=True)
        if kind == "ok":
            return engine_prov_verdict(b, sha)[0]
        return engine_prov_verdict(b, "b" * 40)[0]     # built from another baseline
    cases += [
        ("D9 sidecar 齐全", lambda: _d9("ok"), True),
        ("D9 无 sidecar 拒绝", lambda: _d9("absent"), False),
        ("D9 构建说不出 commit 拒绝", lambda: _d9("nogit"), False),
        ("D9 based_on 与部署基线不符拒绝", lambda: _d9("other"), False),
    ]
    bad = 0
    for name, obj, want in cases:
        got = numeric_verdict(obj)[0] if isinstance(obj, dict) else obj()
        ok = got == want
        bad += 0 if ok else 1
        print("  %-22s %-4s (verdict=%s)" % (name, "PASS" if ok else "FAIL", got))
    print("DEPLOY_GATE_SELF_TEST: %d/%d" % (len(cases) - bad, len(cases)))
    return 1 if bad else 0


def reg_allowed(ids):
    """本轮改判/新增的 register 行 -> 允许出现在 config 增量里的 CLI flag 与 ENV 名。"""
    if not ids:
        return set(), set(), []
    want = [x.strip() for x in ids.split(",") if x.strip()]
    env = os.environ.get("STRATA_REGISTER")
    if env is not None:
        cands = (env,)  # 显式覆盖只认它自己：指向坏路径就当缺表，不静默回落（fail-closed）
    else:
        cands = (os.path.join(ROOT, "deploy", "params", "PARAM_REGISTER.tsv"),
                 "/home/albus/strata166/deploy/params/PARAM_REGISTER.tsv")
    path = next((c for c in cands if c and os.path.isfile(c)), None)
    if path is None:
        return set(), set(), []  # 缺表 -> 空名单：D5 对任何增量 REFUSE，不 traceback
    t = io.open(path, encoding="utf-8-sig").read().splitlines()
    hdr = t[0].split("\t")
    flags, envs, hit = set(), set(), []
    for ln in t[1:]:
        f = ln.split("\t")
        if len(f) != len(hdr) or f[0] not in want:
            continue
        hit.append(f[0])
        if f[5] != "ADOPTED":
            continue
        if f[1] == "CLI":
            flags.add(f[2])
        elif f[1] == "ENV":
            envs.add(f[2])
    return flags, envs, hit


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", help="引擎件名（strata-0.1.x）；--only-image 时可省")
    ap.add_argument("--ab")
    ap.add_argument("--report")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--path", help="要装的那份二进制（未安装时用它查身份 D1、溯源 D9）")
    ap.add_argument("--based-on", help="本次部署的 built_from（CANDIDATE_POINTER 的 built_from）；"
                    "D9 要求 <path>.prov 的 based_on 与它相等")
    ap.add_argument("--cfg-base", help="上一份（在产）config")
    ap.add_argument("--cfg-new", help="要推上去的 config")
    ap.add_argument("--reg-ids", help="本轮改判/新增的 register 行 ID，逗号分隔（D5 的增量账）")
    ap.add_argument("--image", help="要装的镜像 ref（含 tag，如 strata-gfx906:mi50-u0.2.17-…-101，尾段 101=ROCm 10.1）；给它就检 D8 镜像身份")
    # P1323: 镜像装机（换 container，不动 /data/bin）走单独一条入口，只判 D8。
    # 以前唯一带 --image 的调用点在 deploy.sh 里，而 deploy.sh 装的是引擎件、
    # 从不带 --image ⇒ D8 在生产路径上恒 N/A，门等于没接。
    ap.add_argument("--only-image", action="store_true",
                    help="只检 D8 镜像身份（镜像装机前的硬门）；D1–D7 不计算，--exe 可省")
    a = ap.parse_args()
    ok, rows = True, []

    def add(pass_, tag, detail):
        nonlocal ok
        ok = ok and pass_
        rows.append(("PASS" if pass_ else "REFUSE", tag, detail))

    def add_na(tag, detail):
        rows.append(("N/A", tag, detail))

    if a.only_image:
        if not a.image:
            ap.error("--only-image 需要 --image <ref>（要判的就是这个镜像）")
        check_d8(a.image, add, add_na)
        print("%-8s %-12s %s" % ("判定", "判据", "证据"))
        for st, tag, d in rows:
            print("%-8s %-12s %s" % (st, tag, d))
        print("\nDEPLOY_GATE: %s" % ("PASS — D8 镜像身份有证据，可以换容器" if ok
                                    else "REFUSE — 镜像身份不合格，不许换容器"))
        return 0 if ok else 1

    if not a.exe:
        ap.error("--exe 是必填（只有 --only-image 时才可以省）")

    # D1 identity
    ex = a.path if (a.path and os.path.isfile(a.path)) else local_bin(a.exe)
    if ex:
        add(True, "D1 身份", "%s  md5=%s  %d B" % (a.exe, md5(ex), os.path.getsize(ex)))
    elif a.live:
        rc, out = live("docker exec strata166-407 sh -lc 'md5sum /data/bin/%s; stat -c%%s /data/bin/%s'" % (a.exe, a.exe))
        add(rc == 0 and len(out.split()) >= 2, "D1 身份", out.replace("\n", " ")[:90] or "166 上找不到")
    else:
        add(False, "D1 身份", "本机与 166 都没有 %s（不给 --live 就无法确认）" % a.exe)

    # D2 rollback artifact
    n = -1
    if os.path.isdir(BIN):
        try:
            n = len([x for x in os.listdir(BIN) if x.startswith("strata-0.1")])
        except OSError:
            n = 0
        add(n >= 2, "D2 回滚件", "%s 共 %d 个引擎二进制品（>=2 才能回滚）" % (BIN, n))
    elif a.live:
        rc, out = live("ls -1 %s | grep -c 'strata-0.1'" % BIN)
        n = int(out) if out.strip().isdigit() else 0
        add(n >= 2, "D2 回滚件", "166 上共 %d 个引擎二进制品（>=2 才能回滚）" % n)
    else:
        add(False, "D2 回滚件", "本机没有 %s 且未加 --live，无法确认可回滚" % BIN)

    # D3 performance
    ab = None
    if a.ab and os.path.isfile(a.ab):
        ab = json.load(io.open(a.ab, encoding="utf-8"))
        t, b, c = ab.get("target", "?"), ab.get("baseline", {}), ab.get("candidate", {})
        ns = [b.get("n", 0), c.get("n", 0)]
        cv = max(b.get("cv_pct", 0), c.get("cv_pct", 0))
        band = 2 * cv
        delta = (c.get("mean", 0) / b.get("mean", 1) - 1) * 100 if b.get("mean") else 0
        if ab.get("target_kind") == "capacity":
            cap = ab.get("capacity", {})
            bs, cs = cap.get("base_slots"), cap.get("cand_slots")
            add(isinstance(bs, int) and isinstance(cs, int) and bs > 0, "D3a 样本量",
                "%s n_base=%s n_cand=%s；目标量是整数计数（槽），不靠采样" % (t, ns[0], ns[1]))
            add(bool(cap.get("base_line") and cap.get("cand_line")), "D3b 目标",
                "槽 %s -> %s (%+.1f%%)｜证据行：%s" % (bs, cs, 100.0 * (cs - bs) / bs if bs else 0,
                                                     (cap.get("cand_line") or "")[:70]))
            add(isinstance(bs, int) and isinstance(cs, int) and cs > bs, "D3b2 目标方向",
                "容量型必须严格变大（%s > %s）" % (cs, bs))
        else:
            add(min(ns) >= 3, "D3a 样本量", "%s n_base=%s n_cand=%s（每点至少 3）" % (t, ns[0], ns[1]))
            # 没有样本就没有「收益方向」可言。旧写法在 n=0 时 Δ=+0.00% 落进 -2×CV=0.00% 的带内，
            # 打印 PASS —— 那是把「没测」显示成「达标」（SKIP 伪装 PASS）。
            add(min(ns) >= 3 and latency_target_ok(delta, band), "D3b 目标",
                "%s Δ=%+.2f%% vs -2×CV=%.2f%%（要显著变快；n<3 时不判）" % (t, delta, band))
        for g in ab.get("guard", []):
            gd = (g["mean_cand"] / g["mean_base"] - 1) * 100 if g.get("mean_base") else 0
            gb = 2 * g.get("cv_pct", 0)
            _gok = guard_ok(gd, gb)
            # r15: a written, one-time, TTL-bounded waiver may release THIS measurement.
            # It never edits the rule: the row keeps the original percentage and the word
            # REFUSE, and names the waiver, its basis, its TTL and its removal condition.
            _w = None if _gok else waiver_for("D3c", g.get("name", ""), gd, gb)
            if _gok:
                add(True, "D3c 不劣化",
                    "%s Δ=%+.2f%% vs 带宽 %.2f%%（变快不限，变慢不许超；n=%s）" % (g["name"], gd, gb, g.get("n")))
            elif _w:
                add(True, "D3c 一次性豁免",
                    "%s 原值 Δ=%+.2f%% vs 带宽 %.2f%% = REFUSE（原判据未改，阈值/方向未动）；"
                    "经一次性豁免 %s：%s；授予 %s @ %s；TTL %s；回看 %s；解除条件：%s"
                    % (g["name"], gd, gb, _w["id"], _w["basis"], _w["granted_by"],
                       _w["granted_at"], _w["ttl_until"], _w["reviewer"], _w["removed_when"]))
            else:
                add(False, "D3c 不劣化",
                    "%s Δ=%+.2f%% vs 带宽 %.2f%%（变快不限，变慢不许超；n=%s）" % (g["name"], gd, gb, g.get("n")))
    else:
        add(False, "D3 性能", "没有 A/B 证据文件（--ab），无从判断" )

    # D4 numeric (W1043: bitident / kl / anchor -- see numeric_verdict)
    num = (ab or {}).get("numeric", {})
    nok, ndetail = numeric_verdict(num)
    add(nok, "D4 数值", ndetail)

    # D5 config face (delta form: new = base ⊕ what this round's register rows declare)
    if a.cfg_new:
        try:
            ob = json.load(io.open(a.cfg_base, encoding="utf-8-sig")) if a.cfg_base else {}
            nw = json.load(io.open(a.cfg_new, encoding="utf-8-sig"))
        except (OSError, ValueError) as e:
            add(False, "D5 配置面", "读不了 config：%r" % e)
        else:
            flags, envs, ids = reg_allowed(a.reg_ids)
            diffs, notes = [], []
            if not a.cfg_base:
                diffs.append("没给 --cfg-base（无法证明只有声明的增量）")
            if nw.get("exe") != ob.get("exe"):
                notes.append("exe %s -> %s（制品指针，不属参数面）" % (ob.get("exe"), nw.get("exe")))
            for k in sorted(set(ob) | set(nw)):
                if k in ("exe", "args", "env"):
                    continue
                if ob.get(k) != nw.get(k):
                    diffs.append("顶层 %s 变了" % k)
            oa, na = ob.get("args") or [], nw.get("args") or []
            gone = [x for x in oa if x not in na]
            new = [x for x in na if x not in oa]
            for x in gone:
                diffs.append("args 少了 %s" % x)
            for x in new:
                (notes if x in flags else diffs).append(
                    "args +%s（%s）" % (x, "来自 " + ",".join(ids) if x in flags else "本轮 register 没声明"))
            oe, ne = ob.get("env") or {}, nw.get("env") or {}
            for k in sorted(set(ne) - set(oe)):
                (notes if k in envs else diffs).append("env +%s" % k)
            for k in sorted(set(oe) - set(ne)):
                diffs.append("env -%s" % k)
            for k in sorted(set(oe) & set(ne)):
                if oe[k] != ne[k]:
                    diffs.append("env %s 值变了" % k)
            detail = "；".join(notes) if notes else "无增量"
            if diffs:
                add(False, "D5 配置面", "增量超出本轮 register：" + "｜".join(diffs[:4]))
            else:
                add(True, "D5 配置面", "%s（其余键逐项相同）" % detail)
    else:
        # W1043: 任一 SKIP 即不可装。SKIP 必须显示成 SKIP/REFUSE，不能显示 PASS。
        add(False, "D5 配置面", "SKIP 不是 PASS：没给 --cfg-new，无法证明参数面只有声明增量")

    # D6 evidence chain
    if a.report and os.path.isfile(a.report):
        _rl = os.path.join(ROOT, "tools", "round_ledger.py")
        if os.path.isfile(_rl):
            rc = subprocess.run([sys.executable, _rl, "--quiet"],
                                cwd=ROOT, capture_output=True, text=True).returncode
            add(rc == 0, "D6 证据链", "report 在 + 账本行 + 当日记忆 + §6.5 回写块" if rc == 0 else "round_ledger FAIL")
        else:
            add(True, "D6 证据链", "report 在（166 部署面无 round_ledger；四件套由本机 round_close 判）")
    else:
        add(False, "D6 证据链", "SKIP 不是 PASS：装机必须绑定本轮 report（--report 指向的文件不存在）")

    # D7 CI evidence (W1048): the build sha of this exe must be covered by a recorded
    # Downstream gate run (or an explicit exemption row).  Fail closed: a missing table
    # or a missing row is a REFUSE, not a SKIP -- "no evidence" is itself the refusal.
    verdict, detail = ci_run_ok(a.exe)
    add(verdict, "D7 CI 证据", detail)

    # D9 engine provenance (P1550): the bytes must carry what the build said about itself.
    if a.path:
        v9, d9 = engine_prov_verdict(a.path, a.based_on)
        add(v9, "D9 引擎溯源", d9)
    else:
        add_na("D9 引擎溯源", "N/A 没给 --path（不知道要装哪份字节，就不判它的出身）")

    # D8 image identity (W1167 P873): tag == /src/BUILD-IMAGE.json.image_tag_standard
    # == label strata.image.standard. Only for image installs (--image); otherwise N/A.
    if a.image:
        check_d8(a.image, add, add_na)
    else:
        add_na("D8 镜像身份", "N/A 非镜像装机（给 --image 才检；引擎件装机不适用）")

    print("%-8s %-12s %s" % ("判定", "判据", "证据"))
    for st, tag, d in rows:
        print("%-8s %-12s %s" % (st, tag, d))
    # W1043: a SKIP is not evidence. The old banner said "PASS — 六条判据全部有证据，可以装"
    # even when D5/D6 were skipped, which is exactly how a half-green gate gets used
    # as an install permit. Fail closed on any SKIP.
    skips = [tag for st, tag, d in rows if d.startswith("SKIP")]
    all_ok = ok and not skips
    checked = [tag for st, tag, d in rows if st in ("PASS", "REFUSE")]
    n8 = any(t == "D8 镜像身份" for t in checked)
    if all_ok:
        banner = "PASS — %d 条判据全部有证据，可以装%s" % (
            len(checked), "（含 D8 镜像身份）" if n8 else "（D8 N/A：非镜像装机）")
    elif ok:
        banner = "INCOMPLETE — %d 条判据是 SKIP（%s），不能据此装机" % (len(skips), "、".join(skips))
    else:
        banner = "REFUSE — 见上面标 REFUSE 的条目"
    print("\nDEPLOY_GATE: %s" % banner)
    return 0 if all_ok else 1




# ---------------------------------------------------------------- one-time waivers (r15)
# A waiver releases ONE measurement, ONCE, with an expiry and a named reviewer.  It is
# deliberately hostile to the three ways this kind of file goes wrong:
#   1. becoming a standing rule  -> every row must carry ttl_until + removed_when, and any
#      row with scope=standing invalidates the whole file;
#   2. being reused for a different measurement -> delta/band must match to 1e-6;
#   3. rewriting history -> there is no "verdict" column; the gate always prints the
#      original number together with the word REFUSE.
WAIVER_COLS = ("id", "criterion", "subject", "measured_delta", "band", "basis",
               "granted_by", "granted_at", "ttl_until", "reviewer", "removed_when")


def _waiver_path(root=None):
    c = os.environ.get("D3C_WAIVER")
    if c:
        return c
    cands = []
    if root:
        cands += [os.path.join(root, "deploy", "D3C_WAIVER.tsv"),
                  os.path.join(os.path.dirname(root), "deploy", "D3C_WAIVER.tsv")]
    # walk up like release_baseline does: ci/.. -> repo, repo/.. -> 166 root
    d = os.path.dirname(os.path.abspath(__file__))
    for _ in range(4):
        cands.append(os.path.join(d, "deploy", "D3C_WAIVER.tsv"))
        cands.append(os.path.join(d, "D3C_WAIVER.tsv"))
        nd = os.path.dirname(d)
        if nd == d:
            break
        d = nd
    for cand in cands:
        if os.path.isfile(cand):
            return cand
    return ""


def waiver_for(criterion, subject, delta, band):
    """Return the matching waiver dict, or None.  Fail-closed: any malformed row disables
    the whole file rather than being skipped."""
    path = _waiver_path()
    if not path or not os.path.isfile(path):
        return None
    today = __import__("datetime").date.today().isoformat()
    rows, poisoned = [], []
    for line in io.open(path, encoding="utf-8-sig"):
        line = line.rstrip("\n")
        if not line.strip() or line.startswith("#"):
            continue
        f = line.split("\t")
        if len(f) < len(WAIVER_COLS):
            poisoned.append("列数不足: %r" % line[:60])
            continue
        if [x.strip() for x in f[:len(WAIVER_COLS)]] == list(WAIVER_COLS):
            continue  # header row (real files carry one; it is not a waiver)
        d = dict(zip(WAIVER_COLS, f))
        d["scope"] = f[len(WAIVER_COLS)] if len(f) > len(WAIVER_COLS) else ""
        if d.get("scope") in ("standing", "permanent"):
            poisoned.append("%s 写成常设规则（scope=%s）" % (d.get("id"), d.get("scope")))
            continue
        if not d.get("ttl_until") or not d.get("removed_when") or not d.get("reviewer"):
            poisoned.append("%s 缺 ttl_until/removed_when/reviewer（=常设规则的写法）" % d.get("id"))
            continue
        if d["ttl_until"] < today:
            poisoned.append("%s 已过期（ttl_until=%s < %s）" % (d.get("id"), d["ttl_until"], today))
            continue
        try:
            dd, bb = float(d["measured_delta"]), float(d["band"])
        except ValueError:
            poisoned.append("%s 的 measured_delta/band 不是数" % d.get("id"))
            continue
        if abs(dd - delta) > 1e-6 or abs(bb - band) > 1e-6:
            continue
        if d["criterion"] != criterion or d["subject"] != subject:
            continue
        rows.append(d)
    if poisoned:
        return None
    return rows[0] if rows else None


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        sys.exit(self_test())
    sys.exit(main())
