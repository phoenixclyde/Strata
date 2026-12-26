#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""report_lint -- 四件套报告的机械校验。

W1396: the structural checks had gone missing from this copy of the lint.  The standard
(`deploy/REPORT_STANDARD.md`: four tables, one per section, 3 columns `# / 项 / 值`,
14 + 6 + 4 + 4 rows) and the old T0-T4 / S checks were not enforced, so the recent rounds
could drop whole rows (3a args, 6a/6b/6c) or replace the tables with prose and still pass.
Restored here: exactly four tables, one per section, fixed row keys, three non-empty
columns, blank lines around each table, title carries the round, no dual numbering.

用法:  python ci/report_lint.py <report.md>
退出码 0 = 全字段齐备；1 = 有缺项（会逐条列出）。

设计原则：只检查「能不能被后续复核」，不检查文风。
- 容器 id 必须是 12 位 hex；引擎 md5 必须是 32 位 hex（W940 的事故靠这条兜住）
- config 必须同时写 md5 / exe / args 数 / env 数（机主两次指出这里被缩水）
- 队列必须是有序的 `A → B → C` 形态，且至少 5 个 R/P/G 编号
- W1381/P1630（百分比口径）：报告里出现 `%` 的行必须同时带 `ACCEPT_SPEC: PASS (N rows, M closed)`
  原样行（若写 `closed/rows = M/N = X%`，分子分母须与该原样行一致且算术对），或带 `a/b` 分母定义
  （如治理 `24/25 (96%)`）。旧口径把 DONE/CORRECTION/NA...全算进去报 94% 而工具 closed 是 83%——
  两个都"真"但混写让人以为覆盖率高；机器门只认 accept_spec 的 closed 口径。
"""
import re
import sys

PCT = re.compile(r"\d+(?:\.\d+)?%")
RAW_ACCEPT = re.compile(r"ACCEPT_SPEC:\s*PASS\s*\(\s*(\d+)\s+rows,\s*(\d+)\s+closed\s*\)")
CLOSED_RATIO = re.compile(r"closed\s*/\s*rows\s*=\s*(\d+)\s*/\s*(\d+)\s*=\s*\*{0,2}\s*(\d+(?:\.\d+)?)%")
RATIO_DEF = re.compile(r"\d+\s*/\s*\d+\s*[（(]\s*\d+(?:\.\d+)?%\s*[）)]")

TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")


def check_progress_percent(text):
    """W1381/P1630: a percentage in a report must sit next to the tool's raw ACCEPT_SPEC line."""
    fails = []
    for line in text.splitlines():
        if not PCT.search(line):
            continue
        raw = RAW_ACCEPT.search(line)
        ratio = CLOSED_RATIO.search(line)
        if ratio:
            if not raw:
                fails.append("W1381 百分比 %s 缺同行 `ACCEPT_SPEC: PASS (N rows, M closed)` 原样行"
                             % ratio.group(0))
                continue
            num, den, shown = int(ratio.group(1)), int(ratio.group(2)), float(ratio.group(3))
            rows, closed = int(raw.group(1)), int(raw.group(2))
            if (num, den) != (closed, rows):
                fails.append("W1381 百分比分子/分母 %d/%d 与同行 ACCEPT_SPEC (%d rows, %d closed) 不一致"
                             % (num, den, rows, closed))
            elif den == 0 or abs(round(num / den * 100.0, 2) - shown) > 0.005:
                fails.append("W1381 百分比 %s 与 %d/%d 算术不符" % (ratio.group(0), num, den))
        elif raw:
            continue
        elif "closed/rows" in line.replace(" ", ""):
            fails.append("W1381 出现 closed/rows 百分比但没有同行 ACCEPT_SPEC 原样行: %s" % line.strip()[:120])
        elif RATIO_DEF.search(line):
            continue      # denominator visible on the same line (e.g. 治理 24/25 (96%))
        else:
            # W1389: the message itself said `a/b (x%)`; that literal percent sign was read as a
            # format spec and raised ValueError instead of listing the failure (exit 1 either way,
            # but the reason was lost).  Escape it so a bad percentage is reported, not crashed.
            fails.append("W1381 百分比缺少同行 ACCEPT_SPEC 原样行或 a/b (x%%) 分母定义: %s"
                         % line.strip()[:120])
    return fails


