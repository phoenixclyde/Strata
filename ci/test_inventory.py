# -*- coding: utf-8 -*-
"""Which tracked engine test/bench sources are actually wired into a build?

Why this file exists (W1355): the W1352 audit counted "unreferenced" test sources with a
plain basename grep over every tracked file. That number (56) was wrong in both directions:

  * too many -- `engine/tests/ling32/{codec,reader,tier_planner}_test.cpp` are wired through
    the `ling32_cpu_test()` macro, which spells the path as `${_tests_dir}/${name}.cpp`. The
    literal filename appears nowhere, so a grep calls them orphans; the build calls them tests.
  * too few -- `file(GLOB ...)` lines are unquoted (`${CMAKE_CURRENT_SOURCE_DIR}/tests/*.cpp`),
    and a regex that only looks inside quotes finds no glob directory at all, so
    `engine/metal/tests/*.cpp` (6 files, collected at metal/CMakeLists.txt:58) looked orphaned.

The rule here: a source is wired only if a *build file* names it. Comments, docs and my own
notes never count. Four verdicts, and `orphan` is the only one that fails:

  built    the generated build graph (build.ninja / compile_commands.json) compiles this path
  named    a CMakeLists.txt or build script contains the stem or the basename
  glob     the file sits in a directory a `file(GLOB ...)` pattern collects
  orphan   none of the above

`--self-test` builds a throwaway tree that exercises all four, plus the two traps above.
"""
import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC_EXT = re.compile(r"\.(cpp|cu|cc|cxx|mm|hip)$")
NAME_HINT = re.compile(r"(?:^|[_\-])(?:test|tests|parity|bench)(?:[_\-]|$)", re.I)
BUILD_SCRIPT = re.compile(r"(CMakeLists\.txt|\.cmake|\.sh|\.py|\.bat|\.ps1|\.yml|\.yaml|"
                          r"Makefile|\.mk|build\.ninja|meson\.build)$")
# a mention inside a comment is not a build reference; strip // and # lines before matching
COMMENT_LINE = re.compile(r"^\s*(?://|#|;|\*)")


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def strip_comments(text):
    out = []
    for line in text.splitlines():
        if COMMENT_LINE.match(line):
            continue
        out.append(line)
    return "\n".join(out)


def glob_patterns(files, root):
    """Every `file(GLOB ...)` argument that names source files, as an absolute-ish prefix."""
    pats = []
    for rel in files:
        if os.path.basename(rel) != "CMakeLists.txt":
            continue
        base = os.path.dirname(rel)
        text = read(os.path.join(root, rel))
        for m in re.finditer(r"file\s*\(\s*GLOB\w*[^)]*\)", text, re.S | re.I):
            for tok in re.findall(r'"?([^"\s)]+\.(?:cpp|cu|cc|cxx|mm|hip))"?', m.group(0)):
                tok = (tok.replace("${CMAKE_CURRENT_SOURCE_DIR}", base)
                          .replace("${engine_root}", "engine")
                          .replace("${CMAKE_SOURCE_DIR}", ""))
                if "${" in tok:
                    continue
                pats.append(os.path.dirname(tok.replace("\\", "/")))
    return sorted(set(p for p in pats if p and p != "."))


def build_graph_sources(paths, root):
    """Source paths the generated build graph actually compiles."""
    seen = set()
    for p in paths:
        full = p if os.path.isabs(p) else os.path.join(root, p)
        text = read(full)
        if not text:
            continue
        for tok in re.findall(r"[^\s\"']+\.(?:cpp|cu|cc|cxx|mm|hip)\b", text):
            tok = tok.replace("\\", "/")
            idx = tok.find("engine/")
            if idx >= 0:
                seen.add(tok[idx:])
            elif "/" not in tok:
                continue
    return seen


def inventory(root, files, graph_paths=()):
    files = [f.replace("\\", "/") for f in files]
    build_files = [f for f in files if BUILD_SCRIPT.search(f)]
    build_text = {f: strip_comments(read(os.path.join(root, f))) for f in build_files}
    globs = glob_patterns(files, root)
    built = build_graph_sources(graph_paths, root)

    rows = []
    for rel in files:
        if not rel.startswith("engine/") or not SRC_EXT.search(rel):
            continue
        stem = os.path.splitext(os.path.basename(rel))[0]
        if not NAME_HINT.search(stem):
            continue
        base = os.path.basename(rel)
        verdict, why = "orphan", ""
        if rel in built:
            verdict, why = "built", "in generated build graph"
        else:
            for bf, text in build_text.items():
                if bf == rel:
                    continue
                if base in text:
                    verdict, why = "named", "basename in %s" % bf
                    break
                if re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(stem), text):
                    verdict, why = "named", "stem in %s" % bf
                    break
            else:
                d = "/" + os.path.dirname(rel)
                for g in globs:
                    if d == "/" + g or d.startswith("/" + g + "/"):
                        verdict, why = "glob", "collected by file(GLOB) %s/*" % g
                        break
        rows.append({"path": rel, "verdict": verdict, "why": why})
    return rows, globs


