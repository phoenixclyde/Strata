# DeepSeek-V4.1-Flash-1214 (`strata-dsv41`)

Strata runs [DeepSeek-V4.1-Flash-1214](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214) directly from 5-shard [ISTA-DASLab GSQ-RCO GGUF](https://huggingface.co/ISTA-DASLab/DeepSeek-V4.1-Flash-1214-GSQ-RCO-GGUF) files on its dedicated shape engine (`strata-dsv41`, package shape `dsv41`), with no pack conversion step.

## Quick start

```sh
strata launch --family deepseek41 --model GSQ-RCO-IQ1_S --plan
strata launch --family deepseek41 --model GSQ-RCO-IQ1_S --yes --no-tui
```

## Supported quantizations

| Build | Bit width | 5-shard total | MoE experts | Recommended hardware |
| --- | ---: | ---: | ---: | --- |
| **GSQ-RCO-IQ1\_S** *(default)* | 1.50 bpw | 96.71 GiB | 91.87 GiB | 12–24 GiB GPU + 96–128 GiB RAM |
| **GSQ-RCO-IQ1\_M** | 1.75 bpw | 112.73 GiB | 107.89 GiB | 16–32 GiB GPU + 128 GiB RAM |
| **GSQ-RCO-IQ2\_XXS** | 2.00 bpw | 129.27 GiB | 124.21 GiB | 24–32 GiB GPU + 128–192 GiB RAM or UMA |

The dense trunk is ~5.8 GiB and stays pinned on the GPU, while hot experts fill remaining VRAM and cold experts spill automatically to host RAM or SSD.

## Built-in companions

- **Engram table (3-format auto-selection):** Strata automatically selects the best local Engram table beside the model in priority order:
  1. `DeepSeek-V4.1-Flash-1214-Engram-IQ4_NL.gguf` (**103.00 GiB**, default download)
  2. `DeepSeek-V4.1-Flash-1214-Engram-Q8_0.gguf` (**100.8 GiB**, local sidecar / custom mirror)
  3. Official 1214 MXFP8 safetensors (`model-00047-of-00048.safetensors` + `model-00048-of-00048.safetensors`, **189.12 GiB**)
- **DSpark-3 MoE drafter:** `dspark-DeepSeek-V4.1-Flash-1214-MXFP4.gguf` (**7.92 GiB**), ON by default with adaptive backoff.
- **Vision:** `mmproj-DeepSeek-V4.1-Flash-1214-Q8_0.gguf` (**0.48 GiB**) or `mmproj-DeepSeek-V4.1-Flash-1214-BF16.gguf` (**0.91 GiB**).

## Hardware support

- **NVIDIA (CUDA):** Windows x86-64, Linux x86-64, and NVIDIA DGX Spark (Linux ARM64)
- **AMD (HIP):** Windows and Linux
- **Intel Arc (SYCL):** Windows (Linux SYCL is planned for a later release)
- **Apple Silicon (Metal):** macOS ARM64

Context scales up to 1M tokens (`1,048,576`; default `131,072`). Sampling defaults follow the official model card (`temperature=1.0`, `top_p=1.0`), with reasoning effort levels `none`, `low`, `medium`, `high` *(default)*, and `max`.

## gfx906 (MI50) notes

- AMD gfx906 (MI50, 32 GiB, wave64): built with the `mi50` variant (`STRATA_HIP_GFX906`), which compiles the same
  sources through the platform gfx906 compatibility layer (32-lane logical warps on the 64-lane wavefront, `v_dot4`
  for `__dp4a`, no WMMA). Measured on one MI50: the build finishes with no errors, the host tests (`ds4_q10_test`,
  `ds4_mv_arch_test`) pass, and the GPU kernel test (`ds4_q10_hip_test`) passes its Q1_0, Engram and Q5_K checks. A
  full load on a 32 GiB MI50 with the IQ1_M build runs in production (256K context, 3128 routed experts in VRAM,
  the rest on the CPU lane); prompt reading reaches 145-195 tok/s on 6.6K-41.8K token prompts and short-request
  decode about 30 tok/s with the DSpark drafter.

## Expert telemetry (Monitor and /metrics)

The engine reports three fields in its `INFO` line; the Monitor and `GET /metrics` show them as
`engine.expert_slots`, `engine.experts` and `engine.expert_cache_mib`:

- `expert_slots` (3128): every routed layer's experts held in VRAM for this load: the main model's 2744 plus the
  DSpark drafter's 384. `cpu_experts` 12616 and `expert_slots` add up to `experts`.
- `experts` (15744): every routed expert of the main model and the drafter (40 routed layers x 384 + 384).
- `expert_cache_mib` (22590, 22.06 GB): the engine's VRAM expert buffer by its allocator's accounting. It covers the
  3128 resident experts plus the spare, recent and tail slots and the prompt tail borrow area, so it is slightly
  more than 3128 experts' worth.

The Monitor's "experts in VRAM" bar is `expert_slots / experts` (3128 / 15744 = 19.9 pct; #10010). An engine that
does not report `experts` falls back to `expert_cache_mib / GPU memory` (22.06 / 32.0 = 68.9 pct), which is the
share of VRAM the expert buffers occupy rather than the share of experts held in VRAM.
