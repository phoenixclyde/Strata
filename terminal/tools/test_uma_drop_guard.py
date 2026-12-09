"""The shared-memory page drop (STRATA_UMA_DROP_PAGES) runs and prints only in a Linux CUDA build.

src/program/generate.cpp gives the GGUF's cached expert pages back on a GPU that reports cudaDevAttrIntegrated (the DGX Spark).
The same attribute is true on AMD APUs under HIP and on every Mac under the Metal layer, the gfx906 layer has no such attribute,
and Windows has no page drop, so the whole block (the call and its log line) must sit inside the one guard that excludes them.

The check reads the guard's *meaning*, not its spelling (W1329): a rebase renamed the tree's HIP macro
(STRATA_USE_HIP/STRATA_HIP_GFX906 -> STRATA_BUILD_HIP, the family answer build_arch.hpp derives) and this test
went red while the guard was still right.  A rename must not fail it; a lost exclusion must.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT.parent / "engine" / "src" / "program" / "generate.cpp"
MARK = "// SPARK-UMA-DROP"
HIP_MACROS = ("STRATA_BUILD_HIP", "STRATA_USE_HIP", "STRATA_HIP_GFX906", "STRATA_HIP_BUILD")


def guarded_span(lines):
    """(first, last) line index of the guarded block: the `#if` and the `#endif` that closes it.

    Both ends carry the mark, so the pair is found in either direction and the nesting is counted
    between them: a nested `#if` inside the block must not end the span early.
    """
    opens = [i for i, l in enumerate(lines) if re.match(r"#\s*if", l.lstrip()) and MARK in l]
    closes = [i for i, l in enumerate(lines) if re.match(r"#\s*endif", l.lstrip()) and MARK in l]
    if len(opens) != 1:
        raise AssertionError("expected one `#if ... %s`, found %d" % (MARK, len(opens)))
    start = opens[0]
    depth = 0
    for i in range(start, len(lines)):
        s = lines[i].lstrip()
        if re.match(r"#\s*if", s):
            depth += 1
        elif re.match(r"#\s*endif", s):
            depth -= 1
            if depth == 0:
                if closes and i not in closes:
                    raise AssertionError("the guard closes at line %d, which does not carry %s" % (i + 1, MARK))
                return start, i
    raise AssertionError("the guard has no matching #endif")


class UmaDropGuard(unittest.TestCase):
    def setUp(self):
        self.lines = GEN.read_text(encoding="utf-8").splitlines()

    def test_guard_present_once(self):
        guarded_span(self.lines)   # one #if carrying the mark, and it closes

    def test_guard_excludes_hip_metal_and_windows(self):
        first, _ = guarded_span(self.lines)
        guard = self.lines[first]
        # the line's #if condition, without the trailing comment
        cond = guard.split(MARK)[0]
        self.assertIn("__linux__", cond, "the drop must not compile on Windows: %s" % guard.strip())
        self.assertIn("STRATA_GPU_METAL", cond, "the drop must not compile under Metal: %s" % guard.strip())
        negated = [m for m in HIP_MACROS if re.search(r"!\s*defined\s*\(\s*%s\s*\)" % m, cond)]
        self.assertTrue(negated, "the drop must not compile under HIP (one of %s, negated): %s"
                        % (", ".join(HIP_MACROS), guard.strip()))

    def test_call_and_line_inside_the_guard(self):
        first, last = guarded_span(self.lines)
        for needle in ("drop_cached_pages(", "holds every expert, so the", "getenv(\"STRATA_UMA_DROP_PAGES\")"):
            at = [i for i, l in enumerate(self.lines) if needle in l]
            self.assertTrue(at, needle)
            for i in at:
                self.assertTrue(first < i < last, f"{needle!r} at line {i + 1} is outside the Linux-CUDA guard ({first + 1}-{last + 1})")

    def test_line_only_when_pages_were_given_back(self):
        first, last = guarded_span(self.lines)
        block = "\n".join(self.lines[first:last + 1])
        self.assertRegex(block, r"if \(freed > 0\)\s*\n\s*std::fprintf\(stderr, \"strata serve: this GPU shares")


if __name__ == "__main__":
    unittest.main()
