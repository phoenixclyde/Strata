#!/usr/bin/env python3
"""W1439: gfx906 build-contract gate.

The gfx906 build is a hybrid: CMake sees STRATA_ENABLE_CUDA=ON (it compiles the CUDA-shaped
targets), the source sees STRATA_HIP_GFX906=1, the host .cpp pass has no __HIPCC__, and
STRATA_USE_HIP (wave32 RDNA only) is deliberately undefined.  Three different spellings of
"this is AMD/HIP" therefore disagree on gfx906, and a guard written in one spelling silently
compiles the wrong arm (or nothing at all).  This gate reads the *actual* gfx906 configure
(build.ninja: per-TU rule + DEFINES + FLAGS) and checks, mechanically:

  CONTRACT  every gfx906 TU carries STRATA_HIP_GFX906=1, STRATA_HIP_BUILD=1 and
            __HIP_PLATFORM_AMD__=1, and never STRATA_USE_HIP; every HIP TU carries
            --offload-arch=gfx906.
  RAW       a compiled source's preprocessor condition may not name the legacy/raw backend
            switches STRATA_USE_HIP / STRATA_ENABLE_HIP / STRATA_ENABLE_CUDA; the canonical
            names are STRATA_BUILD_HIP / STRATA_BUILD_GFX906 / STRATA_BUILD_WAVE32
            (include/strata/core/build_arch.hpp, force-included into every TU).
  DEAD      a conditional chain that is certainly false under the TU's real macro set and
            mentions a backend switch (STRATA_USE_HIP / __HIPCC__ / STRATA_HIP_GFX906 /
            STRATA_ENABLE_*) is a hidden arm; it must be explicitly canonical (a wave32-only
            or NVIDIA-only condition) or listed in the allow file with a reason.
  COVER    every engine/src/*.{c,cc,cpp,cu} is either compiled by the gfx906 build or listed
            as excluded in the allow file with a reason.  A new file nobody wired in fails
            instead of silently not existing on gfx906.

The allow file (ci/GFX906_GUARD_ALLOW.tsv) is keyed by <kind>\t<key>\t<reason>; line numbers
are never part of a key: DEAD/RAW keys use <file>::<whitespace-normalised condition>#<n>
(the n-th occurrence of that exact condition text in the file), so edits above do not rot it.

Usage:
  gfx906_guard_gate.py --build-ninja build.ninja --engine ../engine
  gfx906_guard_gate.py --build-ninja build.ninja --engine ../engine --write-allow
  gfx906_guard_gate.py --self-test
"""
import argparse
import os
import re
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ALLOW = os.path.join(HERE, "GFX906_GUARD_ALLOW.tsv")

SRC_EXTS = (".c", ".cc", ".cpp", ".cu")
HOST_EXTS = (".c", ".cc", ".cpp")

# W1440: every raw vendor/project selector that must not appear in a condition of a gfx906-compiled source.
# The canonical answers live only in include/strata/core/build_arch.hpp (STRATA_BUILD_* / STRATA_COMPILER_* /
# STRATA_PASS_* / STRATA_HAS_HIP_RUNTIME).  A build/arch question asks STRATA_BUILD_*, never one of these; a
# compiler-pass question asks STRATA_COMPILER_*/STRATA_PASS_*, never the raw vendor macro.
BACKEND_TOKENS = ("STRATA_USE_HIP", "STRATA_ENABLE_HIP", "STRATA_ENABLE_CUDA", "__HIPCC__",
                  "STRATA_HIP_GFX906", "STRATA_BUILD_HIP", "STRATA_BUILD_WAVE32", "STRATA_BUILD_GFX906",
                  "STRATA_BUILD_WAVE64", "STRATA_BUILD_NVIDIA", "__HIP_PLATFORM_AMD__", "GGML_USE_HIP")
