#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ci_runs_sync.py -- D7 的覆盖行只能来自真实跑过的 run，不能来自谁的一句话。

P1631 现场（W1375 收车）：
  `deploy_gate.py` 的 D7 判「本 exe 的构建 sha 在 deploy/CI_RUNS.tsv 里有一条
  Downstream gate run=success」。W1375 的候选件 `strata-0.1.80-w1375-f03ca624`
  （build sha = e70ee4cc1c50...）被 REFUSE，报表写「没有 CI run」——
  而 2026-12-14 用 GitHub 公开 API 一查：run 49277149780 / `Downstream gate` /
  head_sha e70ee4cc1c50 / conclusion success 一直是绿的。
  也就是说：**run 有，读它的通道没有**。缺证据和缺读取手段被记成了同一件事。

所以这个工具的职责只有一个：把「云端确实存在的那次 run」搬进覆盖表，并且能被复核。
  --exe/--sha   查 head_sha==sha 的 `Downstream gate` run；success 才写行
  --verify      对表里每一行回查 GitHub：conclusion 是否仍 success、head_sha 是否仍匹配
  --self-test   不联网：行格式、幂等、BOM 保持、key 匹配规则

口径（不放松 D7）：
  * 只写 status=success 的行；没有 run、run 红、run 还在跑 ⇒ 一行都不写，非零退出；
  * 仓库是公开的 ⇒ 不强制 token；但 403 限流时按 UNCONFIRMED 处理（不是 PASS 也不是 REFUSE）；
  * 行里带 html_url + head_sha + event，复核时逐项回来对；手改一行会被 --verify 抓出来
    （除非有人同时把 GitHub 上的 run 也改了，那不是本工具能防的边界）。
"""
import argparse
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
API = "https://api.github.com"
DEF_REPO = "phoenixclyde/Strata"
DEF_WORKFLOW = "downstream-gate.yml"
DEF_TABLE = "/home/albus/strata166/deploy/CI_RUNS.tsv"


def default_table():
    for p in (os.environ.get("CI_RUNS"),
              DEF_TABLE,
              os.path.join(ROOT, "deploy", "CI_RUNS.tsv")):
        if p and os.path.isfile(p):
            return p
    return DEF_TABLE


def token():
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "STRATA_GH_TOKEN"):
        if os.environ.get(name):
            return os.environ[name].strip()
    p = os.path.join(ROOT, "deploy", "tmp", "_tok.txt")
    if os.path.isfile(p):
        first = io.open(p, encoding="utf-8", errors="replace").read().splitlines()
        if first and first[0].strip():
            return first[0].strip()
    return ""


def api(path, tok="", tries=3):
    hdr = {"Accept": "application/vnd.github+json", "Accept-Encoding": "identity",
           "User-Agent": "strata-ci-runs-sync"}
    if tok:
        hdr["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(API + path, headers=hdr)
    last = None
    for i in range(max(1, tries)):
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                return 200, json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read()[:300].decode("utf-8", "replace")
            except Exception:
                pass
            if e.code in (403, 429) and "rate limit" in body.lower():
                return e.code, body        # caller decides: UNCONFIRMED, never PASS
            return e.code, body
        except Exception as e:                                  # timeout / reset / short read
            last = e
            if i + 1 < tries:
                time.sleep(1.5 * (i + 1))
    return -1, "transport error after %d tries: %r" % (tries, last)


def read_table(path):
    """Return (bom, lines).  BOM is preserved byte for byte -- appending to a BOM file with
    plain utf-8 writes a second BOM in the middle and D7's first data row becomes unreadable."""
    raw = io.open(path, "rb").read()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    return bom, text.splitlines()


def write_table(path, bom, lines):
    tmp = path + ".tmp"
    io.open(tmp, "w", encoding="utf-8", newline="\n").write("\n".join(lines) + "\n")
    if bom:
        raw = io.open(tmp, "rb").read()
        io.open(tmp, "wb").write(b"\xef\xbb\xbf" + raw)
    os.replace(tmp, path)


