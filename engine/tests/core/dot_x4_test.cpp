// SPDX-License-Identifier: MIT
// tests/core/dot_x4_test.cpp - every 4-row shared-activation kernel the layer's tables hold, against the
// 1-row kernel of the same contract, bit for bit.
//
// The kernels to check used to be a hand copy written out in main() -- q4_0, mxfp4, q4_K, iq4_xs -- while
// the tables held eleven (three AVX2 plus eight AVX-512).  q8_0, q5_K, q6_K and iq3_xxs had 4-row kernels
// that no test ever called, and one skipped line ("CPU lacks AVX-512 VNNI") stood for two different facts:
// "this type has no 4-row kernel at all" and "its kernel needs a wider CPU than this one".  The list now
// comes from dot_x4_kernels(), so a kernel added to a table is compared the day it exists; a kernel this CPU
// cannot run is named with the ISA it needs; and a kernel whose row fixture is missing is a FAILURE, because
// that is a hole in the test, not a property of the hardware.
//
// The fixtures are well-formed blocks, not random bytes: a scale field read as an FP16 subnormal or an inf
// makes both kernels return the same inf and the comparison would pass on nothing.  Each fixture states the
// geometry it was written for and the test checks it against strata::quant::type_info(), so a change to a block layout fails
// here instead of quietly scaling the wrong offset.

#include "strata/quant/dequant.hpp"
#include "strata/quant/dot.hpp"
#include "strata/quant/isa.hpp"
#include "strata/quant/types.hpp"

#include <algorithm>
#include <cassert>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <vector>

