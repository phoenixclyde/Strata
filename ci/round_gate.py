#!/usr/bin/env python3
"""One round's closing gate: report + artifacts + push status.

W1002 (machine-owner's three questions): "did you actually port it / where are
the four reports / where is your CI-CD".  The failure mode was never a missing
tool -- report_lint.py, gate.py and the workflows all existed -- it was that
nothing *called* them at the end of a round.  This script is the caller.

  python3 ci/round_gate.py --ci                 # GitHub runner: no GPU, no git needed
  python3 ci/round_gate.py --report <md>       # four-section report lint
  python3 ci/round_gate.py --status            # 166: pushed? tree clean? artifacts? port status?
"""
import argparse
import os
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
# ROOT is the checkout this ci/ belongs to.  On 166 the *deploy root* also carries a `ci/` copy
# (/home/albus/strata166/ci), so HERE.parent is the deploy root there and every check that asks git
# (--git-path hooks) or walks up to .github/ gets the wrong tree: verify.py reported "downstream-gate.yml
# missing" and both hooks "not installed" while the repo had all three.  STRATA_REPO names the source
# checkout (the same variable ggml_home/ledger_check take), so prefer it when it is set.
ROOT = pathlib.Path(os.environ.get("STRATA_REPO") or HERE.parent).resolve()
PY = sys.executable

# W1396: the fixture is now the standard's own shape -- four tables, one per section,
# 3 columns `# / 项 / 值`, 14 + 6 + 4 + 4 rows.  A report that drops 3a/6c or goes back
# to prose must fail the lint, so the positive sample has to carry every row.
GOOD = """# W9000 四项报告

**一、生产容器（10 字段，14 行）**

| # | 项 | 值 |
|---|---|---|
| 1 | 容器 / 镜像 | 4f387a12e84b / strata-gfx906:0.2.10-101 / image 5267df6dbdeb |
| 2 | 运行中引擎 | eea5ea3749ad54b124330386605a18bc / 44,908,992 B / strata 0.1.56 |
| 3 | config | md5 eea5ea3749ad54b124330386605a18bc；exe=/data/bin/strata-0.1.56-090；args 37；env 9；argv 43；差集：−--mtp，+--draft dflash2 |
| 3a | args 明细 | `--pack` `--native` `--expert-profile` `--expert-cache` `--pcie-frac` `--mtp` `--max-context` `--kv` `--prefill` `--prompt-cache-every` `--expert-profile-save` `--conversation-cache-mib` `--conversation-cache-slots` `--kv-grow` `--vision` `--vram-reserve-mib` `--ple-io` `--pool-workers` `--conversation-cache-min-tokens` 合计 19 flag；server 摘 `--mtp` 并追加 `--serve`/`--draft`/`--draft-model`/`--draft-fallback`/`--mtp-draft-vocab` |
| 3b | env 明细 | HSA_OVERRIDE_GFX_VERSION=9.0.6；STRATA_CKPT_MOVE_PARK=1；STRATA_DECODE_TIMING=1；STRATA_GFX906_ATTN_LDS_PAD=1；STRATA_GFX906_TUNED=1；STRATA_HC_DOWN_DP4A=1；STRATA_KVA=1；STRATA_PREFILL_CPU_SHARE=auto；STRATA_PREFILL_CPU_SHARE_MAX=3072；STRATA_ROCBLAS_TUNING=/data/x；STRATA_SPEC_DEPTH=1；共 13 |
| 4 | 健康 | /health status ok；restarts=0；StartedAt 2026-11-05T11:58:52Z |
| 5 | 资源隔离 | ulimit -l unlimited；VmLck: 0 kB |
| 6a | 显存布局 | expert cache 7463 slots / 21.79 GiB；borrows 2606 slots (7.62 GiB)；VRAM free 882 MiB（时点 2026-11-05T11:58Z） |
| 6b | 投机解码 | drafting=auto → DFlash2 drafter；--spec 4；--draft-conf 0.7；--draft-fallback none；接受率 120 of 200（口径：n=3 请求汇总） |
| 6c | Engram/PLE | PLE on，--ple-io mmap，表 320001536 rows/表，170 B/行，Q8_0，基座 681a69f，与 pack 同版匹配 |
| 7 | 回滚件 | strata-0.1.56-080；rollback.sh --exe strata-0.1.56-080 --apply |
| 8 | 本轮改动 / 三方一致 | 零改动；disk = build = running 三方一致 |
| 9 | ROCm 版本（容器内） | .info/version 10.1.0；HIP 7.16.26323-0000000；clang 24.0.0git |
| 10 | llama.cpp（容器内） | b12361 = 951d465f5c7c16fb486ff45bb14d99984e68c6db |

**二、主线（6 行）**

| # | 项 | 值 |
|---|---|---|
| 1 | branch@commit | gfx906/mi50 @ 304bd3be1234567890abcdef1234567890abcdef |
| 2 | tag / describe | mi50-0.2.10-r32 |
| 3 | 上游 commit + tag | ffa80d73 / v0.2.10 |
| 4 | 落后 / 领先 | 落后 0 / 领先 16 |
| 5 | 工作树脏行数 | 脏 0 行 |
| 6 | 远端是否一致 | 本地 HEAD == origin/gfx906/mi50 |

**三、本次落生产（4 行）**

| # | 项 | 值 |
|---|---|---|
| 1 | 逐项改动 | 改动 0；生产零改动 |
| 2 | 回滚命令 | bash ci/rollback.sh --exe strata-0.1.56-080 --apply |
| 3 | 重启次数 | 重启 0 次 |
| 4 | 累计停机 | 停机 0 s |

**四、进度（4 行）**

| # | 项 | 值 |
|---|---|---|
| 1 | 分母 | 196 条 / 已结 120 / closed/rows = 120/196 = 61.22%；ACCEPT_SPEC: PASS (196 rows, 120 closed) |
| 2 | 主线同口径 | fork 168 提交 / 零丢失 |
| 3 | 死块池 | 无新增（0/28） |
| 4 | 有序队列 | R97 → R96 → R86 → R91 → R95 → R94 → R89 → R46 |

治理进度：治理 10/25 (40.00%)（批次 10/25）。
"""
BAD = "conclusion only, no four sections"
# W1381/P1630: old-style percentage without the tool's raw line must be rejected.
BAD_PCT = GOOD.replace("ACCEPT_SPEC: PASS (196 rows, 120 closed)", "")
# W1389: this fixture hits the other branch of check_progress_percent -- a percentage on a line
# with neither ACCEPT_SPEC nor a closed/rows ratio nor an a/b denominator.  Its failure message
# used to carry an unescaped literal `%` and crash with ValueError instead of listing the issue.
BAD_PCT_MSG = GOOD + "\n覆盖率 94%（没有写分母）\n"
# W1396: the two drift shapes that used to pass -- a dropped row and a fifth table.
BAD_ROWS = GOOD.replace("| 6c | Engram/PLE |", "| 6c-旧的 | Engram/PLE |")
BAD_TABLE5 = GOOD + "\n| a | b | c |\n|---|---|---|\n| 1 | 2 | 3 |\n"
BAD_PROSE2 = GOOD.replace("| 4 | 落后 / 领先 | 落后 0 / 领先 16 |\n", "").replace(
    "**二、主线（6 行）**\n\n| # | 项 | 值 |\n|---|---|---|\n| 1 | branch@commit | gfx906/mi50 @ 304bd3be1234567890abcdef1234567890abcdef |\n| 2 | tag / describe | mi50-0.2.10-r32 |\n| 3 | 上游 commit + tag | ffa80d73 / v0.2.10 |\n| 5 | 工作树脏行数 | 脏 0 行 |\n| 6 | 远端是否一致 | 本地 HEAD == origin/gfx906/mi50 |",
    "**二、主线（6 行）**\n\ngfx906/mi50 @ 304bd3be · mi50-0.2.10-r32 · 领先 16 · 脏 0 行\n")