REQ = [
    ("F1 容器/镜像", r"容器\s*/\s*镜像", [r"\b[0-9a-f]{12}\b", r"strata-gfx906:[0-9a-zA-Z.\-]+"]),
    ("F2 运行中引擎", r"运行中引擎", [r"\b[0-9a-f]{32}\b", r"\d{2},\d{3},\d{3}|\d{8,}", r"0\.1\.\d+"]),
    ("F3 config(md5+exe+args+env)", r"\bconfig\b", [r"\b[0-9a-f]{32}\b", r"exe\s*=\s*\S+", r"args\s*\*{0,2}\s*\d+", r"env\s*\*{0,2}\s*\d+"]),
    ("F4 健康", r"健康", [r"/health|status", r"restarts?\s*=?\s*\d+", r"StartedAt|启动时间"]),
    ("F5 资源隔离", r"资源隔离", [r"ulimit\s*-l", r"VmLck"]),
    ("F6 显存布局", r"显存", [r"expert cache", r"borrows", r"VRAM free"]),
    ("F7 回滚件", r"回滚件", [r"pre-|\.pre|strata-0\.1\.\d+", r"rollback|cp .*\.json"]),
    ("F8 本轮改动/三方一致", r"本轮改动", [r"零|无|—", r"disk.*build.*running|三方"]),
    ("M 主线", r"主线", [r"@\s*[0-9a-f]{7,}", r"mi50-0\.\d+\.\d+", r"落后|领先", r"脏\s*\d+\s*行", r"上游"]),
    ("P 落生产", r"本次落生产", [r"重启\s*\**\s*\d+\s*\**\s*次|重启次数", r"停机", r"回滚"]),
    ("Q 进度", r"进度", [r"\d+\s*条", r"已结\s*\d+", r"\d+\.\d+%"]),
    ("Q2 队列", r"队列", [r"→", r"[RPG]\d+(?:[’'′])?"]),
]

# W1025: two dependency facts that a reader cannot reconstruct from anything else in the
# report -- which ROCm the container actually runs, and which llama.cpp the engine was built
# against.  These are checked PER LINE: the point is that the table has a row for them, not
# that the words appear somewhere in the prose (the older checks are whole-text and that is
# exactly how a number goes missing while the gate stays green).
LINE_REQ = [
    ("F9 ROCm 版本（容器内）", r"ROCm",
     [r"\b\d+\.\d+\.\d+(?:-\d+)?\b", r"HIP|hipconfig|\.info/version"]),
    ("F10 llama.cpp 版本（容器内）", r"llama\.cpp",
     [r"b\d{4,5}", r"\b[0-9a-f]{40}\b"]),
    # W1328 / P1518: F3 used to stop at "config args N". The engine never runs that list:
    # drafting:auto strips --mtp and appends the DFlash2 block at start, so a reader of
    # "args 36" believed the MTP layer was loaded while the drafter was DFlash2. The field
    # must now carry the number the engine actually got and name the difference.
    ("F3b 运行面（argv + 差集）", r"config",
     [r"argv\s*\*{0,2}\s*\d+", r"差集[^|\n]{0,160}--[a-z]"]),
]

# W1396 / REPORT_STANDARD.md: the fixed shape of the four tables.  One table per section,
# three columns `# / 项 / 值`, rows exactly as the standard lists them.  Sub-items are rows
# inside the same table; no second table per section, no extra table in the body.
SECTIONS = [
    ("一、生产容器", ["1", "2", "3", "3a", "3b", "4", "5", "6a", "6b", "6c", "7", "8", "9", "10"]),
    ("二、主线", ["1", "2", "3", "4", "5", "6"]),
    ("三、本次落生产", ["1", "2", "3", "4"]),
    ("四、进度", ["1", "2", "3", "4"]),
]
HEADER = ["#", "项", "值"]


def table_cells(line):
    s = line.strip().replace("\\|", "\x00")
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip().replace("\x00", "\\|") for c in s.split("|")]


def find_tables(lines):
    """All GFM table blocks: (start_line, end_line_exclusive, header_cells, sep_line, data_lines)."""
    out = []
    i = 0
    n = len(lines)
    while i + 1 < n:
        if lines[i].strip().startswith("|") and TABLE_SEP.match(lines[i + 1]) and "-" in lines[i + 1]:
            j = i + 2
            while j < n and lines[j].strip().startswith("|"):
                j += 1
            out.append((i, j, table_cells(lines[i]), lines[i + 1], lines[i + 2:j]))
            i = j
        else:
            i += 1
    return out