RAW_TOKENS = ("STRATA_USE_HIP", "STRATA_ENABLE_HIP", "STRATA_ENABLE_CUDA",
              "STRATA_HIP_GFX906", "STRATA_HIP_BUILD", "__HIP_PLATFORM_AMD__", "GGML_USE_HIP",
              "__HIPCC__", "__HIP_DEVICE_COMPILE__", "__CUDACC__", "__CUDA_ARCH__", "__NVCC__", "__NVPTX__")
PROJECT_PREFIXES = ("STRATA_", "INK_", "GGML_", "Q4LITE_", "FB_", "FNX_", "NEMOCHONK_", "HY4_", "KQP_")
DEFAULT_REGISTRY = os.path.join(HERE, "GFX906_MACRO_REGISTRY.tsv")

# gfx906 macro truth table, from the production build.ninja (W1439 evidence):
#   DEFINES: -DSTRATA_HIP_BUILD=1 -DSTRATA_HIP_GFX906=1 -D__HIP_PLATFORM_AMD__=1 ... (CXX and HIP TUs)
#   -include /src/engine/include/strata/core/build_arch.hpp
#   STRATA_USE_HIP is absent; __HIPCC__ is compiler-defined for HIP TUs (.cu), not for host CXX.
BASE_DEFINES = {
    "STRATA_HIP_GFX906": "1", "STRATA_HIP_BUILD": "1", "__HIP_PLATFORM_AMD__": "1",
    "STRATA_BUILD_GFX906": "1", "STRATA_BUILD_HIP": "1", "STRATA_BUILD_WAVE64": "1",
}


def norm(t):
    t = re.sub(r"//.*$", "", t)
    t = re.sub(r"/\*.*?\*/", "", t)
    return re.sub(r"\s+", "", t).strip()


def parse_defines(s):
    d = {}
    for m in re.finditer(r"-D([A-Za-z_]\w*)(?:=(\S+))?", s):
        d[m.group(1)] = m.group(2) if m.group(2) is not None else "1"
    return d


def parse_ninja(path):
    """-> list of dicts {rel, rule, hip, defines, flags} for every build edge with an engine source."""
    out = []
    cur = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\n")
            m = re.match(r"^build (\S+): (\S+) (.*)$", line)
            if m:
                cur = None
                rule = m.group(2)
                ins = [x for x in m.group(3).split() if not x.startswith("|")]
                src = None
                for x in ins:
                    if re.search(r"\.(?:c|cc|cpp|cu)$", x):
                        src = x
                        break
                if src is not None:
                    cur = {"obj": m.group(1), "rule": rule, "src": src,
                           "defines": "", "flags": "", "includes": ""}
                    out.append(cur)
                continue
            if cur is not None:
                if line.startswith("  DEFINES ="):
                    cur["defines"] = line.split("=", 1)[1].strip()
                elif line.startswith("  FLAGS ="):
                    cur["flags"] = line.split("=", 1)[1].strip()
                elif line.startswith("  INCLUDES ="):
                    cur["includes"] = line.split("=", 1)[1].strip()
                elif line.startswith("build ") or line.startswith("rule ") or line.startswith("default "):
                    cur = None
    # keep only engine sources and normalise the path to engine-relative
    res = {}
    for e in out:
        s = e["src"].replace("\\", "/")
        if "/engine/" in s:
            rel = s.split("/engine/", 1)[1]
        elif s.startswith("engine/"):
            rel = s[len("engine/"):]
        else:
            continue
        if not rel.startswith("src/"):
            continue
        hip = "HIP_COMPILER" in e["rule"] or "--offload-arch" in e["flags"]
        d = parse_defines(e["defines"])
        res[rel] = {"rel": rel, "rule": e["rule"], "hip": hip, "defines": d,
                    "flags": e["flags"], "includes": e["includes"]}
    return res


# ------------------------------------------------------------------ preprocessor parser
def logical_lines(text):
    """[(start_line_no, joined_text)] with backslash continuations joined and comments stripped."""
    raw = text.splitlines()
    out, i = [], 0
    while i < len(raw):
        start, t = i + 1, raw[i]
        while t.rstrip().endswith("\\") and i + 1 < len(raw):
            i += 1
            t = t.rstrip()[:-1] + " " + raw[i]
        # strip C comments conservatively (conditions never contain string literals with //)
        t = re.sub(r"/\*.*?\*/", " ", t)
        t = re.sub(r"//.*$", "", t)
        out.append((start, t))
        i += 1
    return out


