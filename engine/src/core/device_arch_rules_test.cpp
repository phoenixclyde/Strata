// src/core/device_arch_rules_test.cpp - the gfx906 arch-and-wave rule; no GPU needed to test.
//
// The point of these cases is the negative control that hardware cannot supply here: this machine has exactly one
// GPU and it is a gfx906.  Passing a wave32 card in as data is the only way to show the rule bites.
#include "strata/core/device_arch_rules.hpp"

#include <cstdio>

static int fails = 0;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); ++fails; } } while (0)

int main() {
    using namespace strata::core;
    const std::string card = "GPU 0 (AMD Radeon VII, gfx906)";

    // the card this engine is for
    CHECK(gfx906_arch_problem("gfx906", 64, card).empty());
    // a wave32 card claiming to be gfx906 (a name override): wave check must still refuse it
    CHECK(!gfx906_arch_problem("gfx906", 32, card).empty());
    CHECK(gfx906_arch_problem("gfx906", 32, card).find("wave32") != std::string::npos);
    CHECK(gfx906_arch_problem("gfx906", 32, card).find("64-lane") != std::string::npos);
    // a different architecture entirely
    CHECK(!gfx906_arch_problem("gfx1100", 32, "GPU 0 (RX 7900 XT, gfx1100)").empty());
    CHECK(gfx906_arch_problem("gfx1100", 64, card).find("gfx906 only") != std::string::npos);
    // empty arch name (a runtime that cannot describe the card) is not silently accepted
    CHECK(!gfx906_arch_problem("", 64, card).empty());
    // the card description is carried through, so the message names the card the user has to hide
    CHECK(gfx906_arch_problem("gfx906", 32, "GPU 3 (Radeon 780M, gfx1103)").find("GPU 3") != std::string::npos);
    // the CUDA build compiles none of this; the header must still be harmless there
    CHECK(gfx906_arch_problem("gfx906", 64, card).size() == 0);

    if (fails == 0) std::puts("device_arch_rules: all cases pass");
    return fails == 0 ? 0 : 1;
}