def check_tables(text):
    """W1396: restore the structural gate (4 tables, fixed row keys, 3 non-empty cells)."""
    fails = []
    lines = text.split("\n")
    marks = []
    for name, _ in SECTIONS:
        hits = [i for i, l in enumerate(lines) if l.strip().startswith("**" + name)]
        if len(hits) != 1:
            fails.append("S 四主节：`**%s` 出现 %d 次（要恰好 1 次）" % (name, len(hits)))
            marks.append(None)
        else:
            marks.append(hits[0])
    if any(m is None for m in marks):
        return fails
    if marks != sorted(marks):
        fails.append("S 四主节：顺序不是 一→二→三→四（位置 %s）" % marks)
        return fails

    tables = find_tables(lines)
    if len(tables) != 4:
        fails.append("T1 表结构：全文有 %d 张表（四件套要恰好 4 张，每节 1 张；子项不许另起表）"
                     % len(tables))

    for si, (name, want_rows) in enumerate(SECTIONS):
        lo = marks[si]
        hi = marks[si + 1] if si + 1 < len(marks) else len(lines)
        inside = [t for t in tables if lo < t[0] < hi]
        if len(inside) != 1:
            fails.append("T1 表结构：`%s` 节里有 %d 张表（要恰好 1 张）" % (name, len(inside)))
            continue
        st, en, hdr, sep, data = inside[0]
        if hdr != HEADER:
            fails.append("T0 表结构：`%s` 表头是 %s（要固定 3 列 `| # | 项 | 值 |`）" % (name, hdr))
        if len(table_cells(sep)) != len(hdr):
            fails.append("T0 表结构：`%s` 表头 %d 列 / 分隔行 %d 列不相等 ⇒ GFM 不认这张表"
                         % (name, len(hdr), len(table_cells(sep))))
        if st > 0 and lines[st - 1].strip():
            fails.append("T4 表结构：`%s` 表格前没有空行（MD058）" % name)
        if en < len(lines) and lines[en].strip():
            fails.append("T4 表结构：`%s` 表格后没有空行（MD058）" % name)
        got_keys = []
        for k, row in enumerate(data, 1):
            c = table_cells(row)
            if len(c) != 3:
                fails.append("T2 表结构：`%s` 第 %d 行是 %d 列（表头 3 列）" % (name, k, len(c)))
            if any(not x for x in c[:3]) or len(c) < 3:
                fails.append("T3 表结构：`%s` 第 %d 行有空单元格（没数据写 `—`）" % (name, k))
            got_keys.append(c[0] if c else "")
        if got_keys != want_rows:
            fails.append("T1 表结构：`%s` 行键是 %s（标准要 %s）" % (name, got_keys, want_rows))

    # the 3a args detail and 3b env detail must stay real lists, not "未变"
    # W1457: two engine families share this four-section report.  Qwen's config carries >=15 CLI
    # flags, >=8 env vars, DFlash2/MTP and a PLE table; DeepSeek-V4.1-Flash-1214 (strata-dsv41)
    # is a separate program with 9 direct-GGUF flags, zero user env vars, DSpark-3 and an Engram
    # table.  Detect the live engine from the 3a argv itself (--model without --pack) so every
    # historical Qwen report keeps its exact thresholds and DS reports are judged on DS facts.
    argv_rows = [table_cells(row)[2] for table in tables for row in table[4]
                 if len(table_cells(row)) == 3 and table_cells(row)[0] == "3a"]
    ds_engine = bool(argv_rows) and ("--model" in argv_rows[0]) and ("--pack" not in argv_rows[0])
    for table in tables:
        for row in table[4]:
            c = table_cells(row)
            if len(c) == 3 and c[0] == "3a":
                nflag = len(set(re.findall(r"--[a-z][a-z0-9-]*", c[2])))
                need = 8 if ds_engine else 15
                if nflag < need:
                    fails.append("3a args 明细只有 %d 个 --flag（要 >=%d）" % (nflag, need))
                if ds_engine and ("--model" not in c[2] or "--engram" not in c[2]):
                    fails.append("3a DS 引擎明细要含 --model 与 --engram")
            if len(c) == 3 and c[0] == "3b":
                if ds_engine:
                    if "env" not in c[2]:
                        fails.append("3b DS 引擎明细要写明 env 项数")
                else:
                    nenv = len(set(re.findall(r"(?:STRATA_|HSA_|LLAMA_CPP_|ROCM_)[A-Z0-9_]+", c[2])))
                    if nenv < 8:
                        fails.append("3b env 明细只有 %d 个变量名（要 >=8）" % nenv)
            if len(c) == 3 and c[0] == "6b":
                if ds_engine:
                    if not re.search(r"DSpark", c[2]):
                        fails.append("6b 投机解码没写实际 drafter（DSpark）")
                    if not re.search(r"接受率|accepted|drafts", c[2]):
                        fails.append("6b 投机解码没写接受率（含 drafts 样本量与口径）")
                else:
                    if not re.search(r"DFlash2|MTP", c[2]):
                        fails.append("6b 投机解码没写实际 drafter（DFlash2/MTP）")
                    if not re.search(r"接受率|accepted", c[2]):
                        fails.append("6b 投机解码没写接受率（含样本量与口径）")
            if len(c) == 3 and c[0] == "6c":
                if ds_engine:
                    if not re.search(r"Engram", c[2]):
                        fails.append("6c Engram 没写 Engram 状态")
                    if not re.search(r"Q8_0|IQ4_NL|Q5_1|BF16", c[2]):
                        fails.append("6c Engram 没写量化格式")
                    if not re.search(r"表|table|rows|行数", c[2]):
                        fails.append("6c Engram 没写表信息")
                else:
                    if not re.search(r"PLE", c[2]):
                        fails.append("6c Engram/PLE 没写 PLE 状态")
                    if not re.search(r"Q8_0|IQ4_NL|Q5_1|BF16", c[2]):
                        fails.append("6c Engram/PLE 没写量化格式")
                    if not re.search(r"表|table|rows|行数", c[2]):
                        fails.append("6c Engram/PLE 没写行数")

    # numbering must be unique (bold headers only), and the H1 must name the round
    if re.search(r"^##\s*[一二三四]、", text, re.M):
        fails.append("S 编号唯一：正文同时出现 `**一、` 与 `## 一、` 两套编号")
    h1 = text.split("\n", 1)[0]
    if not re.search(r"\bW\d{4}\b", h1):
        fails.append("S 标题轮次：标题里没有轮次号（W####）")
    return fails


