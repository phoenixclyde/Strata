// include/strata/core/build_arch.hpp - the three architecture questions this tree asks, answered in one place.
//
// The tree has three GPU builds, and for a long time each guard spelled its own answer:
//
//   build                  macros the compiler sees                     sentence it means
//   CUDA (NVIDIA)          none of the three below                      "an NVIDIA card, cc means what it says"
//   wave32 RDNA (HIP)      STRATA_USE_HIP=1                             "a wave32 AMD card"
//   wave64 gfx906 (this    STRATA_HIP_GFX906=1                          "this MI50 build"
//   project's target)
//
// The trap that cost five rounds (C86, C88, C89): `STRATA_USE_HIP` is set by the wave32 backend ONLY, so a guard that
// means "some AMD backend is present" but was written `#if defined(STRATA_USE_HIP)` is silently false on gfx906 - the
// rocBLAS tuning table compiled to nothing, and a CUDA-only default block handed this card a compute capability of
// 9.0 (ROCm reports it that way) and the MMQ_KQ switch that goes with cc 8.0+.
//
// Ask these three, never the raw macros:
//
//   STRATA_BUILD_HIP      any AMD backend (wave32 RDNA OR wave64 gfx906).  Use for "AMD semantics": a default measured
//                         on an AMD card, a HIP-only file path, a wave64-safe staging choice.
//   STRATA_BUILD_WAVE32   the wave32 RDNA backend only.  Use for "wave32 semantics": permlanex16, DPP row_xmask,
//                         WMMA matrix cores, the RDNA tuning tables.  Never for "AMD".
//   STRATA_BUILD_GFX906   this project's own card.  Use for "the MI50 path": the default table, the 12-head attention
//                         reduction, the q-side swizzle, anything measured here and nowhere else.
//
// A CUDA build defines none of them, which is exactly what `#if !defined(STRATA_BUILD_HIP)` means.  The runtime half of
// the same question is strata::kernels::gfx_arch_is_gfx906(gcnArchName) in kernels/gfx_arch.hpp - a gcn string, not a
// build macro, for code that has to ask about the card in front of it rather than the build it was compiled into.
//
// W1268: both HIP backends put this header on every compile command (`-include`, cmake/backends/hip.cmake and
// cmake/hip_backend.cmake), so a translation unit does not need an #include of its own to ask the three questions.
// An explicit #include is still correct and is what a build outside CMake should do.
#pragma once

#if defined(STRATA_HIP_GFX906)
#define STRATA_BUILD_GFX906 1
#endif

#if defined(STRATA_USE_HIP)
#define STRATA_BUILD_WAVE32 1
#endif

#if defined(STRATA_BUILD_GFX906) || defined(STRATA_BUILD_WAVE32)
#define STRATA_BUILD_HIP 1
#endif

// W1440: the wave-width answer, derived from the platform answers, so no guard ever asks a compiler macro for it.
// gfx906 is a wave64 (GCN/CDNA-class) part; the wave32 backend is RDNA.  For an NVIDIA build neither is defined
// (warp 32 is not a wavefront); ask STRATA_BUILD_NVIDIA if what you mean is "NVIDIA".
#if defined(STRATA_BUILD_HIP) && !defined(STRATA_BUILD_WAVE32)
#define STRATA_BUILD_WAVE64 1
#endif

// W1439: the third answer, explicit.  NVIDIA CUDA is neither AMD backend (nor Metal/SYCL):
// a guard that means "NVIDIA-only code" says !defined(STRATA_BUILD_HIP) or defined(STRATA_BUILD_NVIDIA),
// never a raw compiler macro such as __HIPCC__ (undefined in both the CUDA build and the host pass
// of a HIP build) or STRATA_USE_HIP (undefined on gfx906 by design).
#if !defined(STRATA_BUILD_HIP) && !defined(STRATA_GPU_METAL) && !defined(STRATA_USE_SYCL)
#define STRATA_BUILD_NVIDIA 1
#endif