def parse_rows(lines):
    rows = []
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        f = line.rstrip("\r").split("\t")
        if len(f) < 4:
            continue
        rows.append({"line": n, "key": f[0], "ref": f[1], "run": f[2], "status": f[3],
                     "note": f[4] if len(f) > 4 else "",
                     "round": f[5] if len(f) > 5 else ""})
    return rows


def key_matches(key, sha):
    if not key or not sha:
        return False
    if key == sha:
        return True
    return len(key) >= 7 and len(sha) >= 7 and (sha.startswith(key) or key.startswith(sha))


def find_runs(repo, workflow, sha, tok):
    st, body = api("/repos/%s/actions/workflows/%s/runs?head_sha=%s&per_page=10" % (repo, workflow, sha), tok)
    if st != 200 or not isinstance(body, dict):
        return st, body if not isinstance(body, dict) else None
    return st, body.get("workflow_runs", [])


def already(table_rows, key, run):
    for r in table_rows:
        if str(r["run"]) == str(run) and key_matches(r["key"], key):
            return r
    return None


def build_row(sha, ref, run, note, round_id):
    return "\t".join([sha, ref or "-", str(run.get("id")), "success", note, round_id])


def record(a):
    table = a.table
    tok = token()
    st, body = find_runs(a.repo, a.workflow, a.sha, tok)
    if st == 403 or st == 429:
        print("SYNC: UNCONFIRMED API %s (rate limit / auth): %s" % (st, str(body)[:120]))
        print("  rate limit is not a verdict -- set GITHUB_TOKEN and retry")
        return 9
    if st != 200:
        print("SYNC: FAIL API %s for %s@%s: %s" % (st, a.repo, a.sha[:12], str(body)[:160]))
        return 8
    runs = [r for r in (body or []) if r.get("status") == "completed"]
    green = [r for r in runs if r.get("conclusion") == "success"]
    if not green:
        print("SYNC: REFUSE no completed success run of %s for %s (got %d run(s): %s)"
              % (a.workflow, a.sha[:12],
                 len(body or []), ", ".join("%s/%s" % (r.get("status"), r.get("conclusion")) for r in (body or []))))
        return 1
    run = sorted(green, key=lambda r: r.get("created_at") or "", reverse=True)[0]
    if not os.path.isfile(table):
        print("SYNC: FAIL 覆盖表不存在：%s" % table)
        return 8
    bom, lines = read_table(table)
    rows = parse_rows(lines)
    hit = already(rows, a.sha, run.get("id"))
    if hit:
        print("SYNC: NOOP %s 已有 run %s（第 %d 行，status=%s）"
              % (a.sha[:12], run.get("id"), hit["line"], hit["status"]))
        return 0
    note = ("event=%s; workflow=%s; head_sha=%s; conclusion=success; url=%s; %s"
            % (run.get("event"), a.workflow, (run.get("head_sha") or "")[:40],
               run.get("html_url"), a.note or "recorded from the public API"))
    row = build_row(a.sha, a.ref or run.get("head_branch"), run, note, a.round)
    if a.dry_run:
        print("SYNC: [dry-run] would append -> %s" % row[:200])
        return 0
    write_table(table, bom, lines + [row])
    print("SYNC: APPENDED %s run %s (%s) -> %s" % (a.sha[:12], run.get("id"),
                                                   run.get("html_url"), table))
    return 0


def verify(a):
    tok = token()
    if not os.path.isfile(a.table):
        print("SYNC: FAIL 覆盖表不存在：%s" % a.table)
        return 8
    _bom, lines = read_table(a.table)
    rows = parse_rows(lines)
    if a.only_sha:
        rows = [r for r in rows if a.only_sha in r["key"]]
        print("SYNC verify: 只查 key 含 %r 的 %d 行 / %s" % (a.only_sha, len(rows), a.table))
    else:
        print("SYNC verify: %d 行 / %s" % (len(rows), a.table))
    bad, unchecked, ok = 0, 0, 0
    for r in rows:
        st, body = api("/repos/%s/actions/runs/%s" % (a.repo, r["run"]), tok)
        if st in (403, 429):
            print("  ? #%-4d run %-12s UNCONFIRMED (rate limit)" % (r["line"], r["run"]))
            unchecked += 1
            continue
        if st != 200 or not isinstance(body, dict):
            print("  ! #%-4d run %-12s 回查失败 API %s" % (r["line"], r["run"], st))
            bad += 1
            continue
        sha = body.get("head_sha") or ""
        wf = (body.get("name") or "") + "/" + ((body.get("path") or "").split("/")[-1])
        concl = body.get("conclusion")
        if r["status"] == "exempt":
            ok += 1
            continue
        if concl != "success" or not key_matches(r["key"], sha):
            print("  x #%-4d run %-12s key=%s 云端 head=%s conclusion=%s -- 行与事实不符"
                  % (r["line"], r["run"], r["key"][:12], sha[:12], concl))
            bad += 1
            continue
        ok += 1
        if a.verbose:
            print("  + #%-4d run %-12s %s success" % (r["line"], r["run"], sha[:12]))
    print("SYNC verify: ok=%d bad=%d unchecked=%d" % (ok, bad, unchecked))
    return 0 if bad == 0 and unchecked == 0 else (2 if bad else 9)


