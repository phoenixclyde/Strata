// src/kernels/cuda/qsa_decode_attn.cu - see include/strata/kernels/qsa_decode_attn.hpp.
#include "strata/kernels/qsa_decode_attn.hpp"
#include "strata/core/sm75_series.hpp"
#include "strata/core/sm120_series.hpp"
#include "strata/core/geometry.hpp"
#include "strata/kernels/kv_q8.hpp"
#include "strata/kernels/kv_q4.hpp"
#include "strata/kernels/dp4a.hpp"
#include "strata/kernels/lane_permute.hpp"
// W1365: upstream v0.2.30 added the verify-anchor-sharing kernels to this file (321 lines) and they
// call pdl_trigger() / pdl_wait() and use STRATA_PDL_RESTRICT_SM90.  Git took this header block from
// our side, so the calls arrived without their definitions and the tree stopped compiling -- measured
// with our own source on the b13085 tree: 20 errors, the first at qsa_decode_attn.cu:1866
// "use of undeclared identifier 'pdl_trigger'".  Same errors on b13235, i.e. nothing to do with the
// ggml pin.  A merge that succeeds is not a merge that builds.
#include "strata/kernels/pdl.hpp"

#if defined(STRATA_COMPILER_HIP) || (defined(STRATA_CUDA_ARCH) && (STRATA_CUDA_ARCH < 900))
#define STRATA_PDL_RESTRICT_SM90 __restrict__
#else
#define STRATA_PDL_RESTRICT_SM90
#endif

#if defined(STRATA_COMPILER_HIP)
#include <hip/hip_fp16.h>   // W1039: __half2 for the v_dot2_f32_f16 score path (an AMD header: nvcc has no hip/)
#endif
#if defined(STRATA_BUILD_GFX906)
#include "strata/kernels/gfx_arch.hpp"
#endif

#include <cuda_fp16.h>
#include <cuda_runtime.h>
#if defined(STRATA_COMPILER_HIP) && !defined(STRATA_BUILD_GFX906)
#include "strata/kernels/q8_1_finite.hpp"   // W1408b: the non-gfx906 HIP build links the fused gate+q8 epilogue
#endif

#include <cfloat>
#include <cstdio>
#include <cstdlib>
#include <cstring>

// W1329/P1509: `__builtin_amdgcn_fdot2` is an AMD builtin, and nvcc parses the branch even when
// `if constexpr (F16D)` is false for every instantiation -- `identifier "__builtin_amdgcn_fdot2" is
// undefined`.  CUDA gets the same arithmetic (acc + a.x*b.x + a.y*b.y, fp32) as one fma pair; the HIP
// path keeps the instruction it had.
__device__ __forceinline__ float fdot2(__half2 a, __half2 b, float c) {
#if defined(STRATA_COMPILER_HIP)
    return __builtin_amdgcn_fdot2(a, b, c, false);
#else
    const float2 af = __half22float2(a), bf = __half22float2(b);
    return __fmaf_rn(af.x, bf.x, __fmaf_rn(af.y, bf.y, c));
#endif
}