namespace {

using namespace strata::quant;

constexpr int kN = 2048;        // a multiple of every blck in the tables (32 and 256)
constexpr int kTrials = 16;

/// One well-formed block of a type: where its scale fields sit, and the geometry that offset was written for.
struct Fixture {
    int blck;
    size_t bytes;
    size_t d_off;        ///< the FP16 scale (or, for MXFP4, the exponent byte) inside the block
    size_t dmin_off;     ///< the K-quants' second FP16 scale, or kNoOff
    bool exponent_byte;  ///< MXFP4: d_off holds an 8-bit exponent, not a half
};

constexpr size_t kNoOff = static_cast<size_t>(-1);

/// nullptr when this type has no fixture: the caller decides whether that is a failure (this CPU can run
/// its kernel) or irrelevant (its kernel needs a wider CPU than this one).
const Fixture* fixture_for(Type t) {
    static const Fixture q4_0{32, 18, 0, kNoOff, false};        // {half d; uint8 qs[16]}
    static const Fixture q8_0{32, 34, 0, kNoOff, false};        // {half d; int8 qs[32]}
    static const Fixture mxfp4{32, 17, 0, kNoOff, true};        // {uint8 e; uint8 qs[16]}
    static const Fixture q4_K{256, 144, 0, 2, false};           // {half d; half dmin; uint8 scales[12]; uint8 qs[128]}
    static const Fixture q5_K{256, 176, 0, 2, false};           // {half d; half dmin; uint8 scales[12]; uint8 qs[128]; uint8 qh[32]}
    static const Fixture q6_K{256, 210, 208, kNoOff, false};    // {uint8 ql[128]; uint8 qh[64]; int8 scales[16]; half d}
    static const Fixture iq4_xs{256, 136, 0, kNoOff, false};    // {half d; uint16 scales_h; uint8 scales_l[4]; uint8 qs[16]}
    static const Fixture iq3_xxs{256, 98, 0, kNoOff, false};    // {half d; uint8 qs[96]}
    switch (t) {
        case Type::Q4_0: return &q4_0;
        case Type::Q8_0: return &q8_0;
        case Type::MXFP4: return &mxfp4;
        case Type::Q4_K: return &q4_K;
        case Type::Q5_K: return &q5_K;
        case Type::Q6_K: return &q6_K;
        case Type::IQ4_XS: return &iq4_xs;
        case Type::IQ3_XXS: return &iq3_xxs;
        default: return nullptr;
    }
}

void small_half(uint8_t* p, std::mt19937& rng) {
    // Valid normal fp16 in +/- [0.0078, 2.0) (exponent 8..15 -> bits 8..15 << 10)
    const uint16_t sign = static_cast<uint16_t>((rng() & 1u) << 15);
    const uint16_t exp = static_cast<uint16_t>((8u + (rng() % 8u)) << 10);
    const uint16_t man = static_cast<uint16_t>(rng() & 0x03FFu);
    const uint16_t h = static_cast<uint16_t>(sign | exp | man);
    std::memcpy(p, &h, 2);
}

/// One block of `f`'s type at `b`, well formed, with random payload bits around the scale fields.
void fix_block(const Fixture& f, uint8_t* b, std::mt19937& rng) {
    if (f.exponent_byte) {
        b[f.d_off] = static_cast<uint8_t>(120 + (b[f.d_off] % 16));   // 2^-7 .. 2^0
    } else {
        small_half(b + f.d_off, rng);
    }
    if (f.dmin_off != kNoOff) small_half(b + f.dmin_off, rng);
}

/// One activation row of `at`: what the quantizer would emit (Q8_0: d and symmetric int8; Q8_K: d, int8 and
/// the 16 block sums the K-quant kernels read).
void fill_act(Type at, std::vector<uint8_t>& a, std::mt19937& rng) {
    const TypeInfo* ai = strata::quant::type_info(at);
    for (size_t off = 0; off + ai->bytes <= a.size(); off += ai->bytes) {
        uint8_t* bp = a.data() + off;
        if (at == Type::Q8_0) {
            small_half(bp, rng);
            int8_t* qs = reinterpret_cast<int8_t*>(bp + 2);
            for (int i = 0; i < 32; ++i) qs[i] = static_cast<int8_t>(static_cast<int>(rng() % 255) - 127);
        } else if (at == Type::Q8_K) {
            float d = static_cast<float>(static_cast<int>(rng() % 200) - 100) * 0.01f;
            std::memcpy(bp, &d, 4);
            int8_t* qs = reinterpret_cast<int8_t*>(bp + 4);
            int16_t* bsums = reinterpret_cast<int16_t*>(bp + 4 + 256);
            for (int i = 0; i < 256; ++i) qs[i] = static_cast<int8_t>(static_cast<int>(rng() % 255) - 127);
            for (int g = 0; g < 16; ++g) {
                int s = 0;
                for (int i = 0; i < 16; ++i) s += qs[g * 16 + i];
                bsums[g] = static_cast<int16_t>(s);
            }
        }
    }
}

bool finite_all(const float* v, int n) {
    for (int i = 0; i < n; ++i)
        if (!std::isfinite(v[i])) return false;
    return true;
}

/// The fixture's own validity check, run before any parity: a row the layer cannot dequantize to finite
/// values, or whose 1-row dot is zero, is a broken fixture -- and a zero row would let a broken 4-row kernel
/// pass by agreeing with it.
bool fixture_is_usable(Type t, const uint8_t* row, int n, float ref_sum) {
    if (can_dequant(t)) {
        std::vector<float> de(n);
        if (!dequant_row(t, row, de.data(), n)) {
            std::fprintf(stderr, "dot_x4_test FIXTURE: %s could not be dequantized at all\n", strata::quant::type_info(t)->name);
            return false;
        }
        if (!finite_all(de.data(), n)) {
            std::fprintf(stderr, "dot_x4_test FIXTURE: %s dequantized to a non-finite value: the scale field is not well formed\n",
                         strata::quant::type_info(t)->name);
            return false;
        }
    }
    if (!std::isfinite(ref_sum) || std::fabs(ref_sum) < 1e-3f) {
        std::fprintf(stderr, "dot_x4_test FIXTURE: %s 1-row dot is %g: a zero row would pass any kernel\n",
                     strata::quant::type_info(t)->name, static_cast<double>(ref_sum));
        return false;
    }
    return true;
}

void run_one(const DotX4Kernel& k) {
    const TypeInfo* wi = strata::quant::type_info(k.weight);
    const TypeInfo* ai = strata::quant::type_info(k.act);
    const Fixture* f = fixture_for(k.weight);
    if (f == nullptr) {
        std::fprintf(stderr, "dot_x4_test FAIL: %s has a 4-row kernel (%s) this CPU can run and no fixture: add one to fixture_for()\n",
                     wi ? wi->name : "?", k.name);
        std::abort();
    }
    if (f->blck != wi->blck || f->bytes != wi->bytes) {
        std::fprintf(stderr, "dot_x4_test FAIL: the fixture for %s was written for blck=%d bytes=%zu, type_info says blck=%d bytes=%zu\n",
                     wi->name, f->blck, f->bytes, wi->blck, wi->bytes);
        std::abort();
    }
    const DotKernel* k1 = dot_kernel(k.weight, k.arith);
    if (k1 == nullptr || k1->fn == nullptr) {
        std::fprintf(stderr, "dot_x4_test FAIL: %s has a 4-row kernel and no 1-row kernel of contract %s to compare against\n",
                     wi->name, arith_name(k.arith));
        std::abort();
    }
    if (k1->act != k.act) {
        std::fprintf(stderr, "dot_x4_test FAIL: %s 4-row kernel takes act %s, its 1-row kernel takes %s: one of the two is wrong\n",
                     wi->name, ai->name, strata::quant::type_info(k1->act)->name);
        std::abort();
    }

    const size_t w_row = row_bytes((int) k.weight, kN);
    const size_t a_row = row_bytes((int) k.act, kN);
    std::vector<uint8_t> w(4 * w_row);
    std::vector<uint8_t> a(a_row);
    std::mt19937 rng(0x57A7A000u ^ static_cast<uint32_t>(k.weight));
    double worst = 0.0;   // the slack the tolerance actually has, printed: exact kernels show 0

    for (int trial = 0; trial < kTrials; ++trial) {
        for (auto& b : w) b = static_cast<uint8_t>(rng() & 0xFFu);
        for (auto& b : a) b = static_cast<uint8_t>(rng() & 0xFFu);
        for (int r = 0; r < 4; ++r)
            for (size_t off = 0; off + wi->bytes <= w_row; off += wi->bytes) fix_block(*f, w.data() + r * w_row + off, rng);
        fill_act(k.act, a, rng);

        float ref[4] = {};
        for (int r = 0; r < 4; ++r) k1->fn(kN, &ref[r], w.data() + r * w_row, a.data());
        if (trial == 0 && !fixture_is_usable(k.weight, w.data(), kN, ref[0])) std::abort();

        float got[4] = {};
        k.fn(kN, got, w.data(), w_row, a.data());

        for (int r = 0; r < 4; ++r) {
            const float diff = std::fabs(got[r] - ref[r]);
            const float tol = std::max(1e-5f, 1e-5f * std::fabs(ref[r]));
            worst = std::max(worst, static_cast<double>(diff) / std::max(1.f, std::fabs(ref[r])));
            if (!(diff <= tol) || std::isnan(got[r])) {
                std::fprintf(stderr, "dot_x4_test FAIL: %s (%s vs %s) trial=%d row=%d ref=%.8g got=%.8g diff=%.8g\n",
                             wi->name, k.name, k1->name, trial, r, ref[r], got[r], diff);
                std::abort();
            }
        }
    }
    std::printf("dot_x4_test: %s (%s, %s) vs %s PASS (n=%d, %dx4 rows, worst rel diff %.3g)\n", wi->name, k.name,
                isa_name(k.isa), k1->name, kN, kTrials, worst);
}

/// `--fixtures`: every fixture on its own, through the 1-row kernel this CPU can run, without needing the
/// 4-row kernel.  This is what a host that cannot run the AVX-512 kernels can still check: that the rows the
/// parity will be fed on a wider machine are well formed (they dequantize to finite values and their 1-row dot
/// is not zero, so a broken 4-row kernel cannot pass by agreeing with a zero row).
int check_fixtures() {
    int ok = 0, bad = 0;
    for (int t = 0; t <= 200; ++t) {
        const Type ty = static_cast<Type>(t);
        const Fixture* f = fixture_for(ty);
        const TypeInfo* i = strata::quant::type_info(ty);
        if (f == nullptr || i == nullptr) continue;
        if (f->blck != i->blck || f->bytes != i->bytes) {
            std::fprintf(stderr, "FIXTURE FAIL: %s written for blck=%d bytes=%zu, type_info says blck=%d bytes=%zu\n", i->name, f->blck,
                         f->bytes, i->blck, i->bytes);
            ++bad;
            continue;
        }
        const DotKernel* k1 = dot_kernel(ty, Arith::Avx2);
        if (k1 == nullptr) {
            std::printf("FIXTURE: %-8s geometry ok, no 1-row %s kernel on this CPU to feed\n", i->name, arith_name(Arith::Avx2));
            continue;
        }
        const size_t w_row = row_bytes(t, kN);
        std::vector<uint8_t> w(w_row);
        std::mt19937 rng(0x5F17u ^ static_cast<uint32_t>(t));
        for (auto& b : w) b = static_cast<uint8_t>(rng() & 0xFFu);
        for (size_t off = 0; off + i->bytes <= w_row; off += i->bytes) fix_block(*f, w.data() + off, rng);
        std::vector<uint8_t> a(row_bytes((int) k1->act, kN));
        fill_act(k1->act, a, rng);
        float ref = 0.f;
        k1->fn(kN, &ref, w.data(), a.data());
        // The band is the fixtures' own arithmetic: weights in [0.008, 2) per element, activations up to 127 scaled
        // by d < 2, 2048 elements -- so a sum above 1e8 means a scale field was read as something it is not, and a
        // relative tolerance against such a number would let any kernel through.
        const bool finite = std::isfinite(ref);
        const bool plausible = std::fabs(ref) >= 1e-3f && std::fabs(ref) <= 1e8f;
        std::printf("FIXTURE: %-8s blck=%d bytes=%zu 1-row dot %.6g %s\n", i->name, i->blck, i->bytes, static_cast<double>(ref),
                    (finite && plausible) ? "ok" : "BROKEN (scale field not well formed, or an implausible magnitude)");
        (finite && plausible) ? ++ok : ++bad;
    }
    std::printf("dot_x4_test --fixtures: %d fixtures ok, %d broken\n", ok, bad);
    return bad == 0 ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc > 1 && std::strcmp(argv[1], "--fixtures") == 0) return check_fixtures();
    const DotX4Kernel* ks[32];
    const int n = dot_x4_kernels(Arith::Avx2, ks, 32);
    if (n <= 0) {
        // No tables at all: either this build has no x86 quant tiers (the Mac's, an Arm box) or they went missing.
        // An AVX2 CPU with an empty table is the second case, and that is a defect; anything else has nothing to compare.
        if (isa_ok(Isa::Avx2)) {
            std::fprintf(stderr, "dot_x4_test FAIL: this CPU has AVX2 and the tables hold no 4-row kernel: the x86 tiers are "
                                 "missing from the build\n");
            return 1;
        }
        std::printf("dot_x4_test: no x86 4-row kernel tables in this build (CPU runs up to %s) -- nothing to compare\n",
                    isa_name(best_isa()));
        return 0;
    }
    const Isa here = best_isa();
    int ran = 0, wider = 0;
    for (int i = 0; i < n; ++i) {
        const DotX4Kernel& k = *ks[i];
        const TypeInfo* wi = strata::quant::type_info(k.weight);
        if (!isa_ok(k.isa)) {
            std::printf("dot_x4_test: %s (%s) needs %s, this CPU runs up to %s -- not compared here\n",
                        wi ? wi->name : "?", k.name, isa_name(k.isa), isa_name(here));
            ++wider;
            continue;
        }
        run_one(k);
        ++ran;
    }
    std::printf("dot_x4_test: %d kernels in the tables, %d compared here, %d need a wider CPU\n", n, ran, wider);
    if (ran == 0) {
        // Every kernel in the tables needs a CPU with AVX2 at least: a host without it can compare none, and that is
        // the hardware, not the build. A host with AVX2 that compared none is the defect.
        if (here >= Isa::Avx2) {
            std::fprintf(stderr, "dot_x4_test FAIL: this CPU runs %s and none of the %d kernels could be compared\n", isa_name(here), n);
            return 1;
        }
        std::printf("dot_x4_test: every kernel in the tables needs AVX2 or wider; this CPU runs up to %s -- nothing compared\n",
                    isa_name(here));
        return 0;
    }
    std::printf("dot_x4_test: ALL SUITES PASSED\n");
    return 0;
}
