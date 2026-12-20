#!/usr/bin/env python3
"""AMD-only constructs in files the CUDA compiler reads.

`"v"` is an AMD VALU register in an asm constraint, `__builtin_amdgcn_*` is an AMD builtin, and
`__shfl_xor` / `__shfl_up` / `__shfl_down` are the pre-Volta spellings nvcc removed in CUDA 13.
Each of them is legal under hipcc and fatal under nvcc -- and the CUDA build takes ~40 minutes to
reach the point where it says so.  This reads the files instead.

The rule is lexical and deliberately simple: a construct is allowed when it sits inside a branch of
`#if` whose condition names a HIP marker (`__HIPCC__`, `__AMDGCN__`, `__gfx*`, `STRATA_HIP_GFX906`,
`STRATA_BUILD_HIP`, `GGML_USE_HIP`, `__HIP_PLATFORM_AMD__`, `STRATA_USE_HIP`), and not inside that
branch's `#else`.  A run-time flag does not count -- nvcc parses both arms of `if constexpr`.

Which files: the sources of the CUDA targets (strata_kernels, strata_pf_own, strata_pf_fp4,
strata_prefill), minus anything added inside `if(STRATA_HIP_GFX906)` / `if(STRATA_ENABLE_HIP)`,
plus every engine header they include.

    python tools/check_amd_only.py            # check the tree (also runs the self-test)
    python tools/check_amd_only.py --list     # print the file list it would read
    python tools/check_amd_only.py --verbose  # print every file, not only findings
"""
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MARKERS = ("__HIPCC__", "__AMDGCN__", "__gfx", "STRATA_HIP_GFX906", "STRATA_BUILD_HIP",
           "GGML_USE_HIP", "__HIP_PLATFORM_AMD__", "STRATA_USE_HIP",
           # W1440: canonical build_arch predicates (the sources no longer name the raw switches above)
           "STRATA_BUILD_GFX906", "STRATA_BUILD_WAVE64", "STRATA_BUILD_WAVE32",
           "STRATA_COMPILER_HIP", "STRATA_PASS_DEVICE_HIP")

CONSTRUCTS = (
    (re.compile(r'"=v"\s*\('), 'asm constraint "=v" (an AMD VALU register)'),
    (re.compile(r'"v"\s*\('), 'asm constraint "v" (an AMD VALU register)'),
    (re.compile(r"__builtin_amdgcn_"), "__builtin_amdgcn_* (an AMD builtin)"),
    (re.compile(r"\b__shfl_(?:xor|up|down)\s*\("), "__shfl_* without _sync (removed in CUDA 13)"),
    (re.compile(r"\b__ockl_"), "__ockl_* (an AMD device library)"),
)

TARGET_FILES = (
    ("engine/cmake/strata_gpu_engine.cmake", ("strata_kernels", "strata_prefill")),
    ("engine/cmake/backends/cuda.cmake", ("strata_pf_own", "strata_pf_fp4")),
)
HIP_BLOCKS = ("STRATA_HIP_GFX906", "STRATA_ENABLE_HIP", "STRATA_BUILD_HIP")


def _statements(text):
    """(statement text, inside_hip_block) for every add_library/target_sources call."""
    out, buf, depth, hip_stack = [], [], 0, []
    for raw in text.splitlines():
        line = raw.strip()
        if depth == 0 and not buf:
            if re.match(r"if\s*\(", line):
                hip_stack.append(any(m in line for m in HIP_BLOCKS))
                continue
            if re.match(r"endif\s*\(", line):
                if hip_stack:
                    hip_stack.pop()
                continue
        buf.append(raw)
        depth += raw.count("(") - raw.count(")")
        if depth <= 0 and buf:
            out.append(("\n".join(buf), any(hip_stack)))
            buf, depth = [], 0
    return out