def main(argv):
    # W1353/P1578: `report_lint.py --help` opened a file literally named "--help" and died with a traceback, so a
    # mistyped path and a broken tool looked the same.  Usage is a question with an answer now.
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        print()
        print("usage: python ci/report_lint.py <report.md>   (exit 0 = 全字段齐备, 1 = 有缺项)")
        return 0 if argv else 2
    path = argv[0]
    text = open(path, encoding="utf-8").read()
    flat = re.sub(r"[ \t]+", " ", text)
    fails = []
    for name, header, pats in REQ:
        # the field must appear inside a section whose heading/row names it
        if not re.search(header, flat):
            fails.append("%-28s 缺整个字段（找不到「%s」）" % (name, header))
            continue
        missing = [p for p in pats if not re.search(p, flat)]
        if missing:
            fails.append("%-28s 字段在，但缺: %s" % (name, " / ".join(missing)))

    # queue must be ordered and long enough — take the queue line that carries the most ids
    cands = [l for l in flat.split("\n") if "队列" in l]
    if not cands:
        fails.append("%-28s 完全没有「队列」这一项" % "Q2 队列")
    else:
        # W1296: the id series is no longer R-only.  The queue has carried P#### (and a few
        # G# groups) since the P-series started, so counting only R\d+ made a compliant report
        # fail -- and the tempting "fix" is to invent R ids.  Count every series the ledger uses;
        # the intent (an ordered, long enough queue) is unchanged, and <5 still fails.
        q = max(cands, key=lambda l: len(re.findall(r"[RPG]\d+", l)))
        ids = re.findall(r"[RPG]\d+", q)
        if len(ids) < 5:
            fails.append("%-28s 队列只有 %d 个编号（要 >=5，且用 → 串起来）" % ("Q2 队列", len(ids)))
        elif "→" not in q:
            fails.append("%-28s 队列没有用 → 串成有序形态" % "Q2 队列")

    # dependency facts: they belong to the container table (section 一), so the search is
    # scoped to it -- "somewhere in the prose" is what let the value go missing before.
    scope = re.split(r"\*\*二、|## 二、|二、主线", text)[0]
    for name, header, pats in LINE_REQ:
        rows = [l for l in scope.split("\n") if re.search(header, l)]
        if not any(all(re.search(p, l) for p in pats) for l in rows):
            fails.append("%-28s 生产容器表里需要一行同时含「%s」+ %s（表内 %d 行提到该词，但没写全）"
                         % (name, header, " / ".join(pats), len(rows)))

    # W1396: the four-table shape is a hard gate again.
    fails.extend(check_tables(text))

    # W1073: 第四项 must also carry the governance progress (tunable progress + governance progress).
    if not re.search(r"治理进度", flat):
        fails.append("%-28s 缺整个字段（找不到「治理进度」）" % "Q3 治理进度")
    elif not re.search(r"治理\s*\d+\s*/\s*\d+", flat):
        fails.append("%-28s 治理进度没有 `治理 N/M` 分母" % "Q3 治理进度")

    fails.extend(check_progress_percent(text))

    if not fails:
        print("REPORT_LINT: PASS (%d fields)" % (len(REQ) + len(LINE_REQ)))
        return 0
    print("REPORT_LINT: FAIL (%d issue(s))" % len(fails))
    for f in fails:
        print("  -", f)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