def eval_cond(expr, defines):
    """3-valued evaluation of a preprocessor condition: True / False / None (unknown)."""
    s = expr.strip()
    if not s:
        return None
    # device-pass / capability predicates are true only in a pass or include layout we do not model here.
    if re.search(r"STRATA_PASS_DEVICE|STRATA_CUDA_ARCH|STRATA_HAS_HIP_RUNTIME|__HIP_DEVICE_COMPILE__|__CUDA_ARCH__", s):
        return None
    # defined X / defined(X)
    def _def(m):
        return "1" if m.group(1) in defines else "0"
    s = re.sub(r"\bdefined\s*\(\s*([A-Za-z_]\w*)\s*\)", _def, s)
    s = re.sub(r"\bdefined\s+([A-Za-z_]\w*)", _def, s)
    # __has_* cannot be known statically
    if "__has_" in s:
        return None
    # replace numeric literals (including 1ULL etc.)
    s = re.sub(r"\b(\d+)[uUlL]+\b", r"\1", s)
    # identifiers
    def _id(m):
        name = m.group(0)
        if name in ("and", "or", "not", "True", "False"):
            return name
        if name in defines:
            v = defines[name]
            if v is None or v == "":
                return "0"
            vs = str(v).strip('"')
            if re.fullmatch(r"\d+", vs):
                return vs
            return "0" if vs == "0" else "1"
        if name.startswith("__"):
            return "__UNKNOWN__"          # compiler/runtime defined (e.g. __HIP_DEVICE_COMPILE__)
        if re.fullmatch(r"[A-Za-z_]\w*", name):
            return "0"                    # C preprocessor: undefined identifier in #if is 0
        return "__UNKNOWN__"
    # if followed by '(' and not a known function-like operator -> unknown
    if re.search(r"\b[A-Za-z_]\w*\s*\(", s):
        # allow defined removed above; any remaining call is unknown
        return None
    s = re.sub(r"\b[A-Za-z_]\w*\b", _id, s)
    if "__UNKNOWN__" in s:
        return None
    s = s.replace("&&", " and ").replace("||", " or ")
    s = re.sub(r"!(?!=)", " not ", s)
    try:
        return bool(eval(s, {"__builtins__": {}}, {}))
    except Exception:
        return None


def _positive_defined(tok, cond):
    """True when cond names defined(tok) somewhere and it is not negated (! defined(tok))."""
    for m in re.finditer(r"defined\s*\(\s*%s\s*\)" % re.escape(tok), cond):
        k = m.start() - 1
        while k >= 0 and cond[k] in " \t":
            k -= 1
        if k < 0 or cond[k] != "!":
            return True
    return False


def suspicious_dead(cond, host):
    """A dead chain is suspicious only if it kills code gfx906 expects to compile.

    Intentional dead arms (== wave32-only or NVIDIA/feature-only) are excluded:
      - !defined(STRATA_BUILD_HIP) / !defined(STRATA_BUILD_WAVE32) style negations: NVIDIA/wave32 lanes
      - feature switches that are simply off (STRATA_Q4_OPT, STRATA_HAVE_Q4S, _WIN32, CUDART_VERSION, ...)
    What remains suspicious is a condition that names a backend switch as a POSITIVE requirement:
      - legacy raw STRATA_USE_HIP / STRATA_ENABLE_* (a gfx906 build defines neither)
      - __HIPCC__ in a host TU (the host compiler never defines it)
      - STRATA_HIP_GFX906 / STRATA_BUILD_GFX906 positively (would be true here; dead means another
        term is an impossible combination)
    """
    for tok in RAW_TOKENS:
        if _positive_defined(tok, cond):
            return True
    for tok in ("STRATA_BUILD_GFX906",):
        if _positive_defined(tok, cond):
            return True
    return False