def cuda_sources(root):
    srcs, missing = set(), []
    for rel, targets in TARGET_FILES:
        path = os.path.join(root, rel)
        if not os.path.exists(path):
            missing.append(rel)
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        for stmt, in_hip in _statements(text):
            head = stmt.strip().split("(")[0].strip()
            if head not in ("add_library", "target_sources"):
                continue
            target = stmt.split("(", 1)[1].strip().split()[0] if "(" in stmt else ""
            if target not in targets or in_hip:
                continue
            for m in re.finditer(r"(src/[A-Za-z0-9_./-]+\.(?:cu|cuh|cpp|hpp))", stmt):
                p = os.path.join(root, "engine", m.group(1))
                if os.path.exists(p):
                    srcs.add(os.path.normpath(p))
    return sorted(srcs), missing


INCLUDE = re.compile(r'^\s*#\s*include\s+"([^"]+)"')


def with_headers(root, files):
    """Add the engine headers those files include, recursively (third_party is not ours to fix)."""
    seen, queue = set(), list(files)
    inc_roots = [os.path.join(root, "engine", "include"), os.path.join(root, "engine", "src"),
                 os.path.join(root, "engine")]
    while queue:
        p = queue.pop()
        if p in seen:
            continue
        seen.add(p)
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        for _, line, hip in walk(text):
            if hip:
                continue
            m = INCLUDE.match(line)
            if not m:
                continue
            rel = m.group(1)
            for base in [os.path.dirname(p)] + inc_roots:
                cand = os.path.normpath(os.path.join(base, rel))
                if os.path.exists(cand) and "/third_party/" not in cand.replace("\\", "/"):
                    if cand not in seen:
                        queue.append(cand)
                    break
    return sorted(seen)


def strip_comments(text):
    """The same text with comments blanked out, line count unchanged.

    Prose is not code: this file's own neighbours explain `__builtin_amdgcn_fdot2` in a comment above
    the call, and the checker counted the explanation as a finding (W1330).  Strings and character
    literals are respected, so an asm string containing "//" survives.
    """
    out, i, n = list(text), 0, len(text)
    in_line = in_block = False
    quote = None
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_line:
            if c == "\n":
                in_line = False
            else:
                out[i] = " "
            i += 1
            continue
        if in_block:
            if c == "*" and nxt == "/":
                out[i] = out[i + 1] = " "
                in_block = False
                i += 2
                continue
            if c != "\n":
                out[i] = " "
            i += 1
            continue
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in "\"'":
            quote = c
            i += 1
            continue
        if c == "/" and nxt == "/":
            out[i] = out[i + 1] = " "
            in_line = True
            i += 2
            continue
        if c == "/" and nxt == "*":
            out[i] = out[i + 1] = " "
            in_block = True
            i += 2
            continue
        i += 1
    return "".join(out)


def walk(text, derived=()):
    """(line number, line, inside_a_HIP_branch) for every line of a file.

    A condition that names a macro this file defines inside a HIP branch counts as a HIP guard too
    (`STRATA_F16_DEVICE` is 1 only when __HIPCC__ and a gfx11 target), which is how an indirect family
    switch is read without teaching the checker what each switch means.  Defines are collected as the
    file is walked, so a macro is known from the line that defines it onward.  `#else` of a HIP guard
    is not guarded -- that is the branch a CUDA build takes.
    """
    stack, names = [], list(derived)
    for i, line in enumerate(text.splitlines(), 1):
        s = line.lstrip()
        if s.startswith("#"):
            directive = s[1:].lstrip()
            word = re.match(r"[a-z]+", directive)
            word = word.group(0) if word else ""
            hip = MARKERS + tuple(names)
            if word in ("if", "ifdef", "ifndef"):
                stack.append([any(m in directive for m in hip), False])
                yield i, line, False
                continue
            if word == "elif" and stack:
                if any(m in directive for m in hip):
                    stack[-1] = [True, False]
                elif stack[-1][0]:
                    stack[-1][1] = True
                yield i, line, False
                continue
            if word == "else" and stack:
                stack[-1][1] = not stack[-1][1]
                yield i, line, False
                continue
            if word == "endif" and stack:
                stack.pop()
                yield i, line, False
                continue
            if word == "define" and any(f[0] and not f[1] for f in stack):
                m = re.match(r"define\s+([A-Za-z_][A-Za-z0-9_]*)", directive)
                if m and m.group(1) not in names:
                    names.append(m.group(1))
                yield i, line, True
                continue
        yield i, line, any(f[0] and not f[1] for f in stack)


