# 分支治理：一条源码线 + 一个实验存档（W1285 / P1320）

> 本文不是新政策，而是把 `docs/DOWNSTREAM.md` 开头已立的那条纪律真正执行到底：
> **唯一源码分支 = `gfx906/mi50`；`ci/**` 只作证据，不得构建。**
> 判据、清单、恢复方法都在这里，后续任何"这个分支能不能删"的问题按本文回答，不再一事一议。

## 1 治理前后的形状

| 时点 | 远端 head | 本地分支 | worktree |
|---|---|---|---|
| 治理前 2026-11-30 20:40 | 28 | 25 | 7 |
| 治理后 2026-11-30 21:20 | 3 | 3（+1 宿主） | 1 |
| W1286 之后 | 2 | 2（+1 宿主） | 1 |

分支暴涨的机制很简单：**每个工作项开一条 `w<编号>/mainline`，做完后快进合回主线，却不删源分支**。
于是每条分支都成了主线历史上的一个点，永久留在分支列表里。它们不是"未完成的工作"，是"已完成工作的书签"。

行业惯例（trunk-based development / GitHub flow）对这件事的判断是一致的：
特性分支的生命周期以"合并"为终点，合并即删 head 分支；需要留痕就用 **tag**，不用分支。
分支是"还在动的指针"，一旦不动了，它的信息价值就只剩"那个提交是哪一次"—— 这正是 tag 的语义。

## 2 判据：删之前必须拿到四级证据之一

脚本 `albus/w1284_branch/branch_audit.py` 对每条 ref 机械判定，`apply.py` 在删除前重新判一次（fail-closed）：

| 级别 | 判据 | 命令 | 能否删 |
|---|---|---|---|
| **A 祖先** | 分支 tip 是主线祖先，即分支上每个提交都在主线历史里 | `git merge-base --is-ancestor <tip> gfx906/mi50` | 可删，零损失 |
| **B 树相同** | 树内容与主线逐字节相同（提交不同也算） | `git diff --quiet gfx906/mi50 <tip>` | 可删，零内容损失 |
| **C 补丁等价** | 每个提交都有上游等价补丁（squash/rebase 后的形态） | `git cherry gfx906/mi50 <tip>` 全部 `-` | 可删，内容已在上游 |
| **D 独有** | 以上都不成立 | `git log --cherry-pick --right-only gfx906/mi50...<tip>` 非空 | **不删**；先进别的分支，或保留 |

A 类占绝大多数（41/47 条被删 ref）。它们看着"有 47–1302 个文件差异"，那是**主线领先它们的量**，不是它们独有的内容。
判 A 类只需要一条：tip 是主线祖先。祖先提交永远随主线可达，删分支不会让任何对象变成孤本。

## 3 保留的两条（以及为什么）

| 分支 | 理由 |
|---|---|
| `gfx906/mi50` | 唯一源码/发布主线；GitHub 默认分支；CI 与 `ci/build.sh` 的分支断言都指向它 |
| `attic/negative-results` | **新建**。判否实验 P1314（lookup 一票否决）与 P1318（chunk 折半）的代码存档。两条实验各有 1 个独有提交，按 D 类规则不能直接删，先把它们 `merge --no-ff` 进来，原提交成为本分支祖先 ⇒ 再删原分支 |

第三条 `w1176/d8-identity` 曾以"真孤本"身份保留了一天：`ci/deploy_gate.py` +113/−4 的 D8 镜像身份门从未进主线。
W1286（`afd5834b5`）把它并入主线，自测 38/38，孤本消失，分支随即删除。
它的判据是**四方一致**：`tag == /src/BUILD-IMAGE.json.image_tag_standard == label strata.image.standard == ROCm 去点码`（10.1.0 → `101`，是版本码不是构建序号）。
只在 `--image` 装机时生效；引擎件装机记 `N/A`，不拦。
**接线现状（读调用点核实）**：构建侧已接 —— `ci/build_image.sh` 写完 `BUILD-IMAGE.json` 后，把 tag / label / json / ROCm 四项从**新镜像里读回来**自检，不一致就失败；
装机侧仍是规程 —— `ci/deploy.sh` 只装引擎件（`cp exe → config → restart`），镜像装机是 `recreate.sh` 手写 `docker run`，
须人工先跑 `ci/deploy_gate.py --image <tag>` 并要求 PASS（P1323）。
换句话说：门已入库、判据可测、构建侧闭环；**装机侧尚未强制**，这是待办而不是已生效的拦截。

`attic/negative-results` 的设计意图：**以后所有"判否但有代码"的实验都往这里合**，一个分支装下全部负结果，而不是每条实验留一条分支。
它的净改动应当永远等于"所有已归档实验的并集"，可随时用 `git diff gfx906/mi50 attic/negative-results --stat` 复核。

## 4 删除清单

远端 27 条、本地 22 条（含 W1286 之后才删的 `w1176/d8-identity`），逐条判定与 sha 见 `albus/w1284_branch/audit.json` 与 `apply_log.txt`。

- **A 类 41 条**（远端 23 + 本地 18）：`gfx906/mi50-v0.2.18`、`r63/a1-hyb`、`r65/integ`、`r67/kva-taps`、`r67/rebuild`、
  `rebase-candidate-20261112`、`rebase-gfx906-r51`、`w1254/rebase`、`w1255..w1275/mainline`（含 `w1273b`）、`w1283/p1319`。
