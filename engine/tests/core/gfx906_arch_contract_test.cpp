// tests/core/gfx906_arch_contract_test.cpp - W1439: the gfx906 build-contract test.
//
// Compiled only in the gfx906 lane.  It proves, on the real compiler macros of that build, that
// the canonical architecture answers (include/strata/core/build_arch.hpp) hold and that no raw
// backend switch leaks into a host translation unit, where __HIPCC__ / STRATA_USE_HIP would
// silently select the wrong arm (the W1438/W1439 class of bugs).
#include "strata/core/build_arch.hpp"
#include "strata/kernels/gfx_arch.hpp"

#include <cstdio>

#if !defined(STRATA_HIP_GFX906)
#error "gfx906_arch_contract_test must be built with -DSTRATA_HIP_GFX906=1"
#endif
#if !defined(STRATA_BUILD_GFX906) || !defined(STRATA_BUILD_HIP) || !defined(STRATA_BUILD_WAVE64)
#error "build_arch.hpp did not derive STRATA_BUILD_GFX906 / STRATA_BUILD_HIP / STRATA_BUILD_WAVE64"
#endif
#if defined(STRATA_BUILD_WAVE32)
#error "gfx906 is wave64: STRATA_BUILD_WAVE32 must not be defined"
#endif
#if defined(STRATA_BUILD_NVIDIA)
#error "gfx906 is not NVIDIA: STRATA_BUILD_NVIDIA must not be defined"
#endif
#if defined(STRATA_USE_HIP)
#error "STRATA_USE_HIP is the wave32 RDNA switch and must never be defined on gfx906"
#endif
// W1440: the compiler-pass answers are aliases of the compiler's own macros.  A host .cpp is built by
// the host C++ compiler, so none of them may be set here; the architecture predicates above are the only
// answers a host TU may branch on.
#if defined(STRATA_COMPILER_HIP) || defined(STRATA_COMPILER_CUDA) || defined(STRATA_COMPILER_NVCC) || \
    defined(STRATA_COMPILER_NVPTX) || defined(STRATA_PASS_DEVICE_HIP) || defined(STRATA_PASS_CUDA_DEVICE) || \
    defined(STRATA_PASS_DEVICE)
#error "compiler/pass predicate leaked into a host .cpp of the gfx906 build"
#endif
#if defined(__HIPCC__) || defined(__CUDACC__) || defined(__CUDA_ARCH__) || defined(__NVCC__)
// tests/core/*.cpp is a host translation unit (CXX_COMPILER), even in the gfx906 build.
#error "a host .cpp of the gfx906 build must not see __HIPCC__ / __CUDACC__ / __CUDA_ARCH__ / __NVCC__"
#endif
#if !defined(__HIP_PLATFORM_AMD__)
#error "the gfx906 compat layer defines __HIP_PLATFORM_AMD__ on every TU; it is missing"
#endif

static_assert(strata::arch::build_is_gfx906());
static_assert(strata::arch::build_is_hip());
static_assert(strata::arch::build_is_wave64());
static_assert(!strata::arch::build_is_wave32());
static_assert(strata::arch::build_wave_size() == 64);
static_assert(strata::arch::cc_is_nvidia() == false);

static int fails = 0;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); ++fails; } } while (0)

int main() {
    using namespace strata::kernels;
    // the runtime arch classifier the build contract is written against
    CHECK(gfx_arch_is_gfx906("gfx906"));
    CHECK(gfx_arch_is_gfx906("gfx906:sramecc-:xnack-"));
    CHECK(!gfx_arch_is_gfx906("gfx1201"));
    CHECK(!gfx_arch_is_gfx906("gfx1151"));
    CHECK(!gfx_arch_is_gfx12("gfx906"));
    CHECK(!gfx_arch_is_gfx11_wmma("gfx906"));
    if (fails == 0) std::printf("PASS: gfx906 build contract (GFX906|HIP|WAVE64, not WAVE32/NVIDIA, host TU clean)\n");
    return fails == 0 ? 0 : 1;
}
