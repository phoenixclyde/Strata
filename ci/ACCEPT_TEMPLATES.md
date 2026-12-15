# accept 判据模板（P1595；W1382 起）

`ci/accept_spec.py` 的 `accept` 列是「这一行凭什么算做完了」的机器判据；R4 用
`ci/ACCEPT_FLOOR.tsv` 把它做成只升不降的 ratchet。P1595 处理的是 W1358 开出时
**1256 条闭合行只有 `NO_ACCEPT`**（`ci/ACCEPT_LEGACY.tsv` 按 id 逐个记账，只能减不能增）。

## 一条合格判据的最低要求

- 只用 `accept_spec` 支持的谓词：`exists` / `grep` / `sha256` / `minrows` / `rowid` /
  `round` / `selftest`；同一行多条用 `;` 连接，全部成立才算 real。
- 判据必须指向**该行自己的产物或结果记录**，且取**结果级字面量**：
  - 制品/版本落地 → 专项台账（`deploy/artifact_ledger.tsv`、`deploy/IMAGE_LEDGER.tsv`、
    `deploy/ROCM_STACK_LEDGER.tsv`、`deploy/params/PARAM_REGISTER.tsv`）或该轮
    `deploy/W###_*.md` / `AUDIT###_*.md` 里记录的结果 hash/tag/数值；
  - 实测/判否 → 该轮证据文件（`albus/w####/*`、`/home/albus/<round>/*`、
    `deploy/` 专项文档）里的**唯一测量值**（不是泛词）；
  - 源码改动 → 在源码里 grep 该符号/行为字面量（例：`kva.hpp::tap_first`）。
- 不接受的写法：引用 `PROGRESS.tsv` 自证；只 grep 一个到处都有的泛词；
  没有任何结果字面量只写 `exists:`；为了把数涨上去往 `ACCEPT_LEGACY.tsv` 加行；
  先把 id 从 legacy 删掉再补判据（顺序必须是**先让判据在 166 三根上 dry-run 通过**）。
- 每批先在一台目标机用 `accept_spec.run_one` 对三根
  （`pr/strata-fork` / `strata166` / `/home/albus`）dry-run，把 `bad=0` 的输出留档，
  再改账本；`floor` 升到新的 real 数（不是只 +20）。

## 分块模板

