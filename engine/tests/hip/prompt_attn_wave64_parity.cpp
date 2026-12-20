// W1431/P1532: gfx906 prompt attention (wave64) against an FP64 host reference -- every output element, plus the
// per-phase milliseconds of the two decode-attention passes.
//
// On gfx906 the prompt path runs qsa_decode_attn_batch in batches of 32 queries: qsa_prompt_attn_batch declines on
// this card (its first line returns false under STRATA_HIP_GFX906) and qsa_prompt_attn_parity skips (77) on any
// device that is not gfx11/gfx12, so the wave64 kernel had no kernel-level check or timing of its own (P1532).
//
// Data: int8 K codes with fp16 scales over shuffled pages; V as int8 codes (fmt 1, kv_mode 1) or in q4_0 blocks
// (fmt 3, kv_mode 3 = the production k8v4 layout); selections shaped like the prompt path's (the 2051-cell window:
// 512 recent cells + older cells drifting ~3% a query at ctx 32768; the identity selection below the 2051 bound at a
// short context).  Checks:
//   1. every output element (n_q x n_head x head_dim) against the FP64 host reference: max |diff|, diff / scale;
//   2. per-phase time: qsa_decode_attn_chunks_only (chunk pass), qsa_decode_attn_merge_only (merge pass), and the
//      full qsa_decode_attn_batch over the chunk (ms a chunk, us a query);
//   3. negative control: PATTN_WAVE64_NEG=1 multiplies the reference by a constant (1.01); the gate must fail.
//
// Usage: hip_prompt_attn_wave64_parity [--nq 32] [--reps 5]
// exit 0 pass / 1 fail / 77 skip (no GPU, or this is not a gfx906)
#include "strata/kernels/qsa.hpp"
#include "strata/kernels/qsa_decode_attn.hpp"

#include <hip/hip_runtime.h>
#include <hip/hip_fp16.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <vector>

namespace k = strata::kernels;

