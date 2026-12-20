// include/strata/kernels/lane_permute.hpp - the 32-lane exchanges that gfx906 runs as DPP.
//
// W1036/A1 measured these on the MI50: the router's and the decode attention's reductions moved from
// ds_bpermute (LDS) to DPP (VALU).  DPP permutes inside a 16-lane row, so xor1/2/4/8 are pure lane
// permutations and hand every lane the operand `__shfl_xor_sync` would; xor16 stays a shuffle (its
// scope on a 64-lane wavefront is not what the 32-lane hierarchy needs, and the last level is not
// where the cost is).  v_mov_b32_dpp's encodings are the ones gfx906 has: quad_perm for xor1/xor2,
// two half-row moves with complementary bank masks for xor4, row_ror:8 for xor8.  s_nop is the DPP
// hazard delay.
//
// W1330/P1509: this lives in one place because it had been copied into four kernels, and three of
// the copies said `"v"(dst)` unconditionally -- "v" is an AMD VALU register, so nvcc answers
// `unknown asm constraint letter 'v'` and the CUDA build stops.  DPP is chosen at run time (`dpp`
// arguments, true only on gfx906), but the asm is parsed by whatever compiler reads the file.
// CUDA therefore gets the same lane exchange as one shuffle: same operand pair, same value, same
// order (8, 4, 2, 1).  HIP keeps the instructions it had, character for character.
//
// The HIP block is gated on __HIPCC__ and not on "not __CUDACC__": hipcc defines both.
#pragma once

// <cuda_runtime.h> defines __forceinline__ (hip_runtime.h under HIP) and __shfl_xor_sync.  A header
// that uses them has to bring them: this one is included from a .cu before its own include of
// <cuda_runtime.h> (W1330: HIP's host pass answered `unknown type name '__forceinline__'`).
#include <cuda_runtime.h>

#if defined(STRATA_COMPILER_CUDA) || defined(STRATA_COMPILER_HIP)

namespace strata::kernels {

#if defined(STRATA_COMPILER_HIP)
template <typename T>
__device__ __forceinline__ T dpp_xor1(T v) {
    static_assert(sizeof(T) == 4, "32-bit lanes only");
    int src = *reinterpret_cast<int*>(&v), dst;
    asm volatile("s_nop 4\n\tv_mov_b32_dpp %0, %1 quad_perm:[1,0,3,2] row_mask:0xf bank_mask:0xf"
                 : "=v"(dst) : "v"(src) : "memory");
    return *reinterpret_cast<T*>(&dst);
}
template <typename T>
__device__ __forceinline__ T dpp_xor2(T v) {
    static_assert(sizeof(T) == 4, "32-bit lanes only");
    int src = *reinterpret_cast<int*>(&v), dst;
    asm volatile("s_nop 1\n\tv_mov_b32_dpp %0, %1 quad_perm:[2,3,0,1] row_mask:0xf bank_mask:0xf"
                 : "=v"(dst) : "v"(src) : "memory");
    return *reinterpret_cast<T*>(&dst);
}
template <typename T>
__device__ __forceinline__ T dpp_xor4(T v) {
    static_assert(sizeof(T) == 4, "32-bit lanes only");
    int src = *reinterpret_cast<int*>(&v), dst;
    asm volatile("v_mov_b32 %0, %1\n\ts_nop 1\n\t"
                 "v_mov_b32_dpp %0, %1 row_shl:4 row_mask:0xf bank_mask:0x5\n\t"
                 "v_mov_b32_dpp %0, %1 row_shr:4 row_mask:0xf bank_mask:0xa"
                 : "=v"(dst) : "v"(src) : "memory");
    return *reinterpret_cast<T*>(&dst);
}
template <typename T>
__device__ __forceinline__ T dpp_xor8(T v) {
    static_assert(sizeof(T) == 4, "32-bit lanes only");
    int src = *reinterpret_cast<int*>(&v), dst;
    asm volatile("s_nop 1\n\tv_mov_b32_dpp %0, %1 row_ror:8 row_mask:0xf bank_mask:0xf"
                 : "=v"(dst) : "v"(src) : "memory");
    return *reinterpret_cast<T*>(&dst);
}
#else
template <typename T>
__device__ __forceinline__ T dpp_shfl(T v, int mask) {
    static_assert(sizeof(T) == 4, "32-bit lanes only");
    int src = *reinterpret_cast<int*>(&v), dst;
    dst = __shfl_xor_sync(0xffffffffu, src, mask, 32);
    return *reinterpret_cast<T*>(&dst);
}
template <typename T>
__device__ __forceinline__ T dpp_xor1(T v) { return dpp_shfl(v, 1); }
template <typename T>
__device__ __forceinline__ T dpp_xor2(T v) { return dpp_shfl(v, 2); }
template <typename T>
__device__ __forceinline__ T dpp_xor4(T v) { return dpp_shfl(v, 4); }
template <typename T>
__device__ __forceinline__ T dpp_xor8(T v) { return dpp_shfl(v, 8); }
#endif

// The by-value dispatcher the selection trees use (a run-time mask, four ways).
template <typename T>
__device__ __forceinline__ T dpp_xor(T v, int mask) {
    switch (mask) {
        case 1: return dpp_xor1(v);
        case 2: return dpp_xor2(v);
        case 4: return dpp_xor4(v);
        case 8: return dpp_xor8(v);
        default: return v;
    }
}

}  // namespace strata::kernels

#endif  // __CUDACC__ || __HIPCC__
