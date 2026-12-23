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
  full model load on gfx906 has not been measured yet.
- Apple Silicon (Metal 4) and Intel Arc (SYCL).

## Memory and disk needs

`terminal/strata_control/dsv41_fit.py` asks for 64 GiB of RAM at minimum. For a 32 GiB card it plans the IQ1_M build
at 22.2 GiB of VRAM and 92.0 GiB of RAM. The files take about 224 GiB of disk: 112.73 GiB for the IQ1_M model,
103.00 GiB for IQ4_NL Engram, 7.92 GiB for DSpark-3 and 0.48 GiB for vision.