namespace {
void ck(hipError_t e, const char* what) {
    if (e != hipSuccess) {
        std::fprintf(stderr, "hip_prompt_attn_wave64_parity: %s: %s\n", what, hipGetErrorString(e));
        std::exit(2);
    }
}
float h2f(uint16_t b) {
    __half h;
    std::memcpy(&h, &b, 2);
    return __half2float(h);
}
uint16_t f2h(float f) {
    __half h = __float2half(f);
    uint16_t b;
    std::memcpy(&b, &h, 2);
    return b;
}

// the fp16 scale per 64 values of a cell and head, the int8 pool layout (kv_q8.hpp KV_Q8_GROUP)
constexpr int64_t kScaleGroup = 64;
constexpr double kAbsTol = 1e-3;   // |kernel - FP64| bound; a wrong cell or a wrong scale is O(1e-2..1)

struct Timer {
    hipEvent_t e0 = nullptr, e1 = nullptr;
    Timer() { ck(hipEventCreate(&e0), "event"); ck(hipEventCreate(&e1), "event"); }
    ~Timer() { hipEventDestroy(e0); hipEventDestroy(e1); }
    template <typename F> double ms(F&& f, int reps) {
        double r[3];
        for (int a = 0; a < 3; ++a) {
            for (int i = 0; i < 2; ++i) f();
            ck(hipDeviceSynchronize(), "warm");
            ck(hipEventRecord(e0), "record");
            for (int i = 0; i < reps; ++i) f();
            ck(hipEventRecord(e1), "record");
            ck(hipEventSynchronize(e1), "sync");
            float t = 0.0f;
            ck(hipEventElapsedTime(&t, e0, e1), "elapsed");
            r[a] = (double) t / reps;
        }
        std::sort(r, r + 3);
        return r[1];
    }
};

void* up(const void* h, size_t bytes) {
    void* d = nullptr;
    ck(hipMalloc(&d, bytes + 256), "hipMalloc");
    ck(hipMemset(d, 0, bytes + 256), "hipMemset");
    ck(hipMemcpy(d, h, bytes, hipMemcpyHostToDevice), "hipMemcpy");
    return d;
}

int run_case(int fmt, int64_t ctx, int64_t nq, int reps) {
    const k::QsaShapes s = k::qsa_real_shapes();
    const int64_t HD = s.head_dim, NKV = s.n_head_kv, NH = s.n_head, PS = s.page_size;
    const int64_t SG = HD / kScaleGroup;
    const int64_t cap = k::qsa_selection_width(ctx, s);
    const int64_t pages = (ctx + PS - 1) / PS, rows = pages * NKV * PS;
    std::mt19937 rng(20261220u + (unsigned) (fmt * 100 + ctx % 1000 + nq));
    std::normal_distribution<float> nd(0.f, 1.f);
    std::uniform_int_distribution<int> code(-127, 127);
    std::uniform_real_distribution<float> sc(0.005f, 0.03f);
    std::uniform_int_distribution<int> byte(0, 255);
    constexpr int64_t B4 = 18;
    const int64_t ROW4 = (HD / 32) * B4;   // q4_0: blocks of {fp16 d, 16 code bytes} per 32 values

    std::vector<int8_t> kq((size_t) (rows * HD)), vq;
    std::vector<uint16_t> ks((size_t) (rows * SG)), vs;
    std::vector<uint8_t> v4;
    for (auto& x : kq) x = (int8_t) code(rng);
    for (auto& x : ks) x = f2h(sc(rng));
    if (fmt == 3) {
        v4.resize((size_t) (rows * ROW4));
        for (int64_t b = 0; b < rows * (HD / 32); ++b) {
            const uint16_t d = f2h(sc(rng));
            std::memcpy(v4.data() + (size_t) (b * B4), &d, 2);
            for (int j = 0; j < 16; ++j) v4[(size_t) (b * B4 + 2 + j)] = (uint8_t) byte(rng);
        }
    } else {
        vq.resize((size_t) (rows * HD));
        vs.resize((size_t) (rows * SG));
        for (auto& x : vq) x = (int8_t) code(rng);
        for (auto& x : vs) x = f2h(sc(rng));
    }
    std::vector<int32_t> table((size_t) pages);
    for (int64_t i = 0; i < pages; ++i) table[(size_t) i] = (int32_t) i;
    std::shuffle(table.begin(), table.end(), rng);

    // selections shaped like the prompt path's (qsa_prompt_attn_parity): recent 512 cells + older cells drifting
    std::vector<int32_t> ids((size_t) (nq * cap), 0);
    std::vector<int32_t> steps((size_t) (nq * k::kStepCount), 0);
    std::vector<int32_t> old_cells;
    for (int64_t i = 0; i < nq; ++i) {
        const int64_t pos = ctx - nq + i, nkv = pos + 1;
        const int64_t w = k::qsa_selection_width(nkv, s);
        int32_t* sel = ids.data() + (size_t) (i * cap);
        steps[(size_t) i * k::kStepCount + k::kStepPos] = (int32_t) pos;
        steps[(size_t) i * k::kStepCount + k::kStepNKv] = (int32_t) nkv;
        steps[(size_t) i * k::kStepCount + k::kStepNBid] = (int32_t) (nkv / s.idx_block);
        steps[(size_t) i * k::kStepCount + k::kStepWidth] = (int32_t) w;
        if (w == nkv) {
            for (int64_t c = 0; c < w; ++c) sel[c] = (int32_t) c;
            continue;
        }
        const int64_t recent = 512, older = w - recent;
        if ((int64_t) old_cells.size() != older) {
            std::vector<int32_t> all((size_t) (nkv - recent));
            for (int64_t c = 0; c < nkv - recent; ++c) all[(size_t) c] = (int32_t) c;
            std::shuffle(all.begin(), all.end(), rng);
            old_cells.assign(all.begin(), all.begin() + (size_t) older);
        } else {
            std::uniform_int_distribution<int64_t> pick(0, older - 1), any(0, nkv - recent - 1);
            for (int64_t r = 0; r < older / 32; ++r) {
                const int32_t c = (int32_t) any(rng);
                if (std::find(old_cells.begin(), old_cells.end(), c) == old_cells.end())
                    old_cells[(size_t) pick(rng)] = c;
            }
        }
        std::vector<int32_t> v(old_cells);
        for (int64_t c = nkv - recent; c < nkv; ++c) v.push_back((int32_t) c);
        std::sort(v.begin(), v.end());
        std::copy(v.begin(), v.end(), sel);
    }
    std::vector<float> q((size_t) (nq * NH * HD));
    for (auto& x : q) x = nd(rng) * 2.0f;

    // ---- device copies and the kernel
    k::QsaAttnPools pools;
    pools.page_table = (const int32_t*) up(table.data(), table.size() * 4);
    pools.k_q = (const int8_t*) up(kq.data(), kq.size());
    pools.k_scale = (const uint16_t*) up(ks.data(), ks.size() * 2);
    if (fmt == 3) {
        pools.v_q4 = (const uint8_t*) up(v4.data(), v4.size());
    } else {
        pools.v_q = (const int8_t*) up(vq.data(), vq.size());
        pools.v_scale = (const uint16_t*) up(vs.data(), vs.size() * 2);
    }
    const int32_t* d_ids = (const int32_t*) up(ids.data(), ids.size() * 4);
    const int32_t* d_steps = (const int32_t*) up(steps.data(), steps.size() * 4);
    const float* d_q = (const float*) up(q.data(), q.size() * 4);
    const uint64_t scr_floats = k::qsa_decode_attn_scratch_floats(cap, s);
    float* d_scratch = nullptr;
    float* d_attn = nullptr;
    ck(hipMalloc((void**) &d_scratch, scr_floats * (size_t) nq * 4), "hipMalloc scratch");
    ck(hipMemset(d_scratch, 0, scr_floats * (size_t) nq * 4), "memset scratch");
    ck(hipMalloc((void**) &d_attn, (size_t) (nq * NH * HD) * 4), "hipMalloc attn");
    ck(hipMemset(d_attn, 0x5a, (size_t) (nq * NH * HD) * 4), "memset attn");
    k::qsa_decode_attn_batch(d_q, pools, d_ids, d_steps, cap, s, d_scratch, d_attn, nq, nullptr);
    ck(hipDeviceSynchronize(), "batch sync");
    std::vector<float> got((size_t) (nq * NH * HD));
    ck(hipMemcpy(got.data(), d_attn, got.size() * 4, hipMemcpyDeviceToHost), "download");

    // ---- FP64 host reference over every output element
    auto q4v = [&](int64_t row, int64_t d) {
        const uint8_t* blk = v4.data() + (size_t) (row * ROW4) + (size_t) ((d / 32) * B4);
        uint16_t dsc;
        std::memcpy(&dsc, blk, 2);
        const int j = (int) (d % 32);
        const int cv = j < 16 ? (blk[2 + j] & 0x0F) : (blk[2 + j - 16] >> 4);
        return (double) (cv - 8) * h2f(dsc);
    };
    const double sscale = 1.0 / std::sqrt((double) HD);
    const bool neg = [] {
        const char* v = std::getenv("PATTN_WAVE64_NEG");
        return v && v[0] == '1';
    }();
    std::vector<double> ref((size_t) (nq * NH * HD));
    std::vector<double> sco;
    for (int64_t i = 0; i < nq; ++i) {
        const int64_t w = steps[(size_t) i * k::kStepCount + k::kStepWidth];
        const int32_t* sel = ids.data() + (size_t) (i * cap);
        for (int64_t h = 0; h < NH; ++h) {
            const int64_t kvh = h / (NH / NKV);
            sco.assign((size_t) w, 0.0);
            double mx = -1e300;
            for (int64_t c = 0; c < w; ++c) {
                const int64_t cell = sel[c];
                const int64_t row = ((int64_t) table[(size_t) (cell / PS)] * NKV + kvh) * PS + cell % PS;
                double a = 0.0;
                for (int64_t d = 0; d < HD; ++d) {
                    const double kv = (double) kq[(size_t) (row * HD + d)] * h2f(ks[(size_t) (row * SG + d / kScaleGroup)]);
                    a += (double) q[(size_t) ((i * NH + h) * HD + d)] * kv;
                }
                sco[(size_t) c] = a * sscale;
                mx = std::max(mx, sco[(size_t) c]);
            }
            double l = 0.0;
            for (auto& x : sco) {
                x = std::exp(x - mx);
                l += x;
            }
            for (int64_t d = 0; d < HD; ++d) {
                double a = 0.0;
                for (int64_t c = 0; c < w; ++c) {
                    const int64_t cell = sel[c];
                    const int64_t row = ((int64_t) table[(size_t) (cell / PS)] * NKV + kvh) * PS + cell % PS;
                    const double vv = fmt == 3 ? q4v(row, d)
                                               : (double) vq[(size_t) (row * HD + d)] *
                                                     h2f(vs[(size_t) (row * SG + d / kScaleGroup)]);
                    a += sco[(size_t) c] * vv;
                }
                double r = a / l;
                if (neg) r *= 1.01;   // negative control: one constant of the reference changed on purpose
                ref[(size_t) ((i * NH + h) * HD + d)] = r;
            }
        }
    }
    double max_abs = 0.0, scale = 0.0;
    long long bad = 0;
    for (size_t i = 0; i < ref.size(); ++i) {
        const double g = got[i], r = ref[i];
        if (!std::isfinite(g)) ++bad;
        max_abs = std::max(max_abs, std::fabs(g - r));
        scale = std::max(scale, std::fabs(r));
    }
    const bool ok = bad == 0 && max_abs <= kAbsTol;

    // ---- per-phase time: chunk pass, merge pass, whole batch
    Timer tm;
    const double ms_chunk = tm.ms([&] {
        k::qsa_decode_attn_chunks_only(d_q, pools, d_ids, d_steps, cap, s, d_scratch, nq, 0, nullptr);
    }, reps);
    k::qsa_decode_attn_chunks_only(d_q, pools, d_ids, d_steps, cap, s, d_scratch, nq, 0, nullptr);
    ck(hipDeviceSynchronize(), "chunk sync");
    const double ms_merge = tm.ms([&] {
        k::qsa_decode_attn_merge_only(d_steps, cap, s, d_scratch, d_attn, nq, 0, nullptr);
    }, reps);
    const double ms_batch = tm.ms([&] {
        k::qsa_decode_attn_batch(d_q, pools, d_ids, d_steps, cap, s, d_scratch, d_attn, nq, nullptr);
    }, reps);

    std::printf("%s %s ctx %lld nq %lld cap %lld: max|diff| %.3g (rel %.3g, scale %.3g, non-finite %lld) over %zu elems; "
                "per chunk: chunk %.3f ms + merge %.3f ms, batch %.3f ms (%.1f us a query)%s\n",
                ok ? "PASS" : "FAIL", fmt == 3 ? "int8K+q4_0V" : "int8K+int8V", (long long) ctx, (long long) nq,
                (long long) cap, max_abs, max_abs / std::max(scale, 1e-30), scale, bad, ref.size(), ms_chunk, ms_merge,
                ms_batch, ms_batch * 1000.0 / (double) nq,
                neg ? " [NEGATIVE CONTROL: reference x1.01]" : "");

    ck(hipFree((void*) pools.page_table), "free");
    ck(hipFree((void*) pools.k_q), "free");
    ck(hipFree((void*) pools.k_scale), "free");
    if (fmt == 3) ck(hipFree((void*) pools.v_q4), "free");
    else {
        ck(hipFree((void*) pools.v_q), "free");
        ck(hipFree((void*) pools.v_scale), "free");
    }
    ck(hipFree((void*) d_ids), "free");
    ck(hipFree((void*) d_steps), "free");
    ck(hipFree((void*) d_q), "free");
    ck(hipFree(d_scratch), "free");
    ck(hipFree(d_attn), "free");
    return ok ? 0 : 1;
}
}  // namespace

