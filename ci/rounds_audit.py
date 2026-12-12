#!/usr/bin/env python3
"""rounds_audit -- the axis two project audits skipped: did every conversation round leave what it claimed?

W1352/W1353 audited the repository's state (credentials, CI wiring, docs, test assets, backend guards).  Neither
asked about the rounds themselves, and the answer is not in the repository: a round that shipped nothing leaves no
commit, and a round that shipped something still says nothing about whether its reply followed the standing
instruction ("每轮必须输出完整四项报告", given 2026-11-03).

Input is the host's own session records (JSONL, one directory per project).  Two facts make naive counting lie,
and both were measured here:

  * Most `role=user` records are context injections (`<system-reminder data-role="user-context">`), not prompts.
    Counting them made "compliance" 3-25% depending on the day.  A prompt is the text in `<user_query>`.
  * The same prompt is sometimes stored twice, which manufactures turns with no reply at all (172 of 1557), and
    pairing prompts to replies then shifts by one.  Turns carrying an identical prompt are merged.
  * `timestamp` is epoch MILLISECONDS.  The first pass assumed ISO, produced no dates, and printed "0 turns" --
    a probe that measures nothing still prints a number.

What it reports, none of which depends on perfect pairing:
  A. substantive replies (>= --chars) by month, and how many carry all four report tables;
  B. replies that say 四项报告 but carry no tables -- split into "the report went to albus/w####/reply.md" (the
     file convention that was in force until W1342) and the rest, which are the rounds that really drifted;
  C. rounds (W####) named in replies with no row in the ledger, above the ledger's own floor.

Usage
  python3 ci/rounds_audit.py --sessions DIR [--ledger deploy/PROGRESS.tsv] [--chars 1500]
  python3 ci/rounds_audit.py --self-test
"""
import argparse
import collections
import datetime
import io
import json
import os
import re
import sys

HEADS = ("生产容器", "主线", "落生产", "进度")
UQ = re.compile(r"<user_query>(.*?)</user_query>", re.S)
WID = re.compile(r"\bW(1[0-3]\d\d)\b")


def read_sessions(path):
    """(kind, text, when) per record: kind is 'prompt', 'reply' or 'noise'."""
    for name in sorted(os.listdir(path)):
        if not name.endswith(".jsonl"):
            continue
        with io.open(os.path.join(path, name), encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"role"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if d.get("type") != "message" or d.get("role") not in ("user", "assistant"):
                    continue
                c = d.get("content")
                text = c if isinstance(c, str) else "\n".join(
                    (x.get("text") or "") if isinstance(x, dict) else str(x) for x in c) if isinstance(c, list) else ""
                ts = d.get("timestamp")
                if isinstance(ts, (int, float)):
                    when = datetime.datetime.fromtimestamp(ts / 1000.0)
                else:
                    try:
                        when = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).replace(tzinfo=None)
                    except Exception:
                        when = None
                kind = "noise"
                if d["role"] == "assistant":
                    kind = "reply"
                else:
                    m = UQ.search(text)
                    if m:
                        kind = "prompt"
                        text = re.sub(r"\s+", " ", m.group(1)).strip()
                yield kind, text, when


def four(ok_text):
    return all(h in ok_text for h in HEADS)


def ledger_facts(path):
    import csv
    src, floor = set(), 9999
    if not os.path.exists(path):
        return src, floor
    for r in csv.DictReader(io.open(path, encoding="utf-8-sig"), delimiter="\t"):
        ws = set(WID.findall(r.get("source") or ""))
        src |= ws
        for w in ws:
            floor = min(floor, int(w))
    return src, floor


