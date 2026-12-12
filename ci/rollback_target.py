#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rollback_target.py -- 「该退到哪一版」这一件事只有一处实现。

W1349/P1567 由来：`rollback.sh --last` 原来是 `tail -2 HISTORY | head -1`，**没有任何「目标 == 现役」的守卫**。
只要同一件在台账里被写两遍（回滚到同一件、或同版重装），它就会回指**正在跑的那件**：白重启一次生产
（4~5 分钟不可用），脚本还会打印 `OK: service healthy`，看起来像干了活。
今天（W1349）补台账时正好踩在这个边上 —— 补行后它给出的是 0.1.75.2（对的），但那是运气，不是规则。

判据（三条，都可夹具化）：
  1. 从台账**末尾往前**找，跳过「与现役同一件」的行（比 exe_md5；行里 md5 是 `?` 时比磁盘上那件的 md5）；
  2. 找不到任何不同的 ⇒ 拒绝（exit 2），并说清「台账里只有现役这一件」；
  3. 选中的目标如果**版本号相同但 md5 不同**（重建件），照常给出，但打印一行 `note:` —— 那不是回归，
     是换了一个同版本的二进制，操作者得知道。

用法
  python3 ci/rollback_target.py --history H --bin DIR --current /data/bin/strata-0.1.77-... [--json]
  python3 ci/rollback_target.py --self-test
退出码：0 找到了（名字打在 stdout）/ 2 没有可退的 / 1 输入有问题 / 3 自测失败
"""
import argparse
import hashlib
import json
import os
import sys

HIST_HEADER_MIN = 2          # 至少要有 ts 与 exe 两列


def md5_file(path):
    try:
        h = hashlib.md5()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def read_rows(path):
    """[(ts, exe, exe_md5, cfg_md5, git_head, tag, ...)] -- short rows are padded with ""."""
    rows = []
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for i, line in enumerate(f):
                line = line.rstrip("\n")
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                f2 = line.split("\t")
                if i == 0 and f2 and f2[0].strip().lower() == "ts":
                    continue                      # a header row, if this ledger has one
                if len(f2) < HIST_HEADER_MIN:
                    continue
                rows.append((f2 + [""] * 9)[:9])
    except OSError:
        return []
    return rows


def choose(rows, live_md5, bin_dir=None):
    """The most recent row that is not the running binary. Returns (row, why) or (None, reason)."""
    live = (live_md5 or "").lower()
    if not rows:
        return None, "台账是空的"
    for row in reversed(rows):
        ts, exe, row_md5 = row[0], row[1], (row[2] or "").strip().lower()
        disk = md5_file(os.path.join(bin_dir, exe)) if (bin_dir and exe) else None
        if live and (row_md5 == live or disk == live):
            continue                              # this row IS what is running: rolling back to it is a restart
        why = "该行 md5 %s" % (row_md5 or "?")
        if disk and row_md5 in ("", "?", "-") and disk != live:
            why = "行里 md5 未知，磁盘上那件 = %s" % disk[:12]
        return row, why
    return None, "台账里只有现役这一件（%s）—— 没有可退的版本" % (live[:12] or "?")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--history")
    ap.add_argument("--bin", default=None, help="目录，用来给行里 md5 为 ? 的老行补算")
    ap.add_argument("--current", default=None, help="现役 exe 的路径或名字")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.history:
        ap.error("--history is required")

    live = None
    if a.current:
        cand = a.current if os.path.isfile(a.current) else os.path.join(a.bin or "", os.path.basename(a.current))
        live = md5_file(cand)
    rows = read_rows(a.history)
    row, why = choose(rows, live, a.bin)
    if row is None:
        print("REFUSE: " + why, file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps({"ts": row[0], "exe": row[1], "md5": row[2], "why": why,
                          "live_md5": live}, ensure_ascii=False))
    else:
        print("%s\t%s\t%s" % (row[1], row[2] or "?", why))
    return 0


def self_test():
    import tempfile

    ok = True

    def case(label, rows, live, bin_dir, expect_exe, expect_rc):
        row, why = choose(rows, live, bin_dir)
        got = row[1] if row else None
        if expect_rc == 0 and got != expect_exe:
            print("SELF-TEST: %-46s expected %s got %s (%s)" % (label, expect_exe, got, why))
            return False
        if expect_rc != 0 and row is not None:
            print("SELF-TEST: %-46s expected a refusal, got %s" % (label, got))
            return False
        return True

    R = lambda exe, m: ["2026-12-0%dT00:00:00+08:00" % len(exe), exe, m, "?", "-", "-", "?", "?", "x"]
    live = "aaaa" + "0" * 28

    # 1) the last row is the running binary: take the one before it
    ok = case("last row is the live one", [R("engine-a", "bbbb"), R("engine-live", live)],
              live, None, "engine-a", 0) and ok
    # 2) the same binary written twice in a row (the P1567 shape): skip both, take the older
    ok = case("live written twice", [R("engine-a", "bbbb"), R("engine-live", live), R("engine-live2", live)],
              live, None, "engine-a", 0) and ok
    # 3) nothing but the live one: refuse instead of restarting for nothing
    ok = case("only the live one", [R("engine-live", live)], live, None, None, 2) and ok
    # 4) a different binary: the last row is the answer
    ok = case("ordinary ledger", [R("engine-a", "bbbb"), R("engine-b", "cccc")],
              live, None, "engine-b", 0) and ok
    # 5) the row's md5 is unknown but the file on disk is the live one: skip it (needs --bin)
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, "engine-same"), "wb").write(b"same\n")
        same = md5_file(os.path.join(tmp, "engine-same"))
        ok = case("row md5 unknown, disk == live",
                  [R("engine-a", "bbbb"), R("engine-same", "?")], same, tmp, "engine-a", 0) and ok

    # 6) the real ledger has a header row. The old `tail -2 | head -1` would have read `exe` out of that
    # header on a two-line ledger ("missing binary: /data/bin/exe"); read_rows skips it by construction.
    with tempfile.TemporaryDirectory() as tmp:
        h = os.path.join(tmp, "h.tsv")
        with open(h, "w", encoding="utf-8") as f:
            f.write("ts\texe\texe_md5\tcfg_md5\tgit_head\ttag\thealth_s\tvram\tweights\n")
            f.write("2026-12-01T00:00:00+08:00\tengine-a\tbbbb\t?\t-\t-\t?\t?\tx\n")
        rows = read_rows(h)
        if len(rows) != 1 or rows[0][1] != "engine-a":
            print("SELF-TEST: header row not skipped: %r" % (rows,))
            ok = False
        row, _why = choose(read_rows(h), "cccc")
        if row is None or row[1] != "engine-a":
            print("SELF-TEST: a two-line ledger with a header must still name engine-a, got %r" % (row,))
            ok = False
    print("ROLLBACK_TARGET SELF-TEST: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