int main(int argc, char** argv) {
    int64_t nq = 32;
    int reps = 5;
    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--nq") == 0 && i + 1 < argc) nq = std::atoll(argv[++i]);
        else if (std::strcmp(argv[i], "--reps") == 0 && i + 1 < argc) reps = std::atoi(argv[++i]);
        else {
            std::fprintf(stderr, "usage: hip_prompt_attn_wave64_parity [--nq 32] [--reps 5]\n");
            return 2;
        }
    }
    int cnt = 0;
    if (hipGetDeviceCount(&cnt) != hipSuccess || cnt == 0) {
        std::puts("SKIP: no GPU");
        return 77;
    }
    hipDeviceProp_t prop{};
    ck(hipGetDeviceProperties(&prop, 0), "props");
    if (std::strncmp(prop.gcnArchName, "gfx906", 6) != 0) {
        std::printf("SKIP: %s is not gfx906 (this harness is the wave64 prompt attention)\n", prop.gcnArchName);
        return 77;
    }
    std::printf("hip_prompt_attn_wave64_parity: %s (%s), qsa_decode_attn_batch vs FP64\n", prop.name, prop.gcnArchName);
    int fails = 0;
    fails += run_case(1, 32768, nq, reps);   // prompt window, int8 K + int8 V (kv_mode 1)
    fails += run_case(1, 1500, nq, reps);    // identity selection below the 2051 bound
    fails += run_case(3, 32768, nq, reps);   // production k8v4 layout: int8 K + q4_0 V (kv_mode 3)
    std::printf("%s: %d of 3 case(s) failed\n", fails ? "FAIL" : "PASS", fails);
    return fails ? 1 : 0;
}
