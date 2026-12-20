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

// W1439: the third answer, explicit.  NVIDIA CUDA is neither AMD backend (nor Metal/SYCL):
// a guard that means "NVIDIA-only code" says !defined(STRATA_BUILD_HIP) or defined(STRATA_BUILD_NVIDIA),
// never a raw compiler macro such as __HIPCC__ (undefined in both the CUDA build and the host pass
// of a HIP build) or STRATA_USE_HIP (undefined on gfx906 by design).
#if !defined(STRATA_BUILD_HIP) && !defined(STRATA_GPU_METAL) && !defined(STRATA_USE_SYCL)
#define STRATA_BUILD_NVIDIA 1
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

/// True when compute capability numbers describe an NVIDIA card.  On any AMD build ROCm reports a cc (gfx906 says
/// 9.0), and every cc comparison in the tree then answers for a card that does not exist - the C88 shape.  Host code
/// that has to branch on cc asks this first.
constexpr bool cc_is_nvidia() noexcept { return !build_is_hip(); }

}  // namespace strata::arch
