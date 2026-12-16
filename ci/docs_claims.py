#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""docs_claims.py -- 把文档里「可验证的声称」逐条对照代码/数据行为，未通过即红（W1406/P1590）。

W1357 立的账：docs/README 的声称从未与代码行为逐条对照（docs.yml 只验链接）。本工具是第一块：
每行 ci/DOCS_CLAIMS.tsv = 一条声称：文档里必须仍存在的原文片段（need）+ 一个检查函数（check）。
need 消失 = 声称被改写/删除（STALE，必须更新登记），不是静默通过。检查失败 = 文档说的与代码不符（红）。

  python3 ci/docs_claims.py                # 跑全部声称；任一条 STALE/FAIL 退出 1
  python3 ci/docs_claims.py --list         # 列出登记
  python3 ci/docs_claims.py --self-test    # 机制夹具：人间/失效/改写/缺文件 + 登记与检查函数互相闭合
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CLAIMS = os.path.join(HERE, "DOCS_CLAIMS.tsv")
COLS = ("id", "doc", "need", "check", "expect")
CHECKS = {}


def check(name):
    def deco(fn):
        CHECKS[name] = fn
        return fn
    return deco


def read_text(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return fh.read().replace("\r\n", "\n")


def load_claims(path=CLAIMS):
    rows, seen = [], set()
    with open(path, encoding="utf-8-sig") as fh:
        header = None
        for n, raw in enumerate(fh.read().splitlines(), 1):
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            parts = raw.split("\t")
            if header is None:
                header = parts
                if tuple(header[:len(COLS)]) != COLS:
                    raise ValueError("claims header %r, expected %r" % (header, list(COLS)))
                continue
            if len(parts) != len(COLS):
                raise ValueError("%s:%d has %d columns, expected %d" % (path, n, len(parts), len(COLS)))
            row = dict(zip(COLS, parts))
            if row["id"] in seen:
                raise ValueError("duplicate claim id %s" % row["id"])
            seen.add(row["id"])
            rows.append(row)
    return rows


def _register_entries(root):
    p = os.path.join(root, "terminal", "data", "settings-register.json")
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)["settings"]


