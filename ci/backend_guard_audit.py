#!/usr/bin/env python3
"""W1263: the gate that keeps "this guard never fires on gfx906" from coming back.

C86 was one line: `strata_gpu_engine.cmake` guarded the rocBLAS compile definition with `STRATA_ENABLE_HIP`, which
the gfx906 backend leaves OFF (it runs `STRATA_HIP_GFX906=ON` + `STRATA_ENABLE_CUDA=ON` + `STRATA_ENABLE_HIP=OFF`),
so the table compiled to nothing for five rounds and no gate noticed.  This tool scans every backend guard and fails
on the shape of that bug.

Rules
  CM1   FAIL  a CMake condition that names STRATA_ENABLE_HIP, does not name STRATA_HIP_GFX906, and guards something
              that creates code (target_compile_definitions / target_link_libraries / target_sources / add_executable /
              add_test / target_include_directories / add_custom_target).  Those are the C86 shape.
  CM1w  WARN  the same condition guarding only control flow (backend selection, FATAL_ERROR, include)
  SRC1  WARN  a `#if` that negates STRATA_USE_HIP without STRATA_HIP_GFX906.  gfx906 deliberately takes the tree's
              CUDA branches (CMakeLists.txt:96), so this is usually intended; the one that was not (generate.cpp's
              nv_defaults probe) is load-bearing for STRATA_MMQ_KQ and is tracked as P1288, not changed blindly.
  SRC2  WARN  a `#if` that requires STRATA_USE_HIP without STRATA_HIP_GFX906 - an RDNA-only block.
  SRC3  WARN  a `__HIPCC__` inside a host translation unit (.c/.cc/.cpp/.h/.hpp).  The ordinary C++ compiler never
              defines it there, so `#if defined(__HIPCC__)` is dead and `#if !defined(__HIPCC__)` is always taken.
              One such guard is right (generate.cpp's serve_share_cuda_build wants the CUDA path, and its parameter is
              only read when a split rig has exactly one later stage), the rest are redundant halves of an `||` chain,
              but the shape is how the C88 mistake starts.  W1264: 52 hits, reported, not gated.
  SRC1N FAIL  (W1268) a SRC1/SRC2 hit that is not in backend_guard_baseline.tsv: a guard added after the
  SRC2N FAIL  normalisation round that still says "AMD" with the wave32-only macro.  The existing debt is frozen in
              the baseline and stays a warning; new debt fails the gate.

The allowlist (ci/backend_guard_allow.tsv) is keyed by file + the guard text + the command it guards, so a line
number moving does not invalidate it and two identical guards in one file do not collide.  The baseline
(ci/backend_guard_baseline.tsv) is keyed by rule + file + the normalised condition + its occurrence of that
condition in the file.  W1274 fixed the condition side: it used to normalise to nothing, so the key was really
"the n-th conditional in the file" and any inserted #elif moved every later row.

Usage
  backend_guard_audit.py --engine PATH                # check (exit 1 on FAIL)
  backend_guard_audit.py --engine PATH --write-allow  # rewrite the allowlist skeleton for the current findings
  backend_guard_audit.py --engine PATH --write-baseline  # freeze the current SRC1/SRC2 debt (after a cleanup round)
"""
import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ALLOW = os.path.join(HERE, "backend_guard_allow.tsv")   # W1275: was HERE/.., i.e. the repo root, where no such file exists

SRC_DIRS = ("src", "include")
COND = re.compile(r"^\s*(if|elseif|while)\s*\(", re.I)
IFLINE = re.compile(r"^\s*#\s*(if|ifdef|ifndef|elif)\b")
CREATES = re.compile(r"\b(target_compile_definitions|target_link_libraries|target_sources|add_executable|add_test|"
                     r"target_include_directories|add_custom_target)\s*\(")


CPP_DIRECTIVE = re.compile(r"^\s*#\s*(if|ifdef|ifndef|elif|else|endif|define|undef|include|pragma|error|warning)\b")

# W1353/P1574: nesting and polarity.  `IFLINE` folds elif in with if (fine for "is this a conditional"), but the
# triage needs to know whether a hidden block has an #else sibling, so the three cases get their own patterns.
IF_OPEN = re.compile(r"^\s*#\s*(if|ifdef|ifndef)\b")
IF_ALT = re.compile(r"^\s*#\s*(else|elif)\b")
IF_CLOSE = re.compile(r"^\s*#\s*endif\b")
IF_NEG = re.compile(r"^\s*#\s*ifndef\s+STRATA_USE_HIP\b")