def scan_text(text, derived=()):
    """[(line number, construct label, line)] for AMD-only constructs outside every HIP branch."""
    hits = []
    for i, line, hip in walk(strip_comments(text), derived):
        if hip:
            continue
        for rx, label in CONSTRUCTS:
            if rx.search(line):
                hits.append((i, label, line.strip()[:120]))
                break
    return hits


def check(root=ROOT, verbose=False):
    files, missing = cuda_sources(root)
    if not files:
        print("check_amd_only: no CUDA source lists found (%s); nothing to read"
              % (", ".join(missing) or "engine/cmake"))
        return 0
    files = with_headers(root, files)
    bad = 0
    for p in files:
        with open(p, encoding="utf-8", errors="replace") as f:
            hits = scan_text(f.read())
        rel = os.path.relpath(p, root).replace("\\", "/")
        if hits:
            bad += len(hits)
            for line, label, text in hits:
                print("%s:%d: %s\n    %s" % (rel, line, label, text))
        elif verbose:
            print("  ok %s" % rel)
    print("check_amd_only: %d file(s) read, %d finding(s)%s"
          % (len(files), bad, "" if bad else " -- every AMD-only construct sits behind a HIP guard"))
    return 1 if bad else 0


FIXTURES = (
    ("unguarded asm", 'asm("v_mov_b32_dpp %0" : "=v"(d) : "v"(s));\n', 1),
    ("unguarded builtin", "return __builtin_amdgcn_fdot2(a, b, c, false);\n", 1),
    ("unguarded shuffle", "v += __shfl_xor(v, 8);\n", 1),
    ("guarded asm", "#if defined(__HIPCC__)\nasm(\"x\" : \"=v\"(d));\n#endif\n", 0),
    ("guarded builtin", "#if defined(STRATA_HIP_GFX906)\n__builtin_amdgcn_fdot2(a,b,c,0);\n#endif\n", 0),
    ("the #else of a guard is not guarded",
     "#if defined(__HIPCC__)\n#else\nasm(\"x\" : \"=v\"(d));\n#endif\n", 1),
    ("a macro defined inside a HIP branch guards too",
     "#if defined(__HIPCC__) && defined(__gfx1100__)\n#define F16_DEV 1\n#else\n#define F16_DEV 0\n#endif\n"
     "#if F16_DEV\n__builtin_amdgcn_wave_barrier();\n#endif\n", 0),
    ("... and that macro is 0 elsewhere, so it does not hide an unguarded one",
     "#if defined(__HIPCC__)\n#define F16_DEV 1\n#endif\n__builtin_amdgcn_wave_barrier();\n", 1),
    ("an inner HIP guard survives an outer #else",
     "#if defined(_WIN32)\n#else\n#if defined(__HIPCC__)\nasm(\"x\" : \"=v\"(d));\n#endif\n#endif\n", 0),
)


def selftest():
    bad = 0
    for name, text, want in FIXTURES:
        tmp = tempfile.NamedTemporaryFile("w", suffix=".cu", delete=False, encoding="utf-8")
        try:
            tmp.write(text)
            tmp.close()
            got = len(scan_text(open(tmp.name, encoding="utf-8").read()))
        finally:
            os.unlink(tmp.name)
        if got != want:
            bad += 1
            print("  SELFTEST FAIL %-42s expected %d finding(s), got %d" % (name, want, got))
    print("check_amd_only selftest: %d/%d" % (len(FIXTURES) - bad, len(FIXTURES)))
    return bad


def main(argv):
    if "--list" in argv:
        files, _ = cuda_sources(ROOT)
        for p in with_headers(ROOT, files):
            print(os.path.relpath(p, ROOT).replace("\\", "/"))
        return 0
    rc_self = selftest()
    rc = check(ROOT, verbose="--verbose" in argv)
    return 1 if (rc or rc_self) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
