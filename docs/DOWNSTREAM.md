# Downstream: gfx906 / MI50 维护说明
> **W1381 口径注记**：本件下方「rebase，不 merge」「以 upstream/main 为锚」等是 2026-11 时点的历史方案快照；W1374b 起本树同步上游的实践是 merge 提交（W1363 `56eef88f4`、W1374b `e70ee4cc1`，父提交可复核），操作口径以 `strata-upstream-sync` 技能（W1381 重写）与 `ci/strata-ci watch` 的输出为准。
> **源码分支纪律（W1079/B1 前置 7）**：唯一源码分支 = `gfx906/mi50`；`ci/**` 只作证据，不得构建。`ci/build.sh`/`ci/deploy.sh` 分支断言非主线即拒（`--allow-non-mainline` 显式豁免并登记）。

本仓是 [Niko1221/Strata](https://github.com/Niko1221/Strata) 的**下游厂商分支**：
我们跟随上游，但**不向上游提交 commit、不提 PR**。上游对本仓是只读的
（`remote.upstream.pushurl = DISABLED-no-push-to-upstream`）。

## 当前锚点（W1073，2026-11-09 更新；下方旧表为 2026-11-01 v0.2.9 时点快照，数字不再维护）

| 轴 | 锚点 |
|---|---|
| Niko 轴（git rebase） | 上游 main = `146df3c46873`（`git rev-list --left-right --count upstream/main...gfx906/mi50` = 0/92）；机制 rebase 禁 merge；remote 单一真值 = `upstream`（`ghup` 为同 URL 重复 remote，W1073 起移除） |
| llama.cpp 轴（pin + 补丁梯子） | 默认 pin `3cf03257`（b11062）；生产复合 pin **b12180 = bcb01528 + mmq\* @ 4c1004c**；单一来源 `ci/lcpp_picks/PIN.toml`（W1073/A1）；上游最新 tag b12213 只追踪不跟装 |

### 编码契约（W1073/A5；Chromium/Vivaldi 惯例，降 rebase 冲突面）

1. 新 include 放在上游声明之后，不插队；2. 新成员函数 append 到类末尾；3. 本仓补丁的起点/终点用空行标记；4. 保留上游原有缩进与风格；5. 不碰上游的翻译/本地化文件。

### 治理台账（W1073/A2；CAR 纪律：ID / 状态 / 证据，关闭须客观证据）

| ID | 状态 | 证据 |
|---|---|---|
| A33-1 / M2 / M10 | DONE | gate.py R80 参数化 + 提交（W1073 commits；exe 映射由 repo 路径派生 + STRATA_DATA_BIN 覆盖；--source-only 显式注记 deploy-time-only） |
| M3 / M4 | DONE | round_gate worktree-safe hooks + README W1046 节合回（W1073 commit） |
| P594 账洞 x2（build 路径漂移、末条 tag=-） | OPEN（批 2 补账） | prod_history.tsv retro 行自述 "tag unrecorded, not fabricated" |
| G12 remote 统一 | DONE | 移除重复 remote ghup（同 URL），留 upstream |
| A6 / G11 workflow SHA pin（19 uses 全 pin + 0 浮动 ref 核验） | DONE | W1074 commits（5 条映射 SHA 经双接口交叉验证）；sha_pinning_required 开关待 CI 绿后置 |
| A7 / G3b hooks 入 git + hooksPath | DONE | .githooks/ 入库（W838 护栏原样）、core.hooksPath=.githooks、install-hooks.sh 瘦身引导 |
| P594-1 build 路径漂移（cf2ba243 != 05330748） | OPEN | hc4b 构建树全盘扫描 0 命中（probe-flow 产物已失），prov/2 fail-closed 生效；解除条件=P604 重建后装机、ledger 新行齐 |
| P594-2 末条 tag=- | DONE | mi50-0.2.11-r33-15 追溯标注于 03509d1b + retro 行补记（W1074） |
| G15 EXPECTED_FAIL 机制 | DONE | deploy/EXPECTED_FAIL.tsv + round_close 豁免（登记 EXP-0001 source_provenance:checkD）+ 双负向自测 |
| G5 备份重建五步 | DONE | 当日 bundle + gate 裸库 fetch + 离机副本（D:/strata-backup）+ cron 23:3 + 首次演练回执 DRILL_RECEIPTS.log |
| M5 gpu-gate.yml 迁主线（branches 改 mi50、GDN_PP 删步、checkout SHA pin） | DONE(迁移) | W1075 commit；SECURITY BOUNDARY 保留；runner 实测转绿挂运行验证 |
| GDN_PP 3-case gate 重设计 | OPEN | 原脚本只在冻结件 ci/workbuddy/albus/w1060/，挂载指向待删树（pr/k10）；解除条件=P604 后从冻结件提取+参数化+跑绿再回插 |
| M9 bench 结果 6 文件回 docs/benchmarks/ | DONE | W1075 commit（BUILD/README/engine-timing/needles/speed.json/speed.py） |
| ghrunner 镜像同步源改主线（前置③） | DONE | 同步源 pr/k10 → pr/strata-fork（W1075 命令实测）；技能坑 5 同步更新 |
| M11 / G10 deploy_gate 双实现收敛（D1-D7 单实现，tools/=ci/ 同字节） | DONE | W1075：md5 双边 441e5019…；自测 14/14（含 D7 负向）；负向 REFUSE + 正向 D1/D2/D7 绿实测；166 两数据源 CI_RUNS/REBUILD_RECIPE/SOURCE_PROVENANCE 补齐 |
| M5 GPU gate runner 实测转绿 | DONE | run #16 success（a43e26b21，自托管 gfx906）；历史 #12/13 绿、#14/15 GDN_PP 红、#16 迁移后绿 |
| M7 冻结归档（provenance 5 件 + workbuddy 4552 冻结镜像 + 账本快照 + 报告 47 件） | DONE | W1076：`docs/audits/2026-11-10-m7-freeze/` 58 条 manifest sha256 全验 PASS；workbuddy tar 24,079,509B 入制品库 `/home/albus/strata166/archive/m7-20261110/` + 本机 + `D:/strata-backup` 三份 md5 一致 |
| M11 收尾修正（W1075 追加） | DONE | 合并后补 reg_allowed 缺表守卫（显式覆盖 fail-closed、缺表回空名单）+ `_state()` D7 数据主页 `deploy/` 候选；md5 双边 `8c54a4d3…`、自测 15/15（第 15 用例=D5 缺表守卫）；commit 68cdefbcf |
| G5 离机腿勘误（W1076） | DONE | 「离机副本（D:/strata-backup）」实测=166 同机 `/home/albus/D:/strata-backup`（shim 路径病形状），**非真离机**；修复=脚本腿改名 nearcopy（同机近拷，诚实命名）+ 本机 `D:/strata-backup` 每日拉取自动化（真离机，两机分离）；M7 制品三份 md5 已验 |
| M1 引擎批 hunk 复核（4 提交全裁定，零合并窗口） | DONE | W1077：①R90-S3（0307837be/999b91214→**bfaf7aa6d** 直系祖先，patch-id ef259c9d 同对）**COVERED**，J_best/new_pool_for_device/GGML_PREC_Q8 语义主线存活（5+8+1+26 处）；②get_config 8 sites（537200312）**N/A pin 族适配**——主线签名带 `prec_src1`（8a1a9b5.patch 定义面）、生产基 03509d1b 编译运行实证，删参合入必炸；③pin→b12110+mmq@4c1004c（fa8e67618→**82f1e5257** 直系祖先）**COVERED**；④align 生产基（4fc85a534）**ARCHIVE-ONLY**——fused_gr.cu/qsa_decode_attn.cu blob 逐字节=03509d1b（864400ac/738d14fb） |
| M1 源→新 sha 映射 | DONE | 0307837be→bfaf7aa6d（999b91214 同 patch-id ef259c9d）；fa8e67618→82f1e5257；537200312→无对应（API 代际不同，主线以 1dd96bfd4 unify the API generation 固化其代际）；4fc85a534→无（即生产基 03509d1b，归档）。复写链 patch-id 三型漂移实测（ef259c9d/b0a90081/7a1a0e3c），认件以血缘+符号为准（W1063 A31-26 同则） |
| M1 交叉对账（m1-hunk-review 子代理报告并入，W1077） | DONE | 判定同向（2 COVERED/2 ARCHIVE-ONLY/0 合并）；语义行 sorted +/- md5 48f94da8 证复写链内容逐字同（patch-id 漂移纯上下文：主线循环 kMmqTileColsMax vs 分支 128/8）；「8 sites」口径更正=5 hunks+3 未动调用点；条目 4 三方 blob 全等=合并空操作（承接件 101ad1494/5c1b3fe6d）；M1 清单外引擎件 5 件登记：30e42ca81（dropped mul_mat_q_case prec，方向与主线相反，建议归档）/af797b900/c39e85ea7/0e7a549d8/d9c305b0e，处置随批 5 |
| M1 补充核查（m1-hunk-review 第二轮，W1077） | DONE | build 产物双 API 族实锤：build-r28 mmq.cuh:236 get_config 无 prec（537200312 适配件所指族）vs build-r29b mmq.cuh:238 带 const ggml_prec prec_src1（现行 b12180+mmq@4c1004c 族）——条目 2 定案 ARCHIVE-ONLY/NOT-APPLICABLE，合入必炸编译；1dd96bfd4 动作=补齐第 6 处 prec；条目 1/3 补核通过（回退族 689ca0982/c2e0d97a6 均非主线、实验臂；82f1e5257 后像 5/6 文件与主线逐字节同）；W1063 表勘误×2（J_best→44d71a8f5、overlay 0e7a549d8 非主线）已立横幅；新映射 30e42ca81→ec0179e2b、c39e85ea7→44d71a8f5；537200312+689ca0982 结对归档「3cf03257 适配族」带 pin 族适用标注 |



## 锚点（历史快照：2026-11-01 v0.2.9 时点，逐字保留）

| 项 | 值 |
|---|---|
| 基于上游 | **v0.2.9** = `c62d5e3a15b40ea51c96aae9e8d36928965f53ab` |
| 长期分支 | `gfx906/mi50`（版本号不进分支名） |
| 发布 tag | `mi50-0.2.9-r15`（每个提交一个 tag，见 `git log --decorate`） |
| 生产引擎 | `strata-0.1.55i`（`/data/bin/`，镜像 `strata-gfx906:0.2.9-101`） |
| 与上游距离 | 落后 **0** / 领先 **24**（`git rev-list --left-right --count upstream/main...gfx906/mi50`）——**这是提交数不是改动量，拆解见下一节** |

## 领先上游的 24 个提交到底是什么（2026-11-01 21:0x 核对）

「领先 24」是**提交数**，不是改动量，更不是「改了 24 处引擎」。按「到底改了什么」拆开：

| 类别 | 条数 | 说明 |
|---|---:|---|
| **改引擎（会进二进制）** | **2** | `901e6b0a` 重放（arch-defaults 表 + W839 调用点 + swizzle 扩到 kv_mode 3 + `SELECT_SIMT=2` + rocBLAS 接线 + `dflash2` 的 `STRATA_USE_HIP` 局部定义）、`f8bfcd6d` MMVQ wave-rows 实测表 |
| 只加注释（`src/` 里一行逻辑没变） | 1 | `20e2d7c9`：`fused_gr.cu` 里 5 行注释（Q8_0 是 34 字节块，取 32 位 q 会半对齐） |
| 服务端 Python | 1 | `c3574d42` telemetry 采样线程引用（修 `gfx906/*` 的 CI 红，不影响吞吐） |
| CI / 探针脚本 | 10 | `ci/` 与 `.github/`，跑在 166 或 GitHub，**不进二进制** |
| 纯文档 | 6 | `docs/` |
| 文档 + 探针混合 | 4 | 结论进 docs、工具进 ci/ |

净差异：**41 文件 +3472 −13**。按目录分：`ci/` **21 文件 +2362**、`docs/` **+573**、`.github/` **+201**、
`serve/` +66 −3，**引擎面（`src` + `include` + `CMakeLists.txt`）= 11 文件 +270 −10**。

> **「好多都回滚了」没有被提交数吃掉**：24 个提交累计 +3515/−56，净 +3472/−13 ⇒ 只有 **43 行**被后来的提交改写，
> 而且都在探针脚本内部。**没有一条引擎改动是先加后删的**。被撤回的 R34（LDS 零冲突）、R35（dp4a 归因）、
> R41/C4（前缀不复用）、R23（幅度）等结论，从头到尾只活在 docs 与探针注释里，从未成为可执行改动。

**rebase 时真正要重放的是 4 条**，其余 20 条都是下游新增文件（跟着走即可，不与上游冲突）：
`901e6b0a`（12 文件，冲突面最大）→ `f8bfcd6d` → `c3574d42` → `20e2d7c9`。

复算（不需要问任何人，随时可跑）：

```bash
git rev-list --count v0.2.9..HEAD                              # 24
git diff --shortstat v0.2.9..HEAD                              # 41 files changed, +3472 -13
git log --oneline v0.2.9..HEAD -- src include CMakeLists.txt   # 3（其中 1 条只加注释）
git log --numstat --format='' v0.2.9..HEAD | awk '{a+=$1;d+=$2} END{print a, d}'   # 3515 56：有无"先加后删"
```

**命名债（本轮发现）**：`perf(decode):` 那 5 条**并没有改引擎**（只写 docs + `ci/probe/`），
读 `git log` 时极易被当成性能补丁。今后「只加探针/只写结论」的提交一律用 `probe(...)` / `docs(...)`，
`perf(...)` 只留给真的改了可执行路径的提交。

## 下游提交台账（rebase 时逐条重放；被上游吸收的立刻删）

| 序 | 提交 | 为什么 | 怎么验 |
|---|---|---|---|
| 1 | `docs: hipBLASLt on gfx906 (MI50) …` | 20 轮调查记录，结论 DONE_NEG（结构等价 + 上游路径未维护） | 文档 |
| 2 | `gfx906: replay the 0.2.8 local patches onto v0.2.9` | 0.2.8 线已验证的 gfx906 改动整体重放到 0.2.9（内容见下表） | 引擎起得来、48 层全 MMQ、decode 47 tok/s 量级 |
| 3 | `gfx906: rows-per-wavefront table for the Q8_0 wave kernel` | 单请求 decode 走投机验证窗口（ncols>1），wave kernel 每波只算 1 行，激活与 dp4a 不跨行共享 | 9 形状 × ncols 1/6 逐位 `diff=0`；同镜像 A/B **+4.0%** |
| 4 | `docs: downstream maintenance note` | 本文件 | 文档 |
| 5 | `serve/telemetry: keep the sampler thread references` | 我们的 PCIe 带宽补丁把 `self._thread = Thread(...)` 改成了匿名线程；v0.2.9 新增的 `test_responses.NoLeakedSampler` 读这个属性判"停服后采样线程结束"，属性为 `None` ⇒ CI 在每条 `gfx906/*` 上红（`main` 绿）。`close()` 现在 join 两个采样线程 | 容器内两臂：`.w863bak` **FAIL**（报错与 CI 逐字一致）/ 修复版 **OK**；CI 见 run 41288894503 |
| 6 | `ci: narrow the two push-triggered workflows` | 只在 `main` / `gfx906/mi50` / `ci/**` 上跑 push，加 `concurrency` 取消旧 run；tag push 不再触发（测的还是已测过的代码）。`paths` 未改，rebase 时最多 4 行冲突 | 见 `deploy/CI_CD_POLICY.md`；push 一次即可看到新触发生效 |
| 7 | `ci: add the downstream gate and the upstream watcher` | 新增 3 个文件（**不改上游任何文件**）：`ci/gate.py`（配置面检查）、`downstream-gate.yml`（每次改 `src/`/`include/`/`CMakeLists.txt` 就跑）、`upstream-watch.yml`（每日查上游差距，开/更新一个 issue） | `strata-ci check` 在 166 上 18 项全过；GitHub run 45cee350 **success** |
| 8 | `ci(watch): check out gfx906/mi50 explicitly` | `schedule`/`workflow_dispatch` 只跑**默认分支上存在**的 workflow，所以 `main` 上放了一份副本；副本必须显式 checkout 主线，否则它比较的是 `main`（永远 0 落后） | 手动 dispatch run 41291722718 **success**，日志 `BEHIND: 0` |

### 提交 2 里打包的历史通用修复（**已并入主线，来源分支已归档**）

| 原分支 | 内容 | 归档 tag | 现状 |
|---|---|---|---|
| `amd-monitor-name-consistency` | AMD 板名容量校验（`serve/telemetry.py`） | `archive/amd-monitor-name-consistency` | 逻辑已在主线（`telemetry.py` 读 `product_name` 并按显存校正容量） |
| `amd-monitor-pcie-link` | PCIe 代际识别（Monitor 图块） | `archive/amd-monitor-pcie-link` | 已在主线 |
| `gfx906-cpu-share-guard` | prefill 的 `arm_cpu_share` 误走 CUDA 分支 | `archive/gfx906-cpu-share-guard` | 已在主线 |
| `web-sparkline-axis-floor` | 迷你折线图纵轴下限 | `archive/web-sparkline-axis-floor` | 已在主线 |
| `gfx906-build-fixes-402` | q6_k MMQ 在 gfx9 下没编（CMake） | `archive/gfx906-build-fixes-402` | 上游重构 CMake 后 `_strata_mmq_types` 无条件含 `q6_k`；`libstrata_mmq.a` 里确有 `mmq-instance-q6_k.cu.o` |

> 这 5 条都不含硬件专属逻辑，本来该上游化；本仓不提 PR，所以靠「重放补丁」传递。
> **rebase 后必须逐条确认它们还在**（`git grep` 关键行即可），这是这套模式最脆的环节。

> 上表只列到第 8 条，因为**第 9 条起是探针/文档批次**（22 条，见「领先上游的 24 个提交到底是什么」一节）：
> 它们全是下游新增文件，rebase 不需要逐条决策，也不会与上游冲突。

## 归档记录（2026-11-01，14 条 → 4 条）

| 删除的分支 | 归档 tag | 理由 |
|---|---|---|
| `gfx906/0.2.9-mi50` | `archive/gfx906-0.2.9-mi50` | 旧命名的副本（= `gfx906/mi50` 少一个 docs 提交） |
| `gfx906/0.2.8-mi50` | `archive/gfx906-0.2.8-mi50` | 上一条线，内容已并入主线 |
| `gfx906/hipblaslt-vega20` | `archive/gfx906-hipblaslt-vega20` | 实验已结（DONE_NEG） |
| `gfx906/mmq-plan-banner` | `archive/gfx906-mmq-plan-banner` | R17 诊断 banner，结论已拿到 |
| `gfx906/routed-stream` | `archive/gfx906-routed-stream` | R5/#4283 判否（REJECT） |
| 上面 5 条通用修复 | 各自 `archive/*` | 内容已在主线 |

保留：`gfx906/mi50`（主线）、`main`（上游镜像 + docs）、`bench-mi50-32gb-262k`（社区数据）、`rc/0.1.30`（上游的 rc）。
| 发布 tag | `mi50-0.2.9-r1` |
| 生产引擎 | `strata-0.1.55h`（md5 `9a2ff8742f9918f657a468a7baeb177c`） |
| 与上游距离 | 落后 **0** / 领先 10（`git rev-list --left-right --count upstream/main...gfx906/mi50`） |

## 下游提交台账（rebase 时逐条重放；被上游吸收的立刻删）

| 序 | 提交 | 为什么 | 怎么验 |
|---|---|---|---|
| 1 | `docs: hipBLASLt on gfx906 (MI50) …` | 20 轮调查记录，结论 DONE_NEG（结构等价 + 上游路径未维护） | 文档 |
| 2 | `gfx906: replay the 0.2.8 local patches onto v0.2.9` | 0.2.8 线已验证的 gfx906 改动整体重放到 0.2.9（内容见下表） | 引擎起得来、48 层全 MMQ、decode 47 tok/s 量级 |
| 3 | `gfx906: rows-per-wavefront table for the Q8_0 wave kernel` | 单请求 decode 走投机验证窗口（ncols>1），wave kernel 每波只算 1 行，激活与 dp4a 不跨行共享 | 9 形状 × ncols 1/6 逐位 `diff=0`；同镜像 A/B **+4.0%** |
| 4 | `docs: downstream maintenance note` | 本文件 | 文档 |
| 5 | `serve/telemetry: keep the sampler thread references` | 我们的 PCIe 带宽补丁把 `self._thread = Thread(...)` 改成了匿名线程；v0.2.9 新增的 `test_responses.NoLeakedSampler` 读这个属性判"停服后采样线程结束"，属性为 `None` ⇒ CI 在每条 `gfx906/*` 上红（`main` 绿）。`close()` 现在 join 两个采样线程 | 容器内两臂：`.w863bak` **FAIL**（报错与 CI 逐字一致）/ 修复版 **OK**；CI 见 run 41288894503 |
| 6 | `ci: narrow the two push-triggered workflows` | 只在 `main` / `gfx906/mi50` / `ci/**` 上跑 push，加 `concurrency` 取消旧 run；tag push 不再触发（测的还是已测过的代码）。`paths` 未改，rebase 时最多 4 行冲突 | 见 `deploy/CI_CD_POLICY.md`；push 一次即可看到新触发生效 |
| 7 | `ci: add the downstream gate and the upstream watcher` | 新增 3 个文件（**不改上游任何文件**）：`ci/gate.py`（配置面检查）、`downstream-gate.yml`（每次改 `src/`/`include/`/`CMakeLists.txt` 就跑）、`upstream-watch.yml`（每日查上游差距，开/更新一个 issue） | `strata-ci check` 在 166 上 18 项全过；GitHub run 45cee350 **success** |
| 8 | `ci(watch): check out gfx906/mi50 explicitly` | `schedule`/`workflow_dispatch` 只跑**默认分支上存在**的 workflow，所以 `main` 上放了一份副本；副本必须显式 checkout 主线，否则它比较的是 `main`（永远 0 落后） | 手动 dispatch run 41291722718 **success**，日志 `BEHIND: 0` |

### 提交 2 里打包的历史通用修复（**已并入主线，来源分支已归档**）

| 原分支 | 内容 | 归档 tag | 现状 |
|---|---|---|---|
| `amd-monitor-name-consistency` | AMD 板名容量校验（`serve/telemetry.py`） | `archive/amd-monitor-name-consistency` | 逻辑已在主线（`telemetry.py` 读 `product_name` 并按显存校正容量） |
| `amd-monitor-pcie-link` | PCIe 代际识别（Monitor 图块） | `archive/amd-monitor-pcie-link` | 已在主线 |
| `gfx906-cpu-share-guard` | prefill 的 `arm_cpu_share` 误走 CUDA 分支 | `archive/gfx906-cpu-share-guard` | 已在主线 |
| `web-sparkline-axis-floor` | 迷你折线图纵轴下限 | `archive/web-sparkline-axis-floor` | 已在主线 |
| `gfx906-build-fixes-402` | q6_k MMQ 在 gfx9 下没编（CMake） | `archive/gfx906-build-fixes-402` | 上游重构 CMake 后 `_strata_mmq_types` 无条件含 `q6_k`；`libstrata_mmq.a` 里确有 `mmq-instance-q6_k.cu.o` |

> 这 5 条都不含硬件专属逻辑，本来该上游化；本仓不提 PR，所以靠「重放补丁」传递。
> **rebase 后必须逐条确认它们还在**（`git grep` 关键行即可），这是这套模式最脆的环节。

> 上表只列到第 8 条，因为**第 9 条起是探针/文档批次**（22 条，见「领先上游的 24 个提交到底是什么」一节）：
> 它们全是下游新增文件，rebase 不需要逐条决策，也不会与上游冲突。

## 归档记录（2026-11-01，14 条 → 4 条）

| 删除的分支 | 归档 tag | 理由 |
|---|---|---|
| `gfx906/0.2.9-mi50` | `archive/gfx906-0.2.9-mi50` | 旧命名的副本（= `gfx906/mi50` 少一个 docs 提交） |
| `gfx906/0.2.8-mi50` | `archive/gfx906-0.2.8-mi50` | 上一条线，内容已并入主线 |
| `gfx906/hipblaslt-vega20` | `archive/gfx906-hipblaslt-vega20` | 实验已结（DONE_NEG） |
| `gfx906/mmq-plan-banner` | `archive/gfx906-mmq-plan-banner` | R17 诊断 banner，结论已拿到 |
| `gfx906/routed-stream` | `archive/gfx906-routed-stream` | R5/#4283 判否（REJECT） |
| 上面 5 条通用修复 | 各自 `archive/*` | 内容已在主线 |

保留：`gfx906/mi50`（主线）、`main`（上游镜像 + docs）、`bench-mi50-32gb-262k`（社区数据）、`rc/0.1.30`（上游的 rc）。

## 规矩

1. **只 fetch 上游，永不 push 上游**；分支与 commit 只在本仓。
2. **rebase，不 merge**：上游发新版就 `git rebase upstream/main`，保持薄补丁栈。
3. **分支名不带版本号**；版本信息进 tag（`mi50-<上游版本>-r<N>`）。
4. 补丁必须进本表；合并上游后逐条核对，能删的立刻删。
5. 二进制 / bench 副本 / `*.bak` **不进仓库**（放 `/home/albus/strata166/w863/`）。
6. 生产只跑「发布 tag 对应的 HEAD」；未打 tag 的提交不进生产。
7. **分支用完即归档删**：打 `archive/<名字>` tag 后删远端与本地，别让影子分支堆着。

## CI（GitHub Actions）

上游的 CI 是**租来的**：它替我们守"补丁有没有破坏上游行为"，代价是我们得让它跑得对。

- **会冒烟的两条**：`terminal-minimal-server`（服务端 Python 套件，1298 个用例）和
  `terminal-portable-monitor`（监控客户端，ubuntu + windows 矩阵）。
- **触发收窄**：`push` 只在 `main` / `gfx906/mi50` / `ci/**` 上跑；`tag` 不触发；
  `concurrency` 取消同分支的旧 run。要在一个实验分支上要 CI，就开 `ci/<名字>`。
- **红灯判据**（按序）：① `main` 绿而本分支红 ⇒ 我们的补丁，必修；② 失败在
  `Install pinned runtime requirements` ⇒ 依赖/网络，别改代码；③ 报错是
  `AssertionError: unexpectedly None` ⇒ 优先怀疑我们删了上游新代码依赖的属性。
- **不屏蔽、不 job 级重试、不删测试**：这个门是唯一能发现"改 `serve/` 改坏了"的机器证据。
- **未覆盖**：`src/` / `CMakeLists.txt` 不在任何 workflow 的 `paths` 里 ⇒ **引擎内核改动零 CI**。
  静态门（形状表 / `getenv` 存在性）可作为下一步；真机编译与逐位等价需要 self-hosted runner。

### 仓库设置层（不在 git 里，clone 看不到）

2026-11-01 把 6 个与下游无关的 workflow 设为 `disabled_manually`
（`PUT /repos/{owner}/{repo}/actions/workflows/{id}/disable`，一条调用可逆）：

| 禁用的 | 为什么 |
|---|---|
| `Docker images` | 推的是 `ghcr.io/niko1221/strata`（上游 namespace），fork 里无意义 |
| `Intake` | 上游 issue/PR 治理；**带每日 cron**，会在 fork 上每天扫一次 issue |
| `Reopen` / `Title area` / `Scripts test` | 同上，都是 PR/issue 流程，我们不发 PR |
| `Metal build` | macOS PR 构建，我们没有 mac 改动 |

保留 active：`Minimal serving runtime`、`Portable monitor client`。
恢复任意一条：把 `disable` 换成 `enable` 即可。

> **不要改成"删文件"**：删文件就是一个下游补丁，每次 `rebase upstream/main` 都要解冲突，
> 也收不到上游以后对这些 workflow 的改进。设置层才是 fork 管 CI 的正确位置。

> ⚠️ **不要打开**仓库设置里的 `sha_pinning_required`。上游全部 workflow 用的是 `@v7` / `@v4` tag，
> 一旦强制 SHA pinning，这两条测试 workflow 会立刻全红——而我们不改上游文件。
> 这是"看起来更安全、实际把自己锁死"的选项。

完整过程与反证数据：`deploy/CI_CD_POLICY.md`（工作区文档，不进仓库）。

### 自动化在哪里（2026-11-01 建好）

| 位置 | 做什么 | 入口 |
|---|---|---|
| GitHub（no GPU） | 配置面静态门：R 表形状/取值、`getenv` 真存在、`-DNDEBUG`、hip_compat 路径、备份文件、台账锚点 | `ci/gate.py --source-only`，workflow `Downstream gate` |
| GitHub（no GPU） | 每日 09:23 CST 比较 `gfx906/mi50` 与 `upstream/main`，有差距就开（或更新）一个 `upstream-watch` issue，追平后自动关闭 | workflow `Upstream watch`（`main` 上有副本，因为 schedule 只认默认分支） |
| 166 | 同一份门 + 构建树 + 生产 config，共 18 项 | `/home/albus/strata166/ci/strata-ci check` |
| 166 | 单 TU 编译 → 部署 → 重启 → 健康门 → 台账 | `strata-ci build` / `deploy --apply` / `rollback --last` |

**上游监视故意不自动 rebase**，三条理由都是硬约束：
① 用 `GITHUB_TOKEN` 推的 commit **不会触发任何 workflow**，CI 不会跑，分支会"看着绿其实没测"；
② 我们的 rebase 改写历史，推主线必须 force-push，无人值守做这件事就是在赌主线；
③ rebase 之后必须重编 + 逐位等价，而云端 runner 没有 GPU。
所以自动化只到"发现 + 提醒"，rebase 留给 `strata-ci watch && git rebase upstream/main`。

> 部署门用工具强制，不靠记性：`strata-ci deploy` 在 `HEAD` 没有 `mi50-*` tag 时直接拒绝（已实测）。

## 跟随上游（四步）
4. 补丁必须进上表；合并上游后逐条核对，能删的立刻删。
5. 二进制 / bench 副本 / `*.bak` **不进仓库**（放 `/home/albus/strata166/w863/`）。
6. 生产只跑「发布 tag 对应的 HEAD」；未打 tag 的提交不进生产。
7. **分支用完即归档删**：打 `archive/<名字>` tag 后删远端与本地，别让影子分支堆着。

完整过程与反证数据：`deploy/CI_CD_POLICY.md`（工作区文档，不进仓库）。

## 跟随上游（四步）

```bash
cd /home/albus/strata166/pr/strata-fork
git fetch upstream
git log --oneline upstream/main ^HEAD          # 看上游多了什么
git rebase upstream/main                       # 薄补丁栈整体上移
# 重编 + 验证（deploy/W863_R23_DEPLOY.md 的 d11/d13/d14）
git tag -a mi50-<新版本>-r1 -m "..." && git push origin gfx906/mi50 --force-with-lease && git push origin --tags
```

## 读模式探针（R30 / W863）

`ci/probe/read_probe.cpp` 回答一个方案里长期没答案的问题：**decode 的读，到底是被带宽卡住、
被并行度卡住、还是被访存宽度卡住**。做法是同字节、单变量：

  * `mode0` 每 34 字节 Q8_0 块发 17 条 2 字节 load（生产内核今天的样子）
  * `mode1` 同样的字节用 16 字节流式 load（LDS 中转的天花板）
  * `S` 把归约维切 S 份：字节数不变，只改块数

实测（gfx906，与生产同驻留）：

| 形状 | S | mode0 | mode1 |
|---|---:|---:|---:|
| HC down 10240->320 | 1 | 553 | 613 |
| | 4 | 621 | 826 |
| | 8 | 494 | 493 |
| GDN 2560->10240 | 1 | 566 | 763 |
| HC up 320->10240 | 1 | 125 | n/a（行 340 B 非 16 倍数） |

结论：split-K 给 +12%（膝盖 S=4），宽读给 +11..35%，**但生产 HC 只有 98 GB/s 而朴素 2 字节读
就有 553** —— 读模式最多解释 1.5 倍，剩下的 5.6 倍在融合内核的其它工作里。所以 R31（宽读）
降级，靶心转 R32（量清那 5.6 倍）。

### 后来补的两个模式（R32/R33）

`gemv` 把真实内核的算术加回来（Q8 反量化 + FMA，激活在 LDS），`pad` 只把 per-lane 步长从 32 float
改成 33（消 LDS bank 冲突）。同一批字节：

| 模式 | HC down 10240->320 (S=1) | GDN 2560->10240 (S=1) | big 85 MiB (S=1) |
|---|---:|---:|---:|
| read（只读） | 581 | 631 | 666 |
| wide（16 B） | 636 | 708 | 800 |
| gemv（+反量化+FMA） | 255 | 98 | 264 |
| pad（+33 步长） | 348 | 173 | 353 |

结论：**贵的是每字节约 2 条 ALU（32 cvt + 32 FMA / 32 字节），不是读**；宽读只在纯读时有用。
LDS 填充再回 36..76%。生产 HC 的 98 GB/s 与探针 gemv 的 98 吻合。

同一个探针也量到占用率（从生产汇编取 VGPR）：down T=2 用 119 VGPR = 25% 占用率，
T=3 涨到 140 越过后 128 的线 = 12.5%，**腰斩**；`_fast_` 变体只在 T=3 有用，T=2 无收益且 up 更差
（50% vs 62.5%），所以 `STRATA_TSUM=1` 不该开。

### 第三个模式：dp4a（R35）

`gemv_block_dp4a` 把 32 条 cvt + 32 条 FMA 换成 8 条 `v_dot4_i32_i8`（gfx906 的 Vega 20 有 DL Ops）。
同一份字节：

| 形状 | S=1 只读 | 反量化+FMA | dp4a | 收益 |
|---|---:|---:|---:|---:|
| HC down 10240->320 | 658 | 262 | **454** | +73% |
| GDN 2560->10240 | 630 | 97 | **211** | +117% |
| big 10240->8192 | 665 | 263 | **472** | +79% |

S=1 时 dp4a 到只读的 69%。这就是"每字节 2 条 ALU 降到 0.5 条"的实测值。

代价有三条，都不小：

1. **HC 路径里一条 `__dp4a` / `sdot4` 都没有**。全树的 `__dp4a` 只在 DeepSeek 路径
   （`dsv41/ds4_gguf.cu`）真用，其余四处是注释。`gr_up_q8_q32_kernel` 看着像，其实是
   "每 block 拥有一个 q8_1 组"的**量化输出**变体，不是 dp4a 矩阵乘。⇒ **down 和 up 都要新写**。
2. **激活要量化成 int8**，而 upstream 自己量过这个代价：`s2_gemv_q8.cu:9` 写「激活走 int8 与走
   FP16 的输出差 **0.9498% 相对**」，并因此把 dp4a 推到"数值定下来之后"的阶段。数值会变，要过 KL/argmax 门。
3. **HC 全段只占窗口 7.49 ms = 15.9%**（123 张相位表中位），所以 dp4a 的墙钟上限约 **6.1%**。

顺带一个改变了优先级的事实：同一份中位表里 **专家读 11.78 ms = 24.9%，比整个 HC 还大**，
而它的字节从来没算过。所以下一步先建专家读的账（R26），不是先写 dp4a 内核（R35）。
代价：激活必须量化成 int8（`gr_quantize_q8_0_kernel` 已有），所以**数值会变**，要过 KL/argmax 门；
而且源码里现成的 dp4a 路径只覆盖 up（`gr_up_q8_q32_kernel`），还被
`#if !STRATA_GR_FAST_BUILD`（`fused_gr.cu:2318`）在 gfx906 上编掉了，down 方向要新写。

### 一条被撤回的结论（R34），留在这里当反面教材

上一版这里写过"生产的 `xs[k][v]` 有 32 路 LDS bank 冲突"。**那是错的**，错在读漏了一行：

    const int sub = lane & 7, bl = lane >> 3;
    const int v = 32 * (4 * s + bl) + 4 * sub;

按这个索引，b128 读分的每个相位（8 条 lane）起始 bank 是 0/4/8/.../28，正好 32 个 bank 全覆盖——零冲突。
我当时依据的是探针里自己编的 `xs[32*lane + i]`：lane 步长 128 B，恰好是 32 bank x 4 B，全撞一列。
**教训**：把一个内核的结论搬到另一个内核之前，先把对方的索引算式写出来、算一遍 bank。

### 专家块的粒度（R26）

探针还带一个 3.13 MB 的形状：模型的每个 (layer, expert) 槽位就是这么大（21.79 GiB / 7463 槽），
一层读 8 个做样本。同一批字节：

| S | 只读 | 反量化+FMA | dp4a |
|---:|---:|---:|---:|
| 2 | 700 | 410 | 427 |
| 4 | 726 | 377 | 378 |
| 8 | 712 | 487 | 490 |

对比 HC 的形状（同样算术只剩 37% 的只读），这个粒度能保住 68% —— 因为一块要遍历九万个 Q8 块，
流水线填得满。所以"专家读慢"不是粒度问题。

账目：48 层 x top-10 x 3.13 MB x 96.5% 命中 = 1.45 GB/token、2.60 GB/窗口（dense 的 61%），
8.85 ms 对应 295 GB/s = 屋顶的 33%。生产比同算术的探针低 1.65x，那部分是内核结构，不是物理上限。

两个测量陷阱，写在文件头注释里，因为都真的踩过：
  1. 每遍重读同一批行 ⇒ 命中 L2 ⇒ 报出 1.5 TB/s（高于 HBM 屋顶）。改成每遍读**独立副本**。
  2. `if (result == 不可能值) store` 这种保活写法会被优化掉，**连带读一起消失**。改成每块
     都写一个数据相关的结果。

## 两笔已知欠账（AUDIT19）

| # | 欠什么 | 影响 | 什么时候清 |
|---|---|---|---|
| **A11** | 镜像 `/src/serve/telemetry.py` 仍是旧版（缺 `self._thread` 的 CI 修复，提交 `c3574d42`） | 仅显示层的线程引用，**不影响推理** | 下次重建镜像（`0.2.9-102`）时随镜像带上；用 `docker exec strata166-407 md5sum /src/serve/telemetry.py` 与主线比对 |
| **A12** | `deploy/params/gen_config.py` 的 `META` 停在旧部署，跑 `--write` 会写坏生产 config | 改 config 只能手工定点改 + 双备份 | 修 `META` 之前不要用它生成 |

**为什么记在这里而不是只记在工作区文档**：这两条都是「clone 下来会踩到」的东西，
跟着代码走才有人看得到。

## 屋顶探针（R29 / AUDIT19）

`ci/probe/stream_roof.cpp` 测这张卡的**可达读屋顶**，是所有「带宽利用率」的分母。

实测（2026-11-01，gfx906，与生产同驻留）：**读 884 GB/s（86.3% 规格，1024）**、拷贝 752 GB/s；
并行度曲线：1 block/CU 55% → **4 blocks/CU 86%（峰）** → 8 blocks/CU 82%。

```bash
bash ci/probe/stream_roof_run.sh      # 容器内编译+运行，~40 s，只用 <=256 MiB 显存
```

换卡或换 ROCm 大版本后重跑一次即可刷新分母；不要再用「约 700」这种没有出处的数。

## 已知限制

~~浅克隆~~ **已于 2026-11-01 16:0x 修复**：`git fetch --unshallow upstream` ⇒ `git rev-parse --is-shallow-repository` = `false`，
4933 个提交可达，`.git` 137 MB。历史类判断（落后/领先、merge-base）现在可信。

> 修复前的教训：浅克隆上 `rev-list --count` 把「落后 3528 个提交」算成「落后 1 个」，
> `merge-base` 直接报错，在 main 上 rebase 会把老提交当根整树重放。历史不全时一律用 GitHub API 交叉验证。
# 重新编 + 验证（见 deploy/W863_R23_DEPLOY.md 的 d11/d13/d14 脚本）
git tag -a mi50-<新版本>-r1 -m "..."
git push origin gfx906/mi50 --force-with-lease && git push origin --tags
```

## 已知限制

~~浅克隆~~ **已于 2026-11-01 16:0x 修复**：`git fetch --unshallow upstream` ⇒ `git rev-parse --is-shallow-repository` = `false`，
4933 个提交可达，`.git` 137 MB。历史类判断（落后/领先、merge-base）现在可信。

> 修复前的教训：浅克隆上 `rev-list --count` 把「落后 3528 个提交」算成「落后 1 个」，
> `merge-base` 直接报错，在 main 上 rebase 会把老提交当根整树重放。历史不全时一律用 GitHub API 交叉验证。

## 2026-12-06 W1303：跟到 upstream 0.1.75.2，并把 b 号推到 b13032

**上游落点。** `upstream/main` = `209be8e61`（`Merge Control 0.1.75.2 and the 0.1.75.1 engine update`）。
相对上一颗落点 `8db8753d5`（0.1.71 release prep）是 **1775 个提交 / 2846 个文件**。

**重放账。** 本线在 0.1.71 上是 514 个提交，重放到 0.1.75.2 上活下来 472 个：51 条按 subject
计与上游重合（那次 `comm -23`），其中 `3a5739012`（合并节点）与 `bdf0f004c`（零内容历史接合点）
反查是空补丁，属正常消失。

**两处静默丢失（本轮修）。**
1. `engine/src/prefill/a1b_quantize.cu` 的 `quantize_mmq_q8_1_cuda` / `quantize_scatter_mmq_q8_1_cuda`
   掉了 W1257 的 `const void * x_any, ggml_type type_src1` 前两个形参，而 `moe_mmq.cu` 的调用点是
   b12830 之后的形状 ⇒ 链接期 `undefined symbol ... ihipStream_t*`。整份文件按主线恢复。
2. `ci/lcpp_picks/PIN.toml` 整块 `build_pin` 消失（W1257 那条提交没活下来），本轮按 b13032 重建。

审计三法（都要跑）：① subject 集合差；② 对每个消失提交 `git apply --check -R` 在主干树上反打；
③ `git diff <主线> <主干>` 里删掉且带 `W1xxx` 的行逐条看。

**构建面新增三处修补。**
- `gdn_chunk.cu` 的 `#else`（HIP）分支写 `cudaErrorInvalidValue`，兼容层没映它 ⇒ `strata_hip.h` 补
  `#define cudaErrorInvalidValue hipErrorInvalidValue`，源文件保持上游原文。
- `generate.cpp` 的「每请求重查 trace 标记」块被重放成两份 ⇒ 删第二份。
- `qsa_decode_attn.cu` 的 F16PV 双分支被拼坏（丢 `if constexpr` 开头、`else` 悬空、配对循环多嵌一层）
  ⇒ 按主线形状恢复；串行路也改走 `v_at()`，把 `--kv fp8` 下 KV_MODE 1 丢掉的 `Q8_CODE` 补回来。

**构建实测（同一配方、两个独立 build 目录）。**

| ggml 树 | 结果 | 产物 |
|---|---|---|
| b12977（=v1.1.1，`1579b025`） | `NINJA_RC=0 errors=0` | md5 `c4dfbecd410962306c19d31d90ab13a8`，51,173,000 B |
| b13032（`845648f8`） | `NINJA_RC=0 errors=0` | **同一 md5**；`libggml-base.a` 也同（`647aa093`） |

两次产物逐位相同，说明「两独立 build 目录产同一 md5」的确定性成立，同时说明 **b12977 → b13032 对引擎
二进制是中性的**：引擎实吃的 `ggml-cuda` 头只有 `mmq.cuh` / `common.cuh` / `mmid.cuh`（三者在这两个 b 号上
逐字节同，`mmq.cuh` = `4bdec7e7`）与 `quantize.cuh`（差一个 hunk，只新增 `quantize_mmq_few_f16_cuda`
的声明与 `MMQ_FEW_F16_INT4`，`a1b_quantize.cu` 不调用它）。

**引脚。** `PIN.toml` 现在写 `build_pin = b13032` / `upstream_latest_tag = b13032`。
顺手纠正一条长期误记：**镜像里没有 `/src/third_party/llama.cpp`**（本轮在产镜像内实测不存在），
b 号是**构建期入参**（宿主 checkout 经 `-DSTRATA_GGML_DIR` 挂进去），镜像 tag 尾段是它唯一的落款。

**没做。** 生产容器换引擎。D3/D4 要独占 GPU，得停 `strata166-407` 10–14 min，本轮未动生产
（容器 `0525369a0dc1`、引擎 `186730fb6b18320937c0a6a5ee33363e`、config `6407f1133d68400f6b49aa20945f045e`，restarts=0）。

### W1303 续：测试面的第一次全绿与它照出来的东西

`STRATA_BUILD_TESTS=ON` 在新主干上原来是**编不过**的，而发布目标一直是绿的——两者编译的 TU 不同，这类缺陷只在
测试目标里现形。两处：

1. `engine/src/mgpu/json_lite.hpp` 在 `Value` 内部声明 `std::vector<std::pair<std::string, Value>>`。
   `std::pair` 要元素完整，此处 `Value` 正定义到一半，libstdc++ 13 报
   `template argument must be a complete class`，`device_set.cpp` 与全部 mgpu 测试随之挂掉。
   改成 keys / values 两个平行 `std::vector`（`vector<Value>` 在自身内部是 C++17 明确允许的不完整类型支持），
   `get()` 按下标成对读。上游原文只改了形状。
2. `engine/src/mgpu/probe.cpp` 读 `cudaDevAttrIntegrated`、`cudaDevAttrKernelExecTimeout`；
   兼容层把 `cudaDeviceGetAttribute` 映成了 `strata_device_get_attribute`，却没映这两个枚举。补两行。

修完 419 个测试目标全建成（`NINJA_RC=0 errors=0`）。ctest：**291 过 / 128 失败**，其中 **119 例是
`no ROCm-capable device`**（测试容器没挂 `/dev/kfd`，判据不成立而非数值不成立）。余下 9 例逐条归因：
4 例 `fused_gr_*`（无卡时 `fused_gr_read_multi: invalid arguments`）、1 例 `cvec_parity`（device allocation failed）、
1 例 `ple_parity`（缺 `../../Q2_0/…gguf` 夹具）、2 例符号卫生、1 例 `quant_parity`（q2_0 与 golden 差 1 ULP）。

**符号卫生两例用同一判据扫在产件即可定性**：`tools/check_no_mmq.py` 对 `strata-0.1.70-p1319-g1` 得
`bytes 7 HITS / nm 2742 HITS`，与候选件**同数**；`check_no_ggml.py` 5089 vs 5029。⇒ 这两条在本配方下本来就红，
候选与在产同一画像，**不是重放回归**。这条方法（拿同一判据去扫在产件）值得固定下来：任何"测试红了"的先问
"在产件在这条判据下是不是也红"。

**发布件不变**：上面两处只动测试目标与 mgpu，重编发布目标后 md5 仍是 `c4dfbecd410962306c19d31d90ab13a8`
（51,173,000 B）——顺带把"改头文件不改代码"的中性也证了一遍。候选件已放进 `/data/bin/strata-0.1.75.2-w1303-c4dfbecd`。

### W1303 换件实录：逐位相同，以及在 D7 上诚实地红

**D4。** `quant_quality.py prompt` 走批量 prefill，20 个配对点，每点全词表 float32 logits。三臂 A（在产
`186730fb`）/ Ab（同件新容器）/ B（候选 `c4dfbecd`）的 argv 只用镜像内 `engine_args()` 生成并逐槽比对，36 槽里
只有第 0 槽（exe）不同。结果：地板臂 20/20 逐字节相同；**候选 vs 在产 20/20 逐字节相同**，`pcompare`
top-1 100.00% / KL 0.00000。0.1.71 → 0.1.75.2 这一代上游（1775 提交）在我们的批量 prefill 形状上**没有动一个 bit**。

这份"逐位相同"值多少，说清楚：它覆盖的是 **prefill 批量路径 + 全词表 logits**，不覆盖 decode 的采样分布，
也不覆盖 `--kv fp8`（本窗口用 fp16）与长上下文 KVA 尾段。别把它读成"整栈等价"。

**D3。** 同形状 128 tokens、temp 0、n=8、丢 2 个 warmup：旧件 11.707 ms/tok、候选 11.484 ms/tok，Δ=−1.90%，
判据 2×CV=75.13% ⇒ 带内。**但这个判据在这里几乎没有鉴别力**：旧件那一臂是在刚启动的容器里测的（CV 37.6%），
候选那一臂是在跑了 5 分钟的容器里测的（CV 1.78%）。宽带是冷启动抖动撑出来的，不是引擎噪声。所以结论只能是
"没测到回退"，不是"变快了"。要真判，得两边同温：先各跑一轮暖机，再交错测，或各测 5 分钟后的稳态。

**D7 是这轮唯一的红，而且是真的。** 门在 166 上跑：D1 身份 / D2 回滚件（132 个引擎件）/ D3a / D3b / D4（bit-identical）/
D5 配置面（只有 `exe` 变，其余键逐项相同）/ D6 报告链 全 PASS，**D7 REFUSE**：`deploy/CI_RUNS.tsv` 里没有本件行。
gpu-gate 的 runner 要人工把本地 mirror 刷到这个 sha（166 无 GitHub egress），本轮 push 之后没刷，就没有 run。
没有自写豁免行 —— 豁免是 TTL 受控、要写授予人和解除条件的机制，自己写就是拿 SKIP 冒充 PASS。

**代价与恢复。** 这一轮把生产起了停、停了起共 6 次，每次启动到 ready 约 53 s，累计停机约 9 分钟
（D4 三臂 + D3 测臂各两次 + 最后一次换件重启）。回滚件且留在盘上：`/data/bin/strata-0.1.70-p1319-g1`。

### W1303 续 3：一个字节的 `%`，和一条再也建不出来的 CI run

**`--help` 一直在崩，而且是上游的。** 换件后拿新件跑 `--help` 只出 18,176 字节就 `SIGSEGV`（`rc=139`）。
一开始以为"新版本删了 36 个选项"——那个结论是错的，它来自被崩溃截断的输出。真正的原因在 `usage()`：
整个帮助是**一个** `fprintf`，里面 `Decode about 3% slower` 的 `%` 没写成 `%%`，`printf` 把它读成
`% s`（空格旗标 + 一个没有实参的 `%s`），于是拿一个野指针去取字符串。`usage()` 与上游 `209be8e61`
**逐字相同**（35,592 字节）⇒ 这是上游 0.1.75.2 的笔误，不是重放带来的；同一个文件第 3969 行上游自己
写的就是 `3%%`，可见是漏了一个字符。改成 `3%%` 后 `--help` = `rc 0` / 27,734 字节 / 302 行。

**教训（方法）**：**任何"新版少了某个东西"的结论，先确认输出是完整的。** 拿被截断的 help 当选项面
证据，会得出"上游删了 `--expert-cache`"这种把生产配置判成非法的结论。修好后重算：旧 169 项、新 172 项，
只在旧件有的 **0** 项，只在新件有的是 `--deterministic` 与 `--draft-tap`。0.1.70 → 0.1.75.2 的 CLI 是纯超集。

**`--deterministic` 值得进队列。** 帮助说：同样 prompt 与设置每次给同样答案，落选专家一律在 GPU 上算
（不给 `--pcie-frac` 时按 1），prompt 不使用 CPU 专家。这正好打我们测量方法的老毛病——臂间漂移 1.7%、
相位迁移、decode 冷热不对称。它可以当 A/B 的"地板"用（代价是 CPU 专家池不再参与，速度很可能下降，
所以要同时量"稳定了什么"和"贵了多少"）。

**D7 不是我们没做，是它建不出来。** `deploy/CI_RUNS.tsv` 最后一条是 `2026-12-01T12:33:54Z`。本轮三次
push（接合提交、台账提交、以及一个专为测试触发器推的 `ci/w1303-probe` 分支）**没有建出任何一条 run**；
而 `Upstream watch` 的 schedule 触发在 12-01/02/04 三连成功，说明 Actions 服务本身是好的。同时确认：
19 个 workflow 全 `active`、YAML 全部能 `safe_load`、GitHub 状态页 `All Systems Operational`、
166 上的 runner 从 11:13 起 `Listening for Jobs` 且空到现在。⇒ **push 事件在 repo 层面没有落到 Actions**。
另一半原因是 `~ghrunner/mirror`（`drwxr-x--- ghrunner:ghrunner`）albus 读不到也写不了、且没有无密码 sudo，
所以即便 run 建出来，gpu-gate 的"等 mirror 含本 sha"那道也过不去。这两件都在机主/root 侧。

**修完之后怎么证明它只动了帮助。** 两个二进制 `c4dfbecd`（在产）与 `833c2ae4`（修复版）同尺寸（51,173,000 B）、
`.text` 同尺寸（10,583,652 B）、`.rodata` 同尺寸（1,314,230 B），但 `md5` 都变——因为字面量多了一个 `%`，
`.rodata` 里后面所有字符串整体后移 1 字节。反汇编逐行比：**76,390 行不同，全部是 `leaq`/`movups`/`movdqu`/`movupd`**
（41308 / 1156 / 138 / 108），也就是"装地址的指令"的 RIP 相对位移整体 −1；**没有一条 `call`、`cmp`、分支或算术指令
改变**。⇒ 差异是地址平移，不是逻辑差异。这条可以作为"文本级改动不必付完整 D4"的证据形态，但装机仍然按门走。

### W1303 续 4：`--deterministic` 不买确定性，只买 3% 或 17% 的账单

上游 0.1.75.2 新增的唯一"方法学"开关是 `--deterministic`（另有 `--draft-tap` 属投机链）。它做三件事：
把 `STRATA_PREFILL_CPU_SHARE` 置 0、把 `STRATA_SPEC_FIXED` 置 1（投机窗口按固定成本表而不是实时轮时）、
没给 `--pcie-frac` 时按 1。生产给了 `--pcie-frac 0.20` 且 `STRATA_PREFILL_CPU_SHARE=auto`，所以两臂这样设：
D20 = 现役 argv + `--deterministic` + share=0（pcie 仍 0.20）；D1 = D20 再把 pcie-frac 提到 1。

**结果（同 exe `c4dfbecd`、同形状 128 tokens、温度 0、n=6 丢 2 warmup，每臂 90 s 同温预热）：**

| 臂 | ms/tok 中位 | CV | tok/s | vs 生产 |
|---|---|---|---|---|
| P 生产 | 11.51 | 1.50% | 86.88 | — |
| D20（det，pcie 0.20） | 11.85 | 1.26% | 84.38 | +2.95%（判据 3.01%，带内边缘） |
| D1（det，pcie 1） | 13.45 | 3.28% | 74.39 | **+16.80%**（判据 6.57%，超带） |

**确定性没有改善**：三臂都是"3 提示里 2 条 6/6 逐字相同"。而且逐字看分歧点，P 与 D1 的那条差异在
**最后一个字符**（`…32\n` vs `…32`）——那是 `max_tokens` 与收尾换行 token 的边界，不是数值漂移；
只有 D20 出现过一次真正的提前收尾（`twenty-five` 后停，191 vs 234 字符）。

**所以先纠正我自己**：上一版探针把"最后一个换行"算成不稳定，得出"生产温度 0 不稳定"是错的。
按内容看，生产在温度 0 下是稳定的。这条要写进方法学：**比文本时先决定尾随空白算不算差异**，
否则会把 stop-token 边界当数值漂移，进而把"要不要上确定性模式"这种决定建立在噪声上。

**顺带量到一个值钱的数**：`--pcie-frac 1`（专家全在 GPU 算、CPU 池不参与）让 decode 贵 **16.8%**。
现役 `--pcie-frac 0.20` 的收益就是这个量级，和参数册里"CPU 池把 drain 从 19.1 压到 10.3"是一路的。

**决定**：不采用 `--deterministic` 当 A/B 底板——它买不到确定性，还要么 +3%（带内边缘）、要么 +17%。
下一个候选是 `--draft-tap output|block-input`（投机链的输入取哪一层），判据用 serve 收尾时打印的
`spec depth: accepted/tested` 与 ms/token 一起看。

### W1303 续 5：一条「配置位开、操作位关」的 CI，和它挡住的那道门

**D7 红了六天，不是我们没交证据，是产生证据的那条流水线停了。** 时间线：最后一条 push run 是
`46647382109`（2026-12-01T12:33:54Z，`3a5739012`）。此后 12-06/12-07 的每一次 push——接合提交、
两批台账、以及专为测试触发器推的 `ci/w1303-probe`——一条 run 都没有。而同期的 `Upstream watch`
（schedule）还能跑到 12-04，`Dependency scan` 到 11-30：不是 Actions 整体挂了，是**逐步停摆**。

**判定它「被停用」的证据不是那句报错，是四个互相独立的观察：**
1. `POST /repos/…/actions/workflows/<wf>/dispatches` 对**每一个** workflow 都回
   `422 {"message":"Actions has been disabled for this repository."}`；
2. `GET /repos/…/actions/permissions` 同时回 `{"enabled": true, "allowed_actions": "all", "sha_pinning_required": true}`，
   而 `PUT {"enabled": true}` 回 204 之后 dispatch **仍然** 422——**配置位是开的，操作位是关的**，API 改不动；
3. 一个只有 `echo` 一行的 smoke workflow 被正常索引（`state=active`），触发它同样 422 ⇒ 与我们的
   workflow 文件无关（顺手否掉「YAML 有问题」：19 个 workflow 全部 `safe_load` 通过）；
4. 父仓库 `Niko1221/Strata` 公开、未停用、40k+ run 正常 ⇒ 账号与上游都没事。

**恢复之后第一件事是证明它真恢复了**，不是「dispatch 返回 204 就算」。所以先 dispatch 主线静态门
（run 47824213142，9 步真跑、success），再推一个 `ci/**` 下的单文件探针提交（run **47825195825**，
`event=push`、success）——**push 触发器也回来了**。这条探针值得留着：判断「push 触发是否恢复」不能推
一个已存在的提交，因为那样的推送里没有新提交，天生不会建 run（第一次推 `ci/retro/*` 分支静默无反应，
我一度误读成触发器还没恢复）。

**D7 怎么绿的。** 沿用 W1048 立下的 `ci/retro/*` 形态：分支指向**构建 sha 本身**，在它上面 dispatch
静态门，run 的 `head_sha` 就是那个 sha。两次都 9 步真跑：`96d6c527b` → 47824665748，
`9b3bb6286` → 47824680084。账上补 `CI_RUNS.tsv` 三行、`REBUILD_RECIPE.tsv` 两行，并把 12-01→12-07 的
断档原因写进表里（后来人看到六天空白，得知道那是平台停摆，不是没人管）。重跑 `deploy_gate`：
**DEPLOY_GATE: PASS**，`D7 = 96d6c527b… -> run 47824665748 success`。

**顺手把「可重建」从自述变成实测。** 两个 sha 各开新 worktree、新 build 目录重编，得到 `c4dfbecd`
（在产）与 `833c2ae4`（候选），都是 `errors=0`、51,173,000 B、与手上件逐位相同。这是 `c4dfbecd` 的
第 4 次独立复现（build1 / b13032 交叉 / 本次净室 / 833c2ae4 那次），配方表里那两行现在有实测背书，
D7 查表查到的 sha 是「重编能复现的 sha」，不是「某个目录里写着的 sha」。

**一条新踩的坑。** 刷 runner 镜像时 `git fetch <bundle> +refs/heads/X:refs/heads/gfx906/mi50` 里的 `+`
是**强制**更新：bundle 里取了一个过期的本地分支，镜像于是从 `037ff64a2` 被**倒退**到 `9b3bb6286`。
发现它靠的是刷前刷后各打一次 `rev-parse`。⇒ 刷镜像的规程补两条：先
`merge-base --is-ancestor <旧头> <新头>` 断言不倒退，刷完再比对一次；bundle 里的 ref 名不能想当然。

**状态。** 生产仍是 `c4dfbecd`（未换），`833c2ae4` 作为候选留在 `/data/bin`——它只改 `usage()` 的一个
字符，要装机仍需它自己的 D3/D4 窗口，本轮不开窗口。

### W1304：投机窗口不是杠杆，验证成本才是

**先纠正一条我自己的错读。** 上一轮我说「生产不打印 spec depth」。那是读了 `docker logs`——那里只有 serve 的
`[strata] …` 行。引擎的 stderr 走 `cfg["log"]`（`/data/strata-qwen38flash-udq4kxl-v2.log`，7.7 MB），
`STRATA_SPEC_DEPTH` / `STRATA_DECODE_TIMING` 一直在生效，日志里已经躺着 **3024 条 spec-depth、3016 条
decode-timing**。诊断面找错地方，会得出「参数没生效」这种把配置判成无效的结论。

**生产真实的投机画像**（352,398 个窗口）：逐深度条件接受率 68.07% → 74.67% → 80.62% → 85.17% → 88.37%；
只有 38% 的窗口活到第二档、5.8% 到第五档；平均 3.1 tested / 2.24 accepted。深位反而更容易被接受，这是
存活者偏差（能走到那一步的窗口本来就更自信），但它也说明 `--draft-conf 0.7` 的截断看起来比「接受率低」更像问题。

**于是量它**：同一 argv，只把 `--draft-conf` 从 0.70 降到 0.40 / 0.25，各重启一臂，丢 2 个 warmup、n=6：

| 臂 | conf | ms/tok | CV | tok/s | vs P0 |
|---|---|---|---|---|---|
| P0 | 0.70 | 11.51 | 1.31% | 86.90 | — |
| C40 | 0.40 | 11.45 | 1.22% | 87.34 | −0.51%（判据 2.62%） |
| C25 | 0.25 | 11.52 | 0.67% | 86.83 | +0.07% |

**窗口确实变宽了**：avg T 4.60 → 5.10 → 5.29，tokens/window 4.92 → 5.33，逐深度接受率不变（87–95%）。
**但墙钟一点没动**——三臂都在 11.5 ms/token，CV 0.7–1.3%，判据 2.6%。多接受的 token 被多验的 token 吃掉了：
验证成本随窗口宽度近似线性。这条判据是有效的（不是「噪声太大所以看不见」），所以结论是 **REJ**。

**否定的价值在于它指了下一个目标。** 同一份 decode-timing 行写着：
`55.21 ms/window = adapt wait 4.33 + verify 46.48 (GPU-reach wait 19.97 + per-layer host 24.74 …)`
——**verify 里有一半（24.74 ms）是每层的主机侧时间**，不是 GPU 计算。窗口宽度和投机接受率都动不了这一项；
要动它得看那 24.74 ms 花在哪（64 层 × 每次 launch 的固定开销）。这是下一轮该量的，而不是继续调 draft 参数。

**方法三条。** ① 引擎日志才是诊断面，`docker logs` 只有 serve 的口径；② 改参数先看清它在 `args` 还是
`user_args`（`--spec` / `--draft-conf` 在后者），改错位置容器会静默用默认值；③ 基准脚本自己会算 2×CV，
不要用含 warmup 的样本自己算——那会把 CV 从 1.3% 抬到 42%，把「没差别」读成「噪声太大」。

### W1305：我们一直用「数到四十」在量解码速度

`ci/bench.py` 的提示词从建立起就是 `"Count from 1 to 40, one number per line."`。这是一个**近乎确定性的
续写**：草稿模型几乎不需要猜，投机链的接受率被抬到 4.9–5.3 tokens/window。同一台引擎、同一个小时里换成
一段散文（`--prompt-kind prose`）：

| 口径 | tok/s | ms/token | CV |
|---|---|---|---|
| count，重复同一提示（热前缀） | **86.63** | 11.54 | 2.17% |
| prose，重复同一提示（热前缀） | **66.93** | 14.94 | 2.12% |
| prose，每次带 nonce（冷前缀） | **42.84** | 23.35 | 5.66% |
| 生产引擎日志 3016 个请求的中位 | ≈46.7 | 21.4 | — |

**两个变量要分开看**，这一次做了对照：prose 但每请求相同是 66.93，带 nonce 是 42.84。掉的那 36% 主要不是
「散文更难」，而是**前缀复用**——重复同一提示时 KV 与草稿状态是热的，每个样本都在暖机上起跑。计数任务再把
接受率推到 4.9 tokens/window，于是 86.63。真实流量（不同提示、首轮冷）最像 42.84，生产日志的中位数也落在
那里：**历史那个「86 tok/s」高估了约 2.0×**。

**这对以前的结论意味着什么。** 那些 A/B 全都在同一把尺子（count）下比，所以「带内 / 无差别」的方向性结论
仍然成立；但绝对数字、以及任何「一个 token 值多少毫秒」的换算作废。工具已经改好：`--prompt-kind {count,prose}`
加 `--unique`，默认仍是 count（不动历史可比性），run JSON 里记录用的是哪种。今后 decode 结论以 prose+unique
为准，且因为 CV≈5%，n=10 只能判 ≥11% 的效应。

**顺手把 `--draft-conf` 在真口径下重问了一遍**（上一轮的结论是在 count 下得的，那里链已经跑到 4.6 位）：

| 臂 | conf | ms/tok | CV | tok/s | tokens/window | avg T |
|---|---|---|---|---|---|---|
| P0 | 0.70 | 20.95 | 2.93% | 47.73 | 3.66 | 3.85 |
| C40 | 0.40 | 22.72 | 4.86% | 44.03 | 3.56 | 4.56 |

窗口确实变宽了（T +18%），**但 tokens/window 反而降了**、墙钟 +8.45%（判据 9.71%，带内但方向一致偏坏）
——多测的那几位基本被拒。**保持 0.70**，这条路两个口径都走完了。

**结论**：decode 侧的参数（投机窗口宽度、截断阈值）到此为止——它们动不了「每个 token 要验多少东西」。
下一步要么动验证本身的成本（kernel / 每层 launch），要么动草稿质量（换 pack），两者都不是调参。

### W1306：`--unique` 其实改写了问题；以及首 token 那一秒到底花在哪

W1305 给 `ci/bench.py` 加了 `--unique`，本意是「每次请求换个 nonce，让前缀缓存失效」。实现是把
`" (reference 1a2b3c, answer in your own words)"` **接在用户提示词后面**。这不是换个缓存键，这是换了一道
题：`"Count from 1 to 40, one number per line (reference 1a2b3c, ...)"` 模型就不数了。

同一天、同一个容器、同一份配置，n=10 × 128 tokens，只改 nonce 的位置：

| 提示词 | nonce 位置 | tokens/window | ms/window | 纯 decode |
|---|---|---|---|---|
| count | 用户提示词尾部（旧） | 3.61 | 49.94 | 13.8 ms/token |
| count | system 行（新） | **4.83** | 56.32 | 11.7 ms/token（85.8 tok/s） |
| prose | 用户提示词尾部（旧） | 3.46 | 51.38 | 14.9 ms/token |
| prose | system 行（新） | **2.75** | 42.25 | 15.4 ms/token（65.1 tok/s） |

两种提示词存在的理由就是 4.8 与 2.8 是两个不同的工作区间；旧 flag 把它们压成 3.6 和 3.5，**恰好抹掉了它
自己要量的差别**。W1305 表里 P0/C40 的 `tokens/window`（3.66 / 3.56）是这一版工具量出来的，**那两列作废**；
它的方向性结论（conf 0.4 更差）因为是同口径对比，仍然成立。

修法：nonce 挪进 system 行，用户的问题一个字节都不动，前缀照样是冷的。

**修好之后的基线**（生产容器就位、不停机、n=10，prose 与 count 各一次）：

| 口径 | 端到端 tok/s（中位） | 范围 | 纯 decode |
|---|---|---|---|
| prose + 冷前缀 | 44.3 | 40.3–46.0 | 65.1 tok/s |
| count + 冷前缀 | 53.9 | 49.7–55.1 | 85.8 tok/s |

端到端与纯 decode 之间差 0.9 s，这个差不是解码，是**冷提示词的 prefill**。引擎自己的账本写得很清楚：

```
strata serve: prompt 103 tokens = 0 reused + 103 read in 899 ms (114.6 tok/s)   ← 冷
strata serve: prompt 103 tokens = 98 reused + 5 read in 52 ms (95.9 tok/s)      ← 同请求再来一次
```

**冷 prefill 的成本曲线**（五个新提示词，一个长度一个，全部单发）：

| 引擎报告的位置数 | GPU timeline | wall | 有效 tok/s |
|---|---|---|---|
| 182 | 1049 ms | 1057 | 158.9 |
| 398 | 1573 | 1590 | 235.8 |
| 734 | 2111 | 2142 | 324.6 |
| 1395 | 2608 | 2667 | 498.1 |
| 2691 | 4515 | 4601 | 559.4 |
| 183（第二次独立冷启动） | 1059 | 1067 | 151.3 |

后两点之间斜率 1.47 ms/token，前两点 2.43；用全部五点做最小二乘，斜率 ≈ 1.38 ms/token、**截距 ≈ 800 ms**。
也就是说：**每个新对话先付 0.8 秒，与提示词长短几乎无关**，182 与 183 两次独立测量只差 10 ms。

**这 800 ms 是什么。** 看 182 token 那次的分解，`gemm gate/up` 263 ms（固定部分约 187）、`wait copy`
237 ms（几乎全固定）、`gdn` 103、`hc read` 三项合计 181、`router+shared` 47。量级和「与长度无关」这两点
都指向同一件事：**MoE 层要把该层所有专家都过一遍，而 182 个 token 摊到每层三百多个专家上，每个专家平均
只有半个 token** —— GEMM 的 M≈0.5，固定开销完全无法摊薄。长度上去（2.7k token → 每专家 7.5 个 token）
效率才起来，所以 tok/s 从 159 爬到 559。

**这不是 bug，是 MoE + 小 batch 的结构性成本。** 能动的只有三条：把 batch 做大（并发合批，架构级）、把小 M 的
grouped GEMM 做快（kernel 深水区）、或者减少要过的专家（模型层面，不在我们手里）。`STRATA_PREFILL_ROUTED_STREAM`
（丢弃没有 token 路由到的专家）看起来对症，但 182 token × top-29 已经把每层专家全盖住了，**对我们这个
提示词长度没有收益**，只对「98 reused + 5 read」那种 follow-up 有效——而那条路本来就只要 52 ms。

**上游状态**（本轮查过，不是猜的）：`Niko1221/Strata` main 仍是 `209be8e61`（2026-12-05），与我们的
merge-base 相同 ⇒ 落后 0 个提交。llama.cpp 已从 b 号转 v 号发版（`v1.1.1`，2026-12-04），但 main 仍在前
进：`845648f8`（b13032，我们的 pin，12-06 14:53Z）之后又有 **38 个提交**，最新 `b40e0def`（12-07 13:36Z）。
其中 `8e821c72` 给 HIP 的 `warp_prefix_inclusive_sum` 加了 DPP 路径（gfx906 是 CDNA1，DPP 在硬件里），
`9ffa84fc` 让已 pin 的专家不再走 direct I/O —— 两条都落在我们吃的面上，值得跟，但要重编 + 重跑 D1–D8，
不是本轮能收口的，先记在队列里。

**真实流量里有多少人在付这 0.8 秒。** 引擎日志按请求打 `prompt N tokens = R reused + C read in X ms`，
把这一天 3,145 个请求全量分类：**2,355 个（74.9%）是完全冷启动（0 reused）**，只有 790 个（25.1%）复用了
前缀。冷请求的 read 中位 **2,035 ms**（p90 21,348），有复用的中位只有 **118 ms**。按长度分桶看冷的那些：

| 提示词 token | 请求数 | read 中位 | p10 | p90 |
|---|---|---|---|---|
| 0–200 | 732 | **864 ms** | 434 | 1,117 |
| 200–500 | 94 | 1,858 | 1,351 | 2,382 |
| 500–1,000 | 608 | 1,989 | 1,656 | 2,244 |
| 1,000–2,000 | 309 | 4,033 | 2,591 | 4,500 |
| 2,000–4,000 | 210 | 4,402 | 3,953 | 5,377 |
| 4,000+ | 402 | **21,414** | 10,525 | 52,173 |

两件事因此有了分量：①0–200 桶的 864 ms 与我们单独测出的 800 ms 固定项吻合，**它不是基准的人为产物，
是四分之三的真实请求在付**；②真正的时间大头不在短提示词，而在 4k+ 那 402 个请求（中位 21 秒、p90 52 秒），
下一轮该往那里看，而不是继续抠短提示词的 0.8 秒。

### W1307：4k+ 提示词的 21 秒，和「缓存救不了的那 0.8 秒」

W1306 把短提示词的账算清了（0.8 s 固定项），这一轮去查真正的时间大头。用引擎日志里成对的
`prompt N tokens = R reused + C read in X ms` 与 `prefill timing: ... GPU timeline T ms`，按
「timing 行的 wall 之和 ≈ 该请求的 read_ms」配对（位置配对会错，一个请求可能打多行），得到 874 个
可信样本：

| 提示词 | 请求 | wall 中位 | **wall/token** | 主要相位 |
|---|---|---|---|---|
| 0–500 | 43 | 1309 ms | 5.49 ms | gate/up 25.8%、wait copy 23.2%、gdn 12.6% |
| 500–1k | 346 | 1870 | 3.17 | gate/up 24.6%、wait copy 22.1%、gdn 15.3% |
| 1k–2k | 112 | 3805 | 1.97 | gate/up 26.1%、qsa attn 12.1%、gdn 11.3% |
| 2k–4k | 81 | 4242 | 1.63 | gate/up 31.8%、gdn 16.3%、qsa attn 10.4% |
| 4k–8k | 59 | 9922 | 1.32 | gate/up 36.8%、qsa attn 14.6%、gdn 13.1% |
| 8k–16k | 35 | 12613 | 1.35 | gate/up 34.4%、qsa attn 14.9% |
| 16k–32k | 119 | 20600 | 1.26 | gate/up 33.6%、qsa attn 17.2% |
| 32k+ | 79 | 39883 | 1.15 | gate/up 18.9%、qsa attn 15.8%、gemm down 11.7% |

**每 token 的成本随长度单调下降到 1.15 ms 就停住了**（约 870 tok/s）。最慢的几个是真实的：
130,248 token 的提示词 148.9 秒、90,548 token 的 94.6 秒、44,080 token 的 56.6 秒。KVA 生效了
355 次（`KVA on: split`），对这条曲线没有可见影响。

**为什么用户会发 13 万 token？** 因为聊天客户端每轮都重发整个对话。所以真正该问的是「这些重发
有没有复用」，按长度分桶看 `reused`：

| 提示词 | 请求 | 零复用占比 | read 中位（有复用的） |
|---|---|---|---|
| 0–500 | 1218 | 68% | 70 ms |
| 500–1k | 619 | **98%** | 74 ms |
| 1k–2k | 335 | 92% | 64 ms |
| 2k–4k | 222 | 95% | 214 ms |
| 4k–8k | 89 | 87% | 56 ms |
| 8k–16k | 101 | 56% | 1754 ms |
| 16k–32k | 189 | 79% | 2857 ms |
| 32k–64k | 167 | 60% | 3433 ms |
| 64k+ | 205 | **9%** | 4539 ms |

**两头是好的、中间是坏的**：64k+ 的超长对话 91% 都复用了前缀（复用量中位 165,070 token，只读新的
约 5k），而 500–4k 这一段 92–98% 完全从零算。500–1k 的 98% 有明确原因——`--conversation-cache-min-tokens`
默认 1024，短于此的不 park；但 1k–4k 那 92–95% 没有这个借口。

**于是怀疑槽数。** 配置里 `--conversation-cache-mib 8192`，从没设过 `--conversation-cache-slots`，
而 help 写着 "at most N parked conversations (default 4)"。日志正好印证：`parked=4 bytes=1.5 GB
evictions=5`——只用了预算的 18%，四个槽满了，第五个开始挤。冒烟测试（五个对话各两轮，交错发送）在
4 槽下：第一轮五个全冷（3.1 s），第二轮五个全命中（`1443 reused + 96 read in ~950 ms`），
`evictions` 一路涨到 5——**靠 SSD tier 兜住了**。

**改成 16 槽重启再测（同一脚本）**：`evictions` 从 5 变 0（不再写盘），但第二轮的 read **仍然是
950 ms**（961/939/1001/954/903 对 962/958/942/942/963）。**槽数不是瓶颈，950 ms 也不是 restore 的
代价。**

它是什么：那五次请求只读 **92 个新 token**，`950 ms / 92 = 10.3 ms/token`，比 2k 提示词的 1.63
ms/token 贵 6 倍。**它和 W1306 那条 0.8 s 固定曲线是同一件事**——92 个 token 摊到每层 384 个专家上，
每个专家 0.24 个 token，GEMM 的 M 连 1 都不到。**缓存命中与否不改变它，因为改的是「要算多少新
token」，而这笔钱按「要不要碰专家」收，不按 token 数收。**

顺带读到两条此前没记录的引擎事实：`mid-coverage expert cache (8387 of 24576 slots, 34.1%)`——
专家总数 24,576（384/层），VRAM 只放得下 8,387 个；`the prompt path borrows 2609 CUDA0 cache slots
(7.62 GiB)`——prefill 会**借走**专家缓存做 staging，所以 prefill 期间缓存是缩小的。

**并发呢？** serve 的 argv 里没有任何 `--batch` / `--slots` / `--parallel`，日志也从未打过
`parallel requests:` 那行，即默认「one at a time」。实测同时放四个请求：首 token 分别落在
162 / 745 / 4182 / 7652 ms，**后两个相差 3470 ms ≈ 一个 prefill**，确认是排队而不是合批。引擎确实
有 `--batch N`（2..8，每个 slot 一份自己的 session、VRAM 与主 session 相当），但那是下一轮的题目：
32 GB 卡上 24.48 GiB 已给专家缓存，再开 slot 要先算清 VRAM 账。

**改动与验证**：`--conversation-cache-slots 16` 留在配置里（它把 evictions 归零、少写 SSD，但
**没有**降低 read 时间，如实记下）；decode 未受影响，重启后 prose 43.31 ms/window @ 2.75
tokens/window = **63.5 tok/s**、count 56.39 @ 4.92 = **87.3 tok/s**（上一轮 65.1 / 85.8，同 CV 内）。

### W1308：生产丢了 rocBLAS 解调表（prefill −14.7%），以及 W1307 那张漂移表读反了方向

**先更正。** W1307 说「register 有而生产没有 `STRATA_ADAPT_MID`/`ATTN_DPP`/`ATTN_F16D`/`ROUTE_TAIL_SKIP`，
生产有而 register 没有 `ATTN_DP4A`/`ROCBLAS_TUNING`」——**方向读反了**。`gen_config.py --live` 的左侧是
**live**，右侧才是生成的 config，所以真相恰好相反：

| 事实 | 项 |
|---|---|
| **生产有、register 里没有**（未登记） | `STRATA_ADAPT_MID=1`、`STRATA_GFX906_ATTN_DPP=1`、`STRATA_GFX906_ATTN_F16D=1`、`STRATA_ROUTE_TAIL_SKIP=7` |
| **register 里 ADOPTED、生产却没设**（漏设） | `STRATA_ROCBLAS_TUNING`（P107）、`STRATA_GFX906_ATTN_DP4A`（P512） |

**漏设是真的、而且吃得掉性能。** 引擎启动行直接给了证据：
`strata attn-opt: 0xd (dpp=1 dp4a=0 lds_pad=1 f16d=1 ...)`——P512 标 ADOPTED 说 dp4a 该是 1，生产是 0；
以及整份日志里**没有任何 rocBLAS 调优行**。补回 `STRATA_ROCBLAS_TUNING=/data/gfx906-rocblas-5.7.0.txt`
（文件在，5576 B）后启动行变成 `prefill gemm: rocBLAS tuning enabled (84 rows, 75 with a solution, gfx906,
rocBLAS 5.7.0.962d0059)`。用引擎自己的 prefill timeline 量同一批 100-token prose 请求：

| 臂 | 配置 | GPU timeline（100-token 提示词） | 中位 |
|---|---|---|---|
| A | 补之前 | 764 846 874 849 827 831 818 810 783 804 796 778 790 799 789 793 773 816 802 763 | **794 ms**（n=20） |
| B | + `ROCBLAS_TUNING` | 730 682 653 667 692 669 672 703 669 694 | **677 ms**（n=10） |

**−14.7%**，方差约 30 ms，两簇不重叠。decode 同批 44.98 → 46.10 tok/s（CV 4–5%，带内，即不受影响——
合理，这张表只喂 prompt 的 16-bit GEMM）。配置 md5 `bdbb7cbc` → `e3f4215f`。

**`ATTN_DP4A` 补回后没有收益，已回滚。** `attn-opt` 从 `0xd` 变成 `0xf`（dp4a=1 确实生效），但 prefill
677 → 687 ms（+1.5%，噪声内）、decode 46.10 → 44.84 tok/s（2×CV=12.1%，带内）。P512 的结论不作废
（W1044 测的是 0.1.5x 代次），但在 0.1.75.2 上它不再有可测收益——已把这句话写进 P512 的 evidence。
生产保持 `dp4a=0`。

**还改了一处过时的东西**：`gen_config.py` 的 `META['exe']` 一直写着 `strata-0.1.63-r67-c2`，而生产是
`strata-0.1.75.2-w1303-c4dfbecd`。它自己的注释说「此处必须是生产真值，每次装机换引擎同步更新」——
没同步。已改。

**没做的（列队列）**：生产里那 4 个未登记的 env 仍是未登记状态。我没有给它们补 ADOPTED 行——
`ATTN_DPP` 在 register 里是 P539 **REJECTED**（W1049 在 0.1.57 上测的），而生产一直开着；
`ADAPT_MID`/`ATTN_F16D` 连行都没有。**补登记 = 承认它们是对的，但我这轮没测**，胡承认比不承认更糟。
逐项判定留到下一轮，判据是「在 0.1.75.2 上开/关各测一次」，不是看旧记录。

### W1309：把四个未登记的 env 从生产里拿掉，什么都没变；rocBLAS 的收益只在小提示词上

**先回答上一轮留下的问题：rocBLAS 表在长提示词上有没有用。** 用「`prefill gemm: rocBLAS tuning
enabled` 第一次出现」把日志切成两段（同一引擎、同一 config），只看冷请求（`0 reused`）：

| 提示词 | n（补表前） | ms/token 前 | n（补表后） | ms/token 后 | 变化 |
|---|---|---|---|---|---|
| 0–300 | 317 | 14.31 | 489 | **11.79** | **−17.6%** |
| 300–1k | 352 | 3.53 | 342 | **2.92** | **−17.3%** |
| 1k–3k | 171 | 2.10 | 357 | **1.95** | **−7.1%** |
| 3k–8k | 56 | 1.40 | 34 | 1.59 | **+13.6%** |
| 8k–20k | 47 | 1.38 | 154 | 1.31 | −5.1% |
| 20k+ | 56 | 1.19 | 68 | 1.23 | +3.4% |

**收益集中在 3k 以下**（−7% 到 −18%），1 万以上消失，3–8k 那一格反而 +13.6%。最后这格只有 34 个样本，
且这一段的请求形状混杂（chunk 边界正好在 16k，3–8k 是单 chunk 的最长一段），我**不把它当作劣化结论**，
但记下来：下一轮用人工提示词在 4k/6k 各打三次，把它钉死。

**然后是那四个未登记的 env。** 一次全删（`ADAPT_MID`、`ATTN_F16D`、`ATTN_DPP`、`ROUTE_TAIL_SKIP`），
重启再看：

| 指标 | 删之前（17 env） | 删之后（13 env） |
|---|---|---|
| prefill TTFT（99/297/605/1210/2398 token） | 1660 / 1735 / 2028 / 2773 / 4732 ms | 1693 / 1730 / 2068 / 2806 / 4756 ms |
| decode prose（n=8，去 warmup） | 46.10 tok/s（CV 4.40%） | 44.96 tok/s（CV 4.96%） |
| `attn-opt` | `0xd (dpp=1 ... f16d=1)` | **`0x4 (dpp=0 ... f16d=0)`** |
| `rocBLAS tuning enabled` | 有 | 有 |

prefill 两列在 ±2% 内，decode 差 2.5% 而判据 2×CV=9.9% ⇒ **无可测影响**。两处「本该生效却没生效」的
证据是引擎自己给的：`STRATA_ADAPT_MID` 删掉后日志**仍然**打印 `mid-coverage expert cache ... adaptive
defaults every 4 -> 2, swaps 96 -> 192, decay 0.70 -> 0.92`（默认就是开的）；`STRATA_ROUTE_TAIL_SKIP`
删掉后**仍然**打印 `route tail skip: 27545 missed experts skipped`（`GFX906_TUNED` 的配方给）。

**所以它们被登记为 SUPERSEDED**（P902–P905）：参数不是坏的，是这份配置不需要它。`ATTN_DPP` 尤其值得
记一笔——register 里 P539 从 0.1.57 起就判它 REJECTED，而生产一直开着 1，是登记外的遗留。

**顺带把 P512（`ATTN_DP4A`）从 ADOPTED 改成 SUPERSEDED**：W1308 已实测在 0.1.75.2 上无收益并回滚，
状态和 evidence 现在一致了。

**结果：config 从 17 项 env 降到 13 项，正好等于 `gen_config.py` 生成的那 13 项**，`gen_config --live`
只剩两处结构性差异（`--spec 6` / `--mtp-window` 生产放在 `user_args`、register 放在 `args`）。这是
W1307 以来第一次「权威件能复现生产」。

**一次差点毁掉权威件的操作，记下来。** 写 P902–P905 的脚本第一版把 `out` 初始化成 `[lines[0]]`——
只保住了表头，295 行被写成 5 行。发现的原因是脚本回显 `rows: 5`，随即 `cp PARAM_REGISTER.tsv.bak_w1309`
恢复（291 行完整），改脚本为 `out = list(lines)` 重跑。**教训：改权威件的脚本必须在写盘前打印行数、
写盘后立刻核对，且第一动作永远是备份。**

### W1310：rocBLAS 在 6k 上收益更大（W1309 那格是分桶假象）；以及 `--spec`/`--draft-conf` 只能住在 `user_args`

**先把上一轮留的「3k–8k +13.6%」钉死。** W1309 用的是生产日志分桶（不同请求形状混在一起）。
这次人工造六个唯一提示词（4k 三个、6k 三个，前缀带 run id 保证冷），同一批字节在 A/B 两臂上各跑两遍，
ABBA 交错（A1→B1→B3→A2，每次重启清空 16 槽对话缓存）：

| 提示词 | 有表（A1∪A2，6 条） | 无表（B1∪B3，6 条） | 差 |
|---|---|---|---|
| 4k（4045/4054/4061 tok） | 5632 5610 5651 · 5997 5648 5649 → 中位 **5650 ms** = 1.394 ms/token | 5858 5856 6417 · 5965 5869 5863 → 中位 **5866 ms** = 1.447 | **−3.8%** |
| 6k（6031/6047/6054 tok） | 7877 7893 7821 · 7867 8754 7841 → 中位 **7872 ms** = 1.302 | 9671 8665 8638 · 8629 8619 8479 → 中位 **8634 ms** = 1.428 | **−9.7%** |

**结论与 W1309 相反**：表在 4k 与 6k 上都有收益，而且 6k 上更大（9.7% 对 3.8%）。W1309 那个
「3k–8k 反而 +13.6%」是日志分桶的假象——那一段的请求形状、chunk 边界、并发全都混在一起。
规则再确认一次：**参数效应必须人工单发配对，日志分桶只能用来找方向，不能用来定价。**

**一个必须记住的测量细节**：B 臂第一轮的第一条（p6c，9671 ms）比第三轮的同一提示词（8479）慢 14%。
重启后 51 s healthy + 20 s 沉降不够，热稳态还要更久。所以每臂要么先打一发废弃、要么取中位。
A1∪A2 与 B1∪B3 的中位已经把这个影响摊掉了（B 臂 12 条里最慢的两条正是那两条冷的）。

**然后是 `--mtp-window`。** 它不在生产 argv 里，而 register 的 P43 标 ADOPTED=8192，引擎默认是
**32768**（`generate.cpp:1062`），所以这又是一个「登了但没设」。它不是摆设：`mtp.load()` 与
`d->load()` 都吃这个值，是 draft layer 的注意力窗口。测法必须是长上下文（6k 的提示词窗口 8192
全覆盖，看不出差别）：三个约 20k token 的冷前缀，每个先载入再在同一会话上生成 128 token，每臂 9 样本。

| 臂 | tok/s（9 条中位） | 范围 | **accept 中位** |
|---|---|---|---|
| `--mtp-window 8192` | 55.30 | 45.8–59.9 | **78.2%** |
| 默认 32768 | **57.50** | 47.5–63.3 | **80.0%** |

差 4.0%，在 2×CV（≈15%）之内 ⇒ **不可判**；但两个独立指标（tok/s 与每窗口接受数）同向偏默认，
且 accept 率是不掺时钟抖动的那个指标。P43 的依据是上游对 Strix Halo 的建议，卡和 drafter 都不同。
**判 REJECTED，生产保持不设（=32768）**。

**本轮最值钱的东西是一个机制事实，不是性能数字。** 我试过把 `--spec 6`、`--draft-conf 0.7` 从
`user_args` 挪进 `args`（想让 register 能直接指挥它们），重启后引擎起成了 **`--draft-conf 0.5`**。
查源码：`terminal/serve/server.py:engine_args()` 先 `mine = user_args.capture(cfg)` 再 merge；
`terminal/strata_control/drafting.py` 的 `apply` 只把 **user_args 里**的 `--spec`/`--draft-conf`
当「人的选择」保留，args 里的会被 `CONF_STEPS = ((12000,0.35),(7500,0.5),(3000,0.7),(0,0.8))`
按**引擎专家槽数**重算。本机 8387 槽 ⇒ 落在 7500 档 ⇒ 0.5。

所以：**这两项的唯一权威位置是 `user_args`**，B12 那行才是它们的家；`P05` 以 ADOPTED 生成到 args
属于**重复登记同一个 flag**（这也正是 `--live` 一直显示 `--spec` 差异的来源，不是「漏设」）。
顺便把 0.5 与 0.7 也测了（同口径 n=8）：prose 45.29 vs 44.57、count 54.63 vs 57.61，方向相反且都在
2×CV 内 ⇒ **分不出高下，维持 B12 的 0.7**。

改完 register（P43→REJECTED、P05→REFERENCE、新增 P906 记这条机制）之后，
**`gen_config.py --live` 的 diff 第一次完全为空**——296 行权威件能逐字复现生产。

**顺带交叉验证了 W1307 那个 950 ms。** 16 槽下把同一批六个提示词复跑，全部命中：
`4040 reused + 5 read in 56–178 ms`，即 5 个新 token 花 11–36 ms/token；W1307 量到的是 92 个
新 token 花 950 ms = 10.3 ms/token。**同一个数**，再一次说明那 950 ms 是「碰专家」的固定成本，
不是 restore 的代价。

### W1311：chunk 大小有最优（16k），再大 GDN 就变二次；`--batch 2` 单请求付 42%

**先把 4k 到 32k 的相位摆开**（引擎自己的 `prefill timing` 行，按 tokens 分档取中位；注意这里的
tokens 比 `prompt` 行少 5，chat 模板的固定部分不在 prompt 路径里）：

| 相位 | 4k | 6k | 16k | 32k | 判断 |
|---|---|---|---|---|---|
| gemm gate/up | 579 ms/ktok (40.7%) | 501 (37.1%) | 422 (33.5%) | 373 (32.4%) | 随长度**下降**：规模效应 |
| **qsa attn** | **169** (11.9%) | 184 (13.7%) | **213** (16.9%) | 192 (16.7%) | 涨 26% 后平 |
| gdn | 178 (12.5%) | 174 (12.9%) | 167 (13.3%) | 159 (13.8%) | 恒定 |
| qsa proj | 71 | 76 | 67 | 60 | 恒定/微降 |

`qsa attn` 如果是纯 O(T²)，4k→32k 该从 169 涨到 1350；实测只到 192。原因是 prefill 分 chunk、chunk
固定，所以总量 ∝ T×chunk —— **能真正减少它的参数只有 chunk 大小**。

**于是把 chunk 跑成三臂**（`--prefill auto:{8192,16384,32768}`，同一批五个唯一提示词：一个 4k 对照、
两个约 16k、两个约 32k，全部冷前缀）：

| 提示词 | 8192 | **16384（现役）** | 32768 |
|---|---|---|---|
| 4k（4033 tok） | 1.723\* | **1.392** | 1.69\* |
| 16k（15774 / 15812） | **1.153 / 1.175** | 1.204 / 1.207 | 1.205 / 1.231 |
| 32k（31674 / 31640） | 1.112 / 1.115 | **1.106 / 1.108** | 1.343 / 1.340 |

\* 4k 那两条是各臂重启后的第一发，带沉降（见下），不可比。

**先看对照组**：4k 提示词的 `qsa attn` 在三臂里都是 **682 ms**，逐毫秒相同 —— 因为 `auto:N` 只是
**上限**，4k 在哪种设置下都是一个 chunk。这一条把测量可信度钉住了：差异不是噪声。

**16k 的提示词在 8192 下更快（2.6–4.2%）**，分段说是 attn 3294 → 2909（−11.7%），gate/up 基本不动
（6544 → 6453），wait copy 从 27 涨到 60（绝对值可忽略）。

**但 32k 的提示词在 32768 下崩了 21%**，原因不是 attn（6055 → 6890，只 +14%），是 **gdn**：
5038 → **9635 ms（+91%）**。而 16k 的单 chunk 里 gdn 是 2655，跟 16384 臂的 2651 一样。
也就是说 **GDN 的 recurrence 在 chunk 超过 16k 后变成二次**；把 32k 拆成两个 16k chunk 时它是线性的
（2×2651 ≈ 5038，实测 5038）。`--prefill auto:32768` 看着"更大更好"，实际是个陷阱。

**判：保持 `auto:16384`。** 8192 只在 8k–16k 那一段占优、32k 上还略差 0.5%；而真实流量里 32k+ 的
请求（W1307 记 444 个）是主体。收益 2–4% 且方向分裂，不值得为它换一个全局参数。

**然后是 `--batch 2`。** 引擎自己把代价算得清清楚楚，一条都不用我推：

```
strata generate: --batch: 2 slot sessions on CUDA0 (2.95 GiB each); 18.93 GiB free
strata generate: --batch 2: the slot sessions take 5.90 GiB of VRAM on CUDA0 that the expert cache would otherwise hold
strata generate: KVA (the approximate late-layer prompt read) is off here: batch slots (--batch)
strata generate: expert cache 5441 slots, 15.87 GiB of VRAM
```

**专家缓存从 8389 slots / 24.48 GiB 掉到 5441 slots / 15.87 GiB（−35%）**，KVA 被关，而且 drafter
从 DFlash2 换成了 MTP（DFlash2 不支持多请求，`--draft-conf` 也随之从 argv 消失）。三笔代价换来的是：

| 口径 | 生产（对照） | `--batch 2` |
|---|---|---|
| 单请求 prose | 44.57 tok/s（CV 6.8%） | **26.02**（CV 1.6%） |
| 单请求 count | 57.61（CV 5.0%） | **35.90**（CV 2.9%） |
| 4 个请求串行 | 21.87 s，23.41 tok/s 聚合 | — |
| 4 个请求并发 | — | 18.61 s，**27.51 tok/s 聚合（+17.5%）** |

**单请求 −42%，并发 +17.5%。** 生产是单用户、一次一个请求（W1307 已实测四个并发是排队），
所以这笔账只有一个答案：**判 REJECTED**，已回滚（回滚后 prose 46.54 / count 54.72，与判据同带内）。

顺带记一条：**4k 提示词上 KVA 根本没生效** —— 日志写得很直白
`KVA configured but NOT applied: the prompt is shorter than STRATA_KVA_MIN_PROMPT (prompt 4040 positions,
min_prompt 4096, suffix 2048)`。也就是说 W1309 里"4k 以下 rocBLAS 收益大"和"KVA 无影响"这两件事
不矛盾：在 4k 那一档 KVA 压根没参与。

**一个反复出现的测量坑，这轮第三次踩到，写成规则。** 每个臂重启后的**第一发**都偏慢：4k 对照组
在 8192 臂 6949 ms（对 16384 臂 5612，+24%）、32768 臂 6823 ms（+22%）；W1310 的 B 臂第一发也偏 14%。
`health ok` 之后 51 s + 20 s 沉降不够。**规则：跨臂比较的第一发一律丢弃，或每臂先打一发废弃请求。**

### W1312：prefill 的参数面探到底了 —— rocBLAS 表在 T≥4096 已是最优，swizzle 对 prefill 无效

W1311 把 4k+ 的相位拆清楚了（gate/up 33–40%、qsa attn 12–17%、gdn 12–14%），这一轮逐个去问
「还有没有便宜的余地」。答案都是没有，但每一步都能指出为什么。

**先看 rocBLAS 表的覆盖。** 表是 `f16o N K ldy T solution`，84 行、14 个形状 × 6 个 T 档
（256/512/1024/2048/4096/8192）。`closest()` 取**距离最近的 T 档**，所以 T=15774 的 16k chunk 会落到
8192 那一档。而表里最大的四个形状恰恰在那一档全是 `default`：

| 形状 | 256 | 512 | 1024 | 2048 | 4096 | 8192 |
|---|---|---|---|---|---|---|
| 10240×2560 | −119 | −119 | −119 | −195 | −193 | **default** |
| 12288×2560 | −119 | −119 | default | default | default | **default** |
| 6144×2560 | −115 | −119 | −194 | −195 | **default** | **default** |
| 2560×2560 | −106 | −115 | −192 | −193 | **default** | **default** |

规律是**T 越大越倾向 default**。这既解释了 W1309 的「收益随长度消失」（4k/6k 落到 4096 档，那里还是
tuned；16k 落到 8192 档，那里已经 default），也说明「补表」不是万能药。

**于是直接测外推**：给 10240×2560 加一行 T=16384、借用 T=4096 的 `−605559193`，开
`STRATA_ROCBLAS_VERBOSE=1` 看它到底有没有被用上。日志证明用上了 ——
`rocBLAS solution -605559193 for T=15817 N=10240 K=2560 ldy=10240`（T=15817 距 16384 是 567，
距 8192 是 7625，`closest()` 取了新行）。结果：

| 提示词 | 原表（8192 → default） | 加 T=16384 行（用 4096 的 index） |
|---|---|---|
| 16k（15774 / 15812） | **18988 / 19080 ms** | 19057 / 19561（**+0.4% / +2.5%**） |
| 32k（31674 / 31640） | 35041 / 35066 | 35307 / 35212（+0.8% / +0.4%） |

**借来的 index 在大 T 上确实更差。** 表自己的数据（8192 档测出 default 最好）与这次外推一致：
rocBLAS 在大 T 上自己的选择就是最优，`gate/up` 这一块（33–40%）没有参数层面的余地。已回滚。

**顺带发现表与实现的一处不一致**：实际调用是 `N=48 K=2560 ldy=96`，而表里写的是 `48 2560 48`，
ldy 不匹配 ⇒ 这个形状永远 `no row`、永远走 default。但它的量级可以忽略（48×2560×16000×2 ≈ 3.9 GFLOP，
对 expert GEMM 的 838 GFLOP 是 0.5%），不值得为它补表，记下来备查。

**再问 `qsa attn`。** gfx906 的 OPT 位（DPP/DP4A/LDS pad）W1309 已经测过（`attn-opt 0xd→0x4` 无变化），
但 `STRATA_GFX906_ATTN_QUERY_SWIZZLE` 在 **prefill 路径上从来没测过**。开起来（带 TRACE 确认生效）：

```
strata attn-query-swizzle: active=1 nq=1 cap=2051 kv_mode=3 lane_cell=0
```

`nq=1` 说明它在 decode 上生效（单 query），而 prefill 的结果是 16k **19045 / 19088 ms**（基线
18988 / 19080）、32k **35047 / 35022**（基线 35041 / 35066）—— **±0.3%，没有任何变化**。判无收益，已回滚。

**所以三个相位都被排除了**：`gate/up` 是 rocBLAS 在大 T 上的最优解；`qsa attn` 的 OPT 位与 query swizzle
都不动它；`gdn` 的约束是 chunk ≤ 16k（W1311 的二次复杂度）。4k+ 的 21 秒（32k+ 40 秒、13 万 token 149 秒）
**不再是参数能碰的东西**，下一步只能进代码：`qsa attn` 的 kernel 本身，或者 llama.cpp 上游那 40 多个提交
（HIP DPP、pin 专家不 direct I/O）。

### W1313：短对话的第二轮一直是冷的 —— 不是缓存不够，是门槛挡住了

W1307 的真实流量画像里有一格很刺眼：**500–1k 长度段 619 个请求，98% 完全零复用**。当时归因到
`--conversation-cache-min-tokens` 的「默认 1024」。这一轮把两件事都查清了。

**第一，那个值不是默认。** 引擎的 help 写得很清楚：`default 0 = park any`。生产里跑的 1024 是**显式设置**
的，而 `PARAM_REGISTER.tsv` 里**根本没有这一行**——这是第一个「设了但没登记」的参数（前几轮遇到的是反过来的
「登记了但没设置」）。

**第二，测量方法错了会得出完全相反的答案。** 我第一次让每个对话「两轮连着发」，结果 678 token 的对话在
1024 阈值下第二轮照样命中（`reused 673 of 691`，244 ms）。看起来参数没用。但日志同时在说
`skip parking (726 tokens, below the 1024 minimum)`——两件事都是真的，因为**连续两轮时第一轮的 session
还活着，第二轮走的是进程内续用，根本不经过 conversation cache**。W1307 的测法是「五个对话的第一轮全发完、
再发第二轮」，只有那样才真的落到 conversation cache 上。改成交错之后真相立刻出现：

| `--conversation-cache-min-tokens` | 第二轮 reused | read | 耗时 |
|---|---|---|---|
| **1024（原来的值）** | **0**（全冷） | 664–691 | **1812–1902 ms** |
| **512** | 643–668 | 18 | **236–266 ms** |
| 0 | 647–680 | 18 | 238–268 ms |

五个 ~700 token 的对话、交错两轮，同批提示词，唯一变量就是那个门槛。**第二轮从 1.85 s 掉到 0.25 s，
−86%。**

**然后验代价：短对话会不会把长对话挤出槽。** 一个 ~19k token 的对话先发，接着五个 700 token 的，
然后全部回来：

```
LONG   19246 tok reused 19230 read 16 in 300.0 ms
s0..s4   ~700 tok reused 653-686 read 16 in 242-281 ms
parked=10 bytes=4006921436 evictions=0
```

长对话照样 300 ms 回来，五个短的也全中，**evictions=0**，4.0 GB 占 8 GiB 预算的一半。

**为什么选 512 而不是 0**：这个 flag 的原始意图是「很短的边请求（标题、摘要）不要占长对话要的槽」。
归零会让它们也排队占槽；512 既覆盖了 500–1k 那一整段（W1307 里 98% 冷的那 619 个请求都在里面），
又保住了原意——407 token 的对话仍然打 `skip parking (below the 512 minimum)`。

**判：512，登记 P910。** W1307 那 619 个「零复用」请求，如果其中有相当比例是同一对话的后续轮次，
它们现在付的是 0.25 s 而不是 1.85 s。这条比这一轮之前试过的任何一项参数都便宜——不用换引擎、不用重编、
只改一个从来没人登记过的数字。

### W1314：报告走样的根因是「我改了自己的格式」；进度只有一个来源

这一轮不跑实验，只修两件基础设施上的事，因为它们错了会让后面每一轮的数字都不可信。

**第一件：四项报告。** 对照 `strata-report` 技能的十字段表，我最近五轮交的表缺了六个硬项——
F5 资源隔离、F7 回滚件、F9 ROCm、F10 llama.cpp、3a 的 19 个 flag、3b 的 env 明细；第四项
（进度）被我自己改成了「队列/状态」表。技能 §6 早就写了这个失败模式：老门是全文级匹配，
所以「正文提过 ROCm」也算过；W1025 才把 F9/F10 改成**行级 + 限定在「一、生产容器」段**
（`ci/report_lint.py:75`）。我这几轮正是那个形状。

本轮不是补两句话，是把十个字段**全部现场重采**。几个值得记的取值点：

- F2 的 51,173,000 B 来自 `docker exec stat -c %s`，不是上一轮的拷贝；
- F5 拿到 `ulimit -l = unlimited`、容器内 PID 20 的 `VmLck = 0 kB`（VmRSS 82,050,044 kB）；
- F6 拿到启动横幅的三件套：`expert cache 8386 slots, 24.47 GiB` / `the prompt path borrows
  2609 CUDA0 cache slots (7.62 GiB)` / `956 MiB of VRAM free with everything loaded`；
- F9 三个数分别来自 `/opt/rocm/.info/version`（10.1.0）、`hipconfig --version`
  （7.16.26323-0000000）、`hipcc --version`（AMD clang 24.0.0git e3dd2f54）—— 这台机器上
  它们互不相等，写「ROCm 10.x」等于没写；
- F10 是 b13032 / `845648f8a0a74c018feeb2209df046b16cb7522a` / 树 hash
  `deafe25f0fe7a1cbffb1e3c090e02ed6`（1830 文件全量 `md5sum | md5sum`）。

**顺带撞出两件事。** 一是门自己有个缺陷：Q 进度那条 pattern 是 `\d+\.\d%`，**只允许一位小数**，
我把真值写成 95.32% 反而判红、写成 95.3% 才绿 —— 这正是「数字为了过门被改写」的反面，
已改成 `\d+\.\d+%`（`ci/report_lint.py:30`）。二是 F10 的取法：容器 `/src/ci/lcpp_picks/PIN.toml`
还停在 `3cf03257`(b11062) / `bcb0152876`(b12180) / `4c1004c4`(mmq)，**没有 845648f8**；
而运行件 `/proc/20/exe` 与 `/home/albus/w1303/build_13032/strata` 逐位相同，那棵树链的是
`/home/albus/w1303/ggml13032`（`git log` 头 = `845648f`）。所以 F10 必须取**构建源**，不能取
镜像快照；这也把台账里 P1308（镜像 /src 与运行件构建源不一致）的证据从「提交号不同」
升级成「整份 PIN 落后两代」。

**第二件：进度归一 —— 而它比"漏账"严重得多：项目里有**两本**台账。**

我先是按「W1303 到 W1313 这十一轮一条都没入账」补了 36 行。补完自查时才发现，
"十一轮"这个数字是**从我的对话记忆起点算的，不是从台账的断点算的**：`deploy/PROGRESS.tsv`
的末条确实停在 W1283/W1284 一带，但 **W1285 起就分叉了** —— W1296–W1302 那批 `ledger_add.py`
的第一行写的是

```python
P = r"D:/workbuddy_space/archive/gfx906-mi50-governance/deploy/PROGRESS.tsv"   # albus/w1296/ledger_add.py:5
```

也就是说那几轮在往**本机治理仓**那本写，而我这轮在读写 **166** 那本。两本的形状：

| | A 本机治理仓 | B 166 生产机 |
|---|---|---|
| 行数 / 唯一 id | 1409 / 1401（自身 8 个重复） | 1390 / 1390 |
| 覆盖轮次 | **W1285–W1302** | W1303–W1314（本轮补的） |
| 加权 | 1437 / 1358 = 94.50% | 1417 / 1343 = 94.78% |

两本的末号当时都是 **P1319**，于是各自往上排：A 排到 P1339、B 排到 P1357 ⇒ **43 个编号同号不同条目**
（`P1320` 在 A 是「28 条远端 head 收敛」，在 B 是「主干 rebase 到 0.1.75.2」）。

合并按先占先得（`albus/w1314/merge_ledgers.py`）：A 的 W1285–W1302 **63 行并入**、
**我补的 44 行让号**（P1320–P1357 → P1400–P1437，C109–C114 → C200–C205）、A 自身的 8 个重复 id
改到 P1364–P1371 并在 note 标原号。写后校验 **1453 行 / 1453 唯一 id / 0 重复**。

| | 行数 | 加权总数 | 已结 | 完成率 |
|---|---:|---:|---:|---:|
| W1284（B 本当时的态） | 1346 | 1374 | 1308 | 95.19% |
| W1314 合并前（A 本） | 1409 | 1437 | 1358 | 94.50% |
| **W1314 合一** | **1454** | **1481** | **1393** | **94.06%** |
| 剔除 B3 死块池 | — | 1450 | 1389 | **95.79%** |

**第三件（顺着你的追问查出来的）：队列也丢了 6 条 + 2 条治理债。** 上一轮那 36 行只覆盖
"测了什么"，每轮末尾的「下一轮清单」一条都没进台账。最典型的是 `llama.cpp 845648f8 之后
40+ 提交`：**从 W1306 到 W1313 八轮都写在回复的队列里、台账里一次都没有**。补成 P1430–P1435
（512 实盘 / 16 槽 20+ 对话 / llama.cpp / 候选件 833c2ae4 / CPU_SHARE_MAX / 4k+ 进代码），
外加治理债 P1436（W1304–W1313 十轮没有 `reply.md` 副本）与 P1437（报告门从 W1282 起再没被调用，
`albus/w1002/round_close.py` 与 `tools/report_depth.py` 在本仓库都不存在），以及一条**只登记不下结论**的
P1438：同一份审计还发现 `source` 列的轮次编号在 [W824, W1314] 区间里有 **149 个从未出现**。
这批不能套「另一本有」的解释——那时只有一本台账；要按 `albus/w<编号>/` 目录、`docs` 记录与 git 提交
逐轮定性，本轮不定。

写盘遵守 W1309 的规则：三次写盘各自备份、写前打印行数、写后重读核对、不覆盖历史行。
**顺带修了自己一个 bug**：合并脚本第一版用 `split("\t")` 再要求恰好 10 列，而 note 字段本身含 tab，
于是 A 本 1409 行被读成 737 行（少一半）—— 靠干跑的行数比对抓到，改成 `split("\t", 9)`。
`PLAN_PROGRESS.md` 同步重写成真值（备份 `.bak_w1314` / `.bak_w1314d`），并新建
`deploy/albus/w863/plan_stats.py` 让任何人都能逐字复算（`--block` 出分布、`--open` 出队列）。

**代价与收益**：0 重启、0 换件、0 停机（本轮不碰引擎与 config，三方 md5 全程一致）。
收益不是性能，是**后面每一轮的分子分母都可复核，而且只有一个来源**。