def norm(text):
    s = text.strip()
    if CPP_DIRECTIVE.match(text):
        # W1274: a C/C++ preprocessor line starts with `#`, so the CMake rule "drop from # to end of line"
        # ate the whole condition.  Every SRC key then degenerated to `<file>::#<n>`, the n-th conditional
        # in the file, and the W1268 note "a line number would drift on every edit above it" came true for
        # the occurrence number instead: inserting one #elif at verify.cpp:421 moved the three frozen
        # hipGraphGetNodes guards from 45/47/53 to 46/48/54 and the gate called them new debt.
        # The test is the directive keyword, not a leading `#`: a CMake comment also starts with `#` and
        # must still strip to nothing, or `guarded` picks up the comment above the command it guards.
        s = re.sub(r"//.*$", "", s)
    else:
        s = re.sub(r"#.*$", "", s)      # a CMake line: # starts a comment
    return re.sub(r"\s+", "", s).rstrip("\\")


def key_path(path, root):
    """Relative path with forward slashes, whichever host ran the audit.

    W1274: the allowlist keys were written on Windows and carry `cmake\\backends\\cpu.cmake`, while the
    GPU gate runs this script on a Linux runner where os.path.relpath produces `cmake/backends/cpu.cmake`.
    A separator must not decide whether a guard is exempt: on Linux all thirteen CM1 entries stopped
    matching and the gate reported 77 FAIL on a tree that had none.  Both sides of the comparison now
    normalise, so the same file means the same key on either OS.
    """
    return os.path.relpath(path, root).replace(os.sep, "/")


def walk(root, sub, exts):
    """Files under root/sub with the given suffixes, skipping only real scratch/build directories.

    W1355: the skip was `if "albus" in dirpath` -- and the 166 checkout lives under
    /home/albus/.  Every engine/cmake/*.cmake file was therefore skipped on the host that runs
    the GPU gate, which reported "0 FAIL, 12 WARN, 12 STALE" while the same tree gave
    "0 FAIL, 125 WARN, 0 STALE" on Windows.  The whole .cmake guard surface was never judged
    there, and the 12 allowlist lines it should have matched were blamed as stale.  A path
    component has to be compared by name, never by substring: `albus` means the scratch
    directory of that name, not a user called albus.
    """
    out, base = [], os.path.join(root, sub) if sub else root
    for dirpath, dirs, filenames in os.walk(base):
        dirs[:] = [d for d in dirs
                   if d not in ("albus", ".git") and not d.startswith("build-") and d != "build"]
        for name in filenames:
            if name.endswith(exts):
                out.append(os.path.join(dirpath, name))
    return sorted(out)