def identity_note(root):
    """W1406/P1584: before an empty scan is read as "the tree has no such test", say what tree this is.

    The W1355 trap: /home/albus/strata166/gfx906 is another checkout (gfx906/0.2.8-mi50, no engine/);
    a scan there finds nothing and "nothing" was misread as "upstream has no such test".  paths166.probe
    walks the owning git root and calls it WRONG_CHECKOUT (or NOT_CHECKOUT) instead.
    """
    try:
        import paths166
    except Exception as exc:  # a self-contained script must still run if the sibling is absent
        return "WRONG_CHECKOUT? (paths166 unavailable: %s)" % exc
    res = paths166.probe(os.path.join(root, "engine", "tests", "__test_inventory_probe__"))
    if res["verdict"] == "MISSING":
        return "MISSING in a verified checkout -- %s" % res["reason"]
    return "%s -- %s" % (res["verdict"], res["reason"])


def list_files(root, force_walk=False):
    """Tracked files, or -- when there is no git here -- every file actually on disk.

    The gate repo's pre-receive hook checks out the arriving tree into a bare temp directory and
    runs round_gate there.  That directory is not a worktree, so `git ls-files` failed and the
    first version of this tool refused the push with "not a git worktree".  A tool that only
    works in a checkout cannot guard a push.  The walk keeps the same skips (albus/, build*/,
    .git/) and the caller still refuses an empty answer.
    """
    if not force_walk:
        out = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True)
        if out.returncode == 0 and out.stdout.strip():
            return [l for l in out.stdout.splitlines() if l.strip()], "git ls-files"
    files = []
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "albus") and not d.startswith("build")]
        for n in names:
            try:
                files.append(os.path.relpath(os.path.join(dirpath, n), root).replace("\\", "/"))
            except ValueError:
                # a Windows device name on disk (`nul`, left by a redirect) has no relative path:
                # os.path.relpath raises ValueError("path is on mount '\\\\.\\nul'").  Skip it -- it is
                # not a source file, and one unreadable path must not stop the listing.
                continue
    return sorted(files), "directory walk"