| 块 | 模板（状态） | 示例（W1382/B10） |
|---|---|---|
| B10环境与版本 | **已定**：版本/镜像/制品 → 专项账本或该轮结果文档里的 hash/tag；实测/判否 → 该轮证据文件里的唯一测量值；源码 → grep 源码符号 | `grep:deploy/artifact_ledger.tsv::e0a6987f732a401f780f5dad5812812f`；`grep:albus/w1323/s07_install.py::/data/bin/strata-0.1.77-w1322-1eecfa29`；`grep:engine/include/strata/prefill/kva.hpp::tap_first` |
| CI与治理 | **已定（W1383）**：门脚本/工作流里的结果字面量（`grep:`）或 `round:W####::path`（该轮提交确实改过那个文件）；台账/索引类用 `minrows:` / `grep:` 结果值 | `grep:.github/workflows/gpu-gate.yml::Checkout source is canonical`；`round:W1345::.github/workflows/check.yml`；`minrows:deploy/RELEASE_TAGS.tsv::77` |
| B1参数轴 | **已定（W1385）**：参数实测/判否 → `deploy/W832_OPT_PLAN_V2.md` / `W86x_*.md` / `AUDIT19_*.md` 或 `deploy/params/PARAM_REGISTER.tsv` 的结果级数值；源码核实 → grep 源码符号/注释；`docs/DOWNSTREAM.md` 的轮次回写段落可作结果记录 | `grep:deploy/W832_OPT_PLAN_V2.md::51.75 tok/s`；`grep:deploy/params/PARAM_REGISTER.tsv::524.45`；`grep:docs/DOWNSTREAM.md::794 ms` |
| B2数值债 | **已定（W1388）**：数值债/判据表 → `deploy/W832_OPT_PLAN_V2.md` §4.4 结果表或 `deploy/params/PARAM_REGISTER.tsv` 的符号+数值；判否教训 → 同文档结果段 | `grep:deploy/W832_OPT_PLAN_V2.md::STRATA_HC_Q8=0`；`grep:deploy/W832_OPT_PLAN_V2.md::0.0171`；`grep:deploy/params/PARAM_REGISTER.tsv::STRATA_MMQ_KQ` |
| B7配置旋钮 | **已定（W1388）**：旋钮实测/判否 → `docs/DOWNSTREAM.md` 轮次段、`deploy/W986_PLAN_V3.md`、`deploy/W832_OPT_PLAN_V2.md` 或 `PARAM_REGISTER.tsv` 的 env 行 | `grep:docs/DOWNSTREAM.md::conversation-cache-min-tokens`；`grep:deploy/W986_PLAN_V3.md::0.2–0.7%`；`grep:deploy/params/PARAM_REGISTER.tsv::STRATA_PREFILL_TIMING=1` |
| B8工程 / B6判定探针 | 待做：同上（一次性实测结论 → 结论表 + 行字面量） | — |
| 小宗块（B3入口与死块/B9否决不适用/B9显存/UI与观测/B3内存与缓存/B3git/依赖与版本） | **已定（W1389）**：结果文档里的唯一结果字面量（数值/哈希/run id/配置 md5/行号）+ 该行产物或源码符号；`PARAM_REGISTER.tsv` 的测量行、`W8xx`/`AUDIT*`/`W1174_MODEL_CARD.md`、`W832_OPT_PLAN_V2.md`、`W835/W828/W921/W932/W948/W1174/AUDIT94/95/100/101`、`CANDIDATE_POINTER.tsv`；表格用 `minrows:`（注意实有行数），无独立结果件的 4 条（P929/P930/P933/P1549）留 legacy→P1651 | `grep:deploy/W832_OPT_PLAN_V2.md::槽 7463→8301`；`grep:deploy/W1174_MODEL_CARD.md::b730d457`；`grep:deploy/AUDIT101_W1184.md::RUSTSEC-2026-0382` |
| 性能与标定 / 度量更正 | **已定（W1390）**：性能归档 → `deploy/FOUR_ITEM_REPORT_W1204\|W1205`、`AUDIT121–128`、`deploy/W832_OPT_PLAN_V2.md`；更正物理证据 → `/home/albus/w####`（相对根用 `w####/...`，如 `w1282/boundary2.json`、`w1301/A1.tsv`）或源码符号（`engine/...`）；JSON 用精确键值字面量（`grep:`） | `grep:deploy/AUDIT128_W1212.md::450.20 → 453.36`；`grep:w1282/boundary2.json::"pt": 16385`；`grep:w1301/A1.tsv::1894.30`；`grep:engine/include/strata/prefill/prefill.hpp::printed_ms_ple_` |

## 批次记录（累计 floor）

