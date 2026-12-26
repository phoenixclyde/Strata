#!/usr/bin/env python3
"""release_check -- the five pointers of a release, in one command (W1021, W1022; W1424/P1461).

Why: a release writes the version in four independent places and any one of them can be
stale.  On 2026-11-06 the engine was deployed as `strata-0.1.56-091` while its source said
0.1.57, because `build.ninja` had cached `-DSTRATA_VERSION="0.1.56"`.  Nothing failed: the
binary ran, health was ok, and the label was simply wrong.

    tag                     git describe on the production source tree
    image                   BUILD-IMAGE.json inside the image the container runs
    binary                  the config's exe --version (+ md5); config taken from the container
    compile-time define     -DSTRATA_VERSION in the build dir (build.ninja, else _ci_all.txt)
    llama.cpp pin           ci/lcpp_picks/PIN.toml build_pin sha == the backends workflow pin
                            == BUILD-IMAGE.json ggml_pin (tag alias or sha) == the git tree OID
                            of the ggml tree the build used (computed from its bytes)

W1424/P1461: since W1303 the image carries no third_party/llama.cpp -- the engine is built with
-DSTRATA_GGML_DIR=/ggml against a host llama.cpp tree, so the old "tree inside the image" row
could never pass.  The tree row now judges that build tree: the host path comes from the
REBUILD_RECIPE.tsv row of the running exe (/ggml=<path>) and its git tree OID is computed from
the bytes (blob = sha1("blob <n>\\0" + data), as ci/ggml_identity.py does; no .git needed).

Every field must name the same engine version, and the container's image must be the one
the release claims.  Exit non-zero with the table when they disagree.

Usage: release_check.py [--repo DIR] [--build DIR] [--container NAME] [--recipe FILE] [--json] [--offline]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys

DEF_REPO = "/home/albus/strata166/pr/strata-fork"
DEF_CONT = "strata166-407"
DEF_RECIPE = "/home/albus/strata166/deploy/REBUILD_RECIPE.tsv"


def _pointer_build():
    """Resolve the candidate artifact from the single authoritative pointer.

    The old default was build-r28, whose `strata` is 5e63174d -- a 2026-10 build kept only as
    history.  Every release row that read it compared today's binary against a stale one
    (same class as D21/D12: two sources of truth).  Pointer wins; the literal is the fallback
    for a box that has no pointer yet.
    """
    ptr = os.environ.get("DEPLOY_POINTER") or "/home/albus/strata166/deploy/CANDIDATE_POINTER.tsv"
    try:
        import io as _io
        for ln in _io.open(ptr, encoding="utf-8-sig"):
            if ln.lstrip().startswith("#") or not ln.strip():
                continue
            f = ln.rstrip("\n").split("\t")
            if len(f) >= 2 and f[0].strip() == "build_dir":
                return f[1].strip()
    except OSError:
        pass
    return "/home/albus/strata166/build-pipeline-r34-2"      # 升级轮约定目录，不再回退 build-r28


DEF_BUILD = _pointer_build()


def sh(cmd, **kw):
    r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, **kw)
    return r.returncode, (r.stdout + r.stderr).strip()


def _blob_sha1(path):
    h = hashlib.sha1()
    h.update(b"blob %d\0" % os.path.getsize(path))
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.digest()


def _tree_entries(d):
    names = [n for n in os.listdir(d) if n != ".git"]
    # git orders a directory's entries as if every directory name ended in "/"
    names.sort(key=lambda n: (n + "/") if os.path.isdir(os.path.join(d, n)) and not os.path.islink(os.path.join(d, n)) else n)
    return names


def _git_tree_oid(root):
    """Git tree OID of a work tree computed from its bytes; needs no .git (W1424/P1461)."""
    def rec(d):
        body = b""
        for n in _tree_entries(d):
            p = os.path.join(d, n)
            nb = n.encode("utf-8", "surrogateescape")
            if os.path.islink(p):
                t = os.readlink(p).encode("utf-8", "surrogateescape")
                body += b"120000 " + nb + b"\0" + hashlib.sha1(b"blob %d\0" % len(t) + t).digest()
            elif os.path.isdir(p):
                body += b"40000 " + nb + b"\0" + rec(p)
            else:
                mode = b"100755" if os.access(p, os.X_OK) else b"100644"
                body += mode + b" " + nb + b"\0" + _blob_sha1(p)
        return hashlib.sha1(b"tree %d\0" % len(body) + body).digest()
    return rec(root).hex()


def _read_pins(path):
    """The [[pin]] blocks of ci/lcpp_picks/PIN.toml as dicts (role, sha, alias, tree, ...)."""
    out = []
    if not os.path.isfile(path):
        return out
    cur = None
    for ln in io.open(path, encoding="utf-8", errors="replace"):
        s = ln.strip()
        if s == "[[pin]]":
            if cur:
                out.append(cur)
            cur = {}
            continue
        if cur is None:
            continue
        m = re.match(r'([A-Za-z_]+)\s*=\s*"([^"]*)"', s)
        if m:
            cur[m.group(1)] = m.group(2)
    if cur:
        out.append(cur)
    return out


def _live_config(container):
    """(exe, config) from the running container's own command line and its /data mount."""
    rc, cmd = sh(["docker", "inspect", "-f", "{{json .Config.Cmd}}", container])
    if rc != 0:
        return "", {}
    try:
        argv = json.loads(cmd)
    except Exception:
        return "", {}
    # the container command is one shell string (bash -lc "cd /src/terminal && exec ... --config PATH")
    text = " ".join(argv) if isinstance(argv, list) else str(argv)
    mc = re.search(r"--config\s+(\S+)", text)
    cpath = mc.group(1).strip("'\"") if mc else ""
    if not cpath:
        return "", {}
    rc, mounts = sh(["docker", "inspect", "-f", "{{json .Mounts}}", container])
    if rc != 0:
        return "", {}
    try:
        ms = json.loads(mounts)
    except Exception:
        return "", {}
    host = ""
    for m in ms or []:
        dst = (m.get("Destination") or "").rstrip("/")
        if dst and (cpath == dst or cpath.startswith(dst + "/")):
            host = os.path.join(m.get("Source") or "", cpath[len(dst):].lstrip("/"))
            break
    if not host or not os.path.isfile(host):
        return "", {}
    try:
        cfg = json.load(io.open(host, encoding="utf-8"))
    except Exception:
        return "", {}
    return str(cfg.get("exe") or ""), cfg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=DEF_REPO)
    ap.add_argument("--build", default=DEF_BUILD)
    ap.add_argument("--container", default=DEF_CONT)
    ap.add_argument("--recipe", default=os.environ.get("DEPLOY_RECIPE") or DEF_RECIPE)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--offline", action="store_true",
                    help="skip the rows that need the live box (container, image, binary); "
                         "the tag / pin / build rows are still judged")
    a = ap.parse_args()

    rows, fails = [], []

    # Rows that can only be judged where the engine actually runs.  On a GitHub runner there is
    # no container and no /data/bin, and the run used to die on `docker inspect` with
    # "no such object: strata166-407" -- a host fact scored as a release failure.  --offline turns
    # those into SKIP, which is what a static run can honestly say about them.
    OFFLINE_ROWS = {"container image", "BUILD-IMAGE.json", "binary", "engine versions agree",
                    "llama.cpp pin (release)", "llama.cpp tree (build)"}

    def live(name):
        return not (a.offline and name in OFFLINE_ROWS)

    def add(name, value, ok, note=""):
        if not live(name):
            rows.append({"field": name, "value": "SKIP (needs the live box)",
                         "ok": True, "note": "not checkable on a runner"})
            return
        rows.append({"field": name, "value": value, "ok": ok, "note": note})
        if not ok:
            fails.append(name)

    # 1. tag
    rc, tag = sh(["git", "-C", a.repo, "describe", "--tags"])
    rc2, sha = sh(["git", "-C", a.repo, "rev-parse", "--short", "HEAD"])
    add("tag", "%s @ %s" % (tag, sha), rc == 0 and tag.startswith("mi50-"),
        "must be a mi50-* tag on HEAD")

    # 2. image the container runs + its BUILD-IMAGE.json
    img, meta = "", {}
    if live("container image"):
        rc, img = sh(["docker", "inspect", "-f", "{{.Config.Image}}", a.container])
        if rc != 0:
            img = ""
    add("container image", img or "(none)", bool(img) and img.startswith("strata-gfx906:"),
        "the container must run a strata-gfx906 image")

    if live("BUILD-IMAGE.json") and img:
        rc, js = sh(["docker", "run", "--rm", "--entrypoint", "sh", img, "-c",
                     "cat /src/BUILD-IMAGE.json"], timeout=120)
        try:
            meta = json.loads(js)
        except Exception:
            meta = {}
    img_tag = img.split(":", 1)[1] if ":" in img else ""
    meta_ok = (bool(meta) and all(meta.get(k) for k in ("source_sha", "ggml_pin", "stack", "image_tag_standard"))
               and bool(re.fullmatch(r"[0-9a-f]{40}", str(meta.get("source_sha", ""))))
               and meta.get("image_tag_standard") == img_tag)
    add("BUILD-IMAGE.json", json.dumps(meta, ensure_ascii=False) if meta else "(unreadable)", meta_ok,
        "needs source_sha (40 hex), ggml_pin, stack, and image_tag_standard == the image tag the container runs")

    # 3. the binary the live config points at (config path read from the container's own cmdline)
    exe, cfg = "", {}
    if live("binary"):
        exe, cfg = _live_config(a.container)
    rc, ver, md5 = 1, "", ""
    if live("binary") and exe:
        rc, ver = sh(["docker", "exec", a.container, exe, "--version"])
        rc2, md5 = sh(["docker", "exec", a.container, "md5sum", exe])
    # W1458/P1734: engine families print their own --version form: Qwen family "strata 0.1.96",
    # dsv41 "strata-dsv41 0.1.96 build dsv41" (an independent engine, not linked to llama.cpp/ggml).
    mver = re.match(r"(strata(?:-[a-z0-9]+)?)\s+([0-9]+(?:\.[0-9]+)+)\b", ver or "")
    is_dsv41 = bool(cfg.get("arch") == "deepseek41" or (os.path.basename(exe) or "").startswith("strata-dsv41"))
    add("binary", "%s | %s | %s" % (os.path.basename(exe) or "?", ver or "?", (md5.split()[0] if md5 else "?")),
        rc == 0 and bool(mver),
        "the config's exe in the container must answer --version with strata [family] <x.y.z>")

    # 4. compile-time define cached in the build dir
    btxt = ""
    for fn in ("build.ninja", "_ci_all.txt"):
        fp = os.path.join(a.build, fn)
        if os.path.isfile(fp):
            btxt = io.open(fp, encoding="utf-8", errors="replace").read()
            break
    versions = sorted(set(re.findall(r'DSTRATA_VERSION=\\?"([0-9]+(?:\.[0-9]+)+)\\?"', btxt)))
    add("compile-time version", ",".join(versions) or "(none)", len(versions) == 1,
        "a single value in build.ninja (or _ci_all.txt), or the build dir mixes versions")

    # agreement: binary == compile-time define == the engine version the image's source declares
    engine_bin = mver.group(2) if mver else ""   # W1458/P1734: family-agnostic version token
    engine_def = versions[0] if len(versions) == 1 else ""
    engine_img = ""
    if live("engine versions agree") and img:
        rci, proj = sh(["docker", "run", "--rm", "--entrypoint", "sh", img, "-c",
                        "grep -m1 '^project(' /src/engine/CMakeLists.txt"], timeout=120)
        mg = re.search(r"VERSION\s+([0-9.]+)", proj or "")
        engine_img = mg.group(1) if mg else ""
    same = bool(engine_bin and engine_def and engine_img) and engine_bin == engine_def == engine_img
    add("engine versions agree", "bin=%s image=%s define=%s" % (engine_bin or "?", engine_img or "?", engine_def or "?"),
        same, "bin, image source (engine/CMakeLists.txt project VERSION) and compile-time define must all agree")

    # 5. llama.cpp pin -- the dependency that decides quantisation and kernel behaviour.
    # W1424/P1461: the declarations of this tree are ci/lcpp_picks/PIN.toml (build_pin) and the
    # backends workflow that fetches the same commit; the old third_party/ggml/VERSION.txt in the
    # repo root is gone in the 0.2.x layout.  They must agree; a disagreement is the failure.
    pins = _read_pins(os.path.join(a.repo, "ci", "lcpp_picks", "PIN.toml"))
    alias_sha = {p.get("alias", ""): p.get("sha", "") for p in pins if p.get("alias") and p.get("sha")}
    build_pin = next((p for p in pins if p.get("role") == "build_pin"), {})
    pin_ver = build_pin.get("sha", "")
    pin_wf = ""
    wf_dir = os.path.join(a.repo, ".github", "workflows")
    if os.path.isdir(wf_dir):
        for fn in sorted(os.listdir(wf_dir)):
            if not fn.endswith((".yml", ".yaml")):
                continue
            wtxt = io.open(os.path.join(wf_dir, fn), encoding="utf-8", errors="replace").read()
            mw = re.search(r"(?:LLAMA_CPP_COMMIT:\s*|fetch\b[^\n]*\borigin\s+)([0-9a-f]{40})", wtxt)
            if mw:
                pin_wf = mw.group(1)
                break
    pin_up = pin_ver or pin_wf
    add("llama.cpp pin (upstream)", pin_ver or pin_wf or "(not declared)",
        bool(pin_up) and (not (pin_ver and pin_wf) or pin_ver == pin_wf),
        "ci/lcpp_picks/PIN.toml build_pin sha and the workflow's llama.cpp fetch pin must both exist and agree")

    pin_img_raw = str(meta.get("ggml_pin") or "").strip()
    pin_img = alias_sha.get(pin_img_raw, pin_img_raw) if pin_img_raw else ""
    full = bool(re.fullmatch(r"[0-9a-f]{40}", pin_img))
    add("llama.cpp pin (release)", "%s -> %s" % (pin_img_raw or "(absent)", pin_img or "(unresolved)"),
        full and (not pin_up or pin_img == pin_up),
        "BUILD-IMAGE.json ggml_pin (tag alias or 40-hex sha) must resolve through PIN.toml to the full build pin sha")

    # the tree the engine was actually compiled from (W1424/P1461: not in the image since W1303).
    # Host path comes from the rebuild recipe row of the running exe (/ggml=<path>); the tree OID
    # is computed from the bytes, so a damaged .git in that tree does not matter.
    th, tree_path, want_tree, ok_tree = "", "", build_pin.get("tree", ""), True
    if live("llama.cpp tree (build)") and is_dsv41:
        # W1458/P1734: dsv41 is an independent engine; it does not link llama.cpp/ggml, so there is no /ggml tree.
        th, tree_path, want_tree, ok_tree = "n/a", "dsv41 (independent engine, no llama.cpp/ggml)", "", True
    elif live("llama.cpp tree (build)"):
        exe_base = os.path.basename(exe) if exe else ""
        rec_row = []
        if exe_base and os.path.isfile(a.recipe):
            for ln in io.open(a.recipe, encoding="utf-8-sig", errors="replace"):
                if ln.startswith("#") or not ln.strip():
                    continue
                f = ln.rstrip("\n").split("\t")
                if f and f[0].strip() == exe_base:
                    rec_row = f
                    break
        rtext = "\t".join(rec_row)
        m = re.search(r"/ggml=(\S+)", rtext)
        tree_path = m.group(1) if m else ""
        m2 = re.search(r"\btree ([0-9a-f]{40})\b", rtext)
        rec_tree = m2.group(1) if m2 else ""
        if tree_path and os.path.isdir(tree_path):
            th = _git_tree_oid(tree_path)
        pin_tree = build_pin.get("tree", "")
        want_tree = pin_tree or rec_tree
        ok_tree = (bool(th) and bool(want_tree) and th == want_tree
                   and (not rec_tree or not pin_tree or rec_tree == pin_tree))
    add("llama.cpp tree (build)", "%s %s claimed=%s" % (th[:12] or "?", tree_path or "(no /ggml= in recipe)", (want_tree or "(absent)")[:12]),
        ok_tree,
        ("dsv41 is an independent engine and does not link llama.cpp/ggml; no /ggml tree to verify" if is_dsv41 else
         "git tree OID computed from the build's ggml tree bytes must equal PIN.toml build_pin tree (and the recipe's)"))

    # and the engine must have been compiled from a ggml tree, not from a stale copy
    refs = 0
    for fn, pat in (("build.ninja", "/ggml/"), ("_ci_all.txt", "/llama.cpp/")):
        fp = os.path.join(a.build, fn)
        if os.path.isfile(fp):
            refs = io.open(fp, encoding="utf-8", errors="replace").read().count(pat)
            if refs:
                break
    add("llama.cpp in engine build", "%d references to the ggml tree" % refs, refs > 0,
        "the build dir must reference the ggml tree (build.ninja /ggml/ or _ci_all.txt /llama.cpp/); 0 means the engine used something else")

    if a.json:
        print(json.dumps({"rows": rows, "fails": fails}, ensure_ascii=False, indent=1))
    else:
        for r in rows:
            print("  [%s] %-22s %s" % ("ok " if r["ok"] else "FAIL", r["field"], r["value"]))
            if r["note"] and not r["ok"]:
                print("        -> %s" % r["note"])
    print("RELEASE_CHECK: %s" % ("PASS" if not fails else "FAIL (%s)" % ", ".join(fails)))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