- **D 类 2 条**（先入 attic）：`w1280/p1314`、`w1282/p1318`。
- **C 类 1 条**（本地）：`backup/mi50-pre-w1254`，5/5 补丁与主线等价。
- **D 类 1 条**（远端，白名单）：`dependabot/npm_and_yarn/apps/host/vite-6.4.6`。
  PR #3 已于 2026-11-12 合并关闭；它的唯一增量是 `apps/host/package.json` 的 `vite ^6.4.6`，
  而 `apps/host/` 已被下游裁剪出当前主线，同一行内容存在于 16 个已推送 tag 中（含 `archive/w1175-mainline-ci-20261128`）。
- **stale tracking ref 2 条**：`refs/remotes/from166/mi50`、`refs/remotes/gate/gfx906/mi50`。
  这两个 remote 早已从配置里移除，ref 是残留；tip `3bba5ba42` / `5579addaa` 由已推送的
  `pre-w1176/local-3bba5ba42` 覆盖。
- **D 类 1 条（W1286 后）**：`w1176/d8-identity`。不是删除，是**孤本被消灭**：代码先进主线
  （`afd5834b5`，自测 38/38），主线成为它的新持有者，分支才删。这条是"D 类不能删"规则的正确出口 ——
  先让内容在别处可达，再删。

## 5 孤本保护：先 tag 后删

只有非 A 类需要 tag（A 类由主线历史永久可达，打 tag 是冗余）。四个归档 tag，均为 annotated 且已推到 origin：

```
archive/branch-20261130/dependabot/npm_and_yarn/apps/host/vite-6.4.6
archive/branch-20261130/w1280/p1314
archive/branch-20261130/w1282/p1318
archive/branch-20261130/backup/mi50-pre-w1254
```

命令序列（`apply.py` 的顺序，也是本文建议的手工顺序）：

```bash
git tag -a archive/branch-YYYYMMDD/<name> <sha> -m "Archive <name> before branch deletion"
git push origin refs/tags/archive/branch-YYYYMMDD/<name>   # 先让远端可达
git push origin --delete <name>                            # 再删远端
git branch -d <name>                                       # 本地只用 -d，让 git 再拦一次
```

`-D` 只在有机械证明时使用：本脚本仅对 `backup/*`（cherry 全等价）与已合入 attic 的两条实验放行。

## 6 删完的机械验证

比"看起来对"更硬的判据：**每条被删分支的 tip，必须仍被某个 ref 包含**。

```bash
git for-each-ref --contains <sha> --count=1 --format='%(refname:short)'
```

`apply.py` 对 49 条被删 tip 逐条跑这条命令（W1284 的 47 条 + W1286 的 2 条 `w1176/d8-identity`），
结果写在 `apply_log.txt` 的 `deleted tips still reachable` 一行。
若出现 `ORPHAN!!`，说明产生了孤本，必须立刻用归档 tag 恢复。

## 7 恢复一条被删分支

```bash
git checkout -b <原分支名> archive/branch-20261130/<原分支名>
git push -u origin <原分支名>
```

A 类分支连 tag 都不需要，直接 `git checkout -b <名> <sha>` 即可 —— sha 在 `audit.json` 里。

## 8 worktree

治理前 7 个，移除 6 个（`_wt/w1254`、`albus/w1175/mainline_wt`、`albus/w1176/{d8-identity,main-on-r65,r65-rebase,rebase-main}`）。
移除前先 `git -C <wt> checkout -- .` 复原那个被删的跟踪文件（`terminal/integrations/harness/tool_flow_e2e.py`），
确认 `status --porcelain` 为空后再 `git worktree remove`，不用 `--force`。

保留 `C:/Users/clyde/WorkBuddy/Worktrees/strata_ws/gfx906-mi50-f971e2f2`：它是 WorkBuddy 宿主建的工作树，
含 150.4 MB / 8939 个未跟踪文件（`albus/` 历史脚本、`.r52_work/` 等），删除等于永久丢掉这些孤本。
它对应的分支 `workbuddy/gfx906-mi50-f971e2f2` 一并保留。

## 9 仍未决

| 项 | 状态 | 说明 |
|---|---|---|
| P1321 D8 镜像身份门进主线 | **DONE（W1286）** | `afd5834b5`，自测 38/38；判据四方一致，只在 `--image` 时生效 |
| P1322 唯一镜像构建入口 + `/src/BUILD-IMAGE.json` | **DONE（W1287）** | `ci/build_image.sh`：`--base/--head/--pin/--rocm-code/--tag`，默认 dry-run；尾段与 base 的 ROCm 码不符即拒；构建后把 tag/label/json/ROCm 四项从新镜像读回自检。实证 `mi50-u0.2.23-2e90eeb3-b12830-101`，18 s，四方一致；门 D8 对该镜像 PASS，对无 JSON 的生产镜像 REFUSE |
| P1323 镜像装机脚本入 `ci/` 并强制先跑 D8 | OPEN | 装机仍是 `albus/w12xx/recreate.sh` 手写 `docker run`；门目前是规程不是强制，装镜像前须人工跑 `ci/deploy_gate.py --image <tag>` 并要求 PASS |
| 宿主工作树 150 MB | 保留 | 路径不在项目内，清理由机主决定 |
| 5 个 workflow 监听 `main`，远端无 `main` | 记录 | 删除前后都如此，属既有状态；这些 workflow 在下游永不触发，要么补 `main` 指针要么改 `branches:` |
| `gfx906/mi50-v0.2.18` | 已删 | 名字像发布线，实为 2026-11-22 的一个历史点（A 类），发布由 `mi50-*` tag 承载 |