| batch | block | rows | 处理 | floor 前→后 | legacy 前→后 |
|---|---|---|---|---|---|
| W1382 | B10环境与版本 | 27（P1495/P1494/P1493/P1491/P1490/P1489/P908/P911/P1073/P1074/P1080/P1087/X14/X13/X12/X15/R83/R56/R48/R78/P293/P437/P440/P533/P536/P907/P950） | `ci/ACCEPT_BATCH_W1382.tsv`；dry-run 27/27 found（`albus/w1382/pred_dryrun_166.txt`） | 96→162 | 1256→1229 |
| W1383 | CI与治理 | 28（P926/P927/P957/P959/P966/P973/P1017/P1021/P1443/P1497/P1500/P1501/P1506/P1507/P1508/P1509/P1510/P1518/P1530/P1538/P1540/P1541/P1542/P1543/P1556/P1558/P1559/P1578） | `ci/ACCEPT_BATCH_W1383.tsv`；dry-run 28/28 found, bad=0（`albus/w1383/pred_dryrun_166.txt`） | 163→193（含 P1587/P1644 收口） | 1229→1201 |
| W1384 | ref-untouched 族（跨 B4/B8/B6/B5/B1/B10/交付门/度量更正） | 68（见 `ci/ACCEPT_BATCH_W1384.tsv`） | 逐行核 git 本轮提交 diff（旧式 subject 后缀 (W####) 或无 W 号被 round: 前缀判据误报）；4 行证据已失（P418/P338/P1367/P1482）；dry-run 69 条判据 69/69 ok（`albus/w1384/pred_dryrun_166.txt`） | 193→261（+P1594 收口=262） | 1201→1133 |
| W1385 | B1参数轴 | 51（见 `ci/ACCEPT_BATCH_W1385.tsv`） | 结果级字面量指向 `deploy/W832_OPT_PLAN_V2.md` / `W86x_*.md` / `AUDIT19_*.md` / `PARAM_REGISTER.tsv` / `docs/DOWNSTREAM.md`；P1c/P264/P489 3 条无独立结果件留在 legacy；dry-run 51/51 rows、74/74 predicates、bad=0（`albus/w1385/pred_dryrun_166.txt`） | 262→314（含 P1646 收口） | 1133→1082 |
| W1386 | CI与治理 | 42（见 `ci/ACCEPT_BATCH_W1386.tsv`） | 结果级字面量指向 `deploy/AUDIT*.md` / `FOUR_ITEM_REPORT_*.md` / `deploy/albus/w1315、w1326、w1341` 产物 / `docs/BRANCHES.md` / `.github/workflows/gpu-gate.yml`；W1352-B/P932 2 条无独立结果件留在 legacy（新开 P1648）；dry-run 42/42 rows、46/46 predicates、bad=0（`albus/w1386/pred_dryrun_166.txt`） | 314→359（含 P1641/P1643/P1645 收口） | 1082→1040 |
| W1387 | B10环境与版本 | 61（见 `ci/ACCEPT_BATCH_W1387.tsv`） | 结果级字面量指向 `deploy/AUDIT*.md` / `W832_OPT_PLAN_V2.md` / `W8xx-W9xx` 结果文档 / `PARAM_REGISTER.tsv` / `FOUR_ITEM_REPORT_W1172.md` / `AUDIT94\|95\|97` / `docs/BRANCHES.md` / `docs/DETAILS.md` 与已提交的 `docs/audits/2026-11-10-m7-freeze/evidence47` W1047-W1060 轮回复快照；dry-run 61/61 rows、113/113 predicates、bad=0（`albus/w1387/pred_dryrun_166.txt`） | 359→420（+P1437 收口=421） | 1040→979 |

| W1388 | B2数值债 + B7配置旋钮 | 20（见 `ci/ACCEPT_BATCH_W1388.tsv`） | B2 12 条指向 `deploy/W832_OPT_PLAN_V2.md` / `PARAM_REGISTER.tsv` / evidence47 w1060 回复；B7 8 条指向 `docs/DOWNSTREAM.md` / `W986_PLAN_V3.md` / `W832_OPT_PLAN_V2.md` / `PARAM_REGISTER.tsv`；dry-run 20/20 rows、40/40 predicates、bad=0（`albus/w1388/pred_dryrun_166.txt`） | 421→441（+P1649 收口=442） | 979→959 |
| W1389 | 小宗块（B3入口与死块 4 + B9否决不适用 5 + B9显存 5 + UI与观测 5 + 依赖与版本 6 + B3内存与缓存 2 + B3git 1） | 28（见 `ci/ACCEPT_BATCH_W1389.tsv`） | 指向 `W839_ARCH_ENTRY.md` / `generate.cpp` / `PARAM_REGISTER.tsv` / evidence47 AUDIT13 / `W835` / `W828` / `W832_OPT_PLAN_V2.md` / `W921` / `W932` / `W1174_MODEL_CARD.md` / `app.js` / `AUDIT94/95/100/101` / `W948` / `CANDIDATE_POINTER.tsv` / `REBUILD_RECIPE.tsv` / `WIDTH_SWEEP.tsv`；P929/P930/P933/P1549 4 条无独立结果件留 legacy（新开 P1651）；dry-run 28/28 rows、61/61 predicates、bad=0（`albus/w1389/pred_dryrun_166.txt`） | 442→470 | 959→931 |
| W1390 | 性能与标定 16 + 度量更正 12 | 28（见 `ci/ACCEPT_BATCH_W1390.tsv`） | 性能 16 条指向 `FOUR_ITEM_REPORT_W1204\|W1205`、`AUDIT121–128`、`W832_OPT_PLAN_V2.md` 与 `/home/albus` 旧证据目录 `w1204/pv2.json`、`w1206/r95_rows.json`、`w1208/p309_rows.json`、`w1209/p309_host_replay.cpp`、`w1211/probe_run_final.txt`|`gbuf_stride_probe.cpp`、源码 `native_qsa_score.cu`；度量 12 条指向 `w1280/ab_follow.py`、`w1282/boundary2.json|kva_Be.json|kva_Ae.json|step_ab.py`、`w1266/q_gate.*`、`w1236/arm/a.log|b.log`、`W832`、`w1297/run4.log`、`w1300/window3.log`、`w1301/A1.tsv|Afresh.tsv`、`w1302/fix_park_move.py|fix_qsa_vat.py`、`w1274/abba_result.json|writeback_p189.py`、`prefill.hpp`；度量更正余 14 条无独立结果件留 legacy（新开 P1652）；dry-run 28/28 rows、59/59 predicates、bad=0（`albus/w1390/pred_dryrun_166.txt`） | 470→498 | 931→903 |
| W1391 | B4上游移植 | 37（见 `ci/ACCEPT_BATCH_W1391.tsv`） | 指向 `deploy/W858_THREE_LINES.md` / `W832_OPT_PLAN_V2.md` / `W906`/`W899`/`W921`/`W922`/`W936`/`W938` / `W986_PLAN_V3.md` / `W1002_ENGINEERING_STATUS.md` / `docs/W1003_PORT_DECISION.md` / `AUDIT27_W1006_W1031.md` / `AUDIT28_OUTPUT_REMEDIATION.md` / `REBUILD_RECIPE.tsv` / `artifact_ledger.tsv` / `PORT_PLAN.md` / 源码 `qsa_select.cu` / `w1225/PREREG_W1225.md`；P338 证据失记录被 W832 原文推翻；dry-run 37/37 rows、77/77 predicates、bad=0（`albus/w1391/pred_dryrun_166.txt`） | 498→535 | 903→866 |

B10环境与版本、B2数值债、B7配置旋钮、B3入口与死块、B9否决不适用、B9显存、UI与观测、B3内存与缓存、B3git、性能与标定、B4上游移植十一块已在 legacy 清零；余 866 条跨块待补：B8工程 536 / B6判定探针 214 / B5本机缺口 93 / 度量更正 14（C101/C103/C104/C107/C109/C111/C112/C114/C120/C202/C203/C205/P1355/P1449，P1652）/ 依赖与版本 1（P1549）/ 主线与分支 2（P929/P930）/ 运维 1（P933）/ B1参数轴 3（P1c/P264/P489，P1647）/ CI与治理 2（W1352-B/P932，P1648）仍在 `ACCEPT_LEGACY.tsv`（小宗块 4 条另开 P1651，度量更正 14 条另开 P1652），P1595 保持 OPEN；后续批次按同模板续补。
| W1392 | B5本机缺口（89/93） | 89（见 `ci/ACCEPT_BATCH_W1392.tsv`） | 指向 `deploy/W832_OPT_PLAN_V2.md` / `W986_PLAN_V3.md` / `W882_OPT_PLAN_V5.md` / `W887`/`W892`/`W897`/`W873`/`W927`/`W938`/`W939`/`W951`/`W944`/`W940`/`W1002` / `AUDIT26/27/28/29/102–108/110–112/114/115/118–120/122/128/160` / `FOUR_ITEM_REPORT_W1171/W1172/W1190/W1204/W1205` / `REBUILD_RECIPE.tsv` / `artifact_ledger.tsv` / `PORT_PLAN.md` / `PLAN_PROGRESS.md` / `HANDOVER_W1165.md` / `docs/DOWNSTREAM.md` / `docs/DETAILS.md`；P288/P289/R109/P1063 4 条无独立结果件留 legacy（新开 P1654）；dry-run 89/89 rows、246/246 predicates、bad=0（`albus/w1392/pred_dryrun_166.txt`） | 535→624 | 866→777 |

B5本机缺口 93 条已在 legacy 清零（89 条补判据 + 4 条转 P1654 登记）；余 777 条 legacy 跨块待补：B8工程 536 / B6判定探针 214 / 度量更正 14（P1652）/ B1参数轴 3（P1647）/ CI与治理 2（P1648）/ 主线与分支 2 / 运维 1 / 依赖与版本 1（P1651 四条）/ B5本机缺口 4（P1654），P1595 保持 OPEN；后续批次按同模板续补。
| W1393 | B6判定探针（196/214） | 196（见 `ci/ACCEPT_BATCH_W1393.tsv`） | 指向 `deploy/W8xx/W9xx/W10xx` 结果文档与 `AUDIT16/24/29` 等审计、`FOUR_ITEM_REPORT`、`docs/*.md`；R81/P292/P301/P466/P585/P1078/P1082/P1086/P1091/P1098/P1120/P1127/P1128/P1160/P1167/P1407/P1409/P1410 18 条无独立结果件留 legacy（新开 P1655）；dry-run 196/196 rows、387/387 predicates、bad=0（`albus/w1393/pred_dryrun_166.txt`） | 624→820 | 777→581 |

B6判定探针 214 条已在 legacy 清零（196 条补判据 + 18 条转 P1655 登记）；余 581 条 legacy 跨块待补：B8工程 536 / 度量更正 14（P1652）/ B5本机缺口 4（P1654）/ B1参数轴 3（P1647）/ CI与治理 2（P1648）/ 主线与分支 2 / 运维 1 / 依赖与版本 1（P1651 四条）/ B6判定探针 18（P1655），P1595 保持 OPEN；后续批次按同模板续补。
| W1394 | B8工程（493/536） | 493（见 `ci/ACCEPT_BATCH_W1394.tsv`） | 指向 `deploy/W8xx/W9xx/W10xx/AUDIT*` 结果文档、`REBUILD_RECIPE.tsv`、`CANDIDATE_POINTER.tsv`、`docs/DOWNSTREAM.md` 等；G1a/G1d/P306/P352/P371/P375/P397/P422/P564/P565/P569/P570/P582/P633/P634/P636/P637/P677/P680/P693/P697/P698/P706/P719/P838/P771/P778/P801/P809/P821/P824/P880/P900/P1184/P1188/P1197/P1202/P1225/P1260/P1275/P1284/P1350/P1450 43 条无独立结果件留 legacy（新开 P1656）；dry-run 493/493 rows、978/978 predicates、bad=0（`albus/w1394/pred_dryrun_166.txt`） | 820→1313 | 581→88 |

B8工程 536 条已在 legacy 清零（493 条补判据 + 43 条转 P1656 登记）；余 88 条 legacy 跨块待补：B8工程 43（P1656）/ 度量更正 14（P1652）/ B5本机缺口 4（P1654）/ B1参数轴 3（P1647）/ CI与治理 2（P1648）/ 主线与分支 2 / 运维 1 / 依赖与版本 1（P1651 四条）/ B6判定探针 18（P1655），P1595 保持 OPEN；后续批次按同模板续补。