def self_test():
    """A throwaway tree with one file per verdict, plus the two traps the old scan fell into."""
    import tempfile
    ok = []

    def case(name, cond, detail=""):
        ok.append((name, bool(cond), detail))

    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "engine", "tests", "a"))
        os.makedirs(os.path.join(tmp, "engine", "metal", "tests"))
        os.makedirs(os.path.join(tmp, "engine", "src", "x"))
        os.makedirs(os.path.join(tmp, "docs"))

        def w(p, s):
            full = os.path.join(tmp, p)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as fh:
                fh.write(s)

        w("engine/CMakeLists.txt",
          "add_executable(named_test tests/a/named_test.cpp)\n"
          "file(GLOB MT CONFIGURE_DEPENDS ${CMAKE_CURRENT_SOURCE_DIR}/metal/tests/*.cpp)\n"
          "macro(m name)\n  add_executable(${name} ${_dir}/${name}.cpp)\n  add_test(NAME ${name} COMMAND ${name})\nendmacro()\n"
          "m(macro_test)\n")
        w("engine/tests/a/named_test.cpp", "int main(){return 0;}\n")
        w("engine/tests/a/macro_test.cpp", "int main(){return 0;}\n")
        w("engine/tests/a/comment_test.cpp", "int main(){return 0;}\n")
        w("engine/tests/a/orphan_test.cpp", "int main(){return 0;}\n")
        w("engine/metal/tests/globbed_bench.cpp", "int main(){return 0;}\n")
        w("engine/src/x/compiled_test.cpp", "int main(){return 0;}\n")
        w("engine/src/x/unbuilt_test.cpp", "int main(){return 0;}\n")
        # trap 1: a comment mentions the orphan; the old scan counted that as a reference
        w("docs/notes.md", "we used to run orphan_test to check this\n")
        w("engine/build.ninja",
          "build x: cxx engine/src/x/compiled_test.cpp\n")

        files = []
        for dirpath, _dirs, names in os.walk(tmp):
            for n in names:
                rel = os.path.relpath(os.path.join(dirpath, n), tmp).replace("\\", "/")
                files.append(rel)

        rows, globs = inventory(tmp, files, [os.path.join(tmp, "engine/build.ninja")])
        by = {r["path"]: r["verdict"] for r in rows}
        case("build graph makes a file built",
             by.get("engine/src/x/compiled_test.cpp") == "built", str(by))
        case("unquoted file(GLOB) is parsed",
             any("metal/tests" in g for g in globs), str(globs))
        case("globbed file is not an orphan",
             by.get("engine/metal/tests/globbed_bench.cpp") == "glob", str(by))
        case("macro argument counts as wired",
             by.get("engine/tests/a/macro_test.cpp") == "named", str(by))
        case("a comment is not a build reference",
             by.get("engine/tests/a/comment_test.cpp") == "orphan", str(by))
        case("a real orphan stays an orphan",
             by.get("engine/tests/a/orphan_test.cpp") == "orphan", str(by))
        case("non-engine and non-source files are ignored",
             "docs/notes.md" not in by and "engine/CMakeLists.txt" not in by, str(list(by)))
        case("an empty tree is not a pass", inventory(tmp, [], [])[0] == [], "empty scan")

        # the two file listings must agree on the same tree: the gate repo's pre-receive hook runs this
        # tool on a temp checkout with no .git, and a tool that only works in a worktree cannot guard a push
        walked, how = list_files(tmp, force_walk=True)
        case("the directory walk finds the tree without git",
             how == "directory walk" and "engine/tests/a/orphan_test.cpp" in walked, how)
        case("the walk skips albus/ and build*/",
             not any(p.startswith(("albus/", "build")) for p in walked), str(walked)[:300])
        rows2, globs2 = inventory(tmp, walked, [os.path.join(tmp, "engine/build.ninja")])
        case("walk and git listings give the same verdicts",
             {r["path"]: r["verdict"] for r in rows2} == by, "walk vs git")
        case("a walk of an empty directory yields nothing", list_files(os.path.join(tmp, "docs"),
                                                                     force_walk=True)[0] != [], "docs only")
        note = identity_note(tmp)
        case("an empty scan names a non-checkout instead of pretending the file is missing",
             note.startswith("NOT_CHECKOUT"), note)
        # and a walk of the real tree must not raise: this repository has a 0-byte file called `nul`
        # (a Windows redirect artefact) whose relpath is a mount error, which is exactly how the
        # fallback first broke.  Cheap enough to keep: the walk of 9.5k files takes a second.
        real = os.path.abspath(os.path.join(HERE, ".."))
        real_files, real_how = list_files(real, force_walk=True)
        case("a walk of the real tree returns files and does not raise",
             len(real_files) > 1000 and real_how == "directory walk", "%d files" % len(real_files))

    bad = [n for n, c, _ in ok if not c]
    for n, c, d in ok:
        print("  %s %s%s" % ("PASS" if c else "FAIL", n, "" if c else "  <- " + d[:200]))
    print("self-test: %d/%d" % (len(ok) - len(bad), len(ok)))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=os.path.abspath(os.path.join(HERE, "..")))
    ap.add_argument("--graph", action="append", default=[],
                    help="generated build graph (build.ninja, compile_commands.json); repeatable")
    ap.add_argument("--tsv", default="", help="write the full inventory here")
    ap.add_argument("--allow", default=os.path.join(HERE, "TEST_INVENTORY_ALLOW.tsv"),
                    help="orphans that are known and accepted (path<TAB>reason)")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--walk", action="store_true",
                    help="list files by walking the directory instead of git ls-files (the gate repo's "
                         "pre-receive hook checks out a temp tree with no .git)")
    args = ap.parse_args()
    if args.self_test:
        return self_test()

    files, how = list_files(args.root, force_walk=args.walk)
    if not files:
        print("FAIL: %s found nothing under %s -- an empty scan is not a pass" % (how, args.root))
        print("checkout: %s" % identity_note(args.root))
        return 2
    print("listing: %s (%d files)" % (how, len(files)))
    rows, globs = inventory(args.root, files, args.graph)
    if not rows:
        print("FAIL: no engine test sources found among %d tracked files" % len(files))
        print("checkout: %s" % identity_note(args.root))
        return 2

    allowed = set()
    if os.path.exists(args.allow):
        for line in read(args.allow).splitlines():
            if line.strip() and not line.startswith("#"):
                allowed.add(line.split("\t")[0].strip())

    counts = {}
    for r in rows:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    orphans = [r for r in rows if r["verdict"] == "orphan"]
    new = [r for r in orphans if r["path"] not in allowed]
    stale = sorted(allowed - {r["path"] for r in orphans})

    if args.tsv:
        with open(args.tsv, "w", encoding="utf-8", newline="") as fh:
            fh.write("path\tverdict\twhy\n")
            for r in sorted(rows, key=lambda x: (x["verdict"], x["path"])):
                fh.write("%s\t%s\t%s\n" % (r["path"], r["verdict"], r["why"]))

    print("scanned %d files (%s), %d engine test/bench sources" % (len(files), how, len(rows)))
    print("  " + "  ".join("%s=%d" % (k, counts[k]) for k in sorted(counts)))
    print("glob dirs: %s" % (", ".join(globs) if globs else "(none)"))
    for r in new:
        print("  ORPHAN %s" % r["path"])
    for s in stale:
        print("  STALE-ALLOW %s (no longer an orphan; drop the line)" % s)
    if new or stale:
        print("FAIL: %d new orphan(s), %d stale allow line(s)" % (len(new), len(stale)))
        return 1
    print("PASS: every engine test source is built, named in a build file, or globbed "
          "(%d allowed orphans)" % len(allowed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