def scan_guards(text, defines, host):
    """Return (dead_backend_chains, raw_conditions) for one source.

    dead_backend_chains: [(line_no, condition_text)] - #if/#elif chains that are certainly
    false, have no #else, contain a body, and mention a backend switch.
    raw_conditions: [(line_no, condition_text)] - preprocessor lines naming a raw macro.
    """
    lines = logical_lines(text)
    stack = []
    dead, raw = [], []
    seen = {}

    def key_for(cond):
        k = norm(cond)
        seen[k] = seen.get(k, 0) + 1
        return k + "#%d" % seen[k]

    for ln, t in lines:
        st = t.strip()
        m = re.match(r"^#\s*(if|ifdef|ifndef|elif|else|endif)\b(.*)$", st)
        if not m:
            continue
        kw, rest = m.group(1), m.group(2).strip()
        if kw in ("if", "ifdef", "ifndef"):
            if kw == "ifdef":
                cond = "defined(%s)" % rest
            elif kw == "ifndef":
                cond = "!defined(%s)" % rest
            else:
                cond = rest
            stack.append({"start": ln, "conds": [(ln, cond)], "else": False, "seen": {}})
            if any(re.search(r"\b%s\b" % x, cond) for x in RAW_TOKENS):
                raw.append((ln, cond))
        elif kw == "elif":
            if stack:
                stack[-1]["conds"].append((ln, rest))
                if any(re.search(r"\b%s\b" % x, rest) for x in RAW_TOKENS):
                    raw.append((ln, rest))
        elif kw == "else":
            if stack:
                stack[-1]["else"] = True
        elif kw == "endif":
            if not stack:
                continue
            fr = stack.pop()
            if fr["else"]:
                continue
            vals = [(ln0, c, eval_cond(c, defines)) for ln0, c in fr["conds"]]
            if vals and all(v is False for _, _, v in vals):
                cond_txt = " || ".join(c for _, c, _ in vals)
                if suspicious_dead(cond_txt, host):
                    dead.append((fr["start"], cond_txt))
    return dead, raw


# ------------------------------------------------------------------ coverage
def source_files(engine):
    out = []
    base = os.path.join(engine, "src")
    for dp, dn, fn in os.walk(base):
        dn[:] = [d for d in dn if d not in (".git", "build", "third_party")]
        for name in fn:
            if os.path.splitext(name)[1] in SRC_EXTS:
                p = os.path.join(dp, name)
                out.append(os.path.relpath(p, engine).replace("\\", "/"))
    return sorted(out)


def infer_reason(rel):
    if rel.startswith(("src/q4lite/",)):
        return "Q4_LITE_SHAPE"
    if rel.startswith(("src/ling32/",)):
        return "OTHER_ENGINE_LING32"
    if rel.startswith(("src/nemochonk/",)):
        return "OTHER_ENGINE_NEMOCHONK"
    if rel.startswith(("src/hy4flash/", "src/hy4flash_gguf/")):
        return "OTHER_ENGINE_HY4"
    if rel.startswith(("src/inkling2/",)):
        return "OTHER_ENGINE_INKLING2"
    if rel.startswith(("src/split/", "src/image/", "src/tp/", "src/bridge/", "src/comm/")):
        return "OTHER_ENGINE_OPT_IN"
    if rel.startswith("src/quant/arm/"):
        return "ARM_ONLY"
    if rel.startswith("src/kernels/hip/"):
        return "WAVE32_ONLY"
    if rel.startswith("src/qwen35/"):
        return "NOT_BUILT_ON_GFX906"
    if rel.startswith("src/mgpu/") or "mgpu" in rel:
        return "MGPU_SEPARATE"
    if "wmma_gemm" in rel or "qsa_scores_gfx1100" in rel or rel == "src/prefill/pf_cover_test.cu":
        return "WAVE32_ONLY"
    if any(x in rel for x in ("fp4_tc", "fp8_mxf_tc", "nvfp4", "mmq_nvfp4_w4a4")):
        return "CUDA_ONLY"
    if rel in ("src/kernels/dequant_wide_parity.cpp", "src/kernels/iq_nibble_parity.cpp",
               "src/kernels/mmvq_il_parity.cpp", "src/kernels/pdl_parity.cpp",
               "src/kernels/qsa_append_groups_parity.cpp", "src/kernels/qsa_pattn_parity.cpp",
               "src/kernels/qsa_select_long_parity.cpp", "src/prefill/gdn_harness.cu",
               "src/prefill/gdn_rec_parity.cu", "src/prefill/gemm_f32_parity.cu",
               "src/prefill/gemm_w16_parity.cu", "src/prefill/gr_upmix_parity.cu"):
        return "CUDA_ONLY_TEST"
    if rel in ("src/prefill/mmq_absent.cpp", "src/prefill/mmq_kq_lib.cu", "src/prefill/mmq_kq_loader.cpp"):
        return "OTHER_BUILD_ONLY"
    if rel == "src/kernels/cpu/portable.cpp":
        return "CPU_NON_X86"
    if rel == "src/kernels/cuda/mla_latent_attn.cu":
        return "OTHER_ENGINE_ONLY"
    if "q4s" in rel or "loop_adapter" in rel:
        return "Q4_LITE_SHAPE"
    if rel.endswith("_test.cpp"):
        return "TEST_OPT_IN_OR_OTHER_LANE"
    return "UNCLASSIFIED"


