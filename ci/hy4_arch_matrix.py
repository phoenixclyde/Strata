#!/usr/bin/env python3
"""hy4_arch_matrix.py - the capability macros a target ends up with, computed by the preprocessor.

Why this exists (W1374/P1618): `hy4_gpu.h` decides `HY4_MMA` (matrix-core kernels built) and
`HY4_DEV_WMMA` (this target has WMMA) from arch macros.  For gfx906 that pair is (1, 0): the kernels
build, and every `wmma_f16()` in them compiles to `return c`.  Attention then computes zeros and the
model answers any prompt with one fixed string, silently.  Reading the two #if blocks was not enough
to see it -- the old "no WMMA list" named RDNA2 only, which reads like "the rest are fine".  So this
runs the *real* preprocessor over the real header for a row of targets and judges the resulting
table: for every target, either it has WMMA, or it is routed to the RDNA2 path, or the build refuses
it.  A table cell that is none of those three is the defect.

The check is mechanical and cheap: `clang -E -dM` (or gcc) with stub headers, no GPU, no link, no
HIP toolchain.  It is not a text search, so it cannot be fooled by a comment that says the right
thing, and it needs no list of archs to be maintained here -- the archs it probes are the row labels,
the answer comes from the header itself.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HEADER = os.path.join(ROOT, "engine", "src", "hy4flash", "run", "hy4_gpu.h")

# The rows of the table.  Every one is an arch this project has been asked about or builds for:
# gfx906/90a are ours and the CDNA parts, gfx103x is the RDNA2 lane the header names, gfx11xx/gfx12xx
# are the reference lanes, gfx101x is RDNA1 (also WMMA-less, and also not in the header's list).
ARCHS = ["gfx900", "gfx906", "gfx908", "gfx90a", "gfx1010", "gfx1012", "gfx1030", "gfx1036",
         "gfx1100", "gfx1103", "gfx1151", "gfx1200", "gfx1201"]
KEYS = ("HY4_MMA", "HY4_DEV_WMMA", "HY4_RDNA2", "HY4_GFX12", "HY4_HAVE_SDOT4")

STUBS = {
    "hip/hip_fp16.h": "",
    "hip/hip_runtime.h": "",
    "cstdint": "",
    "cstring": "",
    "cstdlib": "",
    "atomic": "",
}


def find_cc():
    for cand in (os.environ.get("HY4_CC"), "clang", "gcc", "cc"):
        if cand and shutil.which(cand):
            return shutil.which(cand)
    return None


def make_stubs(d):
    for rel, body in STUBS.items():
        p = os.path.join(d, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)


def probe(cc, header, arch, device_pass=True):
    """-> (macros dict, error text or None).  device_pass=False is the host pass: no arch macro."""
    d = tempfile.mkdtemp(prefix="hy4m_")
    try:
        make_stubs(d)
        tu = os.path.join(d, "tu.cpp")
        with open(tu, "w", encoding="utf-8") as f:
            f.write('#include "%s"\n' % os.path.abspath(header).replace("\\", "/"))
        cmd = [cc, "-x", "c++", "-E", "-dM", "-nostdinc", "-I", d]
        if device_pass:
            cmd.append("-D__HIP_DEVICE_COMPILE__=1")
            cmd.append("-D__%s__=1" % arch)
        cmd.append(tu)
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            return {}, (r.stderr or r.stdout or "?").strip()
        got = {}
        for line in r.stdout.splitlines():
            m = re.match(r"#define (%s) (\d+)$" % "|".join(KEYS), line.strip())
            if m:
                got[m.group(1)] = int(m.group(2))
        return got, None
    finally:
        shutil.rmtree(d, ignore_errors=True)


def probe_unguarded(cc, header, arch):
    """Same target with the refusals cut out: what the macros WOULD be, so a refusal can be judged.

    A refusal is only defensible for a target that really has no WMMA, and while the guard fires the
    preprocessor never reaches the defines.  Removing the `#error` line is the only way to ask.
    """
    d = tempfile.mkdtemp(prefix="hy4u_")
    try:
        with open(header, encoding="utf-8", errors="replace") as f:
            text = f.read()
        lines = [("// " + ln) if ln.lstrip().startswith("#error") else ln for ln in text.splitlines()]
        p = os.path.join(d, "unguarded.h")
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return probe(cc, p, arch, device_pass=True)[0]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def verdict(macros, err):
    """One table cell: wmma | rdna2 | refused | broken | unknown."""
    if err is not None:
        # a refusal is only a refusal if it says why; anything else is a different build error and
        # must not be counted as the guard doing its job
        return "refused" if "has no WMMA" in err else "error"
    if not all(k in macros for k in ("HY4_MMA", "HY4_DEV_WMMA", "HY4_RDNA2")):
        return "unknown"
    if macros["HY4_MMA"] and macros["HY4_DEV_WMMA"]:
        return "wmma"
    if macros["HY4_RDNA2"] and not macros["HY4_MMA"]:
        return "rdna2"
    if macros["HY4_MMA"] and not macros["HY4_DEV_WMMA"]:
        return "broken"          # the P1618 cell: kernels exist, WMMA does not
    return "no-mma"


def judge(cc, header, archs=ARCHS, quiet=False):
    """-> (ok, rows, fails).  rows: [(arch, verdict, macros, err)]."""
    rows, fails = [], []
    for arch in archs:
        got, err = probe(cc, header, arch, device_pass=True)
        v = verdict(got, err)
        rows.append((arch, v, got, err))
        if v == "broken":
            fails.append("%s: HY4_MMA=%d HY4_DEV_WMMA=%d with no refusal -- the matrix-core kernels "
                         "build and wmma_f16() returns c (silent zeros)" %
                         (arch, got.get("HY4_MMA", -1), got.get("HY4_DEV_WMMA", -1)))
        elif v in ("error", "unknown"):
            fails.append("%s: %s" % (arch, (err or "macros not defined").splitlines()[0][:200]))
    # Invariants that hold over the whole row set, not per cell.
    for arch, v, got, err in rows:
        if v == "refused":
            bare = probe_unguarded(cc, header, arch)
            if bare.get("HY4_DEV_WMMA") == 1 and bare.get("HY4_RDNA2") == 0:
                fails.append("%s: refused although this target HAS WMMA (HY4_DEV_WMMA=1) -- the guard "
                             "is too wide; it would refuse a lane that works" % arch)
        if v == "rdna2" and not arch.startswith("gfx103"):
            fails.append("%s: routed to the RDNA2 kernels, which are wave32 sdot4 code; this target is "
                         "not RDNA2 (only gfx103x is)" % arch)
        if v == "wmma" and not (arch.startswith("gfx11") or arch.startswith("gfx12")):
            fails.append("%s: claims WMMA (HY4_DEV_WMMA=1) -- only gfx11xx/gfx12xx have it" % arch)
    # A guard that also fires in the host pass would break every build, including the good ones.
    for arch in ("gfx906", "gfx1100"):
        got, err = probe(cc, header, arch, device_pass=False)
        if err is not None:
            fails.append("%s host pass: the header refuses to compile there too (%s) -- the guard must "
                         "be device-pass only, since only that pass knows the target" %
                         (arch, err.splitlines()[0][:160]))
    if not quiet:
        print("%-9s %-8s %s" % ("target", "verdict", "MMA/DEV_WMMA/RDNA2/GFX12/SDOT4"))
        for arch, v, got, err in rows:
            vals = "/".join(str(got.get(k, "-")) for k in KEYS[:5]) if got else "-"
            print("%-9s %-8s %s" % (arch, v, vals))
    return (not fails), rows, fails


# ---------------------------------------------------------------------------------------- fixtures
GOOD = """#pragma once
#define HY4_COLD_API 1
#if defined(__CUDACC__)
#define HY4_MMA 1
#else
#ifndef HY4_CUDA
#define HY4_CUDA 0
#endif
#if defined(__gfx1030__) || defined(__gfx1036__)
#undef HY4_MMA
#define HY4_MMA 0
#define HY4_RDNA2 1
#endif
#ifndef HY4_RDNA2
#define HY4_RDNA2 0
#endif
#ifndef HY4_MMA
#if HY4_RDNA2
#define HY4_MMA 0
#else
#define HY4_MMA 1
#endif
#endif
#if defined(__gfx1200__)
#define HY4_GFX12 1
#else
#define HY4_GFX12 0
#endif
#if defined(__gfx1100__) || defined(__gfx1200__)
#define HY4_DEV_WMMA 1
#else
#define HY4_DEV_WMMA 0
#endif
#if defined(__gfx906__)
#define HY4_HAVE_SDOT4 1
#else
#define HY4_HAVE_SDOT4 0
#endif
#if defined(__HIP_DEVICE_COMPILE__) && HY4_MMA && !HY4_DEV_WMMA && !HY4_RDNA2
#error "hy4: this target has no WMMA (gfx906/gfx908/gfx90a) but HY4_MMA is on"
#endif
#endif
"""


def fixture(tmp, name, text):
    p = os.path.join(tmp, name + ".h")
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def selftest():
    cc = find_cc()
    if not cc:
        print("SELF-TEST FAIL: no C preprocessor (clang/gcc/cc) -- cannot run at all")
        return 1
    tmp = tempfile.mkdtemp(prefix="hy4fx_")
    bad = 0
    archs = ["gfx906", "gfx1030", "gfx1100"]
    cases = [
        ("current shape", GOOD, True),
        # the P1618 defect itself: the guard removed
        ("no guard", GOOD.replace('''#if defined(__HIP_DEVICE_COMPILE__) && HY4_MMA && !HY4_DEV_WMMA && !HY4_RDNA2
#error "hy4: this target has no WMMA (gfx906/gfx908/gfx90a) but HY4_MMA is on"
#endif''', ""), False),
        # a guard that forgets it is device-pass only: every host compile would fail
        ("guard in the host pass too", GOOD.replace(
            "#if defined(__HIP_DEVICE_COMPILE__) && HY4_MMA", "#if HY4_MMA"), False),
        # gfx906 smuggled into the RDNA2 list -- the "fix" that would route a wave64 card to wave32
        ("gfx906 as RDNA2", GOOD.replace("defined(__gfx1030__) ||", "defined(__gfx906__) || defined(__gfx1030__) ||"),
         False),
        # gfx906 claiming WMMA
        ("gfx906 claims WMMA", GOOD.replace("#if defined(__gfx1100__) || defined(__gfx1200__)",
                                            "#if defined(__gfx1100__) || defined(__gfx1200__) || defined(__gfx906__)"),
         False),
        # a guard so wide it refuses a target that does have WMMA
        ("guard refuses everything", GOOD.replace("&& !HY4_DEV_WMMA && !HY4_RDNA2", ""), False),
    ]
    for name, text, want in cases:
        p = fixture(tmp, re.sub(r"\W+", "_", name), text)
        ok, _, fails = judge(cc, p, archs=archs, quiet=True)
        if ok != want:
            print("FAIL fixture %r: judge=%s want=%s  %s" % (name, ok, want, "; ".join(fails[:2])[:300]))
            bad += 1
    shutil.rmtree(tmp, ignore_errors=True)
    print("%d fixtures, %d failed" % (len(cases), bad))
    return 1 if bad else 0


def main(argv):
    # --header PATH judges a different copy of the header; it exists so that "the check would have
    # caught the original defect" can be measured against the pre-fix file instead of asserted.
    if "--self-test" in argv or "--selftest" in argv:
        return selftest()
    cc = find_cc()
    if not cc:
        print("FAIL: no C preprocessor (clang/gcc/cc); cannot verify the arch matrix")
        return 1
    header = HEADER
    for i, a in enumerate(argv):
        if a == "--header" and i + 1 < len(argv):
            header = argv[i + 1]
    ok, rows, fails = judge(cc, header)
    n_broken = sum(1 for _, v, _, _ in rows if v == "broken")
    print("%d targets, %d refused, %d without WMMA and not refused, %d failures"
          % (len(rows), sum(1 for _, v, _, _ in rows if v == "refused"), n_broken, len(fails)))
    for f in fails:
        print("  FAIL " + f)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
