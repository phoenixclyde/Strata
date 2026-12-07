# engine/third_party/ —— 这里的东西，哪些是「引擎编的那棵」，哪些不是

> **W1320 写这份文件的原因**：一个读者打开这个目录，会看到 `ggml/VERSION.txt`（3cf03257 / b11062）
> 和 `strata-ggml/`（一份完整的 ggml 副本），自然会以为「引擎就是从这儿编的 ggml」。
> **不是。** 生产引擎（`c4dfbecd…`，51,173,000 B）编译时用的是仓库外的一棵树
> `/home/albus/w1303/ggml13032`（git worktree，HEAD `845648f8` = b13032），构建时只读挂到容器 `/ggml`。
> 这件事没有运行时痕迹可查，只有三个文件能证明：`build.ninja` 的 `-I/ggml/...`、`CMakeCache` 的
> `STRATA_GGML_DIR`、以及 `<build>/strata` 的 md5 与生产件相同。判据在 `ci/ggml_home.py`（GGML_HOME 门）。

## 四层归属（一份文件只属一层，别混用）

| 层 | 位置 | 是什么 | 谁读它 |
|---|---|---|---|
| ① 实建钉 | `ci/lcpp_picks/PIN.toml` 的 `build_pin`（`sha`/`alias`/`tree`） | 引擎**实际被编译时**用的 ggml 提交 | `ci/build_image.sh`、镜像 tag 的 pin 段、`ci/deploy_gate.py` D8 |
| ② 实建树 | `/home/albus/w1303/ggml13032`（**仓库外**，只读挂 `/ggml`） | ①corresponding 的工作树；1830 文件 / 33 MB | 构建（`-DSTRATA_GGML_DIR`） |
| ③ vendored | `engine/third_party/strata-ggml/`（本目录，131 文件） | **冻结在 b11062**，只服务 **CPU 构建与测试 oracle** | 没传 `-DSTRATA_GGML_DIR` 的 CPU/测试构建 |
| ④ 上游标记 | `engine/third_party/ggml/VERSION.txt` + `ggml-common*.h`（4 文件，与上游逐字节相同） | 上游自己 own-stack 之后留下的版本标记 | 人读 |

**③ 与 ② 差 1768 个提交。** 所以「测试通过」不等于「生产就是这样」——这是 R101 / P1463 要收拾的。

## 为什么不在 third_party（历史，不是疏忽）

- 上游 `Niko1221/Strata` 在 `3e26b4e15`「[Engine] remove llama.cpp's MMQ build path and the vendored
  ggml-cuda (own-stack step 10)」把 `third_party/strata-ggml` **删掉了**：上游不再用 llama.cpp 的 MMQ。
- 我们在 `819f7e996`「r63: A1b MMQ bridge restore (10 impl + 3 abi hdrs + vendored 131 + cmake wiring)」
  把它**加回来**，因为下游的性能路径（prefill 的 expert 乘积）就用 llama.cpp 的 MMQ kernel——
  `engine/src/prefill/a1b_inst_*.cu` 直接 `#include "mmq.cuh"`，把模板实例化进引擎自己的 TU。
- 加回来的那份冻在 b11062，而引擎的 MMQ 桥（`engine/src/prefill/moe_mmq.cu`）要 b12361 引入的
  `ggml_cuda_mm_id_tile_spec`。于是 `strata_ggml_require_mmq_abi()` 在配置期直接 FATAL，
  **强制 CUDA/HIP 构建传 `-DSTRATA_GGML_DIR`** —— 生产构建从那天起就用仓库外的树。
- 把 vendored 刷新到 b12361+ 是 **R101**，一直没做。清单在
  `strata-ggml/REFRESH_MANIFEST.tsv`：**95 个路径** b13032 里有（可直接覆盖）、
  **35 个是下游新增**（`ggml-cuda-tq/` 32 个 TQ 变体的 MMQ 实现、`ggml-cpu/iqp.{cpp,h}`、
  `strata-quant-common.h`——b13032 里没有，刷新时必须保留）、1 个是本文件体系里的 `UPSTREAM.md`。

## 目标（与上游一致）

`third_party/` 是「引擎编的那棵 ggml」的家。达成条件：`-DSTRATA_GGML_DIR` 不再需要，
`ci/ggml_home.py` 的 **G4 从 WARN 变 PASS**（实建树在仓库内）。在此之前，**不要把本目录当成
「引擎编译所用版本」**——那是 ① 和 ② 的事。