def load_allow(path):
    rows = {}
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8") as f:
        for ln in f:
            if ln.startswith("#") or not ln.strip():
                continue
            c = ln.rstrip("\n").split("\t")
            if len(c) >= 3:
                rows[(c[0], c[1].replace("\\", "/"))] = c[2]
    return rows


# ------------------------------------------------------------------ self test
def self_test():
    ok = []

    def case(name, cond, detail=""):
        ok.append((name, bool(cond), detail))

    # eval: gfx906 truth table (W1440: canonical build predicates + compiler aliases)
    gfx = dict(BASE_DEFINES)
    gfx_hip = dict(gfx, STRATA_COMPILER_HIP="1", STRATA_PASS_DEVICE_HIP="1")
    case("raw USE_HIP undefined on gfx906", eval_cond("defined(STRATA_USE_HIP)", gfx_hip) is False)
    case("BUILD_HIP defined on gfx906 host", eval_cond("defined(STRATA_BUILD_HIP)", gfx) is True)
    case("BUILD_WAVE64 defined on gfx906 host", eval_cond("defined(STRATA_BUILD_WAVE64)", gfx) is True)
    case("BUILD_NVIDIA undefined on gfx906", eval_cond("defined(STRATA_BUILD_NVIDIA)", gfx_hip) is False)
    case("COMPILER_HIP only in HIP TU", eval_cond("defined(STRATA_COMPILER_HIP)", gfx) is False and
         eval_cond("defined(STRATA_COMPILER_HIP)", gfx_hip) is True)
    case("wave32 only excludes gfx906", eval_cond("defined(STRATA_BUILD_WAVE32)", gfx_hip) is False)
    case("numeric threshold", eval_cond("STRATA_VERIFY_MAX_T > 8", dict(gfx, STRATA_VERIFY_MAX_T="16")) is True)
    case("unknown device pass stays unknown", eval_cond("defined(STRATA_PASS_DEVICE_HIP)", gfx_hip) is None)

    # dead-chain detection / raw token detection
    text = "#if defined(STRATA_USE_HIP)\nfoo();\n#endif\n"
    d, r = scan_guards(text, gfx_hip, False)
    case("dead USE_HIP chain flagged", len(d) == 1 and len(r) == 1, str((d, r)))
    text_raw = "#if defined(__HIPCC__)\nfoo();\n#endif\n"
    d, r = scan_guards(text_raw, gfx_hip, False)
    case("raw compiler macro flagged as RAW", len(r) == 1 and len(d) == 1, str((d, r)))
    text2 = "#if defined(STRATA_BUILD_HIP)\nfoo();\n#endif\n"
    d, r = scan_guards(text2, gfx, True)
    case("canonical BUILD_HIP not flagged", d == [] and r == [], str((d, r)))
    text3 = "#if defined(STRATA_BUILD_WAVE32)\nfoo();\n#else\nbar();\n#endif\n"
    d, r = scan_guards(text3, gfx, True)
    case("chain with #else never dead", d == [], str(d))
    text4 = "#if defined(STRATA_BUILD_GFX906) && defined(STRATA_BUILD_NVIDIA)\nfoo();\n#endif\n"
    d, r = scan_guards(text4, gfx, True)
    case("impossible canonical chain flagged", len(d) == 1 and len(r) == 0, str((d, r)))
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build-ninja", required=False)
    ap.add_argument("--engine", required=False)
    ap.add_argument("--allow", default=DEFAULT_ALLOW)
    ap.add_argument("--write-allow", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    if a.self_test:
        ok = self_test()
        bad = 0
        for n, c, d in ok:
            if not c:
                bad += 1
                print("  SELFTEST FAIL %s %s" % (n, d))
        print("gfx906_guard_gate selftest: %d/%d" % (len(ok) - bad, len(ok)))
        return 1 if bad else 0
    if not a.build_ninja or not a.engine:
        ap.error("--build-ninja and --engine are required")
    engine = os.path.abspath(a.engine)
    bins = parse_ninja(os.path.abspath(a.build_ninja))
    if not bins:
        print("gfx906_guard_gate: no engine sources in %s -- nothing was scanned is not a pass" % a.build_ninja)
        return 2

    tc, raw_hits, dead_hits, warn_hipcc, unreg = [], [], [], [], []
    registry = set()
    if os.path.exists(DEFAULT_REGISTRY):
        with open(DEFAULT_REGISTRY, encoding="utf-8") as rf:
            for ln in rf:
                if ln.startswith("#") or not ln.strip():
                    continue
                c = ln.rstrip("\n").split("\t")
                if len(c) >= 2 and c[0] != "token":
                    registry.add(c[0])
    else:
        tc.append(("CONTRACT", "missing macro registry %s" % DEFAULT_REGISTRY))
    for rel, b in sorted(bins.items()):
        p = os.path.join(engine, rel)
        if not os.path.exists(p):
            tc.append(("CONTRACT", "%s: build.ninja names a source that does not exist" % rel))
            continue
        d = dict(BASE_DEFINES)
        d.update(b["defines"])
        if b["hip"]:
            d["__HIPCC__"] = "1"
            d["STRATA_COMPILER_HIP"] = "1"
            if "gfx906" not in b["flags"] and "gfx906" not in b["includes"]:
                tc.append(("CONTRACT", "%s: HIP TU without --offload-arch=gfx906" % rel))
        # CONTRACT
        miss = [k for k in ("STRATA_HIP_GFX906", "STRATA_HIP_BUILD", "__HIP_PLATFORM_AMD__") if k not in d]
        if miss:
            tc.append(("CONTRACT", "%s: missing defines %s" % (rel, ",".join(miss))))
        if "STRATA_USE_HIP" in d:
            tc.append(("CONTRACT", "%s: STRATA_USE_HIP leaks into the gfx906 build" % rel))
        with open(p, encoding="utf-8", errors="replace") as f:
            text = f.read()
        dead, raw = scan_guards(text, d, not b["hip"])
        # count occurrences of each normalised condition for stable keys
        for ln, c in raw:
            raw_hits.append(("%s::%s" % (rel, norm(c)), rel, ln, c))
        for ln, c in dead:
            dead_hits.append(("%s::%s" % (rel, norm(c)), rel, ln, c))
        if not b["hip"]:
            for ln, line in logical_lines(text):
                st = line.strip()
                if st.startswith("#") and re.search(r"STRATA_COMPILER_HIP|STRATA_COMPILER_CUDA|STRATA_PASS_DEVICE|STRATA_CUDA_ARCH", st):
                    warn_hipcc.append((rel, ln, st[:120]))
        # W1440 registry: every project-like token in a compiled condition must be registered (category + note).
        for ln, line in logical_lines(text):
            st = line.strip()
            m2 = re.match(r"^#\s*(?:if|elif|ifdef|ifndef)\b(.*)$", st)
            if not m2:
                continue
            body = re.sub(r"/\*.*?\*/", " ", m2.group(1))
            body = re.sub(r"//.*$", "", body)
            for tok in set(re.findall(r"\b[A-Za-z_]\w*\b", body)):
                if tok.startswith(PROJECT_PREFIXES) and tok not in registry and tok not in d:
                    unreg.append((rel, ln, tok))

    # stable occurrence keys: count duplicates in file order (already ordered by scan)
    def with_occ(items):
        cnt = Counter()
        out = []
        for base, rel, ln, c in items:
            cnt[base] += 1
            out.append((base + "#%d" % cnt[base], rel, ln, c))
        return out
    raw_hits = with_occ(raw_hits)
    dead_hits = with_occ(dead_hits)

    # COVERAGE
    allsrc = source_files(engine)
    compiled = set(bins)
    missing = [s for s in allsrc if s not in compiled]

    allow = load_allow(a.allow)
    if a.write_allow:
        rows = []
        for s in missing:
            if ("COVERAGE", s) not in allow:
                rows.append(("COVERAGE", s, infer_reason(s)))
        for k, rel, ln, c in raw_hits:
            if ("RAW", k) not in allow:
                rows.append(("RAW", k, "LEGACY_RAW_MACRO"))
        for k, rel, ln, c in dead_hits:
            if ("DEAD", k) not in allow:
                rows.append(("DEAD", k, "LEGACY_DEAD_ARM"))
        # merge with existing and sort
        for kind, key, why in rows:
            allow[(kind, key)] = why
        with open(os.path.abspath(a.allow), "w", encoding="utf-8", newline="\n") as f:
            f.write("# W1439 gfx906 build-contract allow file: kind<TAB>key<TAB>reason\n")
            f.write("# kinds: COVERAGE (engine/src file not in the gfx906 build), RAW (legacy raw backend macro in a compiled source), DEAD (certainly-false backend conditional chain)\n")
            for (kind, key) in sorted(allow):
                f.write("%s\t%s\t%s\n" % (kind, key, allow[(kind, key)]))
        print("wrote allow: %d entries" % len(allow))
        return 0

    fails, used = [], set()
    for _, msg in tc:
        fails.append("CONTRACT " + msg)
    for rel, ln, tok in unreg:
        fails.append("UNREGISTERED %s:%d %s (add it to ci/GFX906_MACRO_REGISTRY.tsv with a category)" % (rel, ln, tok))
    for s in missing:
        if ("COVERAGE", s) in allow:
            used.add(("COVERAGE", s))
        else:
            fails.append("COVERAGE %s: not compiled by the gfx906 build (unclassified source)" % s)
    for k, rel, ln, c in raw_hits:
        if ("RAW", k) in allow:
            used.add(("RAW", k))
        else:
            fails.append("RAW %s:%d %s" % (rel, ln, c[:110]))
    for k, rel, ln, c in dead_hits:
        if ("DEAD", k) in allow:
            used.add(("DEAD", k))
        else:
            fails.append("DEAD %s:%d certainly-false backend chain: %s" % (rel, ln, c[:110]))
    if not a.quiet:
        for f in fails:
            print("FAIL", f)
        if warn_hipcc:
            print("WARN compiler-pass conditions in host TUs: %d line(s) (informational; registry covers project macros)" % len(warn_hipcc))
    stale = [k for k in allow if k not in used]
    for k in stale:
        print("STALE", k[0], k[1][:120])
    print("AUDIT: %d FAIL, 0 WARN, %d STALE (allow %d, compiled %d, engine src %d, missing %d)"
          % (len(fails), len(stale), len(allow), len(compiled), len(allsrc), len(missing)))
    return 1 if fails or stale else 0


if __name__ == "__main__":
    sys.exit(main())