// W1440: compiler / compilation-pass questions.  These answer ONLY "which compiler is reading this
// translation unit, and in which pass" - never "which GPU family is this build for".  Every guard that
// selects behaviour by vendor or architecture must ask STRATA_BUILD_* above.  A compiler pass macro is
// true in one pass of one vendor's toolchain and false everywhere else, so used as a platform test it
// silently compiled gfx906 paths out (the HIP path in a host .cpp, or a device-path macro in the host pass).
// build_arch.hpp is on every compile command (-include), so these aliases are visible without an #include.
#if defined(__HIPCC__)
#define STRATA_COMPILER_HIP 1
#endif
#if defined(__CUDACC__)
#define STRATA_COMPILER_CUDA 1
#endif
#if defined(__NVCC__)
#define STRATA_COMPILER_NVCC 1
#endif
#if defined(__NVPTX__)
#define STRATA_COMPILER_NVPTX 1
#endif
#if defined(__HIP_DEVICE_COMPILE__)
#define STRATA_PASS_DEVICE_HIP 1
#endif
#if defined(__CUDA_ARCH__)
#define STRATA_PASS_CUDA_DEVICE 1
#define STRATA_CUDA_ARCH __CUDA_ARCH__
#endif
#if defined(STRATA_PASS_DEVICE_HIP) || defined(STRATA_PASS_CUDA_DEVICE)
#define STRATA_PASS_DEVICE 1
#endif

// W1440: can this translation unit actually name the HIP runtime API (hipError_t, hipMalloc, ...)?  True in a
// HIP-compiled TU, or in a host TU whose include path carries the ROCm headers.  A host test compiled by g++ with
// no ROCm include path must not be told the API exists just because the build targets an AMD card.
#if defined(STRATA_BUILD_HIP) && (defined(STRATA_COMPILER_HIP) || __has_include(<hip/hip_runtime.h>))
#define STRATA_HAS_HIP_RUNTIME 1
#endif

// The gfx906 device pass must actually be emitting gfx906 code: --offload-arch=gfx906 defines __gfx906__ in the
// device pass and only there.  If a build loses that flag, the host pass still says gfx906 while every device
// kernel is compiled for something else - fail the build here instead of at the first illegal instruction.
#if defined(STRATA_BUILD_GFX906) && defined(STRATA_PASS_DEVICE_HIP) && !defined(__gfx906__) && !defined(__HIP_ARCH_GFX906_ALLOW_ANY)
#error "gfx906 build: the HIP device pass is not targeting gfx906 (__gfx906__ missing; check --offload-arch=gfx906)"
#endif

// CMake passes STRATA_HIP_BUILD from the backend files as well, so a translation unit that includes nothing still sees
// the family answer.  If the two ever disagree the header is right (it derives from the per-backend macros), so this is
// only a compile-time tripwire for a half-updated build directory.
#if defined(STRATA_HIP_BUILD) && !defined(STRATA_BUILD_HIP)
#error "STRATA_HIP_BUILD is set but neither STRATA_USE_HIP nor STRATA_HIP_GFX906 is: a half-configured gfx906 build?"
#endif
#if defined(STRATA_BUILD_GFX906) && defined(STRATA_BUILD_WAVE32)
#error "STRATA_HIP_GFX906 and STRATA_USE_HIP are separate backends; a translation unit cannot be both"
#endif

namespace strata::arch {

/// True in the gfx906 (MI50, wave64) build.  Compile-time: the card this binary was made for.
constexpr bool build_is_gfx906() noexcept {
#ifdef STRATA_BUILD_GFX906
    return true;
#else
    return false;
#endif
}

/// True in any AMD build (wave32 RDNA or wave64 gfx906).
constexpr bool build_is_hip() noexcept {
#ifdef STRATA_BUILD_HIP
    return true;
#else
    return false;
#endif
}

/// True in the wave32 RDNA build only.  The one predicate that separates RDNA from gfx906.
constexpr bool build_is_wave32() noexcept {
#ifdef STRATA_BUILD_WAVE32
    return true;
#else
    return false;
#endif
}

/// True in the wave64 AMD build only (gfx906 this project targets; CDNA shares the width).
constexpr bool build_is_wave64() noexcept {
#ifdef STRATA_BUILD_WAVE64
    return true;
#else
    return false;
#endif
}

/// Lanes per wavefront/warp for this build: 64 on wave64 AMD, 32 on wave32 RDNA and on NVIDIA.
constexpr int build_wave_size() noexcept {
#if defined(STRATA_BUILD_WAVE64)
    return 64;
#else
    return 32;
#endif
}

/// True when compute capability numbers describe an NVIDIA card.  On any AMD build ROCm reports a cc (gfx906 says
/// 9.0), and every cc comparison in the tree then answers for a card that does not exist - the C88 shape.  Host code
/// that has to branch on cc asks this first.
constexpr bool cc_is_nvidia() noexcept { return !build_is_hip(); }

}  // namespace strata::arch