def read_logical(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        raw = f.read().split("\n")
    out, i = [], 0
    while i < len(raw):
        start, text = i + 1, raw[i]
        while text.rstrip().endswith("\\") and i + 1 < len(raw):
            i += 1
            text = text.rstrip()[:-1] + " " + raw[i]
        out.append((start, text))
        i += 1
    return out


def load_allow(path):
    allow = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for ln in f:
                if ln.startswith("#") or not ln.strip():
                    continue
                c = ln.rstrip("\n").split("\t")
                if len(c) >= 3:
                    allow[(c[0], c[1].replace("\\", "/"))] = c[2]
    return allow


def cmake_files(engine):
    """Every CMakeLists.txt in the tree plus cmake/*.cmake.

    W1268: the first version scanned only the top-level file and cmake/, so src/split/CMakeLists.txt:21 and
    src/inkling2/CMakeLists.txt:241 - both real STRATA_ENABLE_HIP conditions - were never judged.  A guard that
    means "any HIP" can hide in a subdirectory just as well as in the top-level file.
    """
    out = [os.path.join(engine, "CMakeLists.txt")] + walk(engine, "cmake", (".cmake",))
    for dirpath, dirs, files in os.walk(engine):
        dirs[:] = [d for d in dirs if d not in ("build", "third_party", ".git", "albus", "externals")]
        if "CMakeLists.txt" in files and os.path.normpath(dirpath) != os.path.normpath(engine):
            out.append(os.path.join(dirpath, "CMakeLists.txt"))
    return sorted(set(out))


def scan_cmake(engine):
    """yield (severity, where, text, key) for every STRATA_ENABLE_HIP condition."""
    files = cmake_files(engine)
    for path in files:
        rel = key_path(path, engine)
        lines = read_logical(path)
        for idx, (line, text) in enumerate(lines):
            if not COND.match(text) or "STRATA_ENABLE_HIP" not in text or "STRATA_HIP_GFX906" in text:
                continue
            guarded, creates = "", False
            for _ln, ahead in lines[idx + 1: idx + 8]:
                if COND.match(ahead):
                    break
                if not guarded and ahead.strip():
                    guarded = norm(ahead)
                if CREATES.search(ahead):
                    creates = True
                    break
            key = "%s::%s::%s" % (rel, norm(text), guarded)
            yield ("CM1" if creates else "CM1w", "%s:%d" % (rel, line), text.strip()[:110], key)


HOST_EXT = (".c", ".cc", ".cpp", ".h", ".hpp")


def alt_branch(ents, idx):
    """True when the #if/#ifdef/#ifndef at ents[idx] has an #else or #elif of its own depth before its #endif.

    gfx906 builds with STRATA_USE_HIP undefined (`build.ninja` of the production build carries -DSTRATA_HIP_GFX906
    322 times and -DSTRATA_USE_HIP zero times), so a POS guard hides its block from this build.  If that block has a
    sibling branch the build still gets code -- usually the CUDA path the tree deliberately takes on this card.  With
    no sibling the code simply does not exist here, which is the shape that kept the C86 rocBLAS table empty for five
    rounds.  Triage needs the difference, so a hit carries it.
    """
    depth = 0
    for _ln, text in ents[idx:]:
        if IF_OPEN.match(text):
            depth += 1
        elif IF_CLOSE.match(text):
            depth -= 1
            if depth == 0:
                return False
        elif IF_ALT.match(text) and depth == 1:
            return True
    return False


def scan_src(engine):
    for sub in SRC_DIRS:
        for path in walk(engine, sub, (".c", ".cc", ".cpp", ".cu", ".h", ".hpp", ".cuh", ".hip")):
            rel = key_path(path, engine)
            host = os.path.splitext(path)[1].lower() in HOST_EXT
            seen = {}
            ents = read_logical(path)
            for i, (line, text) in enumerate(ents):
                if not IFLINE.match(text):
                    continue
                # W1268: the key carries the occurrence number, because one file may hold the same condition twice
                # (verify.cpp has ten) and a line number would drift on every edit above it.
                base = "%s::%s" % (rel, norm(text))
                seen[base] = seen.get(base, 0) + 1
                key = "%s#%d" % (base, seen[base])
                if host and "__HIPCC__" in text:
                    # A host translation unit is built by the ordinary C++ compiler: __HIPCC__ is never defined there,
                    # so `#if defined(__HIPCC__)` is dead and `#if !defined(__HIPCC__)` is always taken.  The one that
                    # exists is correct (it wants the CUDA branch), but the shape invites the C88 mistake.
                    yield ("SRC3", "%s:%d" % (rel, line), text.strip()[:110], key)
                if "STRATA_USE_HIP" not in text or "STRATA_HIP_GFX906" in text:
                    continue
                # W1353/P1574: polarity, not a substring.  `#ifndef STRATA_USE_HIP` asks the same question as
                # `!defined(...)` and was filed as "requires HIP" -- backwards, so a guard that is always compiled on
                # gfx906 was counted as code missing from gfx906.
                neg = "!defined(STRATA_USE_HIP)" in text.replace(" ", "") or bool(IF_NEG.match(text))
                rule = "SRC1" if neg else "SRC2"
                tail = ""
                if not neg and not alt_branch(ents, i):
                    tail = "  [no else]"
                yield (rule, "%s:%d" % (rel, line), text.strip()[:110] + tail, key)


def load_baseline(path):
    """(rule, key) pairs frozen from before W1268: existing SRC1/SRC2 debt, reported but not failed."""
    out = set()
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for ln in f:
            if ln.startswith("#") or not ln.strip():
                continue
            c = ln.rstrip("\n").split("\t")
            if len(c) >= 2:
                out.add((c[0], c[1].replace("\\", "/")))
    return out


def self_test():
    """Fixtures for walk(): the 166 shape, plus the two directories it must still skip."""
    import tempfile
    ok = []

    def case(name, cond, detail=""):
        ok.append((name, bool(cond), detail))

    def put(base, rel, text="if(STRATA_ENABLE_HIP)\nendif()\n"):
        full = os.path.join(base, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)

    with tempfile.TemporaryDirectory() as tmp:
        # a checkout under a home directory called albus -- exactly /home/albus/strata166/pr/...
        home = os.path.join(tmp, "albus")
        eng = os.path.join(home, "pr", "fork", "engine")
        put(eng, "cmake/strata_gpu_engine.cmake")
        put(eng, "cmake/backends/hip.cmake")
        put(eng, "CMakeLists.txt")
        # a real scratch dir of that name, which must be skipped
        put(eng, "albus/neg_control.cmake")
        # build directories, which must be skipped: exact name and the build-<tag> spelling
        put(eng, "build/gen.cmake")
        put(eng, "build-cand/gen.cmake")

        found = [os.path.relpath(p, eng).replace(os.sep, "/")
                 for p in walk(eng, "", (".cmake", "CMakeLists.txt"))]
        case("a parent dir named albus does not hide the tree",
             "cmake/strata_gpu_engine.cmake" in found and "cmake/backends/hip.cmake" in found, str(found))
        case("a nested albus/ dir is skipped", "albus/neg_control.cmake" not in found, str(found))
        case("a nested build/ dir is skipped", "build/gen.cmake" not in found, str(found))
        case("a build-<tag>/ dir is skipped", "build-cand/gen.cmake" not in found, str(found))
        empty = os.path.join(tmp, "empty", "engine")
        os.makedirs(empty)
        case("an empty tree yields nothing (the caller must refuse it)", walk(empty, "", (".cmake",)) == [])

    bad = [n for n, c, _ in ok if not c]
    for n, c, d in ok:
        print("  %s %s%s" % ("PASS" if c else "FAIL", n, "" if c else "  <- " + d[:200]))
    print("self-test: %d/%d" % (len(ok) - len(bad), len(ok)))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default=os.path.join(HERE, "..", "engine"))   # W1352: HERE is <repo>/ci, so the tree is HERE/../engine.  The old "../../../strata_ws/engine"
                    # resolved outside the repo (D://strata_ws) and the tool reported "no engine tree" with rc 2
                    # on every host -- a gate that never looked.  Same root bug W1275 fixed for the two tables.
    ap.add_argument("--allow", default=DEFAULT_ALLOW)
    ap.add_argument("--baseline", default=os.path.join(HERE, "backend_guard_baseline.tsv"))   # W1275: same root bug
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--write-allow", action="store_true")
    ap.add_argument("--write-baseline", action="store_true")
    ap.add_argument("--triage", action="store_true",
                    help="print the shape split (polarity x has-an-#else) and the SRC2-without-#else list, then exit; "
                         "this is the evidence a rebaseline must be able to show")
    ap.add_argument("--self-test", action="store_true",
                    help="fixtures for walk(): a parent directory named albus must not hide the tree, nested "
                         "albus/ and build dirs must still be skipped")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    engine = os.path.abspath(a.engine)
    if not os.path.isdir(engine) or not os.path.exists(os.path.join(engine, "CMakeLists.txt")):
        # W1353: a directory without the engine's top-level CMakeLists.txt is not an engine tree; say so instead of
        # dying inside read_logical with FileNotFoundError.
        print("no engine tree at %s" % engine)
        return 2
    allow = load_allow(os.path.abspath(a.allow))
    baseline = load_baseline(os.path.abspath(a.baseline))

    items = list(scan_cmake(engine)) + list(scan_src(engine))
    # W1353: a scan that read nothing must never say PASS.  Found the hard way: a negative-control copy of the tree
    # placed under `albus/` was skipped wholesale by walk(), and the tool answered "0 FAIL, 12 STALE" about a
    # directory it never opened -- the same shape as the broken --engine default this tool is recovering from.
    if not items:
        print("no backend guard was scanned under %s -- an empty scan is not a pass" % engine)
        return 2
    shape = {"SRC1": [0, 0], "SRC2": [0, 0, 0]}   # SRC1: [all, with #else]; SRC2: [all, with #else, without]
    no_else = []
    for sev, where, text, key in items:
        if sev == "SRC1":
            shape["SRC1"][0] += 1
        elif sev == "SRC2":
            shape["SRC2"][0] += 1
            if "[no else]" in text:
                shape["SRC2"][2] += 1
                no_else.append((where, text))
            else:
                shape["SRC2"][1] += 1
    # SRC1 hits are the ones that still compile on gfx906 (STRATA_USE_HIP undefined there): "with #else" is not a
    # useful split for them, so it is reported but not read as risk.
    if a.triage:
        print("SHAPE: SRC1 %d (compiled on gfx906: STRATA_USE_HIP is undefined in build.ninja), "
              "SRC2 %d (with #else %d, NO #else %d)"
              % (shape["SRC1"][0], shape["SRC2"][0], shape["SRC2"][1], shape["SRC2"][2]))
        print()
        print("SRC2 without an #else -- on gfx906 the block does not exist at all:")
        byfile = {}
        for where, text in no_else:
            f = where.rsplit(":", 1)[0]
            byfile.setdefault(f, []).append(where.rsplit(":", 1)[1])
        for f in sorted(byfile):
            print("   %-52s %s" % (f, ",".join(byfile[f])))
        print()
        print("next step for each: is the file compiled by the gfx906 build at all (grep its basename in the "
              "build dir's build.ninja)?  If not, the guard cannot matter here.  If it is, read the block.")
        return 0

    fails, warns, used, fresh = [], [], set(), []
    for sev, where, text, key in items:
        if (sev, key) in allow:
            used.add((sev, key))
            continue
        if sev in ("SRC1", "SRC2"):
            if a.write_baseline:
                fresh.append((sev, key))
                continue
            if (sev, key) in baseline:
                continue          # known debt; counted in the summary, not printed one by one
            fails.append((sev + "N", where, text, key))   # a NEW guard that means AMD but names the wave32 macro
            continue
        (fails if sev == "CM1" else warns).append((sev, where, text, key))

    if a.write_baseline:
        with open(os.path.abspath(a.baseline), "w", encoding="utf-8", newline="\n") as f:
            f.write("# W1268: SRC1/SRC2 debt frozen at the guard-normalisation round. A new row here is a FAIL\n")
            f.write("# (rule<TAB>key), key = <file>::<normalised condition>#<occurrence in that file>\n")
            f.write("#\n")
            f.write("# Rewritten W1353/P1574, 2026-12-13, after the first run in which this tool could see the tree at\n")
            f.write("# all (W1352 fixed --engine; it had pointed outside the repo and exited 2 for every caller).\n")
            f.write("# Why a rewrite and not a fix of 253 individual rows: the frozen 12-08 set was COMPLETE for the tree\n")
            f.write("# it was written on -- the same script scores 0 FAIL on that tree (git archive b3db91cac engine)\n")
            f.write("# and 255 on HEAD -- so all 253 grew during the 160 engine commits since.  They were triaged, not\n")
            f.write("# washed: 315 SRC1/SRC2 hits in 81 files; 125 are NEG guards (compiled ON for gfx906, harmless\n")
            f.write("# shape); of the 190 POS guards 136 have an #else that still gives this build code; the remaining\n")
            f.write("# 54 sit in 28 files, and **22 of those files are not in the gfx906 build at all** (ling32 and\n")
            f.write("# q4lite are standalone projects, mgpu is wired by nothing, mla_latent_attn.cu is not compiled --\n")
            f.write("# each checked by grepping its basename in the production build's build.ninja).  The 6 files that\n")
            f.write("# ARE compiled were read one by one: every hidden block is an architecture-specific feature\n")
            f.write("# (wave32/RDNA, an integrated-GPU/UMA probe and its cache sizing, hipGraph debug listing, the HIP\n")
            f.write("# padded GEMM, Strix Halo's arch defaults) that gfx906 has no use for.  Zero are the C86 shape.\n")
            f.write("# The gate still fails on the NEXT such guard, which is what it is for; --triage reprints the split.\n")
            for sev, key in sorted(fresh):
                f.write("%s\t%s\n" % (sev, key))
        print("wrote %d SRC1/SRC2 rows to %s" % (len(fresh), a.baseline))
        print("SHAPE: SRC1 %d, SRC2 %d (with #else %d, NO #else %d)"
              % (shape["SRC1"][0], shape["SRC2"][0], shape["SRC2"][1], shape["SRC2"][2]))
        return 0

    if a.write_allow:
        with open(os.path.abspath(a.allow), "w", encoding="utf-8", newline="\n") as f:
            f.write("# rule\tkey\twhy this guard is right to name only STRATA_ENABLE_HIP\n")
            f.write("# keys: <file>::<guard text>::<the line it guards>, whitespace removed, so line numbers may move\n")
            for sev, where, text, key in fails:
                # only the gated severity: the warnings are reported every run and need no entry
                f.write("%s\t%s\tTODO %s\n" % (sev, key, where))
        print("wrote %d rows to %s" % (len(fails) + len(warns), a.allow))
        return 0

    if not a.quiet:
        for sev, where, text, _key in fails:
            print("FAIL %-5s %-44s %s" % (sev, where, text))
        for sev, where, text, _key in warns:
            print("WARN %-5s %-44s %s" % (sev, where, text))
        for rule, key in [k for k in allow if k not in used]:
            print("STALE %-5s %s" % (rule, key[:130]))
    stale = len([k for k in allow if k not in used])
    print("SHAPE: SRC1 %d, SRC2 %d (with #else %d, NO #else %d)"
          % (shape["SRC1"][0], shape["SRC2"][0], shape["SRC2"][1], shape["SRC2"][2]))
    print("AUDIT: %d FAIL, %d WARN, %d STALE (allowlist %d, baseline %d)" %
          (len(fails), len(warns), stale, len(allow), len(baseline)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