@check("settings_page_renders")
def settings_page_renders(root):
    """The page says it is generated from the register: regenerating it must give exactly the page."""
    path = os.path.join(root, "tools", "settings_register.py")
    spec = importlib.util.spec_from_file_location("_strata_settings_register", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    entries = _register_entries(root)
    want = mod.render_page(entries).replace("\r\n", "\n")
    have = read_text(os.path.join(root, "docs", "SETTINGS.md"))
    if want == have:
        return True, "page == render_page(register): %d chars, %d entries" % (len(have), len(entries))
    a, b = have.splitlines(), want.splitlines()
    first = next((i for i in range(min(len(a), len(b))) if a[i] != b[i]), min(len(a), len(b)))
    return False, "differs at line %d (have %d lines, regenerated %d lines)" % (first + 1, len(a), len(b))


@check("settings_section_counts")
def settings_section_counts(root):
    """`## Switches you can turn on (684)` must have 684 table rows under it (same for every section)."""
    lines = read_text(os.path.join(root, "docs", "SETTINGS.md")).splitlines()
    sec, counts, declared = None, {}, {}
    for ln in lines:
        if ln.startswith("## "):
            m = re.search(r"\((\d+)\)\s*$", ln)
            sec = ln
            counts[sec] = 0
            declared[sec] = int(m.group(1)) if m else None
            continue
        if sec is None or not ln.startswith("|"):
            continue
        if re.match(r"^\|\s*-+", ln) or ln.startswith("| Setting |") or ln.startswith("| Option |"):
            continue
        counts[sec] += 1
    bad, parts = [], []
    for sec, n in counts.items():
        want = declared[sec]
        parts.append("%s=%s" % (want, n))
        if want is None or want != n:
            bad.append("%s: header %s != rows %d" % (sec, want, n))
    ok = bool([1 for v in declared.values() if v is not None]) and not bad
    detail = ", ".join(parts) if ok else "; ".join(bad)
    return ok, detail


@check("settings_names_strata")
def settings_names_strata(root):
    """The page says its settings are STRATA_* environment variables; each listed row must be one."""
    lines = read_text(os.path.join(root, "docs", "SETTINGS.md")).splitlines()
    page_names = []
    section = 0
    for ln in lines:
        if ln.startswith("## "):
            section += 1
            continue
        if section in (1, 2):          # first two sections: column 1 is the STRATA_* setting name
            m = re.match(r"^\|\s*`([^`]+)`\s*\|", ln)
            if m:
                page_names.append(m.group(1))
    entries = _register_entries(root)
    reg = {e["name"]: e for e in entries}
    opt = [e["name"] for e in entries if e.get("status") == "opt-in"]
    roll = [e["name"] for e in entries if e.get("status") == "rollback"]
    non_strata = [n for n in page_names if not n.startswith("STRATA_")]
    unknown = [n for n in page_names if n not in reg]
    expect_n = len(opt) + len(roll)
    ok = bool(page_names) and not non_strata and not unknown and len(page_names) == expect_n \
        and all(n.startswith("STRATA_") for n in opt + roll)
    return ok, "%d page rows (%d opt-in + %d rollback = %d); non-STRATA=%d unknown=%d" % (
        len(page_names), len(opt), len(roll), expect_n, len(non_strata), len(unknown))


@check("settings_kva_example")
def settings_kva_example(root):
    """`STRATA_KVA=1` is used as the example: it must be a real opt-in setting and a row in the page."""
    entries = {e["name"]: e for e in _register_entries(root)}
    e = entries.get("STRATA_KVA")
    page = read_text(os.path.join(root, "docs", "SETTINGS.md"))
    in_page = re.search(r"^\|\s*`STRATA_KVA`\s*\|", page, re.M) is not None
    ok = bool(e) and e.get("status") == "opt-in" and in_page
    return ok, "register: %s status=%s; page row: %s" % (
        bool(e), (e or {}).get("status"), in_page)


@check("launch_set_flag")
def launch_set_flag(root):
    """`strata launch --set NAME=value` puts it in the model's run configuration."""
    cmd = read_text(os.path.join(root, "terminal", "strata_cli", "launch", "cmd.py"))
    runner = read_text(os.path.join(root, "terminal", "strata_cli", "launch", "runner.py"))
    has_arg = re.search(r'add_argument\(\s*"--set"', cmd) is not None
    has_merge = "settings_from_pairs(a.set)" in cmd
    has_extra = "extra = s.extra" in runner or "s.extra.items()" in runner
    ok = has_arg and has_merge and has_extra
    return ok, "add_argument --set=%s settings_from_pairs(a.set)=%s runner reads s.extra=%s" % (
        has_arg, has_merge, has_extra)


@check("title_area")
def title_area(root):
    """CONTRIBUTING: a title must start with [Engine]/[GUI]/[TUI]/[Benchmark]/[Docs]/[Other] + description."""
    yml = read_text(os.path.join(root, ".github", "workflows", "title-area.yml"))
    areas = sorted(set(re.findall(r'"\[([A-Za-z]+)\] "\?\*', yml)))
    want = sorted(["Engine", "GUI", "TUI", "Benchmark", "Docs", "Other"])
    on_pr = "pull_request:" in yml and "issues:" in yml
    exits_fail = "exit 1" in yml
    pat = re.compile(r"^\[(?:%s)\] .+$" % "|".join(re.escape(a) for a in want))
    accepted = ["[Engine] fix decode stop on long prompts", "[GUI] keep the model list after a tab switch"]
    rejected = ["fix decode stop on long prompts", "[Engine]", "[Bug] something", "[Other]"]
    ok = areas == want and on_pr and exits_fail \
        and all(pat.match(t) for t in accepted) and not any(pat.match(t) for t in rejected)
    return ok, "areas=%s; on pull_request+issues=%s; accepts %d/%d rejects %d/%d" % (
        ",".join(areas), on_pr, sum(1 for t in accepted if pat.match(t)), len(accepted),
        sum(1 for t in rejected if not pat.match(t)), len(rejected))


@check("tools_check_covers")
def tools_check_covers(root):
    """CONTRIBUTING: `python tools/check` runs what GitHub's Checks workflow runs."""
    yml = read_text(os.path.join(root, ".github", "workflows", "check.yml"))
    tokens = set()
    for m in re.finditer(r'^\s*-\s*\{[^}\n]*\bonly:\s*"?([a-z0-9,\-]+)"?', yml, re.M):
        for t in m.group(1).split(","):
            if t.strip():
                tokens.add(t.strip())
    p = subprocess.run([sys.executable, os.path.join(root, "tools", "check"), "--list"],
                       capture_output=True, text=True)
    steps = set()
    for line in p.stdout.splitlines():
        parts = line.split()
        if parts:
            steps.add(parts[0])
    missing = sorted(tokens - steps)
    ok = p.returncode == 0 and bool(tokens) and not missing
    return ok, "check.yml only tokens %d; tools/check steps %d; missing=%s" % (
        len(tokens), len(steps), ",".join(missing) or "none")


@check("versions_consistent")
def versions_consistent(root):
    """AGENTS.md: `Version 0.2.33, engine 0.1.83.` matches package.json and the CMake project version."""
    agents = read_text(os.path.join(root, "AGENTS.md"))
    m = re.search(r"Version\s+(\d+\.\d+\.\d+),\s+engine\s+(\d+\.\d+\.\d+)\.", agents)
    pkg = json.loads(read_text(os.path.join(root, "app", "host", "package.json")))["version"]
    cm = read_text(os.path.join(root, "engine", "CMakeLists.txt"))
    mc = re.search(r"project\(\s*strata\s+VERSION\s+(\d+\.\d+\.\d+)", cm)
    if not m or not mc:
        return False, "version claim or project(strata VERSION) not found"
    ok = m.group(1) == pkg and m.group(2) == mc.group(1)
    return ok, "AGENTS %s/%s; package.json %s; CMake %s" % (m.group(1), m.group(2), pkg, mc.group(1))


@check("readme_asset_version")
def readme_asset_version(root):
    """README names the three installers at the version package.json carries."""
    ver = json.loads(read_text(os.path.join(root, "app", "host", "package.json")))["version"]
    readme = read_text(os.path.join(root, "README.md"))
    names = ["Strata-%s-windows-x64-setup.exe" % ver,
             "Strata-%s-linux-x86_64.AppImage" % ver,
             "Strata-%s-macos-arm64.dmg" % ver]
    present = [n for n in names if n in readme]
    ok = len(present) == 3
    return ok, "version %s; README names %d/3 installer assets" % (ver, len(present))


def run(root, claims, checks=None):
    checks = CHECKS if checks is None else checks
    out, fails = [], 0
    for c in claims:
        docp = os.path.join(root, c["doc"])
        try:
            text = read_text(docp)
        except OSError as exc:
            out.append(("FAIL", c["id"], "cannot read %s: %s" % (c["doc"], exc)))
            fails += 1
            continue
        if c["need"] not in text:
            out.append(("STALE", c["id"], "snippet no longer in %s: %r" % (c["doc"], c["need"][:70])))
            fails += 1
            continue
        fn = checks.get(c["check"])
        if fn is None:
            out.append(("FAIL", c["id"], "no such check: %s" % c["check"]))
            fails += 1
            continue
        try:
            ok, detail = fn(root)
        except Exception as exc:
            ok, detail = False, "check raised %s: %s" % (type(exc).__name__, exc)
        out.append(("PASS" if ok else "FAIL", c["id"], detail))
        if not ok:
            fails += 1
    return out, fails, len(claims)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--claims", default=CLAIMS)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if a.list:
        for c in load_claims(a.claims):
            print("%-28s %-26s %s" % (c["id"], c["check"], c["doc"]))
        return 0
    claims = load_claims(a.claims)
    out, fails, total = run(a.root, claims)
    for status, cid, detail in out:
        print("%-5s %-28s %s" % (status, cid, detail))
    print("DOCS_CLAIMS: %s (%d claims, %d failed)" % ("PASS" if fails == 0 else "FAIL", total, fails))
    return 0 if fails == 0 else 1


def self_test():
    import tempfile
    ok = []

    def case(name, cond, detail=""):
        ok.append((name, bool(cond), detail))

    # 1. registry <-> CHECKS closure on the real table: no dangling name, no unused check.
    real = load_claims()
    names = {c["check"] for c in real}
    case("every registered check exists", names <= set(CHECKS), str(sorted(names - set(CHECKS))))
    case("every check function is used by the table", set(CHECKS) <= names, str(sorted(set(CHECKS) - names)))
    case("no duplicate ids", len({c["id"] for c in real}) == len(real), str(len(real)))

    # 2. machinery fixtures
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "d.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("a true claim\nand another\n")
        tables = [
            {"id": "good", "doc": "d.md", "need": "a true claim", "check": "t", "expect": ""},
            {"id": "bad", "doc": "d.md", "need": "and another", "check": "f", "expect": ""},
        ]
        checks = {"t": lambda root: (True, "ok"), "f": lambda root: (False, "wrong")}
        out, fails, total = run(tmp, tables, checks)
        st = {cid: s for s, cid, _ in out}
        case("passing claim is PASS", st.get("good") == "PASS", str(out))
        case("failing check is FAIL and counted", st.get("bad") == "FAIL" and fails == 1, str(out))
        stale = [{"id": "s", "doc": "d.md", "need": "text that was rewritten away", "check": "t", "expect": ""}]
        out2, fails2, _ = run(tmp, stale, checks)
        case("rewritten/removed claim is STALE, not a silent pass", out2[0][0] == "STALE" and fails2 == 1, str(out2))
        miss = [{"id": "m", "doc": "nope.md", "need": "x", "check": "t", "expect": ""}]
        out3, fails3, _ = run(tmp, miss, checks)
        case("missing doc is FAIL", out3[0][0] == "FAIL" and fails3 == 1, str(out3))
        out4, fails4, _ = run(tmp, [{"id": "u", "doc": "d.md", "need": "a true claim", "check": "zz", "expect": ""}], checks)
        case("unknown check name is FAIL", out4[0][0] == "FAIL" and fails4 == 1, str(out4))

        # 3. real checks reject bad fixtures (not just bless the current tree)
        bad_yml = os.path.join(tmp, ".github", "workflows")
        os.makedirs(bad_yml)
        with open(os.path.join(bad_yml, "title-area.yml"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write('on:\n  pull_request:\n  issues:\n'
                     '          case "$T" in\n            "[Engine] "?*|[GUI] "?*)\n              exit 0 ;;\n'
                     '            *)\n              exit 1 ;;\n          esac\n')
        ok_ta, det_ta = title_area(tmp)
        case("title_area fails when an allowed area is missing from the workflow", not ok_ta, det_ta)

    bad = [n for n, c, _ in ok if not c]
    for n, c, d in ok:
        print("  %s %s%s" % ("PASS" if c else "FAIL", n, "" if c else "  <- " + str(d)[:200]))
    print("self-test: %d/%d" % (len(ok) - len(bad), len(ok)))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