def audit(sessions, ledger, chars):
    months = collections.defaultdict(lambda: [0, 0])
    claim_no_table = collections.Counter()
    drift = []
    prompts = []
    for kind, text, when in read_sessions(sessions):
        if kind == "prompt":
            prompts.append(text)
            continue
        if kind != "reply" or len(text) < chars:
            continue
        ok = four(text)
        if when:
            m = when.strftime("%Y-%m")
            months[m][0] += 1
            months[m][1] += ok
        if not ok and "四项报告" in text:
            if "reply.md" in text:
                claim_no_table["filed to reply.md"] += 1
            else:
                claim_no_table["in-conversation drift"] += 1
                drift.append((when.strftime("%Y-%m-%d %H:%M") if when else "?", len(text), text[:70]))
    # duplicate prompt records: merging identical consecutive prompts
    merged, dup = [], 0
    for p in prompts:
        if merged and merged[-1] == p:
            dup += 1
            continue
        merged.append(p)
    return months, claim_no_table, drift, len(prompts), dup


def self_test():
    """A fixture with the three shapes the real records have: an injection, a duplicated prompt, epoch ms."""
    import tempfile
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "x.jsonl")
        with io.open(p, "w", encoding="utf-8") as f:
            def rec(role, text, ms):
                f.write(json.dumps({"type": "message", "role": role, "timestamp": ms,
                                    "content": [{"type": "input_text" if role == "user" else "output_text",
                                                 "text": text}]}) + "\n")
            f.write(json.dumps({"type": "message", "role": "user", "timestamp": 1000,
                                "content": "<system-reminder data-role=\"user-context\">noise</system-reminder>"}) + "\n")
            good = "结论\n## 一、生产容器\n## 二、主线\n## 三、本次落生产\n## 四、进度\n" + "x" * 1600
            bad = "四项报告。\n" + "y" * 1600
            filed = "四项报告在 albus/w9/reply.md\n" + "z" * 1600
            rec("user", "<user_query>继续推进</user_query>", 2_000_000_000_000)
            rec("assistant", good, 2_000_000_001_000)
            rec("user", "<user_query>继续推进</user_query>", 2_000_000_002_000)   # duplicate record
            rec("assistant", bad, 2_000_000_003_000)
            rec("user", "<user_query>换一件事做</user_query>", 2_000_000_004_000)
            rec("assistant", filed, 2_000_000_005_000)
        months, cnt, drift, np, dup = audit(tmp, "no-such-ledger.tsv", 1500)
        checks = [
            ("noise record is not a prompt", np == 3, np),
            ("duplicate prompt merged", dup == 1, dup),
            ("one substantive reply has the four tables", sum(v[1] for v in months.values()) == 1, months),
            ("the drift is counted apart from the filed one",
             cnt["in-conversation drift"] == 1 and cnt["filed to reply.md"] == 1, dict(cnt)),
        ]
        for name, cond, got in checks:
            print("  %-46s %s (%s)" % (name, "ok" if cond else "FAIL", got))
            ok = ok and cond
    print("ROUNDS_AUDIT SELF-TEST: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sessions", help="the host's project directory holding *.jsonl session records")
    ap.add_argument("--ledger", default=os.path.join("deploy", "PROGRESS.tsv"))
    ap.add_argument("--chars", type=int, default=1500, help="what counts as a substantive reply")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.sessions or not os.path.isdir(a.sessions):
        print("--sessions DIR is required (the host's session records); --help explains why")
        return 2
    months, cnt, drift, np, dup = audit(a.sessions, a.ledger, a.chars)
    print("prompts %d (%d duplicate records merged)" % (np, dup))
    print("substantive replies (>=%d chars), four report tables by month:" % a.chars)
    tot = got = 0
    for m in sorted(months):
        n, k = months[m]
        tot += n
        got += k
        print("   %s  %3d/%3d (%.0f%%)" % (m, k, n, 100.0 * k / n))
    print("   total  %d/%d (%.0f%%)" % (got, tot, 100.0 * got / max(1, tot)))
    print("replies that say 四项报告 without the tables: %s" % dict(cnt) if cnt else "none")
    for d in drift[:10]:
        print("   drift %s len=%d | %s" % d)
    src, floor = ledger_facts(a.ledger)
    miss = collections.Counter()
    for kind, text, when in read_sessions(a.sessions):
        if kind == "reply":
            for w in set(WID.findall(text)):
                if int(w) >= floor and w not in src:
                    miss[w] += 1
    print("ledger floor W%d; rounds named in replies with no ledger row: %s"
          % (floor, ", ".join("W" + w for w in sorted(miss)) or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