# W1361: a git hook runs with GIT_DIR (and friends) exported, and every child this gate starts inherits
# them -- so a fixture doing `git init` in a temp dir or `git -C <tmp> add` silently targets the REAL
# repository.  On 2026-12-13 that wrote four commits ("base", "next", "m", "m") and phantom blobs into
# the branch being committed, and deleted tracked files out of the working tree, from a *check*.
# A verification step must not be able to change what it verifies.  One place, so every component gets it.
GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX", "GIT_NAMESPACE")


def clean_env(base=None):
    env = dict(os.environ if base is None else base)
    for k in GIT_ENV_DROP:
        env.pop(k, None)
    return env


def run(args, cwd=None):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=clean_env())


def lint_text(payload, expect_pass):
    with tempfile.NamedTemporaryFile("w", suffix=".md", encoding="utf-8", delete=False) as f:
        f.write(payload)
        p = f.name
    r = run([PY, str(HERE / "report_lint.py"), p])
    ok = (r.returncode == 0) if expect_pass else (r.returncode != 0)
    pathlib.Path(p).unlink(missing_ok=True)
    return ok, (r.stdout + r.stderr).strip().splitlines()[-1] if r.stdout or r.stderr else ""


def ci():
    fails = []
    v = run([PY, str(HERE / "repack_ab" / "verify.py")])
    if v.returncode != 0:
        fails.append("verify.py: " + (v.stdout + v.stderr).strip().replace("\n", " | "))
    else:
        print("  " + v.stdout.strip())
    ph = run([PY, str(HERE / "prefill_phases" / "phases.py"), "--check",
              str(HERE / "prefill_phases" / "PREFILL_PHASES.tsv")])
    if ph.returncode != 0:
        fails.append("phases.py: " + (ph.stdout + ph.stderr).strip().replace("\n", " | "))
    else:
        print("  " + ph.stdout.strip().splitlines()[-1])
    # W1013: the bundle budget (the 5% gate, applied to a sum instead of to single items) and the
    # cfg_apply verdict arithmetic (it crashed once after installing a candidate; see the test's docstring).
    bu = run([PY, str(HERE / "bundle_budget" / "bundle.py")])
    if bu.returncode != 0:
        fails.append("bundle.py: " + (bu.stdout + bu.stderr).strip().replace("\n", " | "))
    else:
        print("  " + bu.stdout.strip().splitlines()[-1])
    tv = run([PY, str(HERE / "test_cfg_verdict.py")])
    if tv.returncode != 0:
        fails.append("test_cfg_verdict.py: " + (tv.stdout + tv.stderr).strip().replace("\n", " | "))
    else:
        print("  " + tv.stdout.strip().splitlines()[-1])
    # W1022: release_check's fifth pointer (llama.cpp pin) -- the negative cases prove it can fail.
    # Skips itself when there is no docker daemon (GitHub runners), loudly.
    sp = run([PY, str(HERE / "selftest_pin.py")])
    if sp.returncode != 0:
        fails.append("selftest_pin.py: " + (sp.stdout + sp.stderr).strip().replace("\n", " | "))
    else:
        print("  " + sp.stdout.strip().splitlines()[-1])
    # W1362: dropping GIT_DIR (above) fixes the mechanism; this is the proof that no component in
    # this gate can write into the repository it is checking.  The fixtures run in a temp repo, so
    # the check is safe to run from inside a git hook -- and the gate proving it cannot edit what it
    # approves is exactly the kind of claim that should not be prose.
    hi = run([PY, str(HERE / "hook_isolation.py"), "--self-test"])
    if hi.returncode != 0:
        fails.append("hook_isolation --self-test: "
                     + (hi.stdout + hi.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + hi.stdout.strip().splitlines()[-1])
    # W1315: the ledger had no completeness gate, so a round that was never written in did not
    # make the denominator grow and the completion rate stayed self-consistent.  The self-test
    # runs on synthetic fixtures here (a GitHub runner has no ledger); the real run is in
    # status(), which is the 166 path, and prints SKIP rather than a silent pass when the ledger
    # is not where it should be.
    print("  GGML_HOME: SKIP (needs the 166 host paths; run with --status on 166)")
    # W1356: ROUND_INTEGRITY.tsv declared its consumer in a header line and that file did not exist, so
    # nobody noticed the matrix stopped at W1159 while 196 more rounds came and went.  The consumer now
    # exists; its fixtures run everywhere, the matrix itself is only readable on the deploy host.
    re_ = run([PY, str(ROOT / "tools" / "audit_round_evidence.py"), "--self-test"])
    if re_.returncode != 0:
        fails.append("audit_round_evidence --self-test: "
                     + (re_.stdout + re_.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + re_.stdout.strip().splitlines()[-1])
    print("  ROUND_EVIDENCE: SKIP (needs deploy/ROUND_INTEGRITY.tsv; run with --status on 166)")
    # W1357: every four-section report quoted "落后 0" -- measured against our own base tag, while the same
    # tree was 156 commits behind upstream's tip.  Two true numbers, one of them printed.  The tool prints both,
    # and warns when the ref is our base tag (never fetched) or older than two days.
    ug = run([PY, str(HERE / "upstream_gap.py"), "--self-test"])
    if ug.returncode != 0:
        fails.append("upstream_gap --self-test: " + (ug.stdout + ug.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + ug.stdout.strip().splitlines()[-1])
    print("  UPSTREAM_GAP: SKIP (no upstream ref on a runner; run with --status on 166)")
    # W1358: the ledger's `accept` column -- "is the row actually done" -- which the ledger had no way to
    # answer for 1348 closed rows.  Fixtures everywhere; the real ledger is read in --status.
    acc = run([PY, str(HERE / "accept_spec.py"), "--self-test"])
    if acc.returncode != 0:
        fails.append("accept_spec --self-test: " + (acc.stdout + acc.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + acc.stdout.strip().splitlines()[-1])
    print("  ACCEPT_SPEC: SKIP (reads the ledger; run with --status on 166)")
    # W1410/P1589: the ratchet files constrain the commit they ride in -- appending an id to
    # ACCEPT_LEGACY (R7 bypass) or lowering the floor (R4 bypass) used to pass green.  Fixtures run
    # everywhere; the history check needs a repository with history, so it lives in --status.
    arr = run([PY, str(HERE / "accept_ratchet.py"), "--self-test"])
    if arr.returncode != 0:
        fails.append("accept_ratchet --self-test: "
                     + (arr.stdout + arr.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + arr.stdout.strip().splitlines()[-1])
    print("  ACCEPT_RATCHET: SKIP (reads the ratchet files' git history; run with --status on 166)")
    # W1378/P1636: the ledger cites evidence under albus/, and `.gitignore:151` has claimed since
    # W1323 that albus/ is "mirrored to 166 (/home/albus/albus)".  On 2026-12-15 that mirror held
    # w1321 and w1323 and nothing else, so two predicates (a selftest and a grep) were unreadable
    # on the host that is supposed to verify them.  Fixtures here; the real mirror in --status.
    evm = run([PY, str(HERE / "evidence_mirror.py"), "--self-test"])
    if evm.returncode != 0:
        fails.append("evidence_mirror --self-test: "
                     + (evm.stdout + evm.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + evm.stdout.strip().splitlines()[-1])
    print("  EVIDENCE_MIRROR: SKIP (the ledger's evidence mirror is on the GPU host; run with --status on 166)")
    # W1358/P1583: the runner mirror was only ever refreshed by hand, and `--check` answered rc=2 on the
    # one host that could answer it (no ssh key from albus to itself).  A check that cannot answer is
    # read as a pass by every hook that calls it.  Fixtures here; the real question in --status.
    mr = run([PY, str(HERE / "mirror_refresh.py"), "--self-test"])
    if mr.returncode != 0:
        fails.append("mirror_refresh --self-test: " + (mr.stdout + mr.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + mr.stdout.strip().splitlines()[-1])
    print("  MIRROR_REFRESH: SKIP (the mirror is on the GPU host; run with --status on 166)")
    # W1357: "did the audit cover the whole project" was answered in prose three times and the prose was wrong
    # every time.  ci/AUDIT_COVERAGE.tsv is the answer as a table, and this validates the table: every covered
    # face's checker must exist and be named somewhere that runs, and every uncovered face must carry an id.
    ac = run([PY, str(HERE / "audit_coverage.py")])
    if ac.returncode != 0:
        fails.append("audit_coverage: " + (ac.stdout + ac.stderr).strip().replace("\n", " | ")[-500:])
    else:
        print("  " + [l for l in ac.stdout.strip().splitlines() if l.startswith("AUDIT_COVERAGE")][-1])
    # W1326: a workflow whose on.push.branches names a branch this fork does not have never runs
    # and never says so.  Four of them were written upstream for `main`; measured 2026-12-09,
    # "Checks" and "Backend compile checks" had ZERO runs ever.  The register makes "must fire on
    # this branch" a written claim, so a new gate cannot be born dead either.
    cw = run([PY, str(HERE / "ci_wiring.py"), "--repo", str(ROOT)])
    if cw.returncode != 0:
        fails.append("ci_wiring.py: " + (cw.stdout + cw.stderr).strip().replace("\n", " | "))
    else:
        print("  " + cw.stdout.strip().splitlines()[-1])
    cws = run([PY, str(HERE / "ci_wiring.py"), "--self-test"])
    if cws.returncode != 0:
        fails.append("ci_wiring.py --self-test: " + (cws.stdout + cws.stderr).strip().replace("\n", " | "))
    # W1412/P1576: ci_wiring says whether a workflow *would* fire on the pushed branch; it cannot
    # see GitHub's per-workflow on/off switch (repository settings, not file content -- W1352 found
    # 5 disabled_manually with 0 runs ever).  The register is ci/WORKFLOW_STATE.tsv: every required
    # gate expected active, 3 opt-in workflows disabled by the W1412 decision, 2 read-only helpers
    # active from W1352.  The tree half runs here; the live GitHub state compare is --status on 166.
    wst = run([PY, str(HERE / "workflow_state.py"), "--repo", str(ROOT)])
    if wst.returncode != 0:
        fails.append("workflow_state.py: " + (wst.stdout + wst.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + wst.stdout.strip().splitlines()[-1])
    wss = run([PY, str(HERE / "workflow_state.py"), "--self-test"])
    if wss.returncode != 0:
        fails.append("workflow_state.py --self-test: "
                     + (wss.stdout + wss.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + wss.stdout.strip().splitlines()[-1])
    print("  WORKFLOW_STATE: live state check SKIP (needs GitHub API + token; run --status on 166)")
    lc = run([PY, str(HERE / "ledger_check.py"), "--self-test"])
    if lc.returncode != 0:
        fails.append("ledger_check --self-test: " + (lc.stdout + lc.stderr).strip().replace("\n", " | "))
    else:
        print("  " + lc.stdout.strip().splitlines()[-1])
    # W1365: "the tree compiles" had no gate at all, so a merge that broke the build shipped green.
    # The self-test is the only part a runner can run (the real answer is a table plus binaries);
    # it is called here so the judgement cannot be weakened without a red.
    ebg = run([PY, str(HERE / "engine_build_gate.py"), "--self-test"])
    if ebg.returncode != 0:
        fails.append("engine_build_gate --self-test: "
                     + (ebg.stdout + ebg.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + ebg.stdout.strip().splitlines()[-1])
    print("  ENGINE_BUILD_GATE: tables checked here; the covers-HEAD run is --status on the "
          "workspace host, the byte check is --artifact-only on the deploy host")
    # W1366: 22 tools in this directory open their tables with a plain utf-8 reader and not one
    # tolerates a BOM, while 37 tracked files already carried one -- including two of ours.  The
    # first real failure was a table whose header was read as a data row.  Teaching 22 readers to
    # strip a mark is 22 chances to miss one; this makes the mark itself a failure.
    bs = run([PY, str(HERE / "bom_scan.py"), "--repo", str(ROOT)])
    if bs.returncode != 0:
        fails.append("bom_scan: " + (bs.stdout + bs.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + bs.stdout.strip().splitlines()[-1])
    bss = run([PY, str(HERE / "bom_scan.py"), "--self-test"])
    if bss.returncode != 0:
        fails.append("bom_scan --self-test: "
                     + (bss.stdout + bss.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + bss.stdout.strip().splitlines()[-1])
    # W1370: ci/NUM_GATE_EVIDENCE.tsv carries `points` / `bit_identical` / `max_dlogit` / `kl_mean`,
    # and those four are not independent: every point identical means the largest difference is zero,
    # so a row saying "20 of 20 identical, max|dlogit| 3e-05" is a row that contradicts itself.  The
    # checker existed from that round on but nothing in this gate ran it -- a tool whose only caller
    # was its own author.  It runs here, over the committed table, and its fixtures run next to it.
    ng = run([PY, str(HERE / "num_gate_check.py"), str(HERE / "NUM_GATE_EVIDENCE.tsv")])
    if ng.returncode != 0:
        fails.append("num_gate_check: " + (ng.stdout + ng.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + ng.stdout.strip().splitlines()[-1])
    ngs = run([PY, str(HERE / "num_gate_check.py"), "--self-test"])
    if ngs.returncode != 0:
        fails.append("num_gate_check --self-test: "
                     + (ngs.stdout + ngs.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + ngs.stdout.strip().splitlines()[-1])
    # W1371/P1606: PIN.toml's header has always named a reader ("recipe_k10.sh --verify").  The script
    # was there; the flag was not; and the debt had been filed against a path one directory too high.
    # A pin table whose reader does not run is a list nobody has checked -- this runs it, and its
    # fixtures, and refuses the round when the header and the data disagree.
    rk = run([PY, str(HERE / "lcpp_picks" / "recipe_k10.py"), "--verify"])
    if rk.returncode != 0:
        fails.append("recipe_k10 --verify: " + (rk.stdout + rk.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + rk.stdout.strip().splitlines()[-1])
    rks = run([PY, str(HERE / "lcpp_picks" / "recipe_k10.py"), "--self-test"])
    if rks.returncode != 0:
        fails.append("recipe_k10 --self-test: "
                     + (rks.stdout + rks.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + rks.stdout.strip().splitlines()[-1])
    # W1372/P1615: the production ggml tree cannot answer `git rev-parse HEAD`, so the question
    # "which llama.cpp is this engine built from" had been answered by documents.  ggml_identity
    # answers it from bytes instead (blob hash per file against the commit own listing).  Only the
    # fixtures run here -- the tree check needs a tree and a manifest, which a CI runner has neither.
    gi = run([PY, str(HERE / "ggml_identity.py"), "--self-test"])
    if gi.returncode != 0:
        fails.append("ggml_identity --self-test: "
                     + (gi.stdout + gi.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  GGML_IDENTITY SELF-TEST: " + gi.stdout.strip().splitlines()[-1])
    # W1374/P1618: hy4's capability macros are computed by the preprocessor from arch macros, and for
    # gfx906 that computation said "matrix-core kernels, no WMMA" -- a pair that builds and computes
    # zeros.  This runs the real preprocessor over the real header for a row of targets and refuses
    # the round when any target ends up in that cell.  Both invocations matter: the fixtures prove the
    # judgement, the table proves the header.
    hm = run([PY, str(HERE / "hy4_arch_matrix.py"), "--self-test"])
    if hm.returncode != 0:
        fails.append("hy4_arch_matrix --self-test: "
                     + (hm.stdout + hm.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  HY4_ARCH_MATRIX SELF-TEST: " + hm.stdout.strip().splitlines()[-1])
    ht = run([PY, str(HERE / "hy4_arch_matrix.py")])
    if ht.returncode != 0:
        fails.append("hy4_arch_matrix: " + (ht.stdout + ht.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  HY4_ARCH_MATRIX: " + ht.stdout.strip().splitlines()[-1])
    # W1366: the deploy gate's receipt check compared the working tree against a receipt written
    # from `git archive`, so on this host (core.autocrlf=true) every gate script differed and every
    # deploy would have been refused as "stale" -- for a gate nobody had changed.  The verdict now
    # reads the commit's blobs.  A self-test, because the fix is in the one check that stands
    # between a candidate engine and production.
    gr = run([PY, str(HERE / "gate_receipt.py"), "--self-test"])
    if gr.returncode != 0:
        fails.append("gate_receipt --self-test: "
                     + (gr.stdout + gr.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + gr.stdout.strip().splitlines()[-1])
    # W1367: the tree that was compiled on the GPU host turned out to be 2,607 of 3,015 blobs
    # different from the commit it was said to come from -- `core.autocrlf=true` on this host, and a
    # tar of the working tree.  C++ does not care, so the build passed and the claim was false.
    # src_export reads blobs through `git cat-file --batch`, which takes object ids and therefore
    # cannot apply a filter, and re-hashes what it wrote before claiming anything.
    se = run([PY, str(HERE / "src_export.py"), "--self-test"])
    if se.returncode != 0:
        fails.append("src_export --self-test: "
                     + (se.stdout + se.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + se.stdout.strip().splitlines()[-1])
    for payload, expect, label in ((GOOD, True, "positive"), (BAD, False, "negative"),
                                   (BAD_PCT, False, "negative-pct"),
                                   (BAD_PCT_MSG, False, "negative-pct-msg"),
                                   (BAD_ROWS, False, "negative-rows"),
                                   (BAD_TABLE5, False, "negative-table5"),
                                   (BAD_PROSE2, False, "negative-prose2")):
        ok, last = lint_text(payload, expect)
        if not ok:
            fails.append("report_lint %s self-test did not behave as expected (%s)" % (label, last))
        elif label == "negative-pct-msg" and ("ValueError" in last or "Traceback" in last):
            fails.append("report_lint %s crashed instead of listing the bad-percentage issue (%s)"
                         % (label, last))
        else:
            print("  report_lint %-12s self-test ok" % label)
    # W1387/P1437: report_lint was only ever run on inline fixtures -- no gate linted the real
    # report a round wrote.  report_gate reads the last FULL_ROUND row of ROUND_INTEGRITY.tsv,
    # resolves its anchor and lints that file (called from status() below).  Its self-test pins
    # the positive/negative/missing-anchor/empty-matrix cases.
    rp = run([PY, str(HERE / "report_gate.py"), "--self-test"])
    if rp.returncode != 0:
        fails.append("report_gate --self-test: " + (rp.stdout + rp.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + rp.stdout.strip().splitlines()[-1])
    # W1381/P1629: the upstream-sync skill had been rewritten only in its header; its
    # commands still said `git rebase`, old paths that do not exist, and a strata-ci that
    # has no +x on 166.  This self-test pins the checker that keeps the text honest.
    us = run([PY, str(HERE / "upstream_skill_check.py"), "--self-test"])
    if us.returncode != 0:
        fails.append("upstream_skill_check --self-test: "
                     + (us.stdout + us.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + us.stdout.strip().splitlines()[-1])
    # W1328: the runtime-face gate has to be gated itself, or the next editing round can
    # weaken the token comparison and nothing says so.
    # W1342: pipeline_lint's FG-4 allow keys had been written the wrong way round since D22 (root is
    # the repo root, the keys said "src/..."), so the exemption never fired and the real sources were
    # reported as new findings.  --self-test pins that direction; a self-test nobody calls is the same
    # bug this file exists to fix, so it is called here.
    pl = run([PY, str(HERE / "pipeline_lint.py"), "--self-test"])
    if pl.returncode != 0:
        fails.append("pipeline_lint --self-test: " + (pl.stdout + pl.stderr).strip().replace("\n", " | "))
    else:
        print("  " + pl.stdout.strip().splitlines()[-1])
    # W1347/P1561: gate.py's flag vocabulary fell two flags behind the engine and printed two reds
    # nobody could act on, in every run, for two weeks.  The parser now reads the vocabulary from the
    # engine's own --help; this self-test pins the parser (and keeps the fallback lists honest), and a
    # self-test nobody calls is the bug this file exists to fix, so it is called here.
    gt = run([PY, str(HERE / "gate.py"), "--self-test"])
    if gt.returncode != 0:
        fails.append("gate.py --self-test: " + (gt.stdout + gt.stderr).strip().replace("\n", " | "))
    else:
        print("  " + gt.stdout.strip().splitlines()[-1])
    # W1348/P1564: "which paths can move the binary" is one rule used by prov/3 and by deploy.sh
    # step 2.  It had two hand copies, both blind to `app/`.  The self-test pins the class.
    ep = run([PY, str(HERE / "engine_paths.py"), "--self-test"])
    if ep.returncode != 0:
        fails.append("engine_paths.py --self-test: " + (ep.stdout + ep.stderr).strip().replace("\n", " | "))
    else:
        print("  " + ep.stdout.strip().splitlines()[-1])
    # W1349/P1567: `rollback --last` used to take `tail -2 | head -1`, so a ledger that lists the
    # running binary twice made it restart production into the same binary and call that a rollback.
    # W1353/P1574: the guard audit.  It existed since W1263 to stop "this guard never fires on gfx906" from coming
    # back, but its --engine default pointed outside the repo and nothing called it, so for five weeks its answer was
    # "no engine tree" and rc 2 -- and 253 new guards of that shape landed unwatched (W1352).  It reads the tree now,
    # its baseline was re-frozen after a triage that is reproducible with --triage, and this is the call that keeps it
    # from rotting again.
    # W1354: the round-coverage tool.  It reads the host's session records (not the repository), so CI cannot run
    # the audit itself -- but its parser is where the three artefacts lived (context records counted as prompts,
    # duplicate prompts making empty turns, epoch-ms timestamps read as ISO), so the fixture runs everywhere.
    ra = run([PY, str(HERE / "rounds_audit.py"), "--self-test"])
    if ra.returncode != 0:
        fails.append("rounds_audit --self-test: " + (ra.stdout + ra.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + ra.stdout.strip().splitlines()[-1])
    # W1355: walk() skipped every directory whose *path text* contained "albus" -- true for the whole
    # 166 checkout, which lives under /home/albus/.  The audit answered "0 FAIL, 12 WARN, 12 STALE" there
    # while the same tree gave 125 WARN on Windows: it never opened engine/cmake.  The fixtures pin the
    # difference between "a directory named albus" and "a user named albus".
    bgs = run([PY, str(HERE / "backend_guard_audit.py"), "--self-test"])
    if bgs.returncode != 0:
        fails.append("backend_guard_audit --self-test: "
                     + (bgs.stdout + bgs.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + bgs.stdout.strip().splitlines()[-1])
    bg = run([PY, str(HERE / "backend_guard_audit.py")])
    if bg.returncode != 0:
        fails.append("backend_guard_audit: " + (bg.stdout + bg.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + bg.stdout.strip().splitlines()[-1])
    # W1439: the gfx906 build-contract gate's fixtures (the full check runs against a gfx906 build.ninja;
    # its self-test runs everywhere, like the one above).
    gg = run([PY, str(HERE / "gfx906_guard_gate.py"), "--self-test"])
    if gg.returncode != 0:
        fails.append("gfx906_guard_gate --self-test: " + (gg.stdout + gg.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + gg.stdout.strip().splitlines()[-1])
    # W1355: a test source that no build file names is a test nobody runs.  The W1352 audit counted 56 of them
    # with a plain filename grep, which was wrong both ways (a CMake macro that spells `${_tests_dir}/${name}.cpp`
    # looks unreferenced; an unquoted file(GLOB) hides its own directory).  The tool answers with build files only,
    # and fails on any orphan that is not in ci/TEST_INVENTORY_ALLOW.tsv with a written reason.
    ti = run([PY, str(HERE / "test_inventory.py")])
    if ti.returncode != 0:
        fails.append("test_inventory: " + (ti.stdout + ti.stderr).strip().replace("\n", " | ")[-500:])
    else:
        print("  " + ti.stdout.strip().splitlines()[-1])
    # W1406/P1584: 166 的权威路径单一出处 ci/166_PATHS.tsv + 探针（先核对检出身份再报缺）。
    # Fixtures run everywhere; the live registry check is --status on 166 only.
    p16 = run([PY, str(HERE / "paths166.py"), "--self-test"])
    if p16.returncode != 0:
        fails.append("paths166 --self-test: " + (p16.stdout + p16.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + p16.stdout.strip().splitlines()[-1])
    print("  PATHS166: registry check SKIP (needs the 166 host; run --status on 166)")
    # W1406/P1590: docs claims (ci/DOCS_CLAIMS.tsv) must still hold: every declared claim's snippet is
    # present and its check passes.  Red here means the docs say something the code no longer does.
    dcs = run([PY, str(HERE / "docs_claims.py"), "--self-test"])
    if dcs.returncode != 0:
        fails.append("docs_claims --self-test: " + (dcs.stdout + dcs.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + dcs.stdout.strip().splitlines()[-1])
    dc = run([PY, str(HERE / "docs_claims.py"), "--root", str(ROOT)])
    if dc.returncode != 0:
        fails.append("docs_claims: " + (dc.stdout + dc.stderr).strip().replace("\n", " | ")[-500:])
    else:
        print("  " + [l for l in dc.stdout.strip().splitlines() if l.startswith("DOCS_CLAIMS")][-1])
    rt = run([PY, str(HERE / "rollback_target.py"), "--self-test"])
    if rt.returncode != 0:
        fails.append("rollback_target.py --self-test: " + (rt.stdout + rt.stderr).strip().replace("\n", " | "))
    else:
        print("  " + rt.stdout.strip().splitlines()[-1])
    # W1352 (project audit): gh_gate_transport_selftest.py pins how a transport failure (the 166 box's
    # IncompleteRead on a 600 KB response) must NOT become "no run exists".  It passed 6/6 and nothing
    # called it -- the same shape as every other self-test that rotted.  Called here.
    ts = run([PY, str(HERE / "gh_gate_transport_selftest.py")])
    if ts.returncode != 0:
        fails.append("gh_gate_transport_selftest.py: " + (ts.stdout + ts.stderr).strip().replace("\n", " | "))
    else:
        print("  " + ts.stdout.strip().splitlines()[-1])
    # W1344/P1550: D9 (engine provenance) and its writer had no caller in this gate, which is
    # the same shape as D22's dead exemption and pipeline_lint's uncalled self-test: a rule that
    # only exists in the file that defines it.  Both directions are pinned here.
    # W1345/P1557: gh_gate.py is deploy.sh step 0's judge ("is there a green run for this sha").
    # It carries a 10-case self-test -- the case list includes "ci script" (must NOT count as an
    # engine change) and "mixed" (must count) -- and nothing called it.  A judge whose self-test
    # nobody runs is the D22 dead-exemption shape again: the rule exists only in the file that
    # defines it.  Measured: it runs offline in 0.2 s, so there is no cost excuse.
    gg = run([PY, str(HERE / "gh_gate.py"), "--self-test"])
    if gg.returncode != 0:
        fails.append("gh_gate --self-test: " + (gg.stdout + gg.stderr).strip().replace("\n", " | "))
    else:
        print("  " + gg.stdout.strip().splitlines()[-1])
    ep = run([PY, str(ROOT / "tools" / "packaging" / "engine_prov.py"), "--self-test"])
    if ep.returncode != 0:
        fails.append("engine_prov --self-test: " + (ep.stdout + ep.stderr).strip().replace("\n", " | "))
    else:
        print("  " + ep.stdout.strip().splitlines()[-1])
    dg = run([PY, str(HERE / "deploy_gate.py"), "--self-test"])
    if dg.returncode != 0:
        fails.append("deploy_gate --self-test: " + (dg.stdout + dg.stderr).strip().replace("\n", " | "))
    else:
        print("  " + dg.stdout.strip().splitlines()[-1])
    af = run([PY, str(HERE / "argface.py"), "--selftest"])
    if af.returncode != 0:
        fails.append("argface --selftest: " + (af.stdout + af.stderr).strip().replace("\n", " | "))
    else:
        print("  " + af.stdout.strip().splitlines()[-1])
    return fails


def ggml_probe_args():
    """W1425c: (build dir, ggml host tree, production engine) for ggml_home, from the deploy pointer.

    W1323 had to move these defaults from w1303 to w1322 when production moved; W1425 moved
    production to w1425 and they were stale again (ggml_home checked the old b13085 tree and
    failed G1 with 94863d4d != 116860e7).  Read them from deploy/CANDIDATE_POINTER.tsv (the same
    pointer deploy.sh and gate.py prov/2 use) and the matching REBUILD_RECIPE.tsv row instead of
    pinning a round's scratch path; env overrides still come first.
    """
    build = os.environ.get("STRATA_GGML_BUILD", "")
    host = os.environ.get("STRATA_GGML_HOST", "")
    engine = os.environ.get("STRATA_PROD_ENGINE", "")
    ptr = os.environ.get("DEPLOY_POINTER", "")
    if not ptr:
        d = HERE
        for _ in range(5):
            cand = d / "deploy" / "CANDIDATE_POINTER.tsv"
            if cand.is_file():
                ptr = str(cand)
                break
            if d.parent == d:
                break
            d = d.parent
    if not ptr and os.path.isfile("/home/albus/strata166/deploy/CANDIDATE_POINTER.tsv"):
        ptr = "/home/albus/strata166/deploy/CANDIDATE_POINTER.tsv"
    fields = {}
    has_ptr = bool(ptr) and os.path.isfile(ptr)
    if has_ptr:
        for line in pathlib.Path(ptr).read_text(encoding="utf-8-sig", errors="replace").splitlines():
            if "\t" in line and line.strip() and not line.lstrip().startswith("#"):
                k, v = line.split("\t", 1)
                fields[k.strip()] = v.strip()
    root = os.path.dirname(os.path.dirname(os.path.abspath(ptr))) if has_ptr else ""
    if not build:
        build = fields.get("build_dir") or "/home/albus/w1425/out/b"
    if not engine:
        if fields.get("path") and root:
            engine = os.path.join(root, fields["path"].lstrip("/"))
        elif fields.get("exe") and root:
            engine = os.path.join(root, "data", "bin", fields["exe"])
        else:
            engine = "/home/albus/strata166/data/bin/strata-0.1.84-w1425-1867b32f"
    if not host and has_ptr:
        rec = os.path.join(os.path.dirname(ptr), "REBUILD_RECIPE.tsv")
        if os.path.isfile(rec):
            exe = fields.get("exe", "")
            for line in pathlib.Path(rec).read_text(encoding="utf-8-sig", errors="replace").splitlines():
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                if exe and line.split("\t", 1)[0] == exe and "/ggml=" in line:
                    host = line.split("/ggml=", 1)[1].split()[0]
                    break
    if not host and not has_ptr:
        host = "/home/albus/w1425/ggml13467"
    return build, host, engine


def status():
    fails = ci()
    # A gate that exists but is never called is the exact bug this file fixes.
    # Only checked on the 166 host: GitHub runners do not have our hooks installed.
    hooks_resolved = run(["git", "rev-parse", "--git-path", "hooks"], cwd=ROOT)
    hook_dir = pathlib.Path(hooks_resolved.stdout.strip() or ".git/hooks")
    if not hook_dir.is_absolute():
        hook_dir = ROOT / hook_dir
    for hook_name in ("pre-commit", "pre-push"):
        hook = hook_dir / hook_name
        # W1324: compare against the SOURCE tree (ROOT), not against the directory this script
        # happens to sit in.  The 166 deploy root carries a copy of ci/ next to albus/ and deploy/,
        # and a --status run from there compared a fresh .githooks/pre-push with that stale copy
        # and reported a drift that did not exist in either tree's git state.
        src = pathlib.Path(ROOT) / "ci" / "hooks" / hook_name
        if not hook.is_file():
            fails.append("%s hook is not installed (run ci/install-hooks.sh)" % hook_name)
        elif "round_gate" not in hook.read_text(encoding="utf-8", errors="replace"):
            fails.append("%s hook is installed but does not call round_gate" % hook_name)
        # W1324: the hook lives in two places -- ci/hooks/ is the source, .githooks/ is what git
        # runs once core.hooksPath points there -- and nothing compared them.  On 2026-12-08 this
        # clone had hooksPath UNSET (so no hook ran at all) and a .githooks/pre-push two hours
        # older than ci/hooks/pre-push.  A copy that can drift silently is not a gate; compare.
        elif src.is_file() and hook.read_bytes() != src.read_bytes():
            fails.append("%s differs from ci/hooks/%s (copy it: ci/install-hooks.sh)" % (hook_name, hook_name))
        elif os.name != "nt" and not os.access(str(hook), os.X_OK):
            # git silently skips a hook it cannot execute, so "the file is there" is not enough.
            # On Windows the bit does not exist (git runs the file anyway), hence the guard.
            fails.append("%s is not executable (git skips it silently): chmod +x" % hook_name)
    if os.path.isdir("/home/albus/strata166"):
        p16c = run([PY, str(HERE / "paths166.py"), "--check"])
        if p16c.returncode != 0:
            fails.append("paths166 --check: " + (p16c.stdout + p16c.stderr).strip().replace("\n", " | ")[-400:])
        else:
            print("  " + p16c.stdout.strip().splitlines()[-1])
    else:
        print("  PATHS166 --check: SKIP (not the 166 host)")
    checks = [
        (["git", "status", "--porcelain"], "working tree is dirty"),
        (["git", "rev-list", "--left-right", "--count", "@{u}...HEAD"], None),
    ]
    tree = run(checks[0][0], cwd=ROOT)
    if tree.stdout.strip():
        fails.append("working tree has %d uncommitted path(s)" % len(tree.stdout.strip().splitlines()))
    lr = run(checks[1][0], cwd=ROOT)
    parts = lr.stdout.split()
    # W1328: this said "origin" but compared @{u}, which on 166 is the gate repo.  A push to
    # origin that skipped the gate therefore read as "ahead of origin" while origin already had
    # it -- name the branch that was actually compared.
    up = run(["git", "rev-parse", "--abbrev-ref", "@{u}"], cwd=ROOT).stdout.strip() or "@{u}"
    if len(parts) == 2 and parts[1] != "0":
        fails.append("%s commit(s) ahead of %s -- CI has never seen them" % (parts[1], up))
    if len(parts) == 2 and parts[0] != "0":
        fails.append("%s commit(s) behind %s" % (parts[0], up))
    remote = run(["git", "ls-remote", "origin", "HEAD"], cwd=ROOT)
    head = run(["git", "rev-parse", "HEAD"], cwd=ROOT)
    if remote.returncode == 0 and remote.stdout.strip() and head.stdout.strip():
        same = remote.stdout.split()[0] == head.stdout.strip()
        print("  remote HEAD == local HEAD: %s" % same)
        if not same:
            fails.append("origin tip differs from local HEAD (not pushed / different default branch)")
    # W1320: which ggml tree the shipped engine was compiled against, and whether the markers
    # inside engine/third_party/ tell the truth about it.  Runs on 166 only (it reads host paths);
    # the CI runner prints SKIP rather than pretending it checked.
    # W1321: --repo means "the source checkout" for every gate that reads code, and the deploy root
    # (which holds deploy/ + albus/) only ever enters as an extra ROOT for ref resolution.  Using
    # STRATA_LEDGER_REPO for both made ggml_home read a PIN.toml that does not exist (three FAILs, all
    # for the wrong reason) and made ledger_check crash in C1 -- caught by the second --status run.
    # W1425c: W1323 taught this block the same lesson once (w1303 -> w1322); the three paths now
    # come from deploy/CANDIDATE_POINTER.tsv + REBUILD_RECIPE.tsv, so an upgrade does not leave the
    # gate checking the previous engine's tree.
    _src = os.environ.get("STRATA_REPO") or str(ROOT)
    _ledger_root = os.environ.get("STRATA_LEDGER_REPO", "")
    _gb, _gh, _ge = ggml_probe_args()
    gh = run([PY, str(HERE / "ggml_home.py"), "--repo", _src,
              "--build", _gb, "--ggml-host", _gh, "--engine", _ge])
    if gh.returncode != 0:
        fails.append("ggml_home: " + (gh.stdout + gh.stderr).strip().replace("\n", " | "))
    else:
        print("  " + gh.stdout.strip().splitlines()[-1])

    # W1412/P1576: the live half of ci/WORKFLOW_STATE.tsv -- is each workflow actually switched on
    # in GitHub right now?  A manually disabled gate looks like a gate with nothing to do.
    wl = run([PY, str(HERE / "workflow_state.py"), "--repo", _src, "--live"])
    if wl.returncode != 0:
        fails.append("workflow_state --live: " + (wl.stdout + wl.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + wl.stdout.strip().splitlines()[-1])

    # W1365: the v0.2.30 merge produced a tree that does not compile, and every gate in this file
    # was green when it did -- none of them compiles the engine.  This one does not compile either;
    # it makes "a build exists for this tree" a row in a table that can be re-checked later
    # (ci/ENGINE_BUILD_EVIDENCE.tsv).  Two hosts answer two halves: the history is here, the
    # binaries are on the deploy host, so each side says SKIP for the half it cannot see.
    ebg = run([PY, str(HERE / "engine_build_gate.py"), "--repo", _src, "--allow-no-repo"])
    if ebg.returncode != 0:
        fails.append("engine_build_gate: " + (ebg.stdout + ebg.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + ebg.stdout.strip().splitlines()[-1])
    ebo = run([PY, str(HERE / "engine_build_gate.py"), "--artifact-only"])
    if ebo.returncode != 0:
        fails.append("engine_build_gate --artifact-only: "
                     + (ebo.stdout + ebo.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + ebo.stdout.strip().splitlines()[-1])
    # W1315: the real completeness run.  Required here, because this is the machine that owns the
    # ledger -- an absent ledger on 166 is a failure, not a skip.
    led = os.environ.get("STRATA_LEDGER", "/home/albus/strata166/deploy/PROGRESS.tsv")
    dep = pathlib.Path(led).parent
    extras = [os.environ.get("STRATA_LEDGER_EXTRA", "/home/albus")]
    if _ledger_root:
        extras.append(_ledger_root)
    # W1342/P1548: on 166 the ledger is here and the checkout is not, so C1/C2/C4 used to be red for
    # a reason that has nothing to do with the ledger ("not a git repository" / refs that only exist
    # in a tree this host does not have).  `ci/git_snapshot.py` writes the three facts next to the
    # ledger; when they are there, pass them.  No environment variable to remember, and their absence
    # degrades to the old behaviour instead of silently passing.
    snap = []
    for name, flag in (("gitlog.txt", "--git-log"),
                       ("tags_from_git.tsv", "--tags-from-git"),
                       ("tree.txt", "--tree-list")):
        sp = dep / name
        if sp.is_file():
            snap += [flag, str(sp)]
    if snap:
        print("  ledger snapshots: " + ", ".join(n for n, _ in
                                                 (("gitlog.txt", 0), ("tags_from_git.tsv", 0), ("tree.txt", 0))
                                                 if (dep / n).is_file()))
    lr = run([PY, str(HERE / "ledger_check.py"), "--ledger", led,
              "--register", str(dep / "params" / "PARAM_REGISTER.tsv"),
              "--tags-tsv", str(dep / "RELEASE_TAGS.tsv"),
              "--repo", _src,
              "--extras", os.pathsep.join(extras),
              "--require-live",
              "--require"] + snap)
    if lr.returncode != 0:
        fails.append("ledger_check: " + (lr.stdout + lr.stderr).strip().replace("\n", " | "))
    else:
        print("  " + lr.stdout.strip().splitlines()[-1])
    # W1356: the round-evidence matrix, read by the consumer that this round finally wrote.  Runs here
    # because both the matrix and the anchors live on the deploy host; the SKIP in --ci is honest about that.
    # W1359: the ref path said "behind 156" against a 4-day-old ref while upstream had released v0.2.30 and
    # moved 25 commits further on.  Ask the server; fall back to the ref only to say it is stale.
    ugg = run([PY, str(HERE / "upstream_gap.py"), "--github"])
    if ugg.returncode != 0:
        print("  UPSTREAM_GAP: the API path needs a token; falling back to the local ref (which may be stale)")
        ugg = run([PY, str(HERE / "upstream_gap.py"), "--root", _src])
    if ugg.returncode != 0:
        fails.append("upstream_gap: " + (ugg.stdout + ugg.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + ugg.stdout.strip().splitlines()[-1])
    # W1379/P1637: the third root, same as accept_spec gets -- the matrix anchors into albus/,
    # whose root on the deploy host is /home/albus, not strata166.  Without it every albus/ anchor
    # was "not under any given root" even after the file was mirrored there.
    _evroot0 = os.environ.get("STRATA_EVIDENCE_ROOT", "/home/albus")
    ev = run([PY, str(ROOT / "tools" / "audit_round_evidence.py"),
              "--matrix", str(dep / "ROUND_INTEGRITY.tsv"), "--ledger", led,
              "--root", _src, "--root", str(dep.parent), "--root", _evroot0,
              # the W1072..W1159 anchors live in the governance archive (4.1 GB, workspace host), so on the
              # deploy host A1 can only be reported as UNVERIFIABLE -- a count in the summary line, never a pass
              "--allow-missing-anchors"])
    if ev.returncode != 0:
        fails.append("audit_round_evidence: " + (ev.stdout + ev.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + ev.stdout.strip().splitlines()[-1])
    # W1358: read the real ledger's accept column on the host that owns it.  Two roots because the ledger
    # lives in deploy/ and the code in the checkout -- a predicate may name either.
    # W1378/P1636: the third root.  Evidence cited as albus/... lives in the deploy host's mirror
    # /home/albus/albus, so its root is /home/albus -- NOT dep.parent (/home/albus/strata166),
    # which is where this used to look, making every albus/ predicate "under no given root".
    _evroot = os.environ.get("STRATA_EVIDENCE_ROOT", "/home/albus")
    ac = run([PY, str(HERE / "accept_spec.py"), "--ledger", led,
              "--root", _src, "--root", str(dep.parent), "--root", _evroot])
    if ac.returncode != 0:
        fails.append("accept_spec: " + (ac.stdout + ac.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + [l for l in ac.stdout.strip().splitlines() if l.startswith("ACCEPT:")][-1])
    # W1410/P1589: R4/R7 are only as strong as the ratchet files' own history -- lowering `floor` or
    # appending an id to ACCEPT_LEGACY in the same commit used to pass both rules.  Check the files
    # against every revision that touched them, and legacy against the closed NO_ACCEPT rows here.
    arr = run([PY, str(HERE / "accept_ratchet.py"), "--ledger", led, "--repo", _src])
    if arr.returncode != 0:
        fails.append("accept_ratchet: "
                     + (arr.stdout + arr.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + arr.stdout.strip().splitlines()[-1])
    # W1387/P1437: the real report gate.  accept_spec checks the ledger; nothing checked the
    # four-section report the newest FULL_ROUND row names.  The matrix lives next to the ledger
    # and the report lives in the evidence mirror (/home/albus/albus/w####/reply.md), so every
    # root accept_spec gets is passed here too.
    _rg = run([PY, str(HERE / "report_gate.py"), "--check",
               "--matrix", str(dep / "ROUND_INTEGRITY.tsv"),
               "--root", _src, "--root", str(dep.parent), "--root", _evroot0])
    if _rg.returncode != 0:
        fails.append("report_gate: " + (_rg.stdout + _rg.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + _rg.stdout.strip().splitlines()[-1])
    # W1378/P1636: existence leg only -- the deploy host holds the mirror, not the source, so it
    # can say "the cited file is here" and not "and it is the byte that was written".  The compare
    # leg runs where the evidence is written (Windows): ci/evidence_mirror.py --check / --sync.
    evc = run([PY, str(HERE / "evidence_mirror.py"), "--ledger", led,
               "--dest-only", "--dest", _evroot, "--quiet"])
    if evc.returncode != 0:
        fails.append("evidence_mirror: " + (evc.stdout + evc.stderr).strip().replace("\n", " | ")[-400:])
    else:
        print("  " + evc.stdout.strip().splitlines()[-1])
    mr2 = run([PY, str(HERE / "mirror_refresh.py"), "--check"])
    if mr2.returncode != 0:
        fails.append("mirror_refresh --check: " + (mr2.stdout + mr2.stderr).strip().replace("\n", " | ")[-300:])
    else:
        print("  " + mr2.stdout.strip().splitlines()[-1])
    ps = HERE / "repack_ab" / "PORT_STATUS.md"
    if ps.is_file():
        line = [l for l in ps.read_text(encoding="utf-8").splitlines()
                if "PRODUCTION_PORT" in l]
        print("  " + (line[0].strip() if line else "PORT_STATUS: no PRODUCTION_PORT line"))
    return fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ci", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--self-test", action="store_true",
                    help="the same fixture corpus --ci runs, announced as a self-test so a ledger "
                         "row can name it as its acceptance (it runs no host-only check)")
    ap.add_argument("--report")
    ap.add_argument("--self-proof", action="store_true",
                    help="run this gate's own fixtures under the repository snapshot, and fail if the "
                         "repository moved: the check that proves every check is read-only (W1362)")
    a = ap.parse_args()
    if a.status:
        # W1379/P1637: run from the deploy root's copy of ci/ (the 166 layout: /home/albus/strata166/ci)
        # and every tool that derives its root from __file__ looks at /home/albus/strata166 -- no
        # engine/, no .github/, no .git -- so `--status` reported 10 failures of which 6 were only
        # "this is not the checkout".  The checkout's copy is the same bytes (mirror_check proves it)
        # but its __file__ is the repository.  Re-exec there when STRATA_REPO names one.
        want = ROOT / "ci" / "round_gate.py"
        if want.is_file() and want.resolve() != pathlib.Path(__file__).resolve():
            # chdir too: a checker that shells out to git without an explicit cwd (mirror_refresh
            # --check does) otherwise reads whichever directory the caller happened to stand in --
            # on 166 that was the deploy root, not a repository, and it reported "not a git
            # repository" as a data failure.
            os.chdir(str(ROOT))
            os.execv(sys.executable, [sys.executable, str(want)] + sys.argv[1:])
    if a.self_proof:
        hp = HERE / "hook_isolation.py"
        if not hp.is_file():
            print("ROUND_GATE SELF-PROOF: FAIL (ci/hook_isolation.py is missing)")
            return 1
        r = run([PY, str(hp), "--", PY, str(HERE / "round_gate.py"), "--self-test"])
        out = (r.stdout + r.stderr).strip()
        print("\n".join(out.splitlines()[-4:]))
        print("ROUND_GATE SELF-PROOF: " + ("PASS" if r.returncode == 0 else "FAIL"))
        return r.returncode
    if a.report:
        r = run([PY, str(HERE / "report_lint.py"), a.report])
        print(r.stdout.strip() or r.stderr.strip())
        return r.returncode
    if a.self_test:
        # W1358: 15 ledger rows cite round_gate as the thing they built, and this gate had no self-test
        # to name -- so those rows could not state anything checkable.  The corpus --ci runs *is* the
        # self-test: it runs every component's fixtures and prints SKIP for host-only checks.  Naming it
        # is what makes it addressable; the work is unchanged.
        fails = ci()
        if fails:
            print("ROUND_GATE SELF-TEST: FAIL (%d)" % len(fails))
            for f in fails:
                print("  -", f)
            return 1
        print("ROUND_GATE SELF-TEST: PASS")
        return 0
    fails = status() if a.status else ci()
    if fails:
        print("ROUND_GATE: FAIL (%d)" % len(fails))
        for f in fails:
            print("  -", f)
        return 1
    print("ROUND_GATE: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
