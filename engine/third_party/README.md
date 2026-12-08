# engine/third_party/ —— 这里的东西，哪些是「引擎编的那棵」，哪些不是

> **W1321 更正 W1320 的一条事实**：W1320 说「上游 `3e26b4e15` 把 `third_party/strata-ggml` 删掉了」——**不对**。
> 那个提交只删了 `ggml/src/ggml-cuda` 与 `ggml/src/ggml-cuda-tq` 两个子树（64 行清单，`check_vendored: 62 files`），
> **ggml-base / ggml-cpu 这份 vendored 副本上游一直留着**（`git ls-tree upstream/main` 64 个文件，pin 也是 b11062）。
> 所以本目录的布局本来就和上游一致；不一致的是我们自己在 r63 加回来的那 68 个文件。
>
> 另一个读者陷阱不变：`ggml/VERSION.txt`（3cf03257 / b11062）+ 一份 ggml 副本，会让人以为「引擎就是从这儿编的」。
> **不是。** 生产引擎（W1323 起是 `1eecfa29…`，53,456,928 B）编的是仓库外的 `/home/albus/w1322/ggml13085`（**b13085**，`aa16847d`）；
> 上一件 `c4dfbecd…`（51,173,000 B）编自 `/home/albus/w1303/ggml13032`（b13032），两棵树都还在盘上，回滚不需要重编，
> 构建时只读挂到容器 `/ggml`；判据在 `ci/ggml_home.py`（GGML_HOME 门）。

## 四层归属（一份文件只属一层，别混用）

| 层 | 位置 | 是什么 | 谁读它 |
|---|---|---|---|
| ① 实建钉 | `ci/lcpp_picks/PIN.toml` 的 `build_pin`（`sha`/`alias`/`tree`） | 引擎**实际被编译时**用的 ggml 提交（**b13085 / `aa16847d` / tree `94863d4d`**，与在产件一致；回滚目标 `b13032` 记在同一文件的 `build_pin_previous`（RETIRED）） | `ci/build_image.sh`、镜像 tag 的 pin 段、`ci/deploy_gate.py` D8 |
| ② 实建树 | `/home/albus/w1322/ggml13085`（在产件，b13085）；`/home/albus/w1303/ggml13032`（回滚件，b13032）（**仓库外**，只读挂 `/ggml`） | ①对应的工作树 | 构建（`-DSTRATA_GGML_DIR=/ggml`） |
| ③ vendored | `engine/third_party/strata-ggml/`（本目录，**64 文件**） | **与上游逐字节相同**，pin b11062，只服务 **CPU 构建与测试 oracle** | 没传 `-DSTRATA_GGML_DIR` 的 CPU/测试构建 |
| ④ 上游标记 | `engine/third_party/ggml/VERSION.txt` + `ggml-common*.h`（4 文件） | 上游 own-stack 之后留下的版本标记 | 人读 |

**③ 与 ② 差 1768 个提交。** 所以「测试通过」不等于「生产就是这样」——这条结论不变。
**但「把 ③ 刷新到 ②」不是正确的修法**（见下）：③ 是上游的 CPU/测试钉，动它等于单方面改上游的 vendored 副本。

## W1321 删掉的那 68 个文件：为什么删，凭什么证明删了没事

r63（`819f7e996`）为恢复 MMQ 桥，把上游 0.2.16 删掉的 `ggml/src/ggml-cuda/`（34 个）和
`ggml/src/ggml-cuda-tq/`（32 个 TQ 变体）又加了回来，还多带 `REFRESH_MANIFEST.tsv` 与
`strata-quant-common.h`（正本在 `engine/include/strata/quant/`，两份 md5 不同：`03f20d2e` vs `b992f17c`）。
这 68 个文件构成了一份**比实建树旧 1768 提交、且谁也没在编的平行副本**：

1. **0 处引用**：`engine/src` + `engine/include` 里 `#include "ggml-cuda/...` 命中 **0**（`ggml-cuda-tq` 同样 0）。
   引擎的 MMQ 头从 `-I/ggml/ggml/src/ggml-cuda` 取（`build_13032/build.ninja` 编译行逐字如此），
   构建图的 include 路径里**根本没有 `third_party/` 这一支**。
2. **上游自带测试就判它违规**：`terminal/tools/test_no_llama_download.py:53` 断言
   `engine/third_party/strata-llama` **不存在**；`terminal/setup.py` 里的 `LLAMA_CPP_ZIP` 也在禁止名单里。
   改之前该测试 **2 红 / 5**，改之后 **5 绿**。
3. 删除前逐文件留了 sha256 + 字节数：`albus/w1321/removed_files.tsv`（69 行）。
   要复原：`git checkout 819f7e996 -- engine/third_party/strata-ggml/ggml/src/ggml-cuda-tq`。
4. 一处**没删**：`ggml/src/ggml-cpu/iqp.{cpp,h}` —— 它们在**上游的** vendored 树里
   （`git ls-tree upstream/main` 第 39/40 行），不是我们加的；`ggml-cpu/CMakeLists.txt:34` 真的编它们。
   W1320 的清单按「在不在 llama.cpp b13032 里」分类，把这两个误标成了 downstream。

**效果（可复算）**：`git ls-tree -r HEAD` 9133 路径 vs `upstream/main` 8860；我们比上游多的 **273 → 204**
（删 69 个：68 个在 `strata-ggml/` 下 + `strata-llama/UPSTREAM.md`）。
`engine/third_party/strata-ggml/` 路径集与上游 **64 = 64**、逐字节 **0 差异**。
`tools/check_vendored.py` → `62 files (60 upstream, 2 edited, 0 added)`（2 edited 是上游自己裁剪的 CMakeLists）。

## MMQ 桥到底要 ggml-cuda 的哪些头（从 ① / ② 取，不从本目录取）

`engine/src/prefill/moe_mmq.cu` 用 `ggml_cuda_mm_id_tile_spec`（b12361 引入），
`a1b_inst_*.cu` 十份 `#include "mmq.cuh"` 把模板实例化进引擎自己的 TU。需要的头：
`common.cuh`、`mma.cuh`、`mmq*.cuh`、`quantize.cu/.cuh`、`vecdotq.cuh`、`vendors/{cuda,hip}.h`，
以及 Strata 出货格式（Q2_0、IQ2_XXS/XS/S、IQ3_XXS/S、IQ4_NL/XS、Q8_0、Q5_0、Q4_K、Q5_K、Q5_1、Q6_K）的 MMQ 实例。
它们全部来自 `-DSTRATA_GGML_DIR` 指向的那棵树；**本目录不提供，也不需要提供**——
`strata_ggml_require_mmq_abi()` 在 `STRATA_GGML_DIR` 为空时配置期 FATAL，根本走不到读本目录那一步。

## 判据（写死在门里，不靠人记）

- `ci/ggml_home.py` **G1** 构建图的 ggml 根 == PIN.toml build_pin；**G1c** 该构建目录的产物 md5 == 生产件；
  **G2** 本目录两个标记同指一棵（b11062，与实建不同 ⇒ vendored 不是引擎编的那棵）；
  **G3** 引擎真带 ggml 符号与 mmq 桥；**G4** 本目录**不含** `ggml/src/ggml-cuda*`（平行副本不许回来）+ 路径集不超出上游 64 文件。
- `tools/check_vendored.py`：逐文件 sha256 对 `strata-ggml/UPSTREAM.md` 的清单。
- `terminal/tools/test_no_llama_download.py`：仓库里不许出现 llama.cpp 源码树或下载 URL。
