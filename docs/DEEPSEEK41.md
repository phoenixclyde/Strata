# DeepSeek V4.1-Flash

DeepSeek-V4.1-Flash-1214 runs in Strata 0.2.39 and later through its own program, `strata-dsv41`
(`engine/src/dsv41`, built by `tools/packaging/dsv41/build.py`). It reads the GSQ-RCO GGUF files directly, with the
Engram memory, DSpark-3 drafter and vision tower as side files. [MODELS.md](MODELS.md) lists the model and its sizes.

## Supported backends

- NVIDIA CUDA (sm_61 and later).
- AMD HIP, wave32: RDNA2 (gfx103x), RDNA3 (gfx110x), RDNA3.5 (gfx115x) and RDNA4 (gfx12xx).
- AMD gfx906 (MI50, 32 GiB, wave64): built with the `mi50` variant (`STRATA_HIP_GFX906`), which compiles the same
  sources through the platform gfx906 compatibility layer (32-lane logical warps on the 64-lane wavefront, `v_dot4`
  for `__dp4a`, no WMMA). Measured on one MI50: the build finishes with no errors, the host tests (`ds4_q10_test`,
  `ds4_mv_arch_test`) pass, and the GPU kernel test (`ds4_q10_hip_test`) passes its Q1_0, Engram and Q5_K checks. A
  full load on a 32 GiB MI50 with the IQ1_M build runs in production (256K context, 3128 routed experts in VRAM,
  the rest on the CPU lane); prompt reading reaches 145-195 tok/s on 6.6K-41.8K token prompts and short-request
  decode about 30 tok/s with the DSpark drafter.
- Apple Silicon (Metal 4) and Intel Arc (SYCL).

## Memory and disk needs

`terminal/strata_control/dsv41_fit.py` asks for 64 GiB of RAM at minimum. For a 32 GiB card it plans the IQ1_M build
at 22.2 GiB of VRAM and 92.0 GiB of RAM. The files take about 224 GiB of disk: 112.73 GiB for the IQ1_M model,
103.00 GiB for IQ4_NL Engram, 7.92 GiB for DSpark-3 and 0.48 GiB for vision.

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