def self_test():
    import tempfile
    cases = []

    def eq(name, got, want):
        cases.append((name, got == want))

    eq("key 全等", key_matches("e70ee4cc1c50", "e70ee4cc1c50"), True)
    eq("key 前缀", key_matches("e70ee4cc1", "e70ee4cc1c50"), True)
    eq("key 反向前缀", key_matches("e70ee4cc1c50", "e70ee4cc1"), True)
    eq("key 不同", key_matches("e70ee4cc1", "6c294c010a"), False)
    eq("exe 名不当 sha", key_matches("strata-0.1.80-w1375", "e70ee4cc1c50"), False)

    d = tempfile.mkdtemp()
    p = os.path.join(d, "CI_RUNS.tsv")
    io.open(p, "wb").write(b"\xef\xbb\xbf# hdr\n#\n" + b"")
    bom, lines = read_table(p)
    eq("BOM 读出", bom, True)
    write_table(p, bom, lines + ["deadbeef\tdemo\t1\tsuccess\tx\tW1"])
    _b2, l2 = read_table(p)
    eq("BOM 保持且只一处", (l2[0], len(l2)), ("# hdr", 3))
    rows = parse_rows(l2)
    eq("一行被解析", (len(rows), rows[0]["run"], rows[0]["status"]), (1, "1", "success"))
    eq("幂等命中", already(rows, "deadbeef", "1") is not None, True)
    eq("幂等不误伤", already(rows, "deadbeef", "2"), None)

    st, body = find_runs.__name__, "find_runs"
    # 行形状：D7 只读前 4 列，第 5/6 列是人读的证据
    row = build_row("a" * 40, "gfx906/mi50", {"id": 7}, "event=push", "W1376")
    f = row.split("\t")
    eq("行有 6 列且 status=success", (len(f), f[3]), (6, "success"))
    eq("空 ref 写占位符", build_row("a" * 40, None, {"id": 7}, "n", "W").split("\t")[1], "-")

    bad = [n for n, o in cases if not o]
    for n, o in cases:
        print("%s %s" % ("ok  " if o else "FAIL", n))
    print("SELFTEST %s (%d/%d)" % ("PASS" if not bad else "FAIL", len(cases) - len(bad), len(cases)))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=None, help="只作标签（D7 用 sha 匹配，exe 名可省）")
    ap.add_argument("--sha", default=None)
    ap.add_argument("--ref", default=None)
    ap.add_argument("--repo", default=DEF_REPO)
    ap.add_argument("--workflow", default=DEF_WORKFLOW)
    ap.add_argument("--table", default=None)
    ap.add_argument("--note", default=None)
    ap.add_argument("--round", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--only-sha", default=None,
                    help="--verify 时只回查 key 含该子串的行（无 token 时限流 60/时，全表 84 行会撞）")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    a.table = a.table or default_table()

    if a.self_test:
        return self_test()
    if a.verify:
        return verify(a)
    if not a.sha:
        print("SYNC: --sha 必给（或 --verify / --self-test）")
        return 2
    if not re.match(r"^[0-9a-f]{7,40}$", a.sha):
        print("SYNC: --sha 不是 sha：%r" % a.sha)
        return 2
    return record(a)


if __name__ == "__main__":
    sys.exit(main())