namespace strata::kernels {
namespace {

constexpr int HD = 256;          // head_dim
constexpr int G = strata::core::kCompiledGeometry.n_head / strata::core::kCompiledGeometry.n_head_kv;   // query heads per KV head (12 for Flash-Next; 1..16, a multiple of 4)
static_assert(G % 4 == 0 && G <= 16, "qsa_decode_attn: query heads per KV head must be 4, 8, 12 or 16 (float4 probability rows, the 16-lane score reduce)");
static_assert(HD == strata::core::kCompiledGeometry.head_dim && G == strata::core::kCompiledGeometry.n_head / strata::core::kCompiledGeometry.n_head_kv, "qsa_decode_attn is compiled for core/geometry.hpp");
constexpr int CHUNK = 64;        // cells per block
constexpr int THREADS = 256;
constexpr int WARPS = THREADS / 32;

__device__ __forceinline__ float warp_sum(float v, bool dpp = false) {
    v += __shfl_xor_sync(0xffffffffu, v, 16);
    if (dpp) { v += dpp_xor8(v); v += dpp_xor4(v); v += dpp_xor2(v); v += dpp_xor1(v); }
    else { v += __shfl_xor_sync(0xffffffffu, v, 8); v += __shfl_xor_sync(0xffffffffu, v, 4);
           v += __shfl_xor_sync(0xffffffffu, v, 2); v += __shfl_xor_sync(0xffffffffu, v, 1); }
    return v;
}
__device__ __forceinline__ float warp_max(float v, bool dpp = false) {
    v = fmaxf(v, __shfl_xor_sync(0xffffffffu, v, 16));
    if (dpp) { v = fmaxf(v, dpp_xor8(v)); v = fmaxf(v, dpp_xor4(v)); v = fmaxf(v, dpp_xor2(v)); v = fmaxf(v, dpp_xor1(v)); }
    else { v = fmaxf(v, __shfl_xor_sync(0xffffffffu, v, 8)); v = fmaxf(v, __shfl_xor_sync(0xffffffffu, v, 4));
           v = fmaxf(v, __shfl_xor_sync(0xffffffffu, v, 2)); v = fmaxf(v, __shfl_xor_sync(0xffffffffu, v, 1)); }
    return v;
}
constexpr int NSC = HD / KV_Q8_GROUP;   // scales per row (4)
// W1036/B1+B2: one lane's 8 dimensions - two v_dot4 against the int8 query, then the (query group scale * K group
// scale) product.  The 8 dimensions of a lane are inside one 64-value group (8 | 64), so the int32 partial is exact
// and the single float multiply is the only rounding step; the surrounding reduction tree is untouched.
__device__ __forceinline__ float dot8_dp4a(int kb0, int kb1, const int8_t* q8p, float qs, float ks) {
    int acc = STRATA_DP4A(kb0, *reinterpret_cast<const int*>(q8p), 0);
    acc = STRATA_DP4A(kb1, *reinterpret_cast<const int*>(q8p + 4), acc);
    return (float) acc * (qs * ks);
}

// 8 consecutive values of one cell's key or value row for KV head `kvh`, dimensions [d0, d0+8).
// Per-format bodies; `load8` below is the KV_MODE dispatcher. value=false is the K side, true the V side.
__device__ __forceinline__ void load8_f16(const QsaAttnPools& p, bool value, long long row, int d0, float* out) {
    const uint16_t* base = (value ? p.v_pool : p.k_pool) + row * HD + d0;
    const uint4 raw = *reinterpret_cast<const uint4*>(base);
    const __half2* h2 = reinterpret_cast<const __half2*>(&raw);
#pragma unroll
    for (int j = 0; j < 4; ++j) {
        const float2 f = __half22float2(h2[j]);
        out[2 * j] = f.x;
        out[2 * j + 1] = f.y;
    }
}
__device__ __forceinline__ void load8_q8(const QsaAttnPools& p, bool value, long long row, int d0, float* out) {
    const int8_t* codes = (value ? p.v_q : p.k_q) + row * HD + d0;
    const uint16_t sbits = (value ? p.v_scale : p.k_scale)[row * (HD / KV_Q8_GROUP) + d0 / KV_Q8_GROUP];
    const float sc = __half2float(__ushort_as_half(sbits));
    const uint2 raw = *reinterpret_cast<const uint2*>(codes);
    const int8_t* c = reinterpret_cast<const int8_t*>(&raw);
#if defined(STRATA_KV_FP8)
    if (qsa_pools_fp8(p)) {   // --kv fp8: E4M3 bytes in the int8 layout (kv_fp8.hpp); uniform per launch
#pragma unroll
        for (int j = 0; j < 8; ++j) out[j] = kv_fp8_to_f32((uint8_t) c[j]) * sc;
        return;
    }
#endif
#pragma unroll
    for (int j = 0; j < 8; ++j) out[j] = (float) c[j] * sc;
}
// One int8-layout code as a float (before the scale): an INT8 code, or an E4M3 byte under --kv fp8 (builds without STRATA_KV_FP8: the plain cast)
#if defined(STRATA_KV_FP8)
#define Q8_CODE(p, c) (qsa_pools_fp8(p) ? kv_fp8_to_f32((uint8_t) (c)) : (float) (c))
#else
#define Q8_CODE(p, c) ((float) (c))
#endif
__device__ __forceinline__ void load8_q4(const QsaAttnPools& p, bool value, long long row, int d0, float* out) {
    constexpr int bytes_per_head = (HD / QK4_0) * sizeof(block_q4_0);
    const int b = d0 / QK4_0;
    const int rem = d0 % QK4_0;
    const block_q4_0* blk = reinterpret_cast<const block_q4_0*>((value ? p.v_q4 : p.k_q4) + row * bytes_per_head) + b;
    const float d = __half2float(__ushort_as_half(blk->d));
    const int j = (rem == 0 || rem == 16) ? 0 : 8;
    const uint8_t* bytes = blk->qs + j;
    if (rem < 16) {
#pragma unroll
        for (int k = 0; k < 8; ++k) out[k] = (float) ((int)(bytes[k] & 0x0F) - 8) * d;
    } else {
#pragma unroll
        for (int k = 0; k < 8; ++k) out[k] = (float) ((int)(bytes[k] >> 4) - 8) * d;
    }
}
template <int KV_MODE>
__device__ __forceinline__ void load8(const QsaAttnPools& p, bool value, long long row, int d0, float* out) {
    if constexpr (KV_MODE == 0) load8_f16(p, value, row, d0, out);
    else if constexpr (KV_MODE == 1) load8_q8(p, value, row, d0, out);
    else if constexpr (KV_MODE == 3) {
        // hybrid K8V4: both sides are defined - K unrotated INT8, V rotated Q4_0 - so a value=true call
        // reads the Q4_0 pool instead of dereferencing the null v_q (no call site does today; PR review)
        if (value) load8_q4(p, value, row, d0, out);
        else load8_q8(p, value, row, d0, out);
    } else load8_q4(p, value, row, d0, out);
}

// One cell's G probabilities (G/4 broadcast float4 loads) into the G accumulators: every accumulator takes one fmaf,
// so the sums are the per-head loop's, bit for bit, for any G.
template <int GG> __device__ __forceinline__ void fold_cell(float (&acc)[GG], const float* w, float v) {
    const float4* w4 = reinterpret_cast<const float4*>(w);
    if constexpr (GG == 12) {   // Flash-Next: the expressions this replaced, so its device code is unchanged
        const float4 w0 = w4[0], w1 = w4[1], w2 = w4[2];
        acc[0] = fmaf(w0.x, v, acc[0]);  acc[1] = fmaf(w0.y, v, acc[1]);
        acc[2] = fmaf(w0.z, v, acc[2]);  acc[3] = fmaf(w0.w, v, acc[3]);
        acc[4] = fmaf(w1.x, v, acc[4]);  acc[5] = fmaf(w1.y, v, acc[5]);
        acc[6] = fmaf(w1.z, v, acc[6]);  acc[7] = fmaf(w1.w, v, acc[7]);
        acc[8] = fmaf(w2.x, v, acc[8]);  acc[9] = fmaf(w2.y, v, acc[9]);
        acc[10] = fmaf(w2.z, v, acc[10]); acc[11] = fmaf(w2.w, v, acc[11]);
        return;
    }
#pragma unroll
    for (int i = 0; i < GG / 4; ++i) {
        const float4 x = w4[i];
        acc[4 * i + 0] = fmaf(x.x, v, acc[4 * i + 0]);
        acc[4 * i + 1] = fmaf(x.y, v, acc[4 * i + 1]);
        acc[4 * i + 2] = fmaf(x.z, v, acc[4 * i + 2]);
        acc[4 * i + 3] = fmaf(x.w, v, acc[4 * i + 3]);
    }
}

// the q8_v3 kernel's value loop: Flash-Next (12 heads per KV head) keeps the expressions this kernel always had (its device code is
// unchanged); any other G folds the cell with fold_cell.  A template, so the branch not taken is not instantiated (G is not 12 in a
// non-Flash-Next build, and the 12-element initialiser below would not compile).
template <int GG> __device__ __forceinline__ void fold_cell_v3(float (&acc)[GG], const float* w, float v) {
    if constexpr (GG == 12) {
        const float4 p0 = *reinterpret_cast<const float4*>(&w[0]);
        const float4 p1 = *reinterpret_cast<const float4*>(&w[4]);
        const float4 p2 = *reinterpret_cast<const float4*>(&w[8]);
        const float pr[GG] = {p0.x, p0.y, p0.z, p0.w, p1.x, p1.y, p1.z, p1.w, p2.x, p2.y, p2.z, p2.w};
#pragma unroll
        for (int h = 0; h < GG; ++h) acc[h] = fmaf(pr[h], v, acc[h]);
    } else {
        fold_cell<GG>(acc, w, v);
    }
}


// Exact-intent score reduce-scatter: the same butterfly pairs as twelve warp_sum calls,
// with 16 shuffle exchanges instead of 60. Used only by the opt-in gfx906 INT8
// query-swizzled specialization; softmax, value accumulation and merge are unchanged.
__device__ __forceinline__ float reduce12_gfx906(const float (&part)[16], int lane) {
    float r8[8];
#pragma unroll
    for (int i = 0; i < 8; ++i) {
        const bool hi = (lane & 16) != 0;
        r8[i] = (hi ? part[i + 8] : part[i]) + __shfl_xor_sync(0xffffffffu, hi ? part[i] : part[i + 8], 16);
    }
    float r4[4];
#pragma unroll
    for (int i = 0; i < 4; ++i) {
        const bool hi = (lane & 8) != 0;
        r4[i] = (hi ? r8[i + 4] : r8[i]) + __shfl_xor_sync(0xffffffffu, hi ? r8[i] : r8[i + 4], 8);
    }
    float r2[2];
#pragma unroll
    for (int i = 0; i < 2; ++i) {
        const bool hi = (lane & 4) != 0;
        r2[i] = (hi ? r4[i + 2] : r4[i]) + __shfl_xor_sync(0xffffffffu, hi ? r4[i] : r4[i + 2], 4);
    }
    const bool hi2 = (lane & 2) != 0;
    const float r1 = (hi2 ? r2[1] : r2[0]) + __shfl_xor_sync(0xffffffffu, hi2 ? r2[0] : r2[1], 2);
    return r1 + __shfl_xor_sync(0xffffffffu, r1, 1);
}
__device__ __forceinline__ int reduce12_head_of_lane(int lane) {
    return ((lane >> 4) & 1) * 8 + ((lane >> 3) & 1) * 4 + ((lane >> 2) & 1) * 2 + ((lane >> 1) & 1);
}

// The chunk kernel's body; `p` is the query's KV pools (the call's one set, or blockIdx.z's slot's set).
// (the body is a device function so the batch window's rows kernel below can run it over each query's own pools without
// the default kernel's signature, or the function-pointer types the pre-sm_75 / HIP selections build, changing)
// W1036: OPT is a bit mask of independent, runtime-selected gfx906 ports - one build, each A/B-able on its own:
//   bit 0 (1) A3  the 32-lane reductions (score sum, chunk softmax) run on DPP instead of ds_bpermute
//   bit 1 (2) B1/B2 the score dot product runs on v_dot4_i32_i8 with a per-64-group int8 query (k8v4 and int8)
//   bit 2 (4) A2  the sq / sp LDS tiles take a pad so column-wise reads stop landing on one bank group
// W1186: F16PV is a separate template flag (not an OPT bit) because it adds a second probability tile in LDS and a
// second summation order; it is instantiated only for the swizzle path this tree runs in production (kv_mode 3,
// OPT 4 or 6), and switching it on is one env var.  The pair loop's arithmetic is V (f16) x P (f16) -> f32 through
// v_dot2_f32_f16; V's q4_0 block is still dequantized per element, so the saving is the twelve scalar FMAs and the
// twelve f32 LDS reads per cell, not the dequantization.
template <int KV_MODE, bool LANE_CELL, bool QUERY_SWIZZLE, bool REDUCE12, int OPT, bool F16PV = false>
__device__ __forceinline__ void attn_chunk_body(const float* __restrict__ q, QsaAttnPools p,
                                                const int32_t* __restrict__ ids, const int32_t* __restrict__ step,
                                                int n_kv_heads, int page_size, float scale,
                                                float* __restrict__ part_acc, float* __restrict__ part_m,
                                                float* __restrict__ part_l, int n_chunks, int cap,
                                                long long scratch_stride) {
    // batched form: query blockIdx.z, with its own q row, selection, step and scratch
    q += (size_t) blockIdx.z * (size_t) (n_kv_heads * G) * HD;
    ids += (size_t) blockIdx.z * (size_t) cap;
    step += (size_t) blockIdx.z * kStepCount;
    part_acc += (size_t) blockIdx.z * (size_t) scratch_stride;
    part_m += (size_t) blockIdx.z * (size_t) scratch_stride;
    part_l += (size_t) blockIdx.z * (size_t) scratch_stride;
    constexpr int SQ_PAD = (OPT & 4) ? 4 : 0;     // A2: 16 bytes per head row (keeps the float4 reads aligned)
    constexpr int SP_PAD = (OPT & 4) ? 1 : 0;
    constexpr int SQ_HEADS = (OPT & 2) ? 1 : G;   // B1/B2 keep the query as int8 below; the fp32 tile is unused
    __shared__ __align__(16) float sq[SQ_HEADS][HD + SQ_PAD];   // 12 KB: this KV head's query heads
    __shared__ float sp[G][CHUNK + SP_PAD];       // scores, then probabilities
    __shared__ __half sp16[(F16PV ? G : 1)][CHUNK];  // W1186: the probabilities as f16 for the P.V dot2 pair
    static_assert(!F16PV || KV_MODE == 3, "the f16 P.V pair runs on the q4_0 V of KV_MODE 3 only");
    __shared__ long long srow[CHUNK];             // pool row of each cell (page, kv head, slot)
    __shared__ __align__(16) int8_t sq8[(OPT & 2) ? G : 1][HD];  // B1/B2: the quantized query
    __shared__ float sq8s[(OPT & 2) ? G : 1][NSC];               // one scale per (head, 64-value group)
    constexpr bool F16D = (OPT & 8) != 0;                        // W1039: fp16 query, v_dot2_f32_f16 scores
    constexpr bool QH16 = F16D || (OPT & 32) != 0;              // W1039: the fp16 query tile, also feeds the P457 fp32-fma arm
    __shared__ __align__(16) __half sqh[QH16 ? G : 1][HD];       // 6 KB: the query as fp16 (k stays int8)
    const int n_ids = __ldg(step + kStepWidth);
    const int chunk = blockIdx.x, kvh = blockIdx.y;
    const int t = threadIdx.x, lane = t & 31, warp = t >> 5;
    const int c0 = chunk * CHUNK;
    const int n_here = min(CHUNK, n_ids - c0);
    const int slot = kvh * n_chunks + chunk;
    if (n_here <= 0) {
        if (t < G) { part_m[slot * G + t] = -FLT_MAX; part_l[slot * G + t] = 0.0f; }
        return;
    }
    // Opt-in gfx906 batched attention: a bijective XOR of query dimensions in LDS only. It swaps the two
    // float4 halves of lanes whose bit 2 is set, retaining 16-byte alignment and the 12 KB tile.
    // The scoring reads undo this permutation; FP operands and operation order are unchanged.
    static_assert(!QUERY_SWIZZLE || !LANE_CELL, "query swizzle is for warp scoring only");
    static_assert(!(OPT & 2) || !LANE_CELL, "the dp4a score keeps the warp-scoring path");
    if constexpr (!(OPT & 2)) {
        for (int i = t; i < G * HD; i += THREADS) {
            const int d = i % HD;
            const int sd = QUERY_SWIZZLE ? (d ^ ((d >> 3) & 4)) : d;
            sq[i / HD][sd] = q[(size_t) (kvh * G) * HD + i];
        }
    }
    if (t < CHUNK) {
        long long r = -1;
        if (t < n_here) {
            const int cell = ids[c0 + t];
            const long long page = (long long) p.page_table[cell / page_size];
            // a block the KV streaming could not make resident keeps page -1 (ctl[3]); its cells are masked
            // (score -FLT_MAX, weight 0) instead of being read from before the pool.
            if (page >= 0) r = (page * n_kv_heads + kvh) * page_size + (cell % page_size);
        }
        srow[t] = r;
    }
    if constexpr (OPT & 2) {
        // B1/B2: the query is quantized the way KV_Q8's K rows are: q_int8 = round(q / d), d = amax / 127.
        // W1041: one WARP per (head, 64-value group) instead of one thread.  The old mapping used 48 of the 256
        // threads, each running a serial 64-element scan twice (~448 instructions) while the other 208 waited at
        // __syncthreads -- and that happened again in every one of the 64 blocks of a query, which is why the
        // dp4a path measured +6.8% instead of -35% (P447/P449).  Now: 48 groups over 8 warps, 2 values per lane,
        // amax by a butterfly.  max is order-independent, so d and every code are bit-identical to the scan.
        // Pattern copied from llama.cpp's quantize_q8_1 (one warp per block, each lane own element).
        constexpr int QPG = KV_Q8_GROUP / 32;   // 64-value group == 2 values per lane
        for (int grp = warp; grp < G * NSC; grp += WARPS) {
            const int h = grp / NSC, g = grp - h * NSC;
            const float* src = q + (size_t) (kvh * G + h) * HD + g * KV_Q8_GROUP + lane * QPG;
            float v[QPG];
#pragma unroll
            for (int j = 0; j < QPG; ++j) v[j] = src[j];
            float amax = 0.0f;
#pragma unroll
            for (int j = 0; j < QPG; ++j) amax = fmaxf(amax, fabsf(v[j]));
#pragma unroll
            // W1330/P1509: __shfl_xor is the pre-Volta spelling nvcc dropped in CUDA 13; the _sync form is
            // what HIP maps it to as well, so one spelling serves both.
            for (int off = 16; off > 0; off >>= 1) amax = fmaxf(amax, __shfl_xor_sync(0xffffffffu, amax, off));
            const float d = amax > 0.0f ? amax / 127.0f : 1.0f;
            if (lane == 0) sq8s[h][g] = d;
#pragma unroll
            for (int j = 0; j < QPG; ++j)
                sq8[h][g * KV_Q8_GROUP + lane * QPG + j] = (int8_t) __float2int_rn(v[j] / d);
        }
        __syncthreads();
    }
    if constexpr (QH16) {
        // W1039: the query as fp16.  No scale, no per-group amax -- one convert per element, all threads.
        for (int i = t; i < G * HD; i += THREADS)
            sqh[i / HD][i % HD] = __float2half(q[(size_t) (kvh * G) * HD + i]);
    }
    __syncthreads();
    if constexpr (LANE_CELL) {
        // S25 (STRATA_ATTN_LANECELL=1): thread t scores cell t % 64 for heads 3 (t / 64) .. +2 by itself - the same
        // 8-dimension partial per former lane (the identical expression), then the former warp_sum's butterfly as
        // lane 0 ran it (a[l] += a[l + o] for o = 16 .. 1), so every score is bit-identical without 12 shuffle
        // reductions per cell
        constexpr int HPT = G * CHUNK / THREADS;   // heads per thread (3)
        const int c = t % CHUNK, h0 = (t / CHUNK) * HPT;
        if (c >= n_here || srow[c] < 0) {
#pragma unroll
            for (int j = 0; j < HPT; ++j) sp[h0 + j][c] = -FLT_MAX;
        } else {
            float a[HPT][32];
#pragma unroll
            for (int l = 0; l < 32; ++l) {
                float k8[8];
                load8<KV_MODE>(p, false, srow[c], l * 8, k8);
#pragma unroll
                for (int j = 0; j < HPT; ++j) {
                    const float4 qa = *reinterpret_cast<const float4*>(&sq[h0 + j][l * 8]);
                    const float4 qb = *reinterpret_cast<const float4*>(&sq[h0 + j][l * 8 + 4]);
                    float s = k8[0] * qa.x + k8[1] * qa.y + k8[2] * qa.z + k8[3] * qa.w +
                              k8[4] * qb.x + k8[5] * qb.y + k8[6] * qb.z + k8[7] * qb.w;
                    a[j][l] = s;
                }
            }
#pragma unroll
            for (int j = 0; j < HPT; ++j) {
#pragma unroll
                for (int o = 16; o > 0; o >>= 1)
#pragma unroll
                    for (int l = 0; l < o; ++l) a[j][l] = a[j][l] + a[j][l + o];
                sp[h0 + j][c] = a[j][0] * scale;
            }
        }
    } else
    // scores: each warp takes cells warp, warp+8, ...; each lane holds 8 of the 256 dimensions.
    for (int c = warp; c < CHUNK; c += WARPS) {
        if (c >= n_here || srow[c] < 0) {
            if (lane < G) sp[lane][c] = -FLT_MAX;
            continue;
        }
        if constexpr (REDUCE12) {
        float part[16];
        if constexpr (OPT & 2) {
            const uint2 kraw = *reinterpret_cast<const uint2*>(p.k_q + srow[c] * HD + lane * 8);
            const float ks = __half2float(__ushort_as_half(p.k_scale[srow[c] * NSC + (lane * 8) / KV_Q8_GROUP]));
#pragma unroll
            for (int h = 0; h < G; ++h)
                part[h] = dot8_dp4a((int) kraw.x, (int) kraw.y, &sq8[h][lane * 8], sq8s[h][lane >> 3], ks);
        } else if constexpr (F16D) {
            const uint2 kraw = *reinterpret_cast<const uint2*>(p.k_q + srow[c] * HD + lane * 8);
            const float ks = __half2float(__ushort_as_half(p.k_scale[srow[c] * NSC + (lane * 8) / KV_Q8_GROUP]));
            const int8_t* kb = reinterpret_cast<const int8_t*>(&kraw);
            __half2 kh[4];
#pragma unroll
            for (int j = 0; j < 4; ++j) kh[j] = __floats2half2_rn((float) kb[2 * j], (float) kb[2 * j + 1]);
#pragma unroll
            for (int h = 0; h < G; ++h) {
                float acc = 0.0f;
#pragma unroll
                for (int j = 0; j < 4; ++j)
                    acc = fdot2(*reinterpret_cast<const __half2*>(&sqh[h][lane * 8 + 2 * j]), kh[j], acc);
                part[h] = acc * ks;
            }
        } else if constexpr (OPT & 16) {
            // P457 arm C: the BASELINE's arithmetic, reached through the OPT path's manual K read.
            // load8_q8 bakes the 64-group scale into k8 and multiplies per element; here the scale is
            // applied once per lane at the end.  Same expression, same fp32 fma, no dot instruction.
            const uint2 kraw = *reinterpret_cast<const uint2*>(p.k_q + srow[c] * HD + lane * 8);
            const float ks = __half2float(__ushort_as_half(p.k_scale[srow[c] * NSC + (lane * 8) / KV_Q8_GROUP]));
            const int8_t* kb = reinterpret_cast<const int8_t*>(&kraw);
            const int qflip = QUERY_SWIZZLE ? (lane & 4) : 0;
#pragma unroll
            for (int h = 0; h < G; ++h) {
                const float4 qa = *reinterpret_cast<const float4*>(&sq[h][lane * 8 + qflip]);
                const float4 qb = *reinterpret_cast<const float4*>(&sq[h][lane * 8 + (qflip ^ 4)]);
                const float pp = (float) kb[0] * qa.x + (float) kb[1] * qa.y + (float) kb[2] * qa.z +
                                 (float) kb[3] * qa.w + (float) kb[4] * qb.x + (float) kb[5] * qb.y +
                                 (float) kb[6] * qb.z + (float) kb[7] * qb.w;
                part[h] = pp * ks;
            }
        } else if constexpr (OPT & 32) {
            // P457 arm D: the query rounded to fp16 and back to float, then the same fp32 fma.
            // Only the input is rounded -- no dot2, no scale change -- so it isolates q precision.
            const uint2 kraw = *reinterpret_cast<const uint2*>(p.k_q + srow[c] * HD + lane * 8);
            const float ks = __half2float(__ushort_as_half(p.k_scale[srow[c] * NSC + (lane * 8) / KV_Q8_GROUP]));
            const int8_t* kb = reinterpret_cast<const int8_t*>(&kraw);
            float kf[8];
#pragma unroll
            for (int j = 0; j < 8; ++j) kf[j] = (float) kb[j] * ks;
#pragma unroll
            for (int h = 0; h < G; ++h) {
                float pp = 0.0f;
#pragma unroll
                for (int j = 0; j < 8; ++j) pp += __half2float(sqh[h][lane * 8 + j]) * kf[j];
                part[h] = pp;
            }
        } else {
        float k8[8];
        load8<KV_MODE>(p, false, srow[c], lane * 8, k8);
#pragma unroll
        for (int h = 0; h < G; ++h) {
            const int qflip = QUERY_SWIZZLE ? (lane & 4) : 0;
            const float4 qa = *reinterpret_cast<const float4*>(&sq[h][lane * 8 + qflip]);
            const float4 qb = *reinterpret_cast<const float4*>(&sq[h][lane * 8 + (qflip ^ 4)]);
            float s = k8[0] * qa.x + k8[1] * qa.y + k8[2] * qa.z + k8[3] * qa.w +
                      k8[4] * qb.x + k8[5] * qb.y + k8[6] * qb.z + k8[7] * qb.w;
            part[h] = s;
        }
        }
#pragma unroll
        for (int h = G; h < 16; ++h) part[h] = 0.0f;
        const float score = reduce12_gfx906(part, lane);
        const int head = reduce12_head_of_lane(lane);
        if ((lane & 1) == 0 && head < G) sp[head][c] = score * scale;
        } else {
        if constexpr (OPT & 2) {
            const uint2 kraw = *reinterpret_cast<const uint2*>(p.k_q + srow[c] * HD + lane * 8);
            const float ks = __half2float(__ushort_as_half(p.k_scale[srow[c] * NSC + (lane * 8) / KV_Q8_GROUP]));
#pragma unroll
            for (int h = 0; h < G; ++h) {
                float s = dot8_dp4a((int) kraw.x, (int) kraw.y, &sq8[h][lane * 8], sq8s[h][lane >> 3], ks);
                s = warp_sum(s, (OPT & 1) != 0);
                if (lane == 0) sp[h][c] = s * scale;
            }
        } else if constexpr (F16D) {
            const uint2 kraw = *reinterpret_cast<const uint2*>(p.k_q + srow[c] * HD + lane * 8);
            const float ks = __half2float(__ushort_as_half(p.k_scale[srow[c] * NSC + (lane * 8) / KV_Q8_GROUP]));
            const int8_t* kb = reinterpret_cast<const int8_t*>(&kraw);
            __half2 kh[4];
#pragma unroll
            for (int j = 0; j < 4; ++j) kh[j] = __floats2half2_rn((float) kb[2 * j], (float) kb[2 * j + 1]);
#pragma unroll
            for (int h = 0; h < G; ++h) {
                float acc = 0.0f;
#pragma unroll
                for (int j = 0; j < 4; ++j)
                    acc = fdot2(*reinterpret_cast<const __half2*>(&sqh[h][lane * 8 + 2 * j]), kh[j], acc);
                float s = acc * ks;
                s = warp_sum(s, (OPT & 1) != 0);
                if (lane == 0) sp[h][c] = s * scale;
            }
        } else {
        float k8[8];
        load8<KV_MODE>(p, false, srow[c], lane * 8, k8);
#pragma unroll
        for (int h = 0; h < G; ++h) {
            const int qflip = QUERY_SWIZZLE ? (lane & 4) : 0;
            const float4 qa = *reinterpret_cast<const float4*>(&sq[h][lane * 8 + qflip]);
            const float4 qb = *reinterpret_cast<const float4*>(&sq[h][lane * 8 + (qflip ^ 4)]);
            float s = k8[0] * qa.x + k8[1] * qa.y + k8[2] * qa.z + k8[3] * qa.w +
                      k8[4] * qb.x + k8[5] * qb.y + k8[6] * qb.z + k8[7] * qb.w;
            s = warp_sum(s, (OPT & 1) != 0);
            if (lane == 0) sp[h][c] = s * scale;
        }
        }
        }
    }
    __syncthreads();
    // per-head chunk max and exp-sum: warp w handles heads w and w+8.
    for (int h = warp; h < G; h += WARPS) {
        const float a = sp[h][lane], b = sp[h][lane + 32];
        const float m = warp_max(fmaxf(a, b), (OPT & 1) != 0);
        const float ea = (lane < n_here && srow[lane] >= 0) ? __expf(a - m) : 0.0f;
        const float eb = (lane + 32 < n_here && srow[lane + 32] >= 0) ? __expf(b - m) : 0.0f;
        sp[h][lane] = ea;
        sp[h][lane + 32] = eb;
        const float l = warp_sum(ea + eb, (OPT & 1) != 0);
        if (lane == 0) { part_m[slot * G + h] = m; part_l[slot * G + h] = l; }
    }
    __syncthreads();
    if constexpr (F16PV) {   // W1189: AFTER the barrier -- the softmax above is written by 8 warps (h = warp, warp+8)
        for (int i = t; i < G * CHUNK; i += THREADS)   // and this copy reads every head; before the barrier it was a race
            sp16[i / CHUNK][i % CHUNK] = __float2half(sp[i / CHUNK][i % CHUNK]);
        __syncthreads();
    }
    // values: thread t owns dimension t for all 12 heads.
    float acc[G];
#pragma unroll
    for (int h = 0; h < G; ++h) acc[h] = 0.0f;
    // W1302: v_at() is the value fetch; KV_MODE 2/3 read the rotated Q4_0 pool.  The rebase had let the
    // body of v_at() be spliced straight into this accumulation loop, which left a `return` inside a
    // void function, and `dim` / `cell` / `p.v_q4` undefined, and shadowed the loop variable.
    auto v_at = [&](int cell, int d) -> float {
        if constexpr (KV_MODE == 0) {
            return __half2float(__ushort_as_half(p.v_pool[srow[cell] * HD + d]));
        } else if constexpr (KV_MODE == 1) {
            const float sc = __half2float(__ushort_as_half(p.v_scale[srow[cell] * (HD / KV_Q8_GROUP) + d / KV_Q8_GROUP]));
            return Q8_CODE(p, p.v_q[srow[cell] * HD + d]) * sc;
        } else {   // modes 2 and 3: V is rotated Q4_0 (kv_q4.hpp); the caller rotates the output back
            constexpr int bytes_per_head = (HD / QK4_0) * sizeof(block_q4_0);
            const block_q4_0* blk =
                reinterpret_cast<const block_q4_0*>(p.v_q4 + srow[cell] * bytes_per_head) + (d / QK4_0);
            const int rem = d % QK4_0;
            const uint8_t byte = blk->qs[rem < 16 ? rem : (rem - 16)];
            const int nibble = (rem < 16) ? ((byte & 0x0F) - 8) : ((byte >> 4) - 8);
            return (float) nibble * __half2float(__ushort_as_half(blk->d));
        }
    };
    if constexpr (F16PV) {
        // W1186 prototype: two cells at a time.  V is still dequantized per element (v_at above reads the q4_0 block
        // the same way); the saving is the twelve scalar FMAs and the twelve f32 LDS reads per cell, replaced by
        // twelve f16 LDS reads of a half2 pair and twelve v_dot2_f32_f16 into the same f32 accumulators.
        // A masked cell carries weight 0, so a pair that straddles one is done scalarly instead of reading a
        // pool row the KV streaming never made resident.
        int c = 0;
        for (; c + 1 < n_here; c += 2) {
            if (srow[c] < 0 || srow[c + 1] < 0) {
                for (int k = 0; k < 2; ++k) {
                    if (srow[c + k] < 0) continue;
                    const float v = v_at(c + k, t);
#pragma unroll
                    for (int h = 0; h < G; ++h) acc[h] = fmaf(sp[h][c + k], v, acc[h]);
                }
                continue;
            }
            const __half2 v2 = __floats2half2_rn(v_at(c, t), v_at(c + 1, t));
#pragma unroll
            for (int h = 0; h < G; ++h) {
                const __half2 p2 = *reinterpret_cast<const __half2*>(&sp16[h][c]);
                acc[h] = fdot2(p2, v2, acc[h]);
            }
        }
        for (; c < n_here; ++c) {   // odd tail: the last cell of an odd chunk
            if (srow[c] < 0) continue;
            const float v = v_at(c, t);
#pragma unroll
            for (int h = 0; h < G; ++h) acc[h] = fmaf(sp[h][c], v, acc[h]);
        }
    } else {
        for (int c = 0; c < n_here; ++c) {
            if (srow[c] < 0) continue;   // masked above, weight 0
            const float v = v_at(c, t);  // W1303: one fetch for every KV_MODE (the inline ladder the rebase left here
                                         // had lost Q8_CODE on the KV_MODE 1 path, i.e. the E4M3 codes under --kv fp8)
#pragma unroll
            for (int h = 0; h < G; ++h) acc[h] = fmaf(sp[h][c], v, acc[h]);
        }
    }
#pragma unroll
    for (int h = 0; h < G; ++h) part_acc[((size_t) slot * G + h) * HD + t] = acc[h];
}

template <int KV_MODE, bool LANE_CELL = false, bool QUERY_SWIZZLE = false, bool REDUCE12 = false, int OPT = 0,
          bool F16PV = false>
__global__ void __launch_bounds__(THREADS) attn_chunk_kernel(const float* __restrict__ q, QsaAttnPools p,
                                                             const int32_t* __restrict__ ids,
                                                             const int32_t* __restrict__ step, int n_kv_heads,
                                                             int page_size, float scale, float* __restrict__ part_acc,
                                                             float* __restrict__ part_m, float* __restrict__ part_l,
                                                             int n_chunks, int cap = 0, long long scratch_stride = 0) {
    attn_chunk_body<KV_MODE, LANE_CELL, QUERY_SWIZZLE, REDUCE12, OPT, F16PV>(q, p, ids, step, n_kv_heads, page_size, scale,
                                                                 part_acc, part_m, part_l, n_chunks, cap,
                                                                 scratch_stride);
}

// The same blocks for queries of different slots: query blockIdx.z reads its own slot's pools, everything else is
// attn_chunk_kernel's batched form (qsa_decode_attn_slots).
template <int KV_MODE, bool LANE_CELL>
__global__ void __launch_bounds__(THREADS) attn_chunk_slots_kernel(const float* __restrict__ q, QsaAttnSlotPools ps,
                                                                   const int32_t* __restrict__ ids,
                                                                   const int32_t* __restrict__ step, int n_kv_heads,
                                                                   int page_size, float scale,
                                                                   float* __restrict__ part_acc,
                                                                   float* __restrict__ part_m,
                                                                   float* __restrict__ part_l, int n_chunks, int cap,
                                                                   long long scratch_stride) {
    attn_chunk_body<KV_MODE, LANE_CELL, false, false, 0>(q, ps.p[blockIdx.z], ids, step, n_kv_heads, page_size, scale,
                                                      part_acc, part_m, part_l, n_chunks, cap, scratch_stride);
}

// Batch windows: query blockIdx.z attends over its own slot's pools (rows.p[z]); the default kernel otherwise.
template <int KV_MODE>
__global__ void __launch_bounds__(THREADS) attn_chunk_rows_kernel(const float* __restrict__ q, QsaAttnPoolsRows rows,
                                                                  const int32_t* __restrict__ ids,
                                                                  const int32_t* __restrict__ step, int n_kv_heads,
                                                                  int page_size, float scale,
                                                                  float* __restrict__ part_acc,
                                                                  float* __restrict__ part_m,
                                                                  float* __restrict__ part_l, int n_chunks, int cap,
                                                                  long long scratch_stride) {
    attn_chunk_body<KV_MODE, false, false, false, 0>(q, rows.p[blockIdx.z], ids, step, n_kv_heads, page_size, scale,
                                                  part_acc, part_m, part_l, n_chunks, cap, scratch_stride);
}

#if !defined(STRATA_COMPILER_HIP)
// Turing (INT8 pools): attn_chunk_kernel<1> bit for bit, rearranged for the SM's shared-memory pipe, which the
// default kernel saturates (its time grew with the queries even with the SMs half empty).  Three changes, none to an
// operand or the order of an operation:
//   - the lane's slice of the 12 query heads (8 dimensions each) is read from shared memory once, into registers,
//     instead of two 16-byte reads per head per cell (with a two-way bank conflict at lane * 8);
//   - the 12 heads' lane sums are reduced with reduce12_gfx906 (16 shuffles, each sum warp_sum's pairs) instead of
//     12 warp_sums (60 shuffles);
//   - the probabilities are stored cell-major, so the value loop reads a cell's 12 as three 16-byte broadcasts.
// RTX 2080 Ti, 2051 selected cells: 1 / 2 / 3 / 4 queries 51.6 / 78.5 / 110 / 146 -> 34.5 / 41.0 / 73.0 / 84.9 us
// (with the merge); 600 cells 45.9 / 74.6 / 105 / 137 -> 28.6 / 32.8 / 33.5 / 33.3 us.  STRATA_ATTN_V3=0 keeps the
// default kernel; =1 takes this one on any CUDA card.
__global__ void __launch_bounds__(THREADS) attn_chunk_q8_v3_kernel(const float* __restrict__ q, QsaAttnPools p,
                                                                   const int32_t* __restrict__ ids,
                                                                   const int32_t* __restrict__ step, int n_kv_heads,
                                                                   int page_size, float scale, float* __restrict__ part_acc,
                                                                   float* __restrict__ part_m, float* __restrict__ part_l,
                                                                   int n_chunks, int cap = 0, long long scratch_stride = 0) {
    q += (size_t) blockIdx.z * (size_t) (n_kv_heads * G) * HD;
    ids += (size_t) blockIdx.z * (size_t) cap;
    step += (size_t) blockIdx.z * kStepCount;
    part_acc += (size_t) blockIdx.z * (size_t) scratch_stride;
    part_m += (size_t) blockIdx.z * (size_t) scratch_stride;
    part_l += (size_t) blockIdx.z * (size_t) scratch_stride;
    __shared__ __align__(16) float sq[G][HD];
    __shared__ __align__(16) float spt[CHUNK][G];   // cell-major: one cell's 12 heads are 3 float4
    __shared__ long long srow[CHUNK];
    const int n_ids = __ldg(step + kStepWidth);
    const int chunk = blockIdx.x, kvh = blockIdx.y;
    const int t = threadIdx.x, lane = t & 31, warp = t >> 5;
    const int c0 = chunk * CHUNK;
    const int n_here = min(CHUNK, n_ids - c0);
    const int slot = kvh * n_chunks + chunk;
    if (n_here <= 0) {
        if (t < G) { part_m[slot * G + t] = -FLT_MAX; part_l[slot * G + t] = 0.0f; }
        return;
    }
    // stored with the gfx906 swizzle (the two float4 halves of lanes with bit 2 swapped): fewer conflicts on the one read
    for (int i = t; i < G * HD; i += THREADS) {
        const int d = i % HD;
        sq[i / HD][d ^ ((d >> 3) & 4)] = q[(size_t) (kvh * G) * HD + i];
    }
    if (t < CHUNK) {
        long long r = -1;
        if (t < n_here) {
            const int cell = ids[c0 + t];
            const long long page = (long long) p.page_table[cell / page_size];
            if (page >= 0) r = (page * n_kv_heads + kvh) * page_size + (cell % page_size);
        }
        srow[t] = r;
    }
    __syncthreads();
    float qr[G][8];
#pragma unroll
    for (int h = 0; h < G; ++h) {
        const int qflip = lane & 4;
        const float4 qa = *reinterpret_cast<const float4*>(&sq[h][lane * 8 + qflip]);
        const float4 qb = *reinterpret_cast<const float4*>(&sq[h][lane * 8 + (qflip ^ 4)]);
        qr[h][0] = qa.x; qr[h][1] = qa.y; qr[h][2] = qa.z; qr[h][3] = qa.w;
        qr[h][4] = qb.x; qr[h][5] = qb.y; qr[h][6] = qb.z; qr[h][7] = qb.w;
    }
    for (int c = warp; c < CHUNK; c += WARPS) {
        if (c >= n_here || srow[c] < 0) {
            if (lane < G) spt[c][lane] = -FLT_MAX;
            continue;
        }
        float k8[8];
        load8<1>(p, false, srow[c], lane * 8, k8);
        float part[16];
#pragma unroll
        for (int h = 0; h < G; ++h)
            part[h] = k8[0] * qr[h][0] + k8[1] * qr[h][1] + k8[2] * qr[h][2] + k8[3] * qr[h][3] +
                      k8[4] * qr[h][4] + k8[5] * qr[h][5] + k8[6] * qr[h][6] + k8[7] * qr[h][7];
#pragma unroll
        for (int h = G; h < 16; ++h) part[h] = 0.0f;
        const float score = reduce12_gfx906(part, lane);
        const int head = reduce12_head_of_lane(lane);
        if ((lane & 1) == 0 && head < G) spt[c][head] = score * scale;
    }
    __syncthreads();
    for (int h = warp; h < G; h += WARPS) {
        const float a = spt[lane][h], b = spt[lane + 32][h];
        const float m = warp_max(fmaxf(a, b));
        const float ea = (lane < n_here && srow[lane] >= 0) ? __expf(a - m) : 0.0f;
        const float eb = (lane + 32 < n_here && srow[lane + 32] >= 0) ? __expf(b - m) : 0.0f;
        spt[lane][h] = ea;
        spt[lane + 32][h] = eb;
        const float l = warp_sum(ea + eb);
        if (lane == 0) { part_m[slot * G + h] = m; part_l[slot * G + h] = l; }
    }
    __syncthreads();
    float acc[G];
#pragma unroll
    for (int h = 0; h < G; ++h) acc[h] = 0.0f;
    for (int c = 0; c < n_here; ++c) {
        if (srow[c] < 0) continue;   // masked above, weight 0
        const float sc = __half2float(__ushort_as_half(p.v_scale[srow[c] * (HD / KV_Q8_GROUP) + t / KV_Q8_GROUP]));
        const float v = Q8_CODE(p, p.v_q[srow[c] * HD + t]) * sc;
        fold_cell_v3<G>(acc, &spt[c][0], v);
    }
#pragma unroll
    for (int h = 0; h < G; ++h) part_acc[((size_t) slot * G + h) * HD + t] = acc[h];
}
bool attn_v3_on() {
    static int on[16] = {};   // by device ordinal: 0 unknown, 1 yes, -1 no
    static const int env = [] { const char* v = std::getenv("STRATA_ATTN_V3"); return v ? (v[0] == '0' ? 0 : 1) : -1; }();
    if (env >= 0) return env == 1;
    int dev = 0;
    if (cudaGetDevice(&dev) != cudaSuccess || dev < 0 || dev >= 16) return false;
    if (on[dev] == 0) {
        int maj = 0, mnr = 0;
        const bool ok = cudaDeviceGetAttribute(&maj, cudaDevAttrComputeCapabilityMajor, dev) == cudaSuccess &&
                        cudaDeviceGetAttribute(&mnr, cudaDevAttrComputeCapabilityMinor, dev) == cudaSuccess;
        if (!ok) cudaGetLastError();
        on[dev] = ok && strata::sm75_default(maj, mnr) ? 1 : -1;   // Turing only, with STRATA_SM75_PERF=1
    }
    return on[dev] > 0;
}
#endif

// PR #540 (sskver): the same attention with fewer shuffles and less shared-memory traffic, bit for bit the kernel
// above (same operands, same order); +7% prompt speed on a V100, where this kernel reads every prompt chunk.  It
// uses more registers (80 vs 38 on sm_70), so on CUDA it runs on cards below sm_75 only, and exists only in the
// experimental build (-DSTRATA_EXPERIMENTAL_SM60=ON).  HIP: built for wave32 cards (not the gfx906 wave64 backend) and
// run on gfx103x (RDNA2), with 8 cells per step and the butterfly's lane exchanges in registers (DPP / permlanex16)
// instead of ds_bpermute: there the score loop is bound by the LDS pipe (the q reads and ds_bpermute share it), not by
// occupancy - 8 cells per step at 7 waves/SIMD beat 1 cell at 9.  Every other card keeps exactly the kernel above.
// Fork (lab/upsync): built on every CUDA build too, for STRATA_ATTN_DAILY=1 (see daily_attn below).  With NC 2 and
// no DPP it is the Daily's (be4cf1c) attn_chunk_kernel line for line - the same reduce12 scores, the same cell-major
// probabilities and the same four-cell value fold - except that `spt` shares `sq`'s storage here (no arithmetic
// change).  Without the variable nothing selects it on a card at or above sm_75.
#if defined(STRATA_EXPERIMENTAL_SM60) || !defined(STRATA_COMPILER_HIP) || !defined(STRATA_BUILD_GFX906)
#define STRATA_ATTN_PRE75_BUILT 1
#endif
#if defined(STRATA_ATTN_PRE75_BUILT)
// A butterfly step's lane exchange, `M` = 1, 2, 4, 8 or 16.  DPP (HIP, wave32): in registers - DPP row_xmask within a
// 16-lane row, v_permlanex16 across the two rows - instead of ds_bpermute; the same value moves, so every sum is
// unchanged bit for bit.
template <bool DPP, int M> __device__ __forceinline__ float shfl_x(float v) {
#if defined(STRATA_COMPILER_HIP)
    if constexpr (DPP) {
        const int x = __float_as_int(v);
        if constexpr (M == 16) return __int_as_float(__builtin_amdgcn_permlanex16(x, x, 0x76543210, 0xfedcba98, false, false));
        else return __int_as_float(__builtin_amdgcn_mov_dpp(x, 0x160 | M, 0xF, 0xF, false));   // row_xmask:M
    }
#endif
    return __shfl_xor_sync(0xffffffffu, v, M);
}
// warp_sum / warp_max with the same pairing order (xor 16, 8, 4, 2, 1)
template <bool DPP> __device__ __forceinline__ float warp_sum_x(float v) {
    v += shfl_x<DPP, 16>(v); v += shfl_x<DPP, 8>(v); v += shfl_x<DPP, 4>(v); v += shfl_x<DPP, 2>(v); v += shfl_x<DPP, 1>(v);
    return v;
}
template <bool DPP> __device__ __forceinline__ float warp_max_x(float v) {
    v = fmaxf(v, shfl_x<DPP, 16>(v)); v = fmaxf(v, shfl_x<DPP, 8>(v)); v = fmaxf(v, shfl_x<DPP, 4>(v));
    v = fmaxf(v, shfl_x<DPP, 2>(v)); v = fmaxf(v, shfl_x<DPP, 1>(v));
    return v;
}
// The 12 heads' lane sums (`part[12..15]` zero), reduce-scattered with warp_sum's pairing order (xor 16, 8, 4, 2, 1):
// every output adds the same two operands at every level, so each sum is bit for bit warp_sum's (float add commutes),
// for 16 shuffles instead of 12 x 5.  Lane l ends holding head head_of_lane(l); lanes l and l^1 agree.
template <bool DPP> __device__ __forceinline__ float reduce12(const float (&part)[16], int lane) {
    float r8[8];
#pragma unroll
    for (int i = 0; i < 8; ++i) {
        const bool hi = (lane & 16) != 0;
        r8[i] = (hi ? part[i + 8] : part[i]) + shfl_x<DPP, 16>(hi ? part[i] : part[i + 8]);
    }
    float r4[4];
#pragma unroll
    for (int i = 0; i < 4; ++i) {
        const bool hi = (lane & 8) != 0;
        r4[i] = (hi ? r8[i + 4] : r8[i]) + shfl_x<DPP, 8>(hi ? r8[i] : r8[i + 4]);
    }
    float r2[2];
#pragma unroll
    for (int i = 0; i < 2; ++i) {
        const bool hi = (lane & 4) != 0;
        r2[i] = (hi ? r4[i + 2] : r4[i]) + shfl_x<DPP, 4>(hi ? r4[i] : r4[i + 2]);
    }
    const bool hi2 = (lane & 2) != 0;
    const float r1 = (hi2 ? r2[1] : r2[0]) + shfl_x<DPP, 2>(hi2 ? r2[0] : r2[1]);
    return r1 + shfl_x<DPP, 1>(r1);
}
__device__ __forceinline__ int head_of_lane(int lane) {
    return ((lane >> 4) & 1) * 8 + ((lane >> 3) & 1) * 4 + ((lane >> 2) & 1) * 2 + ((lane >> 1) & 1);
}

// One V element of pool row `row`, dimension `d` (the value loop's own thread index), per KV format.
template <int KV_MODE>
__device__ __forceinline__ float load_v1(const QsaAttnPools& p, long long row, int d) {
    if constexpr (KV_MODE == 0) {
        return __half2float(__ushort_as_half(p.v_pool[row * HD + d]));
    } else if constexpr (KV_MODE == 1) {
        const float sc = __half2float(__ushort_as_half(p.v_scale[row * (HD / KV_Q8_GROUP) + d / KV_Q8_GROUP]));
        return Q8_CODE(p, p.v_q[row * HD + d]) * sc;
    } else {   // modes 2 and 3: V is rotated Q4_0 (kv_q4.hpp); the caller rotates the output back
        constexpr int bytes_per_head = (HD / QK4_0) * sizeof(block_q4_0);
        const int b = d / QK4_0;
        const int rem = d % QK4_0;
        const block_q4_0* blk = reinterpret_cast<const block_q4_0*>(p.v_q4 + row * bytes_per_head) + b;
        const float dd = __half2float(__ushort_as_half(blk->d));
        const int j = rem < 16 ? rem : (rem - 16);
        const uint8_t byte = blk->qs[j];
        const int nibble = (rem < 16) ? ((byte & 0x0F) - 8) : ((byte >> 4) - 8);
        return (float) nibble * dd;
    }
}

template <int KV_MODE, int NC_ = 2, bool DPP_ = false>
__device__ __forceinline__ void attn_chunk_pre75_body(const float* __restrict__ q, const QsaAttnPools& p,
                                                      const int32_t* __restrict__ ids,
                                                      const int32_t* __restrict__ step, int n_kv_heads,
                                                      int page_size, float scale, float* __restrict__ part_acc,
                                                      float* __restrict__ part_m, float* __restrict__ part_l,
                                                      int n_chunks, int cap, long long scratch_stride) {
    // batched form: query blockIdx.z, with its own q row, selection, step and scratch
    q += (size_t) blockIdx.z * (size_t) (n_kv_heads * G) * HD;
    ids += (size_t) blockIdx.z * (size_t) cap;
    step += (size_t) blockIdx.z * kStepCount;
    part_acc += (size_t) blockIdx.z * (size_t) scratch_stride;
    part_m += (size_t) blockIdx.z * (size_t) scratch_stride;
    part_l += (size_t) blockIdx.z * (size_t) scratch_stride;
    __shared__ __align__(16) float sq[G][HD];     // 12 KB: this KV head's query heads (dead once the scores are done)
    __shared__ float sp[G][CHUNK];                // scores
    __shared__ long long srow[CHUNK];             // pool row of each cell (page, kv head, slot)
    // probabilities, cell-major: the value loop reads one cell's 12 as three float4.  They are first written after the
    // __syncthreads that ends the score phase, the last reader of sq, so they share its storage (64 x 12 of its 256 x 12
    // floats) and the block's shared memory stays what it was before the cell-major layout.
    float (*const spt)[G] = reinterpret_cast<float (*)[G]>(&sq[0][0]);
    static_assert(CHUNK * G <= G * HD, "spt must fit in sq");
    const int n_ids = __ldg(step + kStepWidth);
    const int chunk = blockIdx.x, kvh = blockIdx.y;
    const int t = threadIdx.x, lane = t & 31, warp = t >> 5;
    const int c0 = chunk * CHUNK;
    const int n_here = min(CHUNK, n_ids - c0);
    const int slot = kvh * n_chunks + chunk;
    if (n_here <= 0) {
        if (t < G) { part_m[slot * G + t] = -FLT_MAX; part_l[slot * G + t] = 0.0f; }
        return;
    }
    for (int i = t; i < G * HD; i += THREADS) sq[i / HD][i % HD] = q[(size_t) (kvh * G) * HD + i];
    if (t < CHUNK) {
        long long r = -1;
        if (t < n_here) {
            const int cell = ids[c0 + t];
            const long long page = (long long) p.page_table[cell / page_size];
            // a block the KV streaming could not make resident keeps page -1 (ctl[3]); its cells are masked
            // (score -FLT_MAX, weight 0) instead of being read from before the pool.
            if (page >= 0) r = (page * n_kv_heads + kvh) * page_size + (cell % page_size);
        }
        srow[t] = r;
    }
    __syncthreads();
    // scores: each warp takes cells warp, warp+8, ...; each lane holds 8 of the 256 dimensions.  NC cells per step
    // (warp + 8 * (i + j)): a lane's q slice comes out of shared memory once for all of them, which cuts the traffic
    // that bounds this phase (24 x 16 B per lane per cell, against the FMAs) by NC; every dot product is the same
    // expression as for a single cell, so the scores are unchanged.
    constexpr int NC = NC_;   // CUDA 2 (4 measured slower on a V100: the registers cost occupancy); HIP gfx103x 8
    const int hd = head_of_lane(lane);
    for (int i = 0; i < CHUNK / WARPS; i += NC) {
        int cc[NC];
        bool all_ok = true;
#pragma unroll
        for (int j = 0; j < NC; ++j) {
            cc[j] = warp + WARPS * (i + j);
            all_ok = all_ok && cc[j] < n_here && srow[cc[j]] >= 0;
        }
        if (all_ok) {
            float kk[NC][8];
#pragma unroll
            for (int j = 0; j < NC; ++j) load8<KV_MODE>(p, false, srow[cc[j]], lane * 8, kk[j]);
            float pp[NC][16];
#pragma unroll
            for (int h = 0; h < G; ++h) {
                const float4 qa = *reinterpret_cast<const float4*>(&sq[h][lane * 8]);
                const float4 qb = *reinterpret_cast<const float4*>(&sq[h][lane * 8 + 4]);
#pragma unroll
                for (int j = 0; j < NC; ++j)
                    pp[j][h] = kk[j][0] * qa.x + kk[j][1] * qa.y + kk[j][2] * qa.z + kk[j][3] * qa.w +
                               kk[j][4] * qb.x + kk[j][5] * qb.y + kk[j][6] * qb.z + kk[j][7] * qb.w;
            }
#pragma unroll
            for (int j = 0; j < NC; ++j) {
#pragma unroll
                for (int h = G; h < 16; ++h) pp[j][h] = 0.0f;
                const float sj = reduce12<DPP_>(pp[j], lane);
                if ((lane & 1) == 0 && hd < G) sp[hd][cc[j]] = sj * scale;
            }
        } else {
            for (int k = 0; k < NC; ++k) {   // a masked or out-of-range cell in the group: one cell at a time
                const int c = cc[k];
                if (c >= n_here || srow[c] < 0) {
                    if (lane < G) sp[lane][c] = -FLT_MAX;
                    continue;
                }
                float k8[8];
                load8<KV_MODE>(p, false, srow[c], lane * 8, k8);
                float part[16];
#pragma unroll
                for (int h = 0; h < G; ++h) {
                    const float4 qa = *reinterpret_cast<const float4*>(&sq[h][lane * 8]);
                    const float4 qb = *reinterpret_cast<const float4*>(&sq[h][lane * 8 + 4]);
                    part[h] = k8[0] * qa.x + k8[1] * qa.y + k8[2] * qa.z + k8[3] * qa.w +
                              k8[4] * qb.x + k8[5] * qb.y + k8[6] * qb.z + k8[7] * qb.w;
                }
#pragma unroll
                for (int h = G; h < 16; ++h) part[h] = 0.0f;
                const float s = reduce12<DPP_>(part, lane);
                if ((lane & 1) == 0 && hd < G) sp[hd][c] = s * scale;
            }
        }
    }
    __syncthreads();
    // per-head chunk max and exp-sum: warp w handles heads w and w+8.
    for (int h = warp; h < G; h += WARPS) {
        const float a = sp[h][lane], b = sp[h][lane + 32];
        const float m = warp_max_x<DPP_>(fmaxf(a, b));
        const float ea = (lane < n_here && srow[lane] >= 0) ? __expf(a - m) : 0.0f;
        const float eb = (lane + 32 < n_here && srow[lane + 32] >= 0) ? __expf(b - m) : 0.0f;
        spt[lane][h] = ea;
        spt[lane + 32][h] = eb;
        const float l = warp_sum_x<DPP_>(ea + eb);
        if (lane == 0) { part_m[slot * G + h] = m; part_l[slot * G + h] = l; }
    }
    __syncthreads();
    // values: thread t owns dimension t for all 12 heads.
    float acc[G];
#pragma unroll
    for (int h = 0; h < G; ++h) acc[h] = 0.0f;
    // One cell's 12 weights (three broadcast float4 loads) into the 12 accumulators; the cells are folded in
    // ascending order, so the sums are the plain loop's, bit for bit.
    const auto fold = [&](int c, float v) {
        fold_cell<G>(acc, spt[c], v);
    };
    int c = 0;
    // four cells at a time with their V loads issued together (the loop was one dependent load chain per cell);
    // a group holding a masked cell (page -1, rare) leaves this loop and the scalar one below finishes the chunk.
    for (; c + 4 <= n_here; c += 4) {
        const long long r0 = srow[c], r1 = srow[c + 1], r2 = srow[c + 2], r3 = srow[c + 3];
        if ((r0 | r1 | r2 | r3) < 0) break;
        const float v0 = load_v1<KV_MODE>(p, r0, t), v1 = load_v1<KV_MODE>(p, r1, t);
        const float v2 = load_v1<KV_MODE>(p, r2, t), v3 = load_v1<KV_MODE>(p, r3, t);
        fold(c, v0);
        fold(c + 1, v1);
        fold(c + 2, v2);
        fold(c + 3, v3);
    }
    for (; c < n_here; ++c) {
        if (srow[c] < 0) continue;   // masked above, weight 0
        fold(c, load_v1<KV_MODE>(p, srow[c], t));
    }
#pragma unroll
    for (int h = 0; h < G; ++h) part_acc[((size_t) slot * G + h) * HD + t] = acc[h];
}

template <int KV_MODE, int NC_ = 2, bool DPP_ = false>
__global__ void __launch_bounds__(THREADS) attn_chunk_kernel_pre75(const float* __restrict__ q, QsaAttnPools p,
                                                                   const int32_t* __restrict__ ids,
                                                                   const int32_t* __restrict__ step, int n_kv_heads,
                                                                   int page_size, float scale,
                                                                   float* __restrict__ part_acc,
                                                                   float* __restrict__ part_m,
                                                                   float* __restrict__ part_l, int n_chunks,
                                                                   int cap = 0, long long scratch_stride = 0) {
    attn_chunk_pre75_body<KV_MODE, NC_, DPP_>(q, p, ids, step, n_kv_heads, page_size, scale, part_acc, part_m, part_l,
                                              n_chunks, cap, scratch_stride);
}

#if defined(STRATA_COMPILER_HIP) && !defined(STRATA_BUILD_GFX906) && defined(STRATA_Q4_LITE)
template <bool DPP, int H>
__device__ __forceinline__ float reduce_pre75(const float (&p)[H], int lane) {
    if constexpr (H == 8) {
        float r8[8];
#pragma unroll
        for (int h = 0; h < 8; ++h) r8[h] = p[h] + shfl_x<DPP, 16>(p[h]);
        const bool b8 = (lane & 8) != 0;
        float r4[4];
#pragma unroll
        for (int h = 0; h < 4; ++h)
            r4[h] = (b8 ? r8[h + 4] : r8[h]) + shfl_x<DPP, 8>(b8 ? r8[h] : r8[h + 4]);
        const bool b4 = (lane & 4) != 0;
        float r2[2];
#pragma unroll
        for (int h = 0; h < 2; ++h)
            r2[h] = (b4 ? r4[h + 2] : r4[h]) + shfl_x<DPP, 4>(b4 ? r4[h] : r4[h + 2]);
        const bool b2 = (lane & 2) != 0;
        const float r1 = (b2 ? r2[1] : r2[0]) + shfl_x<DPP, 2>(b2 ? r2[0] : r2[1]);
        return r1 + shfl_x<DPP, 1>(r1);
    } else {
        return reduce12<DPP>(p, lane);
    }
}

// Packed-FP16 (v_pk_fma_f16) Q4_0 attention chunk kernel (#10777, STRATA_ATTN_PRE75_F16).
// Exact offset-binary nibble->FP16 unpack (1024 + n - 1032, 0 ULP for n in 0..15), align-2 safe.
__device__ __forceinline__ void load8_q4_h2(const QsaAttnPools& p, long long row, int d0, __half2 (&kh)[4], float& dk) {
    constexpr int bytes_per_head = (HD / QK4_0) * sizeof(block_q4_0);
    const int b = d0 / QK4_0;
    const int rem = d0 % QK4_0;
    const uint8_t* bp = p.k_q4 + row * bytes_per_head + b * sizeof(block_q4_0);
    dk = __half2float(__ushort_as_half(*reinterpret_cast<const uint16_t*>(bp)));
    const uint8_t* qs = bp + 2 + ((rem == 0 || rem == 16) ? 0 : 8);
    typedef uint32_t u32_a2 __attribute__((aligned(2)));
    const uint32_t w0 = *reinterpret_cast<const u32_a2*>(qs);
    const uint32_t w1 = *reinterpret_cast<const u32_a2*>(qs + 4);
    const uint32_t m0 = (rem < 16) ? (w0 & 0x0F0F0F0Fu) : ((w0 >> 4) & 0x0F0F0F0Fu);
    const uint32_t m1 = (rem < 16) ? (w1 & 0x0F0F0F0Fu) : ((w1 >> 4) & 0x0F0F0F0Fu);
    const uint32_t u0 = __byte_perm(m0, 0x64646464u, 0x4140u);
    const uint32_t u1 = __byte_perm(m0, 0x64646464u, 0x4342u);
    const uint32_t u2 = __byte_perm(m1, 0x64646464u, 0x4140u);
    const uint32_t u3 = __byte_perm(m1, 0x64646464u, 0x4342u);
    const __half2 c1032 = __float2half2_rn(1032.0f);
    kh[0] = __hsub2(*reinterpret_cast<const __half2*>(&u0), c1032);
    kh[1] = __hsub2(*reinterpret_cast<const __half2*>(&u1), c1032);
    kh[2] = __hsub2(*reinterpret_cast<const __half2*>(&u2), c1032);
    kh[3] = __hsub2(*reinterpret_cast<const __half2*>(&u3), c1032);
}

__device__ __forceinline__ __half load_v1_q4_h(const QsaAttnPools& p, long long row, int d) {
    constexpr int bytes_per_head = (HD / QK4_0) * sizeof(block_q4_0);
    const int b = d / QK4_0;
    const int rem = d % QK4_0;
    const block_q4_0* blk = reinterpret_cast<const block_q4_0*>(p.v_q4 + row * bytes_per_head) + b;
    const __half dd = __ushort_as_half(blk->d);
    const int j = rem < 16 ? rem : (rem - 16);
    const uint8_t byte = blk->qs[j];
    const uint16_t nib_u = (rem < 16) ? (uint16_t) (byte & 0x0Fu) : (uint16_t) (byte >> 4);
    const __half nh = __hsub(__ushort_as_half((uint16_t) (nib_u | 0x6400u)), __float2half(1032.0f));
    return __hmul(nh, dd);
}

template <bool SWAP_XZ = true>
__global__ void __launch_bounds__(THREADS, 4) attn_chunk_kernel_pre75_q4_f16(
    const float* q, QsaAttnPools p, const int32_t* ids, const int32_t* step, int n_kv_heads,
    int page_size, float scale, float* part_acc, float* part_m, float* part_l,
    int n_chunks, int cap = 0, long long scratch_stride = 0) {
    if constexpr (G == 8 && HD == 256) {
        const int qi_b = SWAP_XZ ? (int) blockIdx.x : (int) blockIdx.z;
        q += (size_t) qi_b * (size_t) (n_kv_heads * G) * HD;
        ids += (size_t) qi_b * (size_t) cap;
        step += (size_t) qi_b * kStepCount;
        part_acc += (size_t) qi_b * (size_t) scratch_stride;
        part_m += (size_t) qi_b * (size_t) scratch_stride;
        part_l += (size_t) qi_b * (size_t) scratch_stride;

        __shared__ __align__(16) __half2 sq2[G][HD / 2];   // 4 KB
        __shared__ float sp[G][CHUNK];                      // 2 KB
        __shared__ long long srow[CHUNK];                   // 512 B
        __half (*const spt_h)[G] = reinterpret_cast<__half (*)[G]>(&sq2[0][0]);

        const int n_ids = __ldg(step + kStepWidth);
        const int chunk = SWAP_XZ ? (int) blockIdx.z : (int) blockIdx.x, kvh = blockIdx.y;
        const int t = threadIdx.x, lane = t & 31, warp = t >> 5;
        const int c0 = chunk * CHUNK;
        const int n_here = min(CHUNK, n_ids - c0);
        const int slot = kvh * n_chunks + chunk;
        if (n_here <= 0) {
            if (t < G) { part_m[slot * G + t] = -FLT_MAX; part_l[slot * G + t] = 0.0f; }
            return;
        }
        const float2* q2_src = reinterpret_cast<const float2*>(q + (size_t) (kvh * G) * HD);
        for (int i = t; i < G * (HD / 2); i += THREADS) {
            sq2[i / (HD / 2)][i % (HD / 2)] = __float22half2_rn(q2_src[i]);
        }
        if (t < CHUNK) {
            long long r = -1;
            if (t < n_here) {
                const int cell = ids[c0 + t];
                const long long page = (long long) p.page_table[cell / page_size];
                if (page >= 0) r = (page * n_kv_heads + kvh) * page_size + (cell % page_size);
            }
            srow[t] = r;
        }
        __syncthreads();

        constexpr int NC = 8;
        const int hd = head_of_lane(lane);
        auto score_pass = [&](int i_base) {
            int cc[NC];
            bool all_ok = true;
#pragma unroll
            for (int j = 0; j < NC; ++j) {
                cc[j] = warp + WARPS * (i_base + j);
                all_ok = all_ok && cc[j] < n_here && srow[cc[j]] >= 0;
            }
            if (all_ok) {
                __half2 kh[NC][4];
                float dk[NC];
#pragma unroll
                for (int j = 0; j < NC; ++j) {
                    load8_q4_h2(p, srow[cc[j]], lane * 8, kh[j], dk[j]);
                    dk[j] *= scale;
                }
                float pp[NC][G];
#pragma unroll
                for (int h = 0; h < G; ++h) {
                    const uint4 qv = *reinterpret_cast<const uint4*>(&sq2[h][lane * 4]);
                    const __half2 q0 = *reinterpret_cast<const __half2*>(&qv.x);
                    const __half2 q1 = *reinterpret_cast<const __half2*>(&qv.y);
                    const __half2 q2 = *reinterpret_cast<const __half2*>(&qv.z);
                    const __half2 q3 = *reinterpret_cast<const __half2*>(&qv.w);
#pragma unroll
                    for (int j = 0; j < NC; ++j) {
                        __half2 s2 = __hmul2(kh[j][0], q0);
                        s2 = __hfma2(kh[j][1], q1, s2);
                        s2 = __hfma2(kh[j][2], q2, s2);
                        s2 = __hfma2(kh[j][3], q3, s2);
                        pp[j][h] = __half2float(__hadd(__low2half(s2), __high2half(s2))) * dk[j];
                    }
                }
#pragma unroll
                for (int j = 0; j < NC; ++j) {
                    const float sj = reduce_pre75<true>(pp[j], lane);
                    if ((lane & 1) == 0 && hd < G) sp[hd][cc[j]] = sj;
                }
            } else {
                for (int k = 0; k < NC; ++k) {
                    const int c = cc[k];
                    if (c >= n_here || srow[c] < 0) {
                        if (lane < G) sp[lane][c] = -FLT_MAX;
                        continue;
                    }
                    __half2 kh[4];
                    float dk;
                    load8_q4_h2(p, srow[c], lane * 8, kh, dk);
                    dk *= scale;
                    float part[G];
#pragma unroll
                    for (int h = 0; h < G; ++h) {
                        const uint4 qv = *reinterpret_cast<const uint4*>(&sq2[h][lane * 4]);
                        const __half2 q0 = *reinterpret_cast<const __half2*>(&qv.x);
                        const __half2 q1 = *reinterpret_cast<const __half2*>(&qv.y);
                        const __half2 q2 = *reinterpret_cast<const __half2*>(&qv.z);
                        const __half2 q3 = *reinterpret_cast<const __half2*>(&qv.w);
                        __half2 s2 = __hmul2(kh[0], q0);
                        s2 = __hfma2(kh[1], q1, s2);
                        s2 = __hfma2(kh[2], q2, s2);
                        s2 = __hfma2(kh[3], q3, s2);
                        part[h] = __half2float(__hadd(__low2half(s2), __high2half(s2))) * dk;
                    }
                    const float s = reduce_pre75<true>(part, lane);
                    if ((lane & 1) == 0 && hd < G) sp[hd][c] = s;
                }
            }
        };
        score_pass(0);
        __syncthreads();

        for (int h = warp; h < G; h += WARPS) {
            const float a = sp[h][lane], b = sp[h][lane + 32];
            const float m = warp_max_x<true>(fmaxf(a, b));
            const float ea = (lane < n_here && srow[lane] >= 0) ? __expf(a - m) : 0.0f;
            const float eb = (lane + 32 < n_here && srow[lane + 32] >= 0) ? __expf(b - m) : 0.0f;
            spt_h[lane][h] = __float2half(ea);
            spt_h[lane + 32][h] = __float2half(eb);
            const float l = warp_sum_x<true>(ea + eb);
            if (lane == 0) { part_m[slot * G + h] = m; part_l[slot * G + h] = l; }
        }
        __syncthreads();

        __half2 acc2[4];
        const __half2 zero2 = __float2half2_rn(0.0f);
        acc2[0] = zero2; acc2[1] = zero2; acc2[2] = zero2; acc2[3] = zero2;
        auto fold_h2 = [&](int c, __half vh) {
            const uint4 wv = *reinterpret_cast<const uint4*>(&spt_h[c][0]);
            const __half2 v2 = __half2half2(vh);
            acc2[0] = __hfma2(*reinterpret_cast<const __half2*>(&wv.x), v2, acc2[0]);
            acc2[1] = __hfma2(*reinterpret_cast<const __half2*>(&wv.y), v2, acc2[1]);
            acc2[2] = __hfma2(*reinterpret_cast<const __half2*>(&wv.z), v2, acc2[2]);
            acc2[3] = __hfma2(*reinterpret_cast<const __half2*>(&wv.w), v2, acc2[3]);
        };
        int c = 0;
        if (c + 8 <= n_here) {
            long long r[8], any = 0;
#pragma unroll
            for (int j = 0; j < 8; ++j) { r[j] = srow[c + j]; any |= r[j]; }
            if (any >= 0) {
                __half v[8];
#pragma unroll
                for (int j = 0; j < 8; ++j) v[j] = load_v1_q4_h(p, r[j], t);
                for (; c + 16 <= n_here; c += 8) {
                    long long nr[8], nany = 0;
#pragma unroll
                    for (int j = 0; j < 8; ++j) { nr[j] = srow[c + 8 + j]; nany |= nr[j]; }
                    if (nany < 0) break;
                    __half nv[8];
#pragma unroll
                    for (int j = 0; j < 8; ++j) nv[j] = load_v1_q4_h(p, nr[j], t);
#pragma unroll
                    for (int j = 0; j < 8; ++j) fold_h2(c + j, v[j]);
#pragma unroll
                    for (int j = 0; j < 8; ++j) v[j] = nv[j];
                }
#pragma unroll
                for (int j = 0; j < 8; ++j) fold_h2(c + j, v[j]);
                c += 8;
            }
        }
        for (; c < n_here; ++c) {
            if (srow[c] < 0) continue;
            fold_h2(c, load_v1_q4_h(p, srow[c], t));
        }
#pragma unroll
        for (int i = 0; i < 4; ++i) {
            const float2 af = __half22float2(acc2[i]);
            part_acc[((size_t) slot * G + 2 * i + 0) * HD + t] = af.x;
            part_acc[((size_t) slot * G + 2 * i + 1) * HD + t] = af.y;
        }
    }
}

// Single-pass online-softmax packed-FP16 Q4_0 prompt attention kernel (1 block per (query, kv_head)).
template <bool FUSE_EPILOGUE, bool KV_ROT>
__global__ void __launch_bounds__(THREADS, 2) qsa_prompt_attn_q4_f16_kernel(
    const float* __restrict__ q, QsaAttnPools p, const int32_t* __restrict__ ids, const int32_t* __restrict__ steps,
    int n_kv_heads, int page_size, float scale, float* __restrict__ attn, int cap,
    const float* __restrict__ q_full = nullptr, uint16_t* __restrict__ out16 = nullptr, int64_t ld16 = 0) {
    if constexpr (G == 8 && HD == 256) {
        const int qi = (int) blockIdx.x;
        const int kvh = (int) blockIdx.y;
        const int t = (int) threadIdx.x;
        const int lane = t & 31, warp = t >> 5;
        const int n_head = n_kv_heads * G;

        const float* qm = q + (size_t) qi * (size_t) n_head * HD + (size_t) (kvh * G) * HD;
        const int32_t* idsm = ids + (size_t) qi * (size_t) cap;
        const int n_ids = __ldg(steps + (size_t) qi * kStepCount + kStepWidth);

        __shared__ __align__(16) __half2 sq2[G][HD / 2];
        __shared__ float sp[G][CHUNK];
        __shared__ __align__(16) __half spt_h[CHUNK][G];
        __shared__ long long srow[CHUNK];
        __shared__ float s_m[G];
        __shared__ float s_l[G];
        __shared__ float s_alpha[G];

        const float2* q2_src = reinterpret_cast<const float2*>(qm);
        for (int i = t; i < G * (HD / 2); i += THREADS) {
            sq2[i / (HD / 2)][i % (HD / 2)] = __float22half2_rn(q2_src[i]);
        }
        if (t < G) {
            s_m[t] = -FLT_MAX;
            s_l[t] = 0.0f;
            s_alpha[t] = 0.0f;
        }
        float acc[G];
#pragma unroll
        for (int h = 0; h < G; ++h) acc[h] = 0.0f;

        const int hd = head_of_lane(lane);
        const __half2 zero2 = __float2half2_rn(0.0f);

        for (int c0 = 0; c0 < n_ids; c0 += CHUNK) {
            const int n_here = min(CHUNK, n_ids - c0);
            if (t < CHUNK) {
                long long r = -1;
                if (t < n_here) {
                    const int cell = idsm[c0 + t];
                    const long long page = (long long) p.page_table[cell / page_size];
                    if (page >= 0) r = (page * n_kv_heads + kvh) * page_size + (cell % page_size);
                }
                srow[t] = r;
            }
            __syncthreads();

            constexpr int NC = 4;
            for (int grp = 0; grp < 2; ++grp) {
                int cc[NC];
                bool all_ok = true;
#pragma unroll
                for (int j = 0; j < NC; ++j) {
                    cc[j] = warp + WARPS * (grp * NC + j);
                    all_ok = all_ok && cc[j] < n_here && srow[cc[j]] >= 0;
                }
                if (all_ok) {
                    __half2 kh[NC][4];
                    float dk[NC];
#pragma unroll
                    for (int j = 0; j < NC; ++j) {
                        load8_q4_h2(p, srow[cc[j]], lane * 8, kh[j], dk[j]);
                        dk[j] *= scale;
                    }
                    float pp[NC][G];
#pragma unroll
                    for (int h = 0; h < G; ++h) {
                        const uint4 qv = *reinterpret_cast<const uint4*>(&sq2[h][lane * 4]);
                        const __half2 q0 = *reinterpret_cast<const __half2*>(&qv.x);
                        const __half2 q1 = *reinterpret_cast<const __half2*>(&qv.y);
                        const __half2 q2 = *reinterpret_cast<const __half2*>(&qv.z);
                        const __half2 q3 = *reinterpret_cast<const __half2*>(&qv.w);
#pragma unroll
                        for (int j = 0; j < NC; ++j) {
                            __half2 s2 = __hmul2(kh[j][0], q0);
                            s2 = __hfma2(kh[j][1], q1, s2);
                            s2 = __hfma2(kh[j][2], q2, s2);
                            s2 = __hfma2(kh[j][3], q3, s2);
                            pp[j][h] = __half2float(__hadd(__low2half(s2), __high2half(s2))) * dk[j];
                        }
                    }
#pragma unroll
                    for (int j = 0; j < NC; ++j) {
                        const float sj = reduce_pre75<true>(pp[j], lane);
                        if ((lane & 1) == 0 && hd < G) sp[hd][cc[j]] = sj;
                    }
                } else {
                    for (int k = 0; k < NC; ++k) {
                        const int c = cc[k];
                        if (c >= n_here || srow[c] < 0) {
                            if (lane < G) sp[lane][c] = -FLT_MAX;
                            continue;
                        }
                        __half2 kh[4];
                        float dk;
                        load8_q4_h2(p, srow[c], lane * 8, kh, dk);
                        dk *= scale;
                        float part[G];
#pragma unroll
                        for (int h = 0; h < G; ++h) {
                            const uint4 qv = *reinterpret_cast<const uint4*>(&sq2[h][lane * 4]);
                            const __half2 q0 = *reinterpret_cast<const __half2*>(&qv.x);
                            const __half2 q1 = *reinterpret_cast<const __half2*>(&qv.y);
                            const __half2 q2 = *reinterpret_cast<const __half2*>(&qv.z);
                            const __half2 q3 = *reinterpret_cast<const __half2*>(&qv.w);
                            __half2 s2 = __hmul2(kh[0], q0);
                            s2 = __hfma2(kh[1], q1, s2);
                            s2 = __hfma2(kh[2], q2, s2);
                            s2 = __hfma2(kh[3], q3, s2);
                            part[h] = __half2float(__hadd(__low2half(s2), __high2half(s2))) * dk;
                        }
                        const float s = reduce_pre75<true>(part, lane);
                        if ((lane & 1) == 0 && hd < G) sp[hd][c] = s;
                    }
                }
            }
            __syncthreads();

            for (int h = warp; h < G; h += WARPS) {
                const float a = sp[h][lane], b = sp[h][lane + 32];
                const float m_c = warp_max_x<true>(fmaxf(a, b));
                const float m_old = s_m[h];
                const float m_new = fmaxf(m_old, m_c);
                const float alpha = (m_old == -FLT_MAX) ? 0.0f : __expf(m_old - m_new);
                const float ea = (lane < n_here && srow[lane] >= 0) ? __expf(a - m_new) : 0.0f;
                const float eb = (lane + 32 < n_here && srow[lane + 32] >= 0) ? __expf(b - m_new) : 0.0f;
                spt_h[lane][h] = __float2half(ea);
                spt_h[lane + 32][h] = __float2half(eb);
                const float l_c = warp_sum_x<true>(ea + eb);
                if (lane == 0) {
                    s_m[h] = m_new;
                    s_l[h] = s_l[h] * alpha + l_c;
                    s_alpha[h] = alpha;
                }
            }
            __syncthreads();

            __half2 c_acc2[4];
            c_acc2[0] = zero2; c_acc2[1] = zero2; c_acc2[2] = zero2; c_acc2[3] = zero2;
            auto fold_h2 = [&](int c, __half vh) {
                const uint4 wv = *reinterpret_cast<const uint4*>(&spt_h[c][0]);
                const __half2 v2 = __half2half2(vh);
                c_acc2[0] = __hfma2(*reinterpret_cast<const __half2*>(&wv.x), v2, c_acc2[0]);
                c_acc2[1] = __hfma2(*reinterpret_cast<const __half2*>(&wv.y), v2, c_acc2[1]);
                c_acc2[2] = __hfma2(*reinterpret_cast<const __half2*>(&wv.z), v2, c_acc2[2]);
                c_acc2[3] = __hfma2(*reinterpret_cast<const __half2*>(&wv.w), v2, c_acc2[3]);
            };
            int c = 0;
            if (c + 8 <= n_here) {
                long long r[8], any = 0;
#pragma unroll
                for (int j = 0; j < 8; ++j) { r[j] = srow[c + j]; any |= r[j]; }
                if (any >= 0) {
                    __half v[8];
#pragma unroll
                    for (int j = 0; j < 8; ++j) v[j] = load_v1_q4_h(p, r[j], t);
                    for (; c + 16 <= n_here; c += 8) {
                        long long nr[8], nany = 0;
#pragma unroll
                        for (int j = 0; j < 8; ++j) { nr[j] = srow[c + 8 + j]; nany |= nr[j]; }
                        if (nany < 0) break;
                        __half nv[8];
#pragma unroll
                        for (int j = 0; j < 8; ++j) nv[j] = load_v1_q4_h(p, nr[j], t);
#pragma unroll
                        for (int j = 0; j < 8; ++j) fold_h2(c + j, v[j]);
#pragma unroll
                        for (int j = 0; j < 8; ++j) v[j] = nv[j];
                    }
#pragma unroll
                    for (int j = 0; j < 8; ++j) fold_h2(c + j, v[j]);
                    c += 8;
                }
            }
            for (; c < n_here; ++c) {
                if (srow[c] < 0) continue;
                fold_h2(c, load_v1_q4_h(p, srow[c], t));
            }
#pragma unroll
            for (int i = 0; i < 4; ++i) {
                const float2 af = __half22float2(c_acc2[i]);
                acc[2 * i + 0] = fmaf(acc[2 * i + 0], s_alpha[2 * i + 0], af.x);
                acc[2 * i + 1] = fmaf(acc[2 * i + 1], s_alpha[2 * i + 1], af.y);
            }
            __syncthreads();
        }

        if constexpr (FUSE_EPILOGUE) {
            float* const s_out = reinterpret_cast<float*>(&sq2[0][0]);
            const int64_t out_stride = ld16 > 0 ? ld16 : (int64_t) n_head * HD;
            for (int hb = 0; hb < G; hb += 4) {
#pragma unroll
                for (int hi = 0; hi < 4; ++hi) {
                    const int h = hb + hi;
                    const float inv_l = s_l[h] > 0.0f ? (1.0f / s_l[h]) : 0.0f;
                    const float sc = KV_ROT ? (inv_l * 0.0625f) : inv_l;
                    s_out[hi * HD + t] = acc[h] * sc;
                }
                __syncthreads();
                if (warp < 4) {
                    const int h = hb + warp;
                    const int gh = kvh * G + h;
                    float reg[8];
#pragma unroll
                    for (int j = 0; j < 8; ++j) reg[j] = s_out[warp * HD + j * 32 + lane];
                    if constexpr (KV_ROT) {
#pragma unroll
                        for (int step = 1; step < 32; step <<= 1) {
#pragma unroll
                            for (int j = 0; j < 8; ++j) {
                                const float val = reg[j];
                                const float val2 = __shfl_xor_sync(0xffffffffu, val, step, 32);
                                reg[j] = (lane & step) == 0 ? (val + val2) : (val2 - val);
                            }
                        }
#pragma unroll
                        for (int step = 1; step < 8; step <<= 1) {
#pragma unroll
                            for (int j = 0; j < 8; j += 2 * step) {
#pragma unroll
                                for (int k = 0; k < step; ++k) {
                                    const float x = reg[j + k];
                                    const float y = reg[j + k + step];
                                    reg[j + k] = x + y;
                                    reg[j + k + step] = x - y;
                                }
                            }
                        }
                    }
                    const float* qf_row = q_full + ((size_t) qi * (size_t) n_head + (size_t) gh) * (2 * HD) + HD;
                    uint16_t* dst_row = out16 + (size_t) qi * (size_t) out_stride + (size_t) gh * HD;
#pragma unroll
                    for (int j = 0; j < 8; ++j) {
                        const int d = j * 32 + lane;
                        const float gate = qf_row[d];
                        const float gated_v = reg[j] * (1.0f / (1.0f + expf(-gate)));
                        dst_row[d] = __half_as_ushort(__float2half(gated_v));
                    }
                }
                __syncthreads();
            }
        } else {
            float* outm = attn + (size_t) qi * (size_t) n_head * HD + (size_t) (kvh * G) * HD;
#pragma unroll
            for (int h = 0; h < G; ++h) {
                const float inv_l = s_l[h] > 0.0f ? (1.0f / s_l[h]) : 0.0f;
                outm[(size_t) h * HD + t] = acc[h] * inv_l;
            }
        }
    }
}
#endif

// Multi-slot batched form of attn_chunk_kernel_pre75: query blockIdx.z attends over ps.p[blockIdx.z]
// with the exact pre75 arithmetic and accumulation order (bitwise identical to per-query attn_chunk_kernel_pre75).
template <int KV_MODE, int NC_ = 2, bool DPP_ = false>
__global__ void __launch_bounds__(THREADS) attn_chunk_slots_pre75_kernel(
    const float* __restrict__ q, QsaAttnSlotPools ps, const int32_t* __restrict__ ids,
    const int32_t* __restrict__ step, int n_kv_heads, int page_size, float scale, float* __restrict__ part_acc,
    float* __restrict__ part_m, float* __restrict__ part_l, int n_chunks, int cap, long long scratch_stride) {
    attn_chunk_pre75_body<KV_MODE, NC_, DPP_>(q, ps.p[blockIdx.z], ids, step, n_kv_heads, page_size, scale, part_acc,
                                              part_m, part_l, n_chunks, cap, scratch_stride);
}

// Per-row batched form of attn_chunk_kernel_pre75 (STRATA_BATCH_ATTN_ROWS=1 with STRATA_ATTN_DAILY=1).
template <int KV_MODE, int NC_ = 2, bool DPP_ = false>
__global__ void __launch_bounds__(THREADS) attn_chunk_rows_pre75_kernel(
    const float* __restrict__ q, QsaAttnPoolsRows rows, const int32_t* __restrict__ ids,
    const int32_t* __restrict__ step, int n_kv_heads, int page_size, float scale, float* __restrict__ part_acc,
    float* __restrict__ part_m, float* __restrict__ part_l, int n_chunks, int cap, long long scratch_stride) {
    attn_chunk_pre75_body<KV_MODE, NC_, DPP_>(q, rows.p[blockIdx.z], ids, step, n_kv_heads, page_size, scale, part_acc,
                                              part_m, part_l, n_chunks, cap, scratch_stride);
}
#endif  // STRATA_ATTN_PRE75_BUILT

__global__ void __launch_bounds__(HD) attn_merge_kernel(const float* __restrict__ part_acc,
                                                        const float* __restrict__ part_m,
                                                        const float* __restrict__ part_l, int n_chunks,
                                                        float* __restrict__ attn, long long scratch_stride = 0) {
    part_acc += (size_t) blockIdx.y * (size_t) scratch_stride;
    part_m += (size_t) blockIdx.y * (size_t) scratch_stride;
    part_l += (size_t) blockIdx.y * (size_t) scratch_stride;
    attn += (size_t) blockIdx.y * (size_t) gridDim.x * HD;
    const int h = blockIdx.x;                 // global query head
    const int kvh = h / G, hl = h % G;
    const int d = threadIdx.x;
    float M = -FLT_MAX;
    for (int c = 0; c < n_chunks; ++c) M = fmaxf(M, part_m[(kvh * n_chunks + c) * G + hl]);
    float L = 0.0f, acc = 0.0f;
    for (int c = 0; c < n_chunks; ++c) {
        const int slot = kvh * n_chunks + c;
        const float m = part_m[slot * G + hl];
        if (m == -FLT_MAX) continue;
        const float w = __expf(m - M);
        L = fmaf(part_l[slot * G + hl], w, L);
        acc = fmaf(part_acc[((size_t) slot * G + hl) * HD + d], w, acc);
    }
    attn[(size_t) h * HD + d] = L > 0.0f ? acc / L : 0.0f;
}

// attn_merge_kernel's arithmetic in the same chunk order, with two changes that leave every output bit as it was
// (the Daily's 3effa9d5, from Hardin22; qsa_merge_daily_parity compares the two kernels on the same partials, all four
// KV formats):
//
// (1) Bounded by the width.  The chunk kernel writes m = -FLT_MAX, l = 0 for every chunk with c0 >= step[kStepWidth]
//     (its `n_here <= 0` exit) and the merge skips exactly those, so it can stop at n_act = ceil(width / CHUNK):
//     fmaxf with -FLT_MAX never changes M, and a skipped chunk never touches L or acc.  The drafter's merge walks its
//     whole capacity (--mtp-window 32768: 512 chunks) at every context, where a short context fills one or two.
// (2) Loads batched.  attn_merge_kernel loads part_l / part_acc behind its `m == -FLT_MAX` branch, so the compiler
//     issues each chunk's l and acc loads inside that chunk's branch: a few dependent L2 round trips per chunk.  Here
//     the m, l and acc of U chunks are loaded first, guarded only by the chunk index, then consumed in chunk order.
//     The skip is a select on the loaded m instead of a branch, so the loads cannot move back behind it.  The values
//     selected are the very fmaf's attn_merge_kernel computes (same operands, same order), and a skipped chunk leaves
//     L and acc as they were, as its `continue` does.
constexpr int kMergeU = 16;

template <int U, bool TAIL>
__device__ __forceinline__ void merge_max_block(const float* __restrict__ pm, int c0, int n_act, float& M) {
    float mm[U];
#pragma unroll
    for (int u = 0; u < U; ++u) mm[u] = (!TAIL || c0 + u < n_act) ? pm[(size_t) (c0 + u) * G] : -FLT_MAX;
#pragma unroll
    for (int u = 0; u < U; ++u)
        if (!TAIL || c0 + u < n_act) M = fmaxf(M, mm[u]);
}

template <int U, bool TAIL>
__device__ __forceinline__ void merge_sum_block(const float* __restrict__ pm, const float* __restrict__ pl,
                                                const float* __restrict__ pa, int c0, int n_act, float M, float& L,
                                                float& acc) {
    float mm[U], ll[U], aa[U];
#pragma unroll
    for (int u = 0; u < U; ++u) {
        const bool in = !TAIL || c0 + u < n_act;
        mm[u] = in ? pm[(size_t) (c0 + u) * G] : -FLT_MAX;
        ll[u] = in ? pl[(size_t) (c0 + u) * G] : 0.0f;
        aa[u] = in ? pa[(size_t) (c0 + u) * G * HD] : 0.0f;
    }
#pragma unroll
    for (int u = 0; u < U; ++u) {
        const float w = __expf(mm[u] - M);
        const float L_next = fmaf(ll[u], w, L);
        const float acc_next = fmaf(aa[u], w, acc);
        const bool live = !(mm[u] == -FLT_MAX);   // attn_merge_kernel: `if (m == -FLT_MAX) continue;`
        L = live ? L_next : L;
        acc = live ? acc_next : acc;
    }
}

template <int U>
__global__ void __launch_bounds__(HD) attn_merge_v2_kernel(const float* __restrict__ part_acc,
                                                           const float* __restrict__ part_m,
                                                           const float* __restrict__ part_l, int n_chunks,
                                                           const int32_t* __restrict__ steps,
                                                           float* __restrict__ attn, long long scratch_stride = 0) {
    part_acc += (size_t) blockIdx.y * (size_t) scratch_stride;
    part_m += (size_t) blockIdx.y * (size_t) scratch_stride;
    part_l += (size_t) blockIdx.y * (size_t) scratch_stride;
    attn += (size_t) blockIdx.y * (size_t) gridDim.x * HD;
    // the step record the chunk kernel read for this query (attn_chunk_kernel: step + blockIdx.z * kStepCount)
    const int width = __ldg(steps + (size_t) blockIdx.y * kStepCount + kStepWidth);
    const int n_act = width > 0 ? min(n_chunks, (width - 1) / CHUNK + 1) : 0;
    const int h = blockIdx.x;                 // global query head
    const int kvh = h / G, hl = h % G;
    const int d = threadIdx.x;
    // chunk c of this head: part_m / part_l [(kvh * n_chunks + c) * G + hl], part_acc [that * HD + d]
    const size_t base = (size_t) kvh * (size_t) n_chunks * G + (size_t) hl;
    const float* pm = part_m + base;
    const float* pl = part_l + base;
    const float* pa = part_acc + base * HD + (size_t) d;
    const int n_full = n_act - n_act % U;
    float M = -FLT_MAX;
    for (int c0 = 0; c0 < n_full; c0 += U) merge_max_block<U, false>(pm, c0, n_act, M);
    if (n_full < n_act) merge_max_block<U, true>(pm, n_full, n_act, M);
    float L = 0.0f, acc = 0.0f;
    for (int c0 = 0; c0 < n_full; c0 += U) merge_sum_block<U, false>(pm, pl, pa, c0, n_act, M, L, acc);
    if (n_full < n_act) merge_sum_block<U, true>(pm, pl, pa, n_full, n_act, M, L, acc);
    attn[(size_t) h * HD + d] = L > 0.0f ? acc / L : 0.0f;
}

#if defined(STRATA_BUILD_GFX906)
// The compat backend can target other architectures. Check the calling thread's current device,
// caching only its last ordinal so a layer split or another thread cannot reuse the wrong answer.
bool query_swizzle_gfx906_device() {
    static thread_local int cached_device = -1;
    static thread_local bool cached_supported = false;
    int device = -1;
    if (hipGetDevice(&device) != hipSuccess || device < 0) {
        cached_device = -1;
        cached_supported = false;
        (void) hipGetLastError();
        return false;
    }
    if (device != cached_device) {
        cached_device = -1;
        cached_supported = false;
        hipDeviceProp_t prop{};
        if (hipGetDeviceProperties(&prop, device) != hipSuccess) {
            (void) hipGetLastError();
            return false;
        }
        cached_supported = gfx_arch_is(prop.gcnArchName, "gfx906") && prop.warpSize == 64;
        cached_device = device;
    }
    return cached_supported;
}
#endif

// Fork (lab/upsync): STRATA_ATTN_DAILY=1 runs the Daily's (be4cf1c) decode attention on every CUDA card: the chunk
// pass on PR #540's kernel (attn_chunk_kernel_pre75<M, 2, false>, the Daily's attn_chunk_kernel), bit for bit the
// default kernel's partials.  CUDA only; unset or anything but "1" keeps upstream 0.1.42's kernels.
// STRATA_ATTN_PRE75=0 still turns the chunk kernel off (A/B).
// 147-verify: unset, it is on for a compute capability 12.0 card (sm120_series.hpp; RTX PRO 5000, a 4-token verify round
// -2.6%, bitwise); STRATA_ATTN_DAILY=0 (anything but "1") keeps upstream's kernels there too.
[[maybe_unused]] bool daily_attn() {
#if defined(STRATA_COMPILER_HIP)
    return false;
#else
    static const int env = [] {
        const char* v = std::getenv("STRATA_ATTN_DAILY");
        if (v == nullptr) return -1;
        return v[0] == '1' && v[1] == '\0' ? 1 : 0;
    }();
    if (env >= 0) return env != 0;
    static int per_dev[64];   // 0 unknown, 1 no, 2 yes
    int dev = 0;
    if (cudaGetDevice(&dev) != cudaSuccess || dev < 0 || dev >= 64) { cudaGetLastError(); return false; }
    if (!per_dev[dev]) {
        int maj = 0, mnr = 0;
        const bool ok = cudaDeviceGetAttribute(&maj, cudaDevAttrComputeCapabilityMajor, dev) == cudaSuccess &&
                        cudaDeviceGetAttribute(&mnr, cudaDevAttrComputeCapabilityMinor, dev) == cudaSuccess;
        if (!ok) cudaGetLastError();
        per_dev[dev] = ok && strata::sm12x_default(maj, mnr, strata::kGb10AttnDaily) ? 2 : 1;
    }
    return per_dev[dev] == 2;
#endif
}

#if defined(STRATA_ATTN_PRE75_BUILT)
// CUDA: the current device is below sm_75 (experimental build) or STRATA_ATTN_DAILY=1 (any card); HIP: it is gfx103x
// (per device: a layer split can mix cards).
// STRATA_ATTN_PRE75=0 turns PR #540's kernel off (A/B); on HIP =1 also runs it on another wave32 card.
bool pre75_attn() {
    static const int env = [] {
        const char* e = std::getenv("STRATA_ATTN_PRE75");
        return e == nullptr ? -1 : e[0] == '0' ? 0 : e[0] == '1' ? 1 : -1;
    }();
    if (env == 0) return false;
#if !defined(STRATA_COMPILER_HIP) && !defined(STRATA_EXPERIMENTAL_SM60)
    return daily_attn();   // the ready-made engine: upstream's attn_chunk_kernel unless STRATA_ATTN_DAILY=1
#else
#if !defined(STRATA_COMPILER_HIP)
    if (daily_attn()) return true;
#endif
    static int cc[64] = {};
    int dev = 0;
    if (cudaGetDevice(&dev) != cudaSuccess || dev < 0 || dev >= 64) { cudaGetLastError(); return false; }
#if defined(STRATA_COMPILER_HIP)
    if (cc[dev] == 0) {   // 2: gfx103x, 1: another card
        hipDeviceProp_t prop{};
        if (hipGetDeviceProperties(&prop, dev) != hipSuccess) { (void) hipGetLastError(); return false; }
        cc[dev] = std::strncmp(prop.gcnArchName, "gfx103", 6) == 0 ? 2 : 1;
    }
    return env == 1 || cc[dev] == 2;
#else
    if (cc[dev] == 0) {
        int major = 0, minor = 0;
        if (cudaDeviceGetAttribute(&major, cudaDevAttrComputeCapabilityMajor, dev) != cudaSuccess ||
            cudaDeviceGetAttribute(&minor, cudaDevAttrComputeCapabilityMinor, dev) != cudaSuccess) {
            cudaGetLastError();
            return false;
        }
        cc[dev] = 10 * major + minor;
    }
    return cc[dev] < 75;
#endif
#endif  // ready-made CUDA engine
}
// `PRE` picks PR #540's kernel; the environment's choice is STRATA_ATTN_CHUNK.
#if defined(STRATA_COMPILER_HIP)
#define STRATA_ATTN_CHUNK_SEL(M, PRE) ((PRE) ? attn_chunk_kernel_pre75<M, 8, true> : attn_chunk_kernel<M>)
#else
#define STRATA_ATTN_CHUNK_SEL(M, PRE) ((PRE) ? attn_chunk_kernel_pre75<M> : attn_chunk_kernel<M>)
#endif
#define STRATA_ATTN_CHUNK(M) STRATA_ATTN_CHUNK_SEL(M, pre75_attn())
#else
#define STRATA_ATTN_CHUNK_SEL(M, PRE) attn_chunk_kernel<M>
#define STRATA_ATTN_CHUNK(M) attn_chunk_kernel<M>
#endif

#if defined(STRATA_ATTN_PRE75_BUILT)
// Opt-in (default OFF): unlock batched multi-slot / multi-row pre75 attention when STRATA_ATTN_DAILY=1 / pre75_attn()
// is active. Explicit STRATA_ATTN_PRE75_SLOTS=0/1 wins; otherwise follows STRATA_BATCH_QSA_STREAM_OPT.
bool pre75_slots_on() {
    static const bool on = [] {
        const char* v = std::getenv("STRATA_ATTN_PRE75_SLOTS");
        if (v != nullptr) return std::atoi(v) != 0;
        const char* b = std::getenv("STRATA_BATCH_QSA_STREAM_OPT");
        return b != nullptr && std::atoi(b) != 0;
    }();
    return on;
}
#endif

// S25: STRATA_ATTN_LANECELL=1 - the score phase one cell per thread (bit-identical scores, no shuffle reductions)
bool lane_cell_attn() {
    static const bool on = [] { const char* v = std::getenv("STRATA_ATTN_LANECELL"); return v && v[0] == '1'; }();
    return on;
}

// 0 fp16, 1 int8, 2 q4_0, 3 int8 K with q4_0 V
int attn_kv_mode(const QsaAttnPools& p) {
    return p.k_q4 != nullptr ? 2 : (p.k_q != nullptr && p.v_q4 != nullptr ? 3 : (p.k_q != nullptr ? 1 : 0));
}

// STRATA_ATTN_MERGE_V2: 1 merges with attn_merge_v2_kernel, 0 with attn_merge_kernel.  Unset it follows
// STRATA_ATTN_DAILY (the Daily had it on by default on NVIDIA), so upstream's merger stays the default.
int attn_merge_v2() {
    static const int env = [] {
        const char* v = std::getenv("STRATA_ATTN_MERGE_V2");
        return v != nullptr && *v != '\0' ? (std::atoi(v) != 0 ? 1 : 0) : -1;
    }();
    return env >= 0 ? env : (daily_attn() ? 1 : 0);
}

// the merge of `n_q` queries' partials: v2 = 0 attn_merge_kernel, 1 attn_merge_v2_kernel (bitwise the same output)
void launch_merge(int v2, const float* part_acc, const float* part_m, const float* part_l, int n_chunks,
                  const int32_t* steps, float* attn, long long stride, unsigned n_head, unsigned n_q, cudaStream_t st) {
    if (v2)
        attn_merge_v2_kernel<kMergeU><<<dim3(n_head, n_q), HD, 0, st>>>(part_acc, part_m, part_l, n_chunks, steps,
                                                                         attn, stride);
    else
        attn_merge_kernel<<<dim3(n_head, n_q), HD, 0, st>>>(part_acc, part_m, part_l, n_chunks, attn, stride);
}

// qsa_decode_attn_batch's chunk pass: `n_q` queries' partials into `scratch` (one stride each).  `kernel` < 0 is the
// environment's choice (lane cell, gfx906 swizzle, STRATA_ATTN_DAILY / PR #540); 0 is attn_chunk_kernel and 1 PR #540's
// kernel where it is built (the parity harness: never the environment).
namespace {
// W1036: one binary, one switch per port, so the ports are measured one at a time against the SAME plain kernel.
// Any bit selects attn_chunk_kernel<M, false, false, false, OPT> (no query swizzle, no reduce12), i.e. the plain
// baseline is STRATA_GFX906_ATTN_{QUERY_SWIZZLE,REDUCE12}=0 with every OPT switch off.
int gfx906_attn_opt() {
#if defined(STRATA_BUILD_GFX906)
    static const int v = [] {
        int o = 0;
        const char* a = std::getenv("STRATA_GFX906_ATTN_DPP");
        const char* b = std::getenv("STRATA_GFX906_ATTN_DP4A");
        const char* c = std::getenv("STRATA_GFX906_ATTN_LDS_PAD");
        const char* d = std::getenv("STRATA_GFX906_ATTN_F16D");   // W1039: bit 3, fp16 query + v_dot2_f32_f16
        const char* e = std::getenv("STRATA_GFX906_ATTN_CTLREAD");  // W1039/P457: bit 4, baseline arithmetic
        const char* f = std::getenv("STRATA_GFX906_ATTN_F16Q");     // W1039/P457: bit 5, fp16 query + fp32 fma
        if (a && a[0] == '1') o |= 1;
        if (b && b[0] == '1') o |= 2;
        if (c && c[0] == '1') o |= 4;
        if (d && d[0] == '1') o |= 8;
        if (e && e[0] == '1') o |= 16;
        if (f && f[0] == '1') o |= 32;
        return o;
    }();
    // W1195: say the mask once.  Two gate runs were unreadable because the arm's OPT value was
    // inferred from env overrides on a config that already carried ATTN_* keys; a line in the log
    // ends that class of doubt.
    static const bool said = [] {
        std::fprintf(stderr, "strata attn-opt: 0x%x (dpp=%d dp4a=%d lds_pad=%d f16d=%d ctlread=%d f16q=%d)\n",
                     v, v & 1, (v >> 1) & 1, (v >> 2) & 1, (v >> 3) & 1, (v >> 4) & 1, (v >> 5) & 1);
        return true;
    }();
    (void) said;
    return v;
#else
    return 0;
#endif
}
}
#define STRATA_ATTN_OPT_STEP(M, O)                                                                       \
    attn_chunk_kernel<M, false, false, false, O><<<grid, THREADS, 0, st>>>(                               \
        q, pools, ids, step, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l,       \
        n_chunks, 0, 0)
#define STRATA_ATTN_OPT_BATCH(M, O)                                                                      \
    attn_chunk_kernel<M, false, false, false, O><<<grid, THREADS, 0, st>>>(                               \
        q, pools, ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l,      \
        n_chunks, (int) cap, stride)
#define STRATA_ATTN_OPT_DISPATCH(LAUNCH, M)                                                              \
    switch (opt) {                                                                                        \
        case 1: LAUNCH(M, 1); break;                                                                      \
        case 2: LAUNCH(M, 2); break;                                                                      \
        case 3: LAUNCH(M, 3); break;                                                                      \
        case 4: LAUNCH(M, 4); break;                                                                      \
        case 5: LAUNCH(M, 5); break;                                                                      \
        case 6: LAUNCH(M, 6); break;                                                                      \
        case 7: LAUNCH(M, 7); break;                                                                      \
        case 8: LAUNCH(M, 8); break;                                                                      \
        case 9: LAUNCH(M, 9); break;                                                                      \
        /* W1192: LDS_PAD|F16D.  The kernel takes any OPT mask; only the switch was missing this    \
           pair, so the combination silently ran nothing before the default below existed. */        \
        case 12: LAUNCH(M, 12); break;                                                                   \
        /* W1192: an OPT combination outside the cases above (e.g. LDS_PAD|F16D = 12) fell through     \
           and returned WITHOUT launching, leaving the caller's buffer untouched -- a silent wrong     \
           answer, not a slow one.  Fall back to the baseline instantiation instead. */               \
        default: LAUNCH(M, 0); break;                                                                     \
    }

// W1039: the same dispatch for the query-swizzle path -- the production recipe keeps GFX906_ATTN_QUERY_SWIZZLE on,
// so the switches above were still unreachable.  Swizzle and reduce12 stay what production uses; only OPT differs.
#define STRATA_ATTN_OPT_SWZ(M, O)                                                                         \
    attn_chunk_kernel<M, false, true, true, O><<<grid, THREADS, 0, st>>>(                                 \
        q, pools, ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l,       \
        n_chunks, (int) cap, stride)

#define STRATA_ATTN_OPT_DISPATCH_SWZ(LAUNCH, M)                                                           \
    switch (opt_sw) {                                                                                     \
        case 1: LAUNCH(M, 1); break;                                                                      \
        case 2: LAUNCH(M, 2); break;                                                                      \
        case 3: LAUNCH(M, 3); break;                                                                      \
        case 4: LAUNCH(M, 4); break;                                                                      \
        case 5: LAUNCH(M, 5); break;                                                                      \
        case 6: LAUNCH(M, 6); break;                                                                      \
        case 7: LAUNCH(M, 7); break;                                                                      \
        case 8: LAUNCH(M, 8); break;                                                                      \
        case 9: LAUNCH(M, 9); break;                                                                      \
        /* W1192: LDS_PAD|F16D.  The kernel takes any OPT mask; only the switch was missing this    \
           pair, so the combination silently ran nothing before the default below existed. */        \
        case 12: LAUNCH(M, 12); break;                                                                   \
        case 16: LAUNCH(M, 16); break;                                                                    \
        case 32: LAUNCH(M, 32); break;                                                                    \
        /* W1192: an OPT combination outside the cases above (e.g. LDS_PAD|F16D = 12) fell through     \
           and returned WITHOUT launching, leaving the caller's buffer untouched -- a silent wrong     \
           answer, not a slow one.  Fall back to the baseline instantiation instead. */               \
        default: LAUNCH(M, 0); break;                                                                     \
    }

void launch_chunks_batch(const float* q, const QsaAttnPools& pools, const int32_t* ids, const int32_t* steps,
                         int64_t cap, const QsaShapes& s, float* scratch, int64_t n_q, cudaStream_t st, int kernel) {
    const int kv_mode = pools.k_q4 != nullptr ? 2 : (pools.k_q != nullptr && pools.v_q4 != nullptr ? 3
                        : (pools.k_q != nullptr ? 1 : 0));
    const int n_chunks = (int) ((cap + CHUNK - 1) / CHUNK);
    // per query: [acc: n_chunks*n_head*HD][m: n_chunks*n_head][l: n_chunks*n_head], all offsets from one stride
    const long long stride = (long long) qsa_decode_attn_scratch_floats(cap, s);
    float* part_acc = scratch;
    float* part_m = scratch + (size_t) n_chunks * s.n_head * HD;
    float* part_l = part_m + (size_t) n_chunks * s.n_head;
    const float scale = 1.0f / sqrtf((float) HD);
    const dim3 grid((unsigned) n_chunks, (unsigned) s.n_head_kv, (unsigned) n_q);
#if defined(STRATA_ATTN_PRE75_BUILT)
    const bool pre = kernel < 0 ? pre75_attn() : kernel == 1;
#endif
    // S25: STRATA_ATTN_LANECELL=1 - the score phase one cell per thread (bit-identical scores, no shuffle reductions)
    const bool lane_cell = kernel < 0 && lane_cell_attn();
#if defined(STRATA_BUILD_GFX906)
    static const bool query_swizzle = [] {
        const char* v = std::getenv("STRATA_GFX906_ATTN_QUERY_SWIZZLE"); return v && v[0] == '1';
    }();
    // W794: the permutation is a q-side LDS bijection, independent of the KV format, so KV_MODE 3
    // (k8v4: int8 K + q4_0 V) takes it too (upstream #1661 measured it on int8 only).
    const bool use_query_swizzle = kernel < 0 && query_swizzle && !lane_cell &&
                                   (kv_mode == 1 || kv_mode == 3) && query_swizzle_gfx906_device();
    static const bool query_swizzle_trace = std::getenv("STRATA_GFX906_ATTN_QUERY_SWIZZLE_TRACE") != nullptr;
    static thread_local bool query_swizzle_said = false;
    if (query_swizzle_trace && !query_swizzle_said) {
        query_swizzle_said = true;
        std::fprintf(stderr, "strata attn-query-swizzle: active=%d nq=%lld cap=%lld kv_mode=%d lane_cell=%d\n",
                     use_query_swizzle, (long long) n_q, (long long) cap, kv_mode, lane_cell);
    }
#endif
#define STRATA_ATTN_LC(M) attn_chunk_kernel<M, true><<<grid, THREADS, 0, st>>>(q, pools, ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride)
#if defined(STRATA_BUILD_GFX906)
    // W1037: the gfx906 OPT switches (DPP / DP4A / LDS pad) were wired into qsa_decode_attn_batch_rows and
    // qsa_decode_attn_slots only.  Prefill attention calls qsa_decode_attn_batch -> launch_chunks_batch ->
    // attn_chunk_kernel<M> (the plain instantiation), so on the production path they were dead code: with all
    // four switches on, the measured `qsa attn` phase did not move (578.3 -> 577.3 ms at 2.5K).
#if defined(STRATA_BUILD_GFX906)
    if ((gfx906_attn_opt() & 48) != 0 && !use_query_swizzle) {   // P457: bits 16/32 live on the swizzle path
        static thread_local bool said = false;
        if (!said) { said = true;
            std::fprintf(stderr, "strata attn-opt: bits 16/32 need the query-swizzle path; running the baseline\n"); }
    }
#endif
    if (const int opt = gfx906_attn_opt();
        opt != 0 && (opt & 48) == 0 && !lane_cell && !use_query_swizzle && (kv_mode == 3 || kv_mode == 1)) {
        if (kv_mode == 3) STRATA_ATTN_OPT_DISPATCH(STRATA_ATTN_OPT_BATCH, 3)
        else STRATA_ATTN_OPT_DISPATCH(STRATA_ATTN_OPT_BATCH, 1)
        return;   // the caller runs the merge pass
    }
#endif
    if (lane_cell) {
        if (kv_mode == 3) STRATA_ATTN_LC(3);
        else if (kv_mode == 2) STRATA_ATTN_LC(2);
        else if (kv_mode == 1) STRATA_ATTN_LC(1);
        else STRATA_ATTN_LC(0);
    } else
#undef STRATA_ATTN_LC
#if defined(STRATA_BUILD_GFX906)
    // Opt-in INT8 batched attention: prefill, verification and MTP (including n_q=1).
    // Other pool formats and lane-cell scoring keep their paths; qsa_decode_attn_step is unchanged.
    // A k8v4 model's MTP drafter uses INT8 pools and can therefore take this path.
    if (use_query_swizzle) {
        // use_query_swizzle already requires INT8, warp scoring, and the calling
        // thread's current device to be exactly gfx906 with a 64-lane wavefront.
        static const bool reduce12 = [] {
            const char* v = std::getenv("STRATA_GFX906_ATTN_REDUCE12");
            return v && v[0] == '1' && v[1] == '\0';
        }();
        // W1186: the f16 P.V pair, opt-in and only where this tree can instantiate it (kv_mode 3, the LDS_PAD
        // OPT bits 4 or 6); the baseline is the same kernel without it, so an A/B is one env var and one restart.
        static const bool f16pv = [] {
            const char* v = std::getenv("STRATA_GFX906_ATTN_F16PV");
            return v && v[0] == '1' && v[1] == '\0';
        }();
        if (f16pv && kv_mode == 3 && (gfx906_attn_opt() == 4 || gfx906_attn_opt() == 6)) {
            static thread_local bool said = false;
            if (!said) {
                said = true;
                std::fprintf(stderr, "strata attn-f16pv: P.V on v_dot2_f32_f16 (opt %d)\n", gfx906_attn_opt());
            }
            if (gfx906_attn_opt() == 6)
                attn_chunk_kernel<3, false, true, true, 6, true><<<grid, THREADS, 0, st>>>(q, pools, ids, steps,
                    (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
            else
                attn_chunk_kernel<3, false, true, true, 4, true><<<grid, THREADS, 0, st>>>(q, pools, ids, steps,
                    (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
            return;
        }
        // W1039: this is the instantiation production actually runs (swizzle + reduce12), so the OPT switch has to
        // be applied here, not only on the plain <M> path above.
        if (const int opt_sw = gfx906_attn_opt(); opt_sw != 0) {
            if (kv_mode == 3) STRATA_ATTN_OPT_DISPATCH_SWZ(STRATA_ATTN_OPT_SWZ, 3)
            else              STRATA_ATTN_OPT_DISPATCH_SWZ(STRATA_ATTN_OPT_SWZ, 1)
            return;
        }
        if (reduce12) {
            if (kv_mode == 3)
                attn_chunk_kernel<3, false, true, true><<<grid, THREADS, 0, st>>>(q, pools, ids, steps,
                    (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
            else
            attn_chunk_kernel<1, false, true, true><<<grid, THREADS, 0, st>>>(q, pools, ids, steps,
                (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
            static const bool trace = [] {
                const char* v = std::getenv("STRATA_GFX906_ATTN_REDUCE12_TRACE");
                return v && v[0] == '1' && v[1] == '\0';
            }();
            static thread_local bool said = false;
            if (trace && !said) {
                said = true;
                std::fprintf(stderr, "strata attn-reduce12: selected=1 query_swizzle=1 kv_mode=1 nq=%lld cap=%lld\n",
                             (long long) n_q, (long long) cap);
            }
        } else {
            if (kv_mode == 3)
                attn_chunk_kernel<3, false, true><<<grid, THREADS, 0, st>>>(q, pools, ids, steps,
                    (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
            else
            attn_chunk_kernel<1, false, true><<<grid, THREADS, 0, st>>>(q, pools, ids, steps,
                (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
        }
    } else
#endif
#if !defined(STRATA_COMPILER_HIP)
    if (kernel < 0 && kv_mode == 1 && attn_v3_on())   // (the parity harness names its kernel: never the environment)
        attn_chunk_q8_v3_kernel<<<grid, THREADS, 0, st>>>(q, pools, ids, steps, (int) s.n_head_kv, (int) s.page_size,
                                                          scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
    else
#endif
#if defined(STRATA_BUILD_GFX906)
    if (const int opt = (kernel < 0 ? gfx906_attn_opt() : 0);
        opt != 0 && (opt & 48) == 0 && !lane_cell && (kv_mode == 3 || kv_mode == 1)) {
        if (kv_mode == 3) STRATA_ATTN_OPT_DISPATCH(STRATA_ATTN_OPT_BATCH, 3)
        else STRATA_ATTN_OPT_DISPATCH(STRATA_ATTN_OPT_BATCH, 1)
    } else if (kv_mode == 3)
        STRATA_ATTN_CHUNK_SEL(3, pre)<<<grid, THREADS, 0, st>>>(q, pools, ids, steps, (int) s.n_head_kv,
                                                                (int) s.page_size, scale, part_acc, part_m, part_l,
                                                                n_chunks, (int) cap, stride);
#else
#if defined(STRATA_COMPILER_HIP) && !defined(STRATA_BUILD_GFX906) && defined(STRATA_ATTN_PRE75_BUILT)
#if defined(STRATA_Q4_LITE)
    if (kernel < 0 && pre && n_q >= 2 && kv_mode == 2 && G == 8 && HD == 256 &&
        ([] {
            static const bool on = [] {
                const char* e = std::getenv("STRATA_ATTN_PRE75_F16");
                if (e != nullptr && e[0] != '\0') return e[0] != '0';
                return !strata::qwen_defaults_026();
            }();
            return on;
        }())) {
        static bool logged_dec_f16 = false;
        if (!logged_dec_f16) {
            logged_dec_f16 = true;
            std::fprintf(stderr, "strata: qsa_attn: packed-FP16 Q4_0 decode attention active "
                                 "(STRATA_ATTN_PRE75_F16=0 turns it off)\n");
        }
        const dim3 grid_sw((unsigned) n_q, (unsigned) s.n_head_kv, (unsigned) n_chunks);
        launch_pdl(attn_chunk_kernel_pre75_q4_f16<true>, grid_sw, dim3(THREADS), 0, st, q, pools, ids, steps,
                   (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
    } else
#endif
    if (kernel < 0 && pre && n_q >= 2 && kv_mode != kKvModeFp8 && kv_mode != kKvModeBf16 && strata::core::r9700_q4_active()) {
        const dim3 grid_sw((unsigned) n_q, (unsigned) s.n_head_kv, (unsigned) n_chunks);
        if (kv_mode == 3)
            launch_pdl(attn_chunk_kernel_pre75<3, 8, true, true>, grid_sw, dim3(THREADS), 0, st, q, pools, ids, steps,
                       (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
        else if (kv_mode == 2)
            launch_pdl(attn_chunk_kernel_pre75<2, 8, true, true>, grid_sw, dim3(THREADS), 0, st, q, pools, ids, steps,
                       (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
        else if (kv_mode == 1)
            launch_pdl(attn_chunk_kernel_pre75<1, 8, true, true>, grid_sw, dim3(THREADS), 0, st, q, pools, ids, steps,
                       (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
        else
            launch_pdl(attn_chunk_kernel_pre75<0, 8, true, true>, grid_sw, dim3(THREADS), 0, st, q, pools, ids, steps,
                       (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
    } else
#endif
#if defined(STRATA_ATTN_PRE75_BUILT) && !defined(STRATA_COMPILER_HIP)
    // STRATA_ATTN_PF (INT8 pools on pre75 kernel): more K cells per score step (NC=8) and V loads in flight (VC=16)
    if (kv_mode == 1 && ((kernel < 0 && pre && attn_pf_on()) || kernel == 2)) {
        attn_chunk_kernel_pre75<1, 8, false, false, 16><<<grid, THREADS, 0, st>>>(q, pools, ids, steps, (int) s.n_head_kv,
            (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
    } else
#endif
#if defined(STRATA_ATTN_PRE75_BUILT)
    if (kernel < 0 && pre && attn_pre75_pipe_mode() != 0) {
        const int pm = attn_pre75_pipe_mode();
        launch_pre75_pipe_batch(kv_mode, qsa_pools_fp8(pools), attn_pre75_pipe_use_lookahead(pm),
                                attn_pre75_pipe_skip_dead_writes(pm, attn_merge_v2() != 0) ? 1 : 0, grid, st, q, pools,
                                ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l,
                                n_chunks, (int) cap, stride);
    } else
#endif
    if (kv_mode == 3)
        launch_pdl(STRATA_ATTN_CHUNK_SEL(3, pre), grid, dim3(THREADS), 0, st, q, pools, ids, steps, (int) s.n_head_kv,
                   (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride);
#endif
    else if (kv_mode == 2)
        STRATA_ATTN_CHUNK_SEL(2, pre)<<<grid, THREADS, 0, st>>>(q, pools, ids, steps, (int) s.n_head_kv,
                                                                (int) s.page_size, scale, part_acc, part_m, part_l,
                                                                n_chunks, (int) cap, stride);
    else if (kv_mode == 1)
        STRATA_ATTN_CHUNK_SEL(1, pre)<<<grid, THREADS, 0, st>>>(q, pools, ids, steps, (int) s.n_head_kv,
                                                                (int) s.page_size, scale, part_acc, part_m, part_l,
                                                                n_chunks, (int) cap, stride);
    else
        STRATA_ATTN_CHUNK_SEL(0, pre)<<<grid, THREADS, 0, st>>>(q, pools, ids, steps, (int) s.n_head_kv,
                                                                (int) s.page_size, scale, part_acc, part_m, part_l,
                                                                n_chunks, (int) cap, stride);
}

// qsa_decode_attn_batch's merge pass over the partials launch_chunks_batch wrote; `v2` names the merge kernel
void launch_merge_batch(const int32_t* steps, int64_t cap, const QsaShapes& s, const float* scratch, float* attn,
                        int64_t n_q, int v2, cudaStream_t st) {
    const int n_chunks = (int) ((cap + CHUNK - 1) / CHUNK);
    const long long stride = (long long) qsa_decode_attn_scratch_floats(cap, s);
    const float* part_acc = scratch;
    const float* part_m = scratch + (size_t) n_chunks * s.n_head * HD;
    const float* part_l = part_m + (size_t) n_chunks * s.n_head;
    launch_merge(v2, part_acc, part_m, part_l, n_chunks, steps, attn, stride, (unsigned) s.n_head, (unsigned) n_q, st);
}

}  // namespace

#if defined(STRATA_Q4_LITE)
bool qsa_prompt_attn_q4_f16_batch(const float* q, const QsaAttnPools& pools, const int32_t* ids, const int32_t* steps,
                                  int64_t cap, const QsaShapes& s, float* attn, int64_t n_q, void* stream,
                                  const float* q_full, uint16_t* out16, int64_t ld16, bool kv_rot) {
#if defined(STRATA_COMPILER_HIP) && !defined(STRATA_BUILD_GFX906)
    static const bool on = [] {
        const char* e = std::getenv("STRATA_ATTN_PRE75_F16");
        if (e != nullptr && e[0] != '\0') return e[0] != '0';
        return !strata::qwen_defaults_026();
    }();
    if (!on || n_q < 64 || n_q > 65535 || s.head_dim != HD || s.n_head != (int64_t) G * s.n_head_kv || G != 8 || HD != 256)
        return false;
    if (pools.k_q4 == nullptr || pools.v_q4 == nullptr || pools.page_table == nullptr) return false;
    static bool logged_pf_f16 = false;
    if (!logged_pf_f16) {
        logged_pf_f16 = true;
        std::fprintf(stderr, "strata: qsa_attn: packed-FP16 Q4_0 prompt attention active "
                             "(fused_gate=%d kv_rot=%d; STRATA_ATTN_PRE75_F16=0 turns it off)\n",
                     (q_full != nullptr && out16 != nullptr) ? 1 : 0, kv_rot ? 1 : 0);
    }
    const float scale = 1.0f / std::sqrt((float) s.head_dim);
    const dim3 grid((unsigned) n_q, (unsigned) s.n_head_kv);
    if (q_full != nullptr && out16 != nullptr) {
        if (kv_rot)
            qsa_prompt_attn_q4_f16_kernel<true, true><<<grid, THREADS, 0, (cudaStream_t) stream>>>(
                q, pools, ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, attn, (int) cap, q_full, out16, ld16);
        else
            qsa_prompt_attn_q4_f16_kernel<true, false><<<grid, THREADS, 0, (cudaStream_t) stream>>>(
                q, pools, ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, attn, (int) cap, q_full, out16, ld16);
    } else {
        qsa_prompt_attn_q4_f16_kernel<false, false><<<grid, THREADS, 0, (cudaStream_t) stream>>>(
            q, pools, ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, attn, (int) cap);
    }
    const cudaError_t e = cudaGetLastError();
    if (e != cudaSuccess) {
        std::fprintf(stderr, "qsa_prompt_attn_q4_f16_batch: %s\n", cudaGetErrorString(e));
        return false;
    }
    return true;
#else
    (void) q; (void) pools; (void) ids; (void) steps; (void) cap; (void) s; (void) attn; (void) n_q; (void) stream;
    (void) q_full; (void) out16; (void) ld16; (void) kv_rot;
    return false;
#endif
}
#endif

void qsa_decode_attn_batch(const float* q, const QsaAttnPools& pools, const int32_t* ids, const int32_t* steps,
                           int64_t cap, const QsaShapes& s, float* scratch, float* attn, int64_t n_q, void* stream) {
    if (n_q <= 0) return;
    if (s.head_dim != HD || s.n_head != (int64_t) G * s.n_head_kv || cap <= 0 || !scratch || !ids || !steps ||
        !pools.page_table || n_q > 65535) {
        std::fprintf(stderr, "qsa_decode_attn_batch: unsupported geometry or missing buffers\n");
        std::exit(1);
    }
    cudaStream_t st = (cudaStream_t) stream;
    launch_chunks_batch(q, pools, ids, steps, cap, s, scratch, n_q, st, -1);
    launch_merge_batch(steps, cap, s, scratch, attn, n_q, attn_merge_v2(), st);
    const cudaError_t e = cudaGetLastError();
    if (e != cudaSuccess) {
        std::fprintf(stderr, "qsa_decode_attn_batch: %s\n", cudaGetErrorString(e));
        std::exit(1);
    }
}

bool qsa_decode_attn_slots(const float* q, const QsaAttnSlotPools& pools, const int32_t* ids, const int32_t* steps,
                           int64_t cap, const QsaShapes& s, float* scratch, float* attn, int64_t n_q, void* stream) {
#if defined(STRATA_CUDA_BELOW_SM70)
    // P1528: below Volta a kernel takes at most 4096 B of parameters (CUDA 12.1 raises that to 32764 B on Volta and
    // newer only), and both slots kernels below take QsaAttnSlotPools by value: 64 x sizeof(QsaAttnPools) = 4684 B.
    // nvcc builds one image per architecture in the list, so a single sub-Volta arch caps the kernel for the whole
    // build.  The alternatives are a 4.7 KB copy to __constant__ or to a device buffer per step - the first is
    // undefined when two streams launch with different pools, the second adds a copy to a path whose point is one
    // launch instead of n.  So this build answers what the header already promises, "unsupported combinations return
    // false for caller fallback", and the caller runs the per-query kernel.  The two slots kernels are templates
    // instantiated only in this function, so they get no image here and cannot overflow.
    (void) q; (void) pools; (void) ids; (void) steps; (void) cap; (void) s; (void) scratch; (void) attn;
    (void) n_q; (void) stream;
    return false;
#else
    if (n_q <= 0) return true;
    if (n_q > kQsaAttnMaxSlots) return false;
    if (s.head_dim != HD || s.n_head != (int64_t) G * s.n_head_kv || cap <= 0 || !scratch || !ids || !steps) {
        std::fprintf(stderr, "qsa_decode_attn_slots: unsupported geometry or missing buffers\n");
        std::exit(1);
    }
    const int kv_mode = attn_kv_mode(pools.p[0]);
    for (int64_t z = 0; z < n_q; ++z) {
        if (!pools.p[z].page_table) {
            std::fprintf(stderr, "qsa_decode_attn_slots: missing page table\n");
            std::exit(1);
        }
        if (attn_kv_mode(pools.p[z]) != kv_mode) return false;
    }
    const bool lane_cell = lane_cell_attn();
#if defined(STRATA_ATTN_PRE75_BUILT)
    bool use_pre75 = false;
    if (!lane_cell && pre75_attn()) {
        if (!pre75_slots_on()) return false;
        use_pre75 = true;
    }
#endif
#if defined(STRATA_BUILD_GFX906)
    static const bool query_swizzle = [] {
        const char* v = std::getenv("STRATA_GFX906_ATTN_QUERY_SWIZZLE"); return v && v[0] == '1';
    }();
    if (query_swizzle && !lane_cell && kv_mode == 1 && query_swizzle_gfx906_device()) return false;
#endif
    const int n_chunks = (int) ((cap + CHUNK - 1) / CHUNK);
    const long long stride = (long long) qsa_decode_attn_scratch_floats(cap, s);
    float* part_acc = scratch;
    float* part_m = scratch + (size_t) n_chunks * s.n_head * HD;
    float* part_l = part_m + (size_t) n_chunks * s.n_head;
    const float scale = 1.0f / sqrtf((float) HD);
    const dim3 grid((unsigned) n_chunks, (unsigned) s.n_head_kv, (unsigned) n_q);
    cudaStream_t st = (cudaStream_t) stream;
#if defined(STRATA_ATTN_PRE75_BUILT)
    if (use_pre75) {
#if defined(STRATA_COMPILER_HIP)
#define STRATA_ATTN_SLOTS_PRE75(M) attn_chunk_slots_pre75_kernel<M, 8, true><<<grid, THREADS, 0, st>>>(q, pools, ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride)
#else
#define STRATA_ATTN_SLOTS_PRE75(M) attn_chunk_slots_pre75_kernel<M, 2, false><<<grid, THREADS, 0, st>>>(q, pools, ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride)
#endif
        if (kv_mode == 3) STRATA_ATTN_SLOTS_PRE75(3);
        else if (kv_mode == 2) STRATA_ATTN_SLOTS_PRE75(2);
        else if (kv_mode == 1) STRATA_ATTN_SLOTS_PRE75(1);
        else STRATA_ATTN_SLOTS_PRE75(0);
#undef STRATA_ATTN_SLOTS_PRE75
    } else
#endif
    {
#define STRATA_ATTN_SLOTS(M, LC) attn_chunk_slots_kernel<M, LC><<<grid, THREADS, 0, st>>>(q, pools, ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride)
        if (lane_cell) {
            if (kv_mode == 3) STRATA_ATTN_SLOTS(3, true);
            else if (kv_mode == 2) STRATA_ATTN_SLOTS(2, true);
            else if (kv_mode == 1) STRATA_ATTN_SLOTS(1, true);
            else STRATA_ATTN_SLOTS(0, true);
        } else {
            if (kv_mode == 3) STRATA_ATTN_SLOTS(3, false);
            else if (kv_mode == 2) STRATA_ATTN_SLOTS(2, false);
            else if (kv_mode == 1) STRATA_ATTN_SLOTS(1, false);
            else STRATA_ATTN_SLOTS(0, false);
        }
#undef STRATA_ATTN_SLOTS
    }
    launch_merge(attn_merge_v2(), part_acc, part_m, part_l, n_chunks, steps, attn, stride, (unsigned) s.n_head,
                 (unsigned) n_q, st);
    const cudaError_t e = cudaGetLastError();
    if (e != cudaSuccess) {
        std::fprintf(stderr, "qsa_decode_attn_slots: %s\n", cudaGetErrorString(e));
        std::exit(1);
    }
    return true;
#endif  // defined(STRATA_CUDA_BELOW_SM70)
}

void qsa_decode_attn_batch_rows(const float* q, const QsaAttnPoolsRows& rows, const int32_t* ids, const int32_t* steps,
                                int64_t cap, const QsaShapes& s, float* scratch, float* attn, int64_t n_q, void* stream) {
    if (n_q <= 0) return;
    const QsaAttnPools& pools = rows.p[0];
    if (rows.n != n_q || n_q > kAttnRowsMax || s.head_dim != HD || s.n_head != (int64_t) G * s.n_head_kv || cap <= 0 ||
        !scratch || !ids || !steps) {
        std::fprintf(stderr, "qsa_decode_attn_batch_rows: unsupported geometry or missing buffers\n");
        std::exit(1);
    }
    const int kv_mode = attn_kv_mode(pools);
    const int n_chunks = (int) ((cap + CHUNK - 1) / CHUNK);
    const long long stride = (long long) qsa_decode_attn_scratch_floats(cap, s);
    float* part_acc = scratch;
    float* part_m = scratch + (size_t) n_chunks * s.n_head * HD;
    float* part_l = part_m + (size_t) n_chunks * s.n_head;
    const float scale = 1.0f / sqrtf((float) HD);
    const dim3 grid((unsigned) n_chunks, (unsigned) s.n_head_kv, (unsigned) n_q);
    cudaStream_t st = (cudaStream_t) stream;
    // The plain kernel is what qsa_decode_attn_batch runs unless one of its variants is on (lane-cell scoring, the
    // pre-sm_75 / gfx103x kernel, the gfx906 swizzle): there each row goes through that call, one launch per row.
    static const bool lane_cell_rows = [] { const char* v = std::getenv("STRATA_ATTN_LANECELL"); return v && v[0] == '1'; }();
    bool per_row = lane_cell_rows;
    for (int64_t r = 0; !per_row && r < n_q; ++r) {
        if (!rows.p[r].page_table || attn_kv_mode(rows.p[r]) != kv_mode) per_row = true;
    }
#if defined(STRATA_ATTN_PRE75_BUILT)
    bool use_pre75 = false;
    if (!per_row && pre75_attn()) {
        if (pre75_slots_on()) use_pre75 = true;
        else per_row = true;
    }
#endif
#if defined(STRATA_BUILD_GFX906)
    per_row = true;
#if defined(STRATA_ATTN_PRE75_BUILT)
    use_pre75 = false;
#endif
#endif
    if (per_row) {
        for (int64_t r = 0; r < n_q; ++r)
            qsa_decode_attn_batch(q + (size_t) r * s.n_head * HD, rows.p[r], ids + (size_t) r * cap,
                                  steps + (size_t) r * kStepCount, cap, s, scratch + (size_t) r * stride,
                                  attn + (size_t) r * s.n_head * HD, 1, stream);
        return;
    }
#if defined(STRATA_ATTN_PRE75_BUILT)
    if (use_pre75) {
#if defined(STRATA_COMPILER_HIP)
#define STRATA_ATTN_ROWS_PRE75(M) attn_chunk_rows_pre75_kernel<M, 8, true><<<grid, THREADS, 0, st>>>(q, rows, ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride)
#else
#define STRATA_ATTN_ROWS_PRE75(M) attn_chunk_rows_pre75_kernel<M, 2, false><<<grid, THREADS, 0, st>>>(q, rows, ids, steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride)
#endif
        if (kv_mode == 3) STRATA_ATTN_ROWS_PRE75(3);
        else if (kv_mode == 2) STRATA_ATTN_ROWS_PRE75(2);
        else if (kv_mode == 1) STRATA_ATTN_ROWS_PRE75(1);
        else STRATA_ATTN_ROWS_PRE75(0);
#undef STRATA_ATTN_ROWS_PRE75
    } else
#endif
    {
#define STRATA_ATTN_ROWS(M) attn_chunk_rows_kernel<M><<<grid, THREADS, 0, st>>>(q, rows, ids, steps, (int) s.n_head_kv, \
        (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) cap, stride)
        if (kv_mode == 3) STRATA_ATTN_ROWS(3);
        else if (kv_mode == 2) STRATA_ATTN_ROWS(2);
        else if (kv_mode == 1) STRATA_ATTN_ROWS(1);
        else STRATA_ATTN_ROWS(0);
#undef STRATA_ATTN_ROWS
    }
    launch_merge(attn_merge_v2(), part_acc, part_m, part_l, n_chunks, steps, attn, stride, (unsigned) s.n_head,
                 (unsigned) n_q, st);
    const cudaError_t e = cudaGetLastError();
    if (e != cudaSuccess) {
        std::fprintf(stderr, "qsa_decode_attn_batch_rows: %s\n", cudaGetErrorString(e));
        std::exit(1);
    }
}

uint64_t qsa_decode_attn_scratch_floats(int64_t cap, const QsaShapes& s) {
    const int64_t chunks = (cap + CHUNK - 1) / CHUNK;
    return (uint64_t) chunks * (uint64_t) s.n_head * (HD + 2) + 64;
}

void qsa_decode_attn_step(const float* q, const QsaAttnPools& pools, const int32_t* ids, const int32_t* step,
                          int64_t cap, const QsaShapes& s, float* scratch, float* attn, void* stream) {
    if (s.head_dim != HD || s.n_head != (int64_t) G * s.n_head_kv || cap <= 0 || !scratch || !ids || !step ||
        !pools.page_table) {
        std::fprintf(stderr, "qsa_decode_attn: unsupported geometry or missing buffers\n");
        std::exit(1);
    }
    const int kv_mode = pools.k_q4 != nullptr ? 2 : (pools.k_q != nullptr && pools.v_q4 != nullptr ? 3
                        : (pools.k_q != nullptr ? 1 : 0));
    if (kv_mode == 3 ? (!pools.k_scale || !pools.v_q4)
                     : (kv_mode == 2 ? (!pools.v_q4) : (kv_mode == 1 ? (!pools.v_q || !pools.k_scale || !pools.v_scale)
                                                                     : (!pools.k_pool || !pools.v_pool)))) {
        std::fprintf(stderr, "qsa_decode_attn: incomplete KV pools\n");
        std::exit(1);
    }
    const int n_chunks = (int) ((cap + CHUNK - 1) / CHUNK);
    float* part_acc = scratch;
    float* part_m = scratch + (size_t) n_chunks * s.n_head * HD;
    float* part_l = part_m + (size_t) n_chunks * s.n_head;
    const float scale = 1.0f / sqrtf((float) HD);
    const dim3 grid((unsigned) n_chunks, (unsigned) s.n_head_kv);
    cudaStream_t st = (cudaStream_t) stream;
#if !defined(STRATA_COMPILER_HIP)
    if (kv_mode == 1 && attn_v3_on())
        attn_chunk_q8_v3_kernel<<<grid, THREADS, 0, st>>>(q, pools, ids, step, (int) s.n_head_kv, (int) s.page_size,
                                                          scale, part_acc, part_m, part_l, n_chunks, 0, 0);
    else
#endif
    if (const int opt = gfx906_attn_opt(); opt != 0 && (kv_mode == 3 || kv_mode == 1)) {
        if (kv_mode == 3) STRATA_ATTN_OPT_DISPATCH(STRATA_ATTN_OPT_STEP, 3)
        else STRATA_ATTN_OPT_DISPATCH(STRATA_ATTN_OPT_STEP, 1)
    } else if (kv_mode == 3)
        STRATA_ATTN_CHUNK(3)<<<grid, THREADS, 0, st>>>(q, pools, ids, step, (int) s.n_head_kv, (int) s.page_size,
                                                        scale, part_acc, part_m, part_l, n_chunks, 0, 0);
    else if (kv_mode == 2)
        STRATA_ATTN_CHUNK(2)<<<grid, THREADS, 0, st>>>(q, pools, ids, step, (int) s.n_head_kv, (int) s.page_size,
                                                        scale, part_acc, part_m, part_l, n_chunks, 0, 0);
    else if (kv_mode == 1)
        STRATA_ATTN_CHUNK(1)<<<grid, THREADS, 0, st>>>(q, pools, ids, step, (int) s.n_head_kv, (int) s.page_size,
                                                        scale, part_acc, part_m, part_l, n_chunks, 0, 0);
    else
        STRATA_ATTN_CHUNK(0)<<<grid, THREADS, 0, st>>>(q, pools, ids, step, (int) s.n_head_kv, (int) s.page_size,
                                                        scale, part_acc, part_m, part_l, n_chunks, 0, 0);
    launch_merge(attn_merge_v2(), part_acc, part_m, part_l, n_chunks, step, attn, 0, (unsigned) s.n_head, 1u, st);
    const cudaError_t e = cudaGetLastError();
    if (e != cudaSuccess) {
        std::fprintf(stderr, "qsa_decode_attn: %s\n", cudaGetErrorString(e));
        std::exit(1);
    }
}

// qsa_merge_daily_parity: qsa_decode_attn_batch's two passes apart, the chunk kernel and the merge named by the
// arguments (never the environment), so the Daily's kernels and upstream's can be run on the same inputs and the
// outputs compared bit for bit.  The engine never calls these.
void qsa_decode_attn_chunks_only(const float* q, const QsaAttnPools& pools, const int32_t* ids, const int32_t* steps,
                                 int64_t cap, const QsaShapes& s, float* scratch, int64_t n_q, int daily_chunk,
                                 void* stream) {
    if (n_q <= 0 || n_q > 65535 || s.head_dim != HD || s.n_head != (int64_t) G * s.n_head_kv || cap <= 0 || !scratch ||
        !q || !ids || !steps || !pools.page_table || (daily_chunk != 0 && daily_chunk != 1)) {
        std::fprintf(stderr, "qsa_decode_attn_chunks_only: unsupported geometry or missing buffers\n");
        std::exit(1);
    }
    launch_chunks_batch(q, pools, ids, steps, cap, s, scratch, n_q, (cudaStream_t) stream, daily_chunk);
    const cudaError_t e = cudaGetLastError();
    if (e != cudaSuccess) {
        std::fprintf(stderr, "qsa_decode_attn_chunks_only: %s\n", cudaGetErrorString(e));
        std::exit(1);
    }
}

void qsa_decode_attn_merge_only(const int32_t* steps, int64_t cap, const QsaShapes& s, const float* scratch,
                                float* attn, int64_t n_q, int v2, void* stream) {
    if (n_q <= 0 || n_q > 65535 || s.head_dim != HD || s.n_head != (int64_t) G * s.n_head_kv || cap <= 0 || !scratch ||
        (v2 != 0 && v2 != 1) || !steps || !attn) {
        std::fprintf(stderr, "qsa_decode_attn_merge_only: unsupported geometry or missing buffers\n");
        std::exit(1);
    }
    launch_merge_batch(steps, cap, s, scratch, attn, n_q, v2, (cudaStream_t) stream);
    const cudaError_t e = cudaGetLastError();
    if (e != cudaSuccess) {
        std::fprintf(stderr, "qsa_decode_attn_merge_only: %s\n", cudaGetErrorString(e));
        std::exit(1);
    }
}

// W1329/P1509: qsa_prompt_attn.cu has called this on every HIP build since the W1042 port
// (5763796ff), and the port took the call site but not the implementation -- upstream keeps it in
// this file behind `__HIPCC__ && !STRATA_HIP_GFX906` (two RDNA2 prompt kernels plus `rdna23_exact`).
// The gfx906 build never noticed because that guard compiles the call site out; the gfx1100/1201
// build of the same source does not, so the executable stopped at `undefined symbol`.  Until the
// RDNA2 kernels are ported and measured on a card we have, answer false: the caller falls through
// to the generic prompt attention, which is the path every non-RDNA2 card takes today.
bool qsa_prompt_attn_rx6700_batch(const float* q, const QsaAttnPools& pools, const int32_t* ids, const int32_t* steps,
                                  int64_t cap, const QsaShapes& s, float* attn, int64_t n_q, void* stream) {
    (void) q; (void) pools; (void) ids; (void) steps; (void) cap; (void) s; (void) attn; (void) n_q; (void) stream;
    return false;
}

namespace {

constexpr int kVerifyShareMax = 9;
constexpr int kVerifyMGrp = 2;   // 2 verify rows/CTA: 20-30 KiB SMEM, 0 reg spills, 2x less KV reads, full SM occupancy

__device__ __forceinline__ float verify_reduce_g(const float (&part)[16], int lane) {
    float r8[8];
#pragma unroll
    for (int i = 0; i < 8; ++i) {
        const bool hi = (lane & 16) != 0;
        r8[i] = (hi ? part[i + 8] : part[i]) + __shfl_xor_sync(0xffffffffu, hi ? part[i] : part[i + 8], 16);
    }
    float r4[4];
#pragma unroll
    for (int i = 0; i < 4; ++i) {
        const bool hi = (lane & 8) != 0;
        r4[i] = (hi ? r8[i + 4] : r8[i]) + __shfl_xor_sync(0xffffffffu, hi ? r8[i] : r8[i + 4], 8);
    }
    float r2[2];
#pragma unroll
    for (int i = 0; i < 2; ++i) {
        const bool hi = (lane & 4) != 0;
        r2[i] = (hi ? r4[i + 2] : r4[i]) + __shfl_xor_sync(0xffffffffu, hi ? r4[i] : r4[i + 2], 4);
    }
    const bool hi2 = (lane & 2) != 0;
    const float r1 = (hi2 ? r2[1] : r2[0]) + __shfl_xor_sync(0xffffffffu, hi2 ? r2[0] : r2[1], 2);
    return r1 + __shfl_xor_sync(0xffffffffu, r1, 1);
}

__device__ __forceinline__ int verify_head_of_lane(int lane) {
    return ((lane >> 4) & 1) * 8 + ((lane >> 3) & 1) * 4 + ((lane >> 2) & 1) * 2 + ((lane >> 1) & 1);
}

template <int KV_MODE>
__device__ __forceinline__ float load_v1_shared(const QsaAttnPools& p, long long row, int d) {
    if constexpr (KV_MODE == 0) {
        return __half2float(__ushort_as_half(__ldg(p.v_pool + row * HD + d)));
    } else if constexpr (KV_MODE == 1) {
        const float sc = __half2float(__ushort_as_half(__ldg(p.v_scale + row * (HD / KV_Q8_GROUP) + d / KV_Q8_GROUP)));
        return Q8_CODE(p, __ldg(p.v_q + row * HD + d)) * sc;
    } else {
        constexpr int bytes_per_head = (HD / QK4_0) * sizeof(block_q4_0);
        const int b = d / QK4_0;
        const int rem = d % QK4_0;
        const block_q4_0* blk = reinterpret_cast<const block_q4_0*>(p.v_q4 + row * bytes_per_head) + b;
        const float sc = __half2float(__ushort_as_half(__ldg(&blk->d)));
        const int j = rem < 16 ? rem : (rem - 16);
        const uint8_t byte = __ldg(blk->qs + j);
        const int nibble = (rem < 16) ? ((byte & 0x0F) - 8) : ((byte >> 4) - 8);
        return (float) nibble * sc;
    }
}

template <int KV_MODE>
__global__ void __launch_bounds__(THREADS)
attn_verify_shared_chunk_kernel(const float* q_, QsaAttnPools p,
                                const int32_t* shared_ids_,
                                const int32_t* d_shared_n_,
                                const int32_t* steps_,
                                int n_kv_heads, int page_size, float scale,
                                float* part_acc_,
                                float* part_m_,
                                float* part_l_,
                                int n_chunks, int n_q, long long scratch_stride) {
    pdl_trigger();
    pdl_wait();
    const float* STRATA_PDL_RESTRICT_SM90 q = q_;
    const int32_t* STRATA_PDL_RESTRICT_SM90 shared_ids = shared_ids_;
    const int32_t* STRATA_PDL_RESTRICT_SM90 d_shared_n = d_shared_n_;
    const int32_t* STRATA_PDL_RESTRICT_SM90 steps = steps_;
    float* STRATA_PDL_RESTRICT_SM90 part_acc = part_acc_;
    float* STRATA_PDL_RESTRICT_SM90 part_m = part_m_;
    float* STRATA_PDL_RESTRICT_SM90 part_l = part_l_;
    const int chunk = blockIdx.x;
    const int kvh = blockIdx.y;
    const int m0 = (int) blockIdx.z * kVerifyMGrp;
    const int nm = min(kVerifyMGrp, n_q - m0);
    if (nm <= 0) return;

    const int t = threadIdx.x;
    const int lane = t & 31;
    const int warp = t >> 5;
    const int n_head = n_kv_heads * G;
    const int slot = kvh * n_chunks + chunk;

    const int raw_ids = __ldg(d_shared_n);
    const int max_ids = n_chunks * CHUNK;
    const int n_ids = raw_ids < max_ids ? raw_ids : max_ids;
    const int c0 = chunk * CHUNK;
    const int n_here = min(CHUNK, n_ids - c0);
    if (n_here <= 0) {
        if (t < G) {
            for (int mi = 0; mi < nm; ++mi) {
                const int m = m0 + mi;
                part_m[(size_t) m * scratch_stride + slot * G + t] = -FLT_MAX;
                part_l[(size_t) m * scratch_stride + slot * G + t] = 0.0f;
            }
        }
        return;
    }

    __shared__ __align__(16) float sq[kVerifyMGrp][G][HD];   // 16 KiB (G=8) / 24 KiB (G=12)
    __shared__ float sp[kVerifyMGrp][G][CHUNK];              //  4 KiB (G=8) /  6 KiB (G=12)
    __shared__ long long srow[CHUNK];
    __shared__ int32_t scell[CHUNK];
    __shared__ int32_t s_max_pos[kVerifyMGrp];

    // Stage nm verify queries for this KV head into SMEM (0 global Q reads inside score loop!)
    for (int mi = 0; mi < nm; ++mi) {
        const float* qm = q + (size_t) (m0 + mi) * (size_t) n_head * HD + (size_t) (kvh * G) * HD;
        for (int i = t; i < G * HD; i += THREADS) sq[mi][i / HD][i % HD] = qm[i];
    }
    if (t < CHUNK) {
        long long r = -1;
        int32_t cell = 0x7fffffff;
        if (t < n_here) {
            cell = __ldg(shared_ids + c0 + t);
            const long long page = (long long) __ldg(p.page_table + cell / page_size);
            if (page >= 0) r = (page * n_kv_heads + kvh) * page_size + (cell % page_size);
        }
        srow[t] = r;
        scell[t] = cell;
    }
    if (t < nm) s_max_pos[t] = __ldg(steps + (size_t) (m0 + t) * kStepCount + kStepPos);
    __syncthreads();

    // Score pass: load each K cell ONCE into registers and evaluate nm verify rows from SMEM using 16-shuffle reduce
    const int hd = verify_head_of_lane(lane);
    for (int c = warp; c < CHUNK; c += WARPS) {
        if (c >= n_here || srow[c] < 0) {
            if (lane < G) {
                for (int mi = 0; mi < nm; ++mi) sp[mi][lane][c] = -FLT_MAX;
            }
            continue;
        }
        float k8[8];
        load8<KV_MODE>(p, false, srow[c], lane * 8, k8);
        const int32_t cell_pos = scell[c];
        for (int mi = 0; mi < nm; ++mi) {
            if (cell_pos > s_max_pos[mi]) {
                if (lane < G) sp[mi][lane][c] = -FLT_MAX;
                continue;
            }
            float part[16];
#pragma unroll
            for (int h = 0; h < G; ++h) {
                const float4 qa = *reinterpret_cast<const float4*>(&sq[mi][h][lane * 8]);
                const float4 qb = *reinterpret_cast<const float4*>(&sq[mi][h][lane * 8 + 4]);
                part[h] = k8[0] * qa.x + k8[1] * qa.y + k8[2] * qa.z + k8[3] * qa.w +
                          k8[4] * qb.x + k8[5] * qb.y + k8[6] * qb.z + k8[7] * qb.w;
            }
#pragma unroll
            for (int h = G; h < 16; ++h) part[h] = 0.0f;
            const float s = verify_reduce_g(part, lane);
            if ((lane & 1) == 0 && hd < G) sp[mi][hd][c] = s * scale;
        }
    }
    __syncthreads();

    // Per-(verify row, head) chunk softmax; reuse sq storage for cell-major probabilities spt[mi][c][h]
    float (*const spt)[CHUNK][G] = reinterpret_cast<float (*)[CHUNK][G]>(&sq[0][0][0]);
    const int total_mh = nm * G;
    for (int mh = warp; mh < total_mh; mh += WARPS) {
        const int mi = mh / G;
        const int h = mh % G;
        const int m = m0 + mi;
        const float a = sp[mi][h][lane];
        const float b = sp[mi][h][lane + 32];
        const float mx = warp_max(fmaxf(a, b));
        const bool va = (lane < n_here && srow[lane] >= 0 && scell[lane] <= s_max_pos[mi] && a > -FLT_MAX * 0.5f);
        const bool vb = (lane + 32 < n_here && srow[lane + 32] >= 0 && scell[lane + 32] <= s_max_pos[mi] && b > -FLT_MAX * 0.5f);
        const float ea = va ? __expf(a - mx) : 0.0f;
        const float eb = vb ? __expf(b - mx) : 0.0f;
        spt[mi][lane][h] = ea;
        spt[mi][lane + 32][h] = eb;
        const float l = warp_sum(ea + eb);
        if (lane == 0) {
            part_m[(size_t) m * scratch_stride + slot * G + h] = (l > 0.0f) ? mx : -FLT_MAX;
            part_l[(size_t) m * scratch_stride + slot * G + h] = l;
        }
    }
    __syncthreads();

    // Value accumulation: load each V element ONCE across nm verify rows (0 register spills, 4-cell ILP)
    float acc[kVerifyMGrp][G];
#pragma unroll
    for (int mi = 0; mi < kVerifyMGrp; ++mi)
#pragma unroll
        for (int h = 0; h < G; ++h) acc[mi][h] = 0.0f;
    int c = 0;
    for (; c + 4 <= n_here; c += 4) {
        const long long r0 = srow[c], r1 = srow[c + 1], r2 = srow[c + 2], r3 = srow[c + 3];
        if ((r0 | r1 | r2 | r3) < 0) break;
        const float v0 = load_v1_shared<KV_MODE>(p, r0, t);
        const float v1 = load_v1_shared<KV_MODE>(p, r1, t);
        const float v2 = load_v1_shared<KV_MODE>(p, r2, t);
        const float v3 = load_v1_shared<KV_MODE>(p, r3, t);
        for (int mi = 0; mi < nm; ++mi) {
            fold_cell<G>(acc[mi], spt[mi][c + 0], v0);
            fold_cell<G>(acc[mi], spt[mi][c + 1], v1);
            fold_cell<G>(acc[mi], spt[mi][c + 2], v2);
            fold_cell<G>(acc[mi], spt[mi][c + 3], v3);
        }
    }
    for (; c < n_here; ++c) {
        if (srow[c] < 0) continue;
        const float v = load_v1_shared<KV_MODE>(p, srow[c], t);
        for (int mi = 0; mi < nm; ++mi) fold_cell<G>(acc[mi], spt[mi][c], v);
    }
    for (int mi = 0; mi < nm; ++mi) {
        float* dst = part_acc + (size_t) (m0 + mi) * scratch_stride;
#pragma unroll
        for (int h = 0; h < G; ++h) dst[((size_t) slot * G + h) * HD + t] = acc[mi][h];
    }
}

__global__ void __launch_bounds__(HD)
attn_verify_shared_merge_kernel(const float* part_acc_,
                                const float* part_m_,
                                const float* part_l_,
                                const int32_t* d_shared_n_,
                                int n_chunks, float* attn_,
                                long long scratch_stride) {
    pdl_trigger();
    pdl_wait();
    const float* STRATA_PDL_RESTRICT_SM90 part_acc = part_acc_;
    const float* STRATA_PDL_RESTRICT_SM90 part_m = part_m_;
    const float* STRATA_PDL_RESTRICT_SM90 part_l = part_l_;
    const int32_t* STRATA_PDL_RESTRICT_SM90 d_shared_n = d_shared_n_;
    float* STRATA_PDL_RESTRICT_SM90 attn = attn_;
    const int head = blockIdx.x;
    const int m = blockIdx.y;
    const int n_head = gridDim.x;
    const int kvh = head / G;
    const int h = head % G;
    const int d = threadIdx.x;
    const int n_ids = __ldg(d_shared_n);
    const int n_act = n_ids > 0 ? min(n_chunks, (n_ids + CHUNK - 1) / CHUNK) : 0;

    part_acc += (size_t) m * scratch_stride;
    part_m += (size_t) m * scratch_stride;
    part_l += (size_t) m * scratch_stride;
    attn += (size_t) m * (size_t) n_head * HD;

    float M = -FLT_MAX;
    for (int c = 0; c < n_act; ++c) {
        const int slot = kvh * n_chunks + c;
        M = fmaxf(M, part_m[slot * G + h]);
    }
    float L = 0.0f;
    float out = 0.0f;
    if (M > -FLT_MAX * 0.5f) {
        for (int c = 0; c < n_act; ++c) {
            const int slot = kvh * n_chunks + c;
            const float mc = part_m[slot * G + h];
            const float lc = part_l[slot * G + h];
            if (lc > 0.0f && mc > -FLT_MAX * 0.5f) {
                const float w = __expf(mc - M);
                L = fmaf(lc, w, L);
                out = fmaf(part_acc[((size_t) slot * G + h) * HD + d], w, out);
            }
        }
    }
    attn[(size_t) head * HD + d] = L > 0.0f ? (out / L) : 0.0f;
}

}  // namespace

bool qsa_decode_attn_verify_shared(const float* q, const QsaAttnPools& pools, const int32_t* shared_ids,
                                   const int32_t* d_shared_n, const int32_t* steps, int64_t cap, const QsaShapes& s,
                                   float* scratch, float* attn, int64_t n_q, void* stream) {
    if (n_q < 2 || n_q > kVerifyShareMax || s.head_dim != HD || s.n_head != (int64_t) G * s.n_head_kv ||
        cap <= 0 || !q || !shared_ids || !d_shared_n || !steps || !pools.page_table || !scratch || !attn) {
        return false;
    }
    const int kv_mode = attn_kv_mode(pools);
    if (kv_mode == 3 ? (!pools.k_scale || !pools.v_q4)
                     : (kv_mode == 2 ? (!pools.v_q4) : (kv_mode == 1 ? (!pools.v_q || !pools.k_scale || !pools.v_scale)
                                                                     : (!pools.k_pool || !pools.v_pool)))) {
        return false;
    }
    const int64_t cap_shared = cap + 16;
    const int n_chunks = (int) ((cap_shared + CHUNK - 1) / CHUNK);
    const long long stride = (long long) qsa_decode_attn_scratch_floats(cap_shared, s);
    float* part_acc = scratch;
    float* part_m = scratch + (size_t) n_chunks * s.n_head * HD;
    float* part_l = part_m + (size_t) n_chunks * s.n_head;
    const float scale = 1.0f / sqrtf((float) HD);
    const unsigned m_groups = (unsigned) ((n_q + kVerifyMGrp - 1) / kVerifyMGrp);
    const dim3 grid((unsigned) n_chunks, (unsigned) s.n_head_kv, m_groups);
    cudaStream_t st = (cudaStream_t) stream;
    if (kv_mode == 3)
        launch_pdl(attn_verify_shared_chunk_kernel<3>, grid, dim3(THREADS), 0, st, q, pools, shared_ids, d_shared_n,
                   steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) n_q,
                   stride);
    else if (kv_mode == 2)
        launch_pdl(attn_verify_shared_chunk_kernel<2>, grid, dim3(THREADS), 0, st, q, pools, shared_ids, d_shared_n,
                   steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) n_q,
                   stride);
    else if (kv_mode == 1)
        launch_pdl(attn_verify_shared_chunk_kernel<1>, grid, dim3(THREADS), 0, st, q, pools, shared_ids, d_shared_n,
                   steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) n_q,
                   stride);
    else
        launch_pdl(attn_verify_shared_chunk_kernel<0>, grid, dim3(THREADS), 0, st, q, pools, shared_ids, d_shared_n,
                   steps, (int) s.n_head_kv, (int) s.page_size, scale, part_acc, part_m, part_l, n_chunks, (int) n_q,
                   stride);
    launch_pdl(attn_verify_shared_merge_kernel, dim3((unsigned) s.n_head, (unsigned) n_q), dim3(HD), 0, st,
               part_acc, part_m, part_l, d_shared_n, n_chunks, attn, stride);
    const cudaError_t e = cudaGetLastError();
    if (e != cudaSuccess) {
        std::fprintf(stderr, "qsa_decode_attn_verify_shared: %s\n", cudaGetErrorString(e));
        std::exit(1);
    }
    return true;
}

// W1408b: upstream v0.2.33's verify.cpp calls qsa_decode_attn_batch_gated_q8 whenever a HIP build is NOT gfx906
// (`#if defined(STRATA_USE_HIP) && !defined(STRATA_HIP_GFX906)`), but the W1403 merge kept this gfx906 file and
// dropped upstream's r97 kernels, leaving that symbol undefined on gfx1100/gfx1201 builds.  Under the same
// !STRATA_HIP_GFX906 guard (so the gfx906 production machine code is byte-for-byte unchanged) this adds the
// generic-path implementation: launch_chunks_batch partials + the upstream merge kernel that fuses the QSA gate
// and the Q8_1 quantisation (the same arithmetic as attn_merge_v2_kernel + native_qsa_gate_apply + the q8_1
// quantizer, which is what the gated contract promises).
#if defined(STRATA_COMPILER_HIP) && !defined(STRATA_BUILD_GFX906)
namespace {
struct alignas(4) QsaQ81Block {
    __half2 ds;
    int8_t qs[32];
};
static_assert(sizeof(QsaQ81Block) == 36, "QsaQ81Block must match Q81Block");

template <int U, int CHUNK_SZ = CHUNK>
__global__ void __launch_bounds__(HD) attn_merge_v2_gate_q8_r97_kernel(
    const float* __restrict__ part_acc, const float* __restrict__ part_m, const float* __restrict__ part_l,
    int n_chunks, const int32_t* __restrict__ steps, const float* __restrict__ q_full,
    QsaQ81Block* __restrict__ out_q8, long long scratch_stride) {
    part_acc += (size_t) blockIdx.y * (size_t) scratch_stride;
    part_m   += (size_t) blockIdx.y * (size_t) scratch_stride;
    part_l   += (size_t) blockIdx.y * (size_t) scratch_stride;
    const int width = steps[(size_t) blockIdx.y * kStepCount + kStepWidth];
    int n_act = 0;
    if constexpr (CHUNK_SZ == 0) n_act = n_chunks;
    else n_act = width > 0 ? min(n_chunks, (width - 1) / CHUNK_SZ + 1) : 0;
    const int h = blockIdx.x;
    const int kvh = h / G, hl = h % G;
    const int d = threadIdx.x;
    const size_t base = (size_t) kvh * (size_t) n_chunks * G + (size_t) hl;
    const float* pm = part_m + base;
    const float* pl = part_l + base;
    const float* pa = part_acc + base * HD + (size_t) d;
    const int n_full = n_act - n_act % U;
    float M = -FLT_MAX;
    for (int c0 = 0; c0 < n_full; c0 += U) merge_max_block<U, false>(pm, c0, n_act, M);
    if (n_full < n_act) merge_max_block<U, true>(pm, n_full, n_act, M);
    float L = 0.0f, acc = 0.0f;
    for (int c0 = 0; c0 < n_full; c0 += U) merge_sum_block<U, false>(pm, pl, pa, c0, n_act, M, L, acc);
    if (n_full < n_act) merge_sum_block<U, true>(pm, pl, pa, n_full, n_act, M, L, acc);
    const float val = L > 0.0f ? acc / L : 0.0f;
    // Exact native_qsa_gate_apply formula (native_qsa.cu:99-101)
    const size_t head_glob = (size_t) blockIdx.y * (size_t) gridDim.x + (size_t) h;
    const float raw = q_full[head_glob * (size_t) (2 * HD) + (size_t) HD + (size_t) d];
    const float xi = val * (1.0f / (1.0f + expf(-raw)));
    // Exact native_quantize_q8_1_kernel formula (native_mmvq.cu:180-185)
    const float amax = warp_max(fabsf(xi));
    const float sum  = warp_sum(xi);
    const float sc   = q8_1_finite(amax / 127.0f);
    const int8_t qv  = q8_1_quant(xi, sc, amax);
    const size_t blk_idx = head_glob * (size_t) (HD / 32) + (size_t) (d >> 5);
    const int lane = d & 31;
    out_q8[blk_idx].qs[lane] = qv;
    if (lane == 0) out_q8[blk_idx].ds = q8_1_ds(sc, sum);
}
}  // namespace

void qsa_decode_attn_batch_gated_q8(const float* q, const QsaAttnPools& pools, const int32_t* ids,
                                    const int32_t* steps, int64_t cap, const QsaShapes& s, float* scratch,
                                    const float* q_full, void* x_q8_1, int64_t n_q, void* stream) {
    if (n_q <= 0) return;
    if (s.head_dim != HD || s.n_head != (int64_t) G * s.n_head_kv || cap <= 0 || !scratch || !ids || !steps ||
        !pools.page_table || !q_full || !x_q8_1 || n_q > 65535) {
        std::fprintf(stderr, "qsa_decode_attn_batch_gated_q8: unsupported geometry or missing buffers\n");
        std::exit(1);
    }
    cudaStream_t st = (cudaStream_t) stream;
    launch_chunks_batch(q, pools, ids, steps, cap, s, scratch, n_q, st, -1);
    const int n_chunks = (int) ((cap + CHUNK - 1) / CHUNK);
    const long long stride = (long long) qsa_decode_attn_scratch_floats(cap, s);
    const float* part_acc = scratch;
    const float* part_m = part_acc + (size_t) n_chunks * s.n_head * HD;
    const float* part_l = part_m + (size_t) n_chunks * s.n_head;
    attn_merge_v2_gate_q8_r97_kernel<kMergeU, CHUNK><<<dim3((unsigned) s.n_head, (unsigned) n_q), dim3(HD), 0, st>>>(
        part_acc, part_m, part_l, n_chunks, steps, q_full, static_cast<QsaQ81Block*>(x_q8_1), stride);
    const cudaError_t e = cudaGetLastError();
    if (e != cudaSuccess) {
        std::fprintf(stderr, "qsa_decode_attn_batch_gated_q8: %s\n", cudaGetErrorString(e));
        std::exit(1);
    }
}
#endif

// W1450: upstream v0.2.40 added the graph-capturable indirect / prefix-cascade slots variants; this fork keeps
// its own qsa_decode_attn.cu (the gfx906 OPT/SWZ/REDUCE12 dispatch).  Upstream's own gfx906 branch of
// qsa_decode_attn_slots_indirect returns false; the cascade path is likewise unavailable here, so the callers
// in mtp.cpp (opt-in STRATA_BATCH_MTP_FUSED / INDIRECT) keep their exact per-slot path.
bool qsa_decode_attn_slots_indirect(const float* q, const QsaAttnPools* pools_d, int kv_mode, bool fp8,
                                    const int32_t* ids, const int32_t* steps, int64_t cap, const QsaShapes& s,
                                    float* scratch, float* attn, int64_t n_q, void* stream) {
    (void) q; (void) pools_d; (void) kv_mode; (void) fp8; (void) ids; (void) steps;
    (void) cap; (void) s; (void) scratch; (void) attn; (void) n_q; (void) stream;
    return false;
}

bool qsa_decode_attn_slots_cascade(const float* q, const QsaAttnSlotPools& pools, const int32_t* ids,
                                   const int32_t* steps, int64_t cap, const QsaShapes& s, float* scratch,
                                   int scratch_slots, float* attn, int64_t n_q, const QsaCascadeDesc* d_cascade,
                                   void* stream) {
    (void) q; (void) pools; (void) ids; (void) steps; (void) cap; (void) s; (void) scratch;
    (void) scratch_slots; (void) attn; (void) n_q; (void) d_cascade; (void) stream;
    return false;
}

}  // namespace strata::kernels
