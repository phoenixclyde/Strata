// include/strata/core/device_arch_rules.hpp - the gfx906 build's arch-and-wave rule as a pure function (no GPU needed to test).
//
// #1728: the gfx906 engine's kernels assume 64-lane waves.  A wave32 card would either fault or, worse, compute
// wrong numbers quietly.  The check used to live only in generate.cpp's main path (printed and returned 2), so
// `strata --device-info` / `strata-device --list-devices` and every other tool that reaches the same binary said
// nothing and went on.  W1265/P1294 moved it behind gpu_arch_problem(), which every entry point already asks;
// this header is the part of that answer that does not need a device.
#pragma once

#include <string>

namespace strata::core {

/// Empty when this card can run the gfx906 engine; otherwise the sentence that says why not.
/// `card` is the caller's description ("GPU 0 (AMD Radeon VII, gfx906)"), so the message points at the card.
inline std::string gfx906_arch_problem(const std::string& arch, int warp_size, const std::string& card) {
    if (arch != "gfx906")
        return card + " is not gfx906; this Strata engine was compiled for gfx906 only (use the ready-made engine "
                      "for this card, or hide the card with HIP_VISIBLE_DEVICES)";
    if (warp_size != 64)
        return card + " runs wave" + std::to_string(warp_size) +
               "; this engine's gfx906 kernels need 64-lane waves (use the ready-made wave32 engine for this card, "
               "or hide the card with HIP_VISIBLE_DEVICES)";
    return "";
}

}  // namespace strata::core
