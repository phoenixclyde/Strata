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
  A. substantive replies (>= --chars) by month, and how many carry all four report parts (W1409);
  B. replies that say 四项报告 but carry no report parts -- split into "the report went to albus/w####/reply.md"
     (the file convention that was in force until W1342) and the rest, which are the rounds that really drifted;
  C. rounds (W####) named in replies with no row in the ledger, above the ledger's own floor.

W1409: part A was a literal-substring machine (`"生产容器" in text and "落生产" in text and ...`) and it started
lying the day the headings drifted.  Rounds W1377-W1395 titled the first part `一、生产十字段（10 字段…）` and the
third `三、本次落生产` / `三、落产情况`, so the old check counted 28 December report replies as drift.  `four()` now
looks for four heading lines (any markdown emphasis: `#`, `**`, `一、`/`①`) that name the four parts.  The difference
is measured, not assumed: on this host's records (2026-12-17) literal 383/1052 (36%) vs structural 521/1052 (50%);
December 93/132 (70%) vs 130/132 (98.5%), the remaining two being the real 2026-12-07 non-report answers (Actions
disabled debugging).  The self-test pins both a variant heading style and a prose-only claim.

W1414: the other half of P1580 -- "drift does not grow".  W1409 fixed which replies count as drift; nothing yet
recorded what the drift was, so a new drifting round would just be a bigger number in a prose report.  The
baseline `ci/ROUNDS_DRIFT_BASELINE.tsv` lists the known drift minutes (13 as of 2026-12-18: 8 on 2026-11-14,
3 on 2026-11-28, the 2 real 2026-12-07 drifts).  `--baseline FILE` fails on any drift entry not listed and on a
listed entry that went missing (stale baseline), and fails if the records shrank.  The checker is read-only;
the writer is `albus/w1414/record_drift_baseline.py` on the host.

Usage
  python3 ci/rounds_audit.py --sessions DIR [--ledger deploy/PROGRESS.tsv] [--chars 1500]
                             [--baseline ci/ROUNDS_DRIFT_BASELINE.tsv]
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

# W1409: the four parts by the words rounds used in their section headings.  Keep each tuple generous -- the point
# is the four-part structure, not one round's wording; the self-test pins a variant style and a negative.
PARTS = (
    ("production", ("生产", "容器", "十字段", "十段")),
    ("mainline", ("主线",)),
    ("landed", ("落生产", "落产", "落库", "本次落", "本轮落", "本轮成果", "本轮改动")),
    ("progress", ("进度", "队列")),
)
HEAD_LINE = re.compile(r"^\s*(#{1,4}\s|\*\*|[一二三四][、.]|[①②③④])")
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
    """True when the reply has a heading for each of the four report parts (W1409: structure, not exact wording)."""
    hs = [l.strip() for l in ok_text.splitlines() if l.strip() and HEAD_LINE.match(l)]
    return all(any(any(w in h for w in words) for h in hs) for _, words in PARTS)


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


def load_baseline(path):
    """The recorded drift baseline: key/value TSV, one `known` row per drift minute (W1414)."""
    b = {"known": [], "drift": None, "substantive": None}
    with io.open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.rstrip("\n").rstrip("\r")
            if not line.strip() or line.lstrip("\ufeff").startswith("#") or line == "key\tvalue":
                continue
            k, _, v = line.partition("\t")
            if k == "known":
                b["known"].append(v)
            elif k == "drift":
                b["drift"] = int(v)
            elif k == "substantive":
                b["substantive"] = int(v)
            elif k not in ("date", "four"):
                raise ValueError("unknown baseline key %r" % k)
    if b["drift"] is None:
        raise ValueError("baseline has no drift count")
    if b["drift"] != len(b["known"]):
        raise ValueError("baseline drift=%d but %d known rows" % (b["drift"], len(b["known"])))
    return b


def drift_verdict(drift, substantive, baseline):
    """(ok, line) comparing the measured drift list against the recorded baseline, read-only."""
    known = list(baseline["known"])
    seen = [d[0] for d in drift]
    new = [d for d in drift if d[0] not in known]
    stale = [k for k in known if k not in seen]
    fails = []
    if new:
        fails.append("new drift: " + "; ".join("%s len=%d | %s" % (d[0], d[1], d[2][:60]) for d in new))
    if stale:
        fails.append("stale baseline: listed drift gone: " + ", ".join(stale))
    if len(drift) != baseline["drift"]:
        fails.append("drift count %d != baseline %d" % (len(drift), baseline["drift"]))
    if baseline["substantive"] is not None and substantive < baseline["substantive"]:
        fails.append("session records shrank: substantive %d < baseline %d" % (substantive, baseline["substantive"]))
    if fails:
        return False, "ROUNDS_DRIFT: FAIL (" + "; ".join(fails) + ")"
    return True, "ROUNDS_DRIFT: PASS (%d known drift entries, 0 new; substantive %d)" % (len(drift), substantive)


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
            good_v = "结论\n## 一、生产十字段（10 字段）\n## 二、主线\n## 三、本次落生产\n## 四、进度与队列\n" + "x" * 1600
            bad = "四项报告。\n" + "y" * 1600
            filed = "四项报告在 albus/w9/reply.md\n" + "z" * 1600
            rec("user", "<user_query>继续推进</user_query>", 2_000_000_000_000)
            rec("assistant", good, 2_000_000_001_000)
            rec("user", "<user_query>继续推进</user_query>", 2_000_000_002_000)   # duplicate record
            rec("assistant", bad, 2_000_000_003_000)
            rec("user", "<user_query>换一件事做</user_query>", 2_000_000_004_000)
            rec("assistant", filed, 2_000_000_005_000)
            rec("user", "<user_query>再换一件事做</user_query>", 2_000_000_006_000)
            rec("assistant", good_v, 2_000_000_007_000)
        months, cnt, drift, np, dup = audit(tmp, "no-such-ledger.tsv", 1500)
        # W1414: the drift baseline -- exact list passes; an unknown drift minute fails; a listed minute that
        # disappeared fails (stale); fewer substantive replies than recorded fails (records cannot shrink).
        tot = sum(v[0] for v in months.values())
        bl = os.path.join(tmp, "baseline.tsv")
        def write_base(known, substantive, label):
            with io.open(bl, "w", encoding="utf-8", newline="") as f:
                f.write("# fixture\nkey\tvalue\ndate\t2026-12-18\nsubstantive\t%d\ndrift\t%d\n" % (substantive, len(known)))
                for k in known:
                    f.write("known\t%s\n" % k)
        write_base([drift[0][0]], tot, "ok")
        ok1, m1 = drift_verdict(drift, tot, load_baseline(bl))
        write_base(["2000-01-01 00:00"], tot, "new")
        ok2, m2 = drift_verdict(drift, tot, load_baseline(bl))
        write_base([drift[0][0]], tot, "old")
        b = load_baseline(bl); b["known"].append("2026-12-07 20:15")
        ok3, m3 = drift_verdict(drift, tot, b)
        write_base([drift[0][0]], tot + 1, "shrunk")
        ok4, m4 = drift_verdict(drift, tot, load_baseline(bl))
        checks = [
            ("noise record is not a prompt", np == 4, np),
            ("duplicate prompt merged", dup == 1, dup),
            ("replies with the four parts, both heading styles", sum(v[1] for v in months.values()) == 2, months),
            ("a missing fourth part is not a report",
             not four("## 一、生产\n## 二、主线\n## 三、本次落生产\n" + "x" * 1600), "three parts"),
            ("the drift is counted apart from the filed one",
             cnt["in-conversation drift"] == 1 and cnt["filed to reply.md"] == 1, dict(cnt)),
            ("drift baseline matching passes", ok1 and "PASS" in m1, m1),
            ("an unlisted drift minute fails", (not ok2) and "new drift" in m2, m2),
            ("a listed minute that disappeared fails", (not ok3) and "stale baseline" in m3, m3),
            ("fewer substantive replies than baseline fails", (not ok4) and "shrank" in m4, m4),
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
    ap.add_argument("--baseline", help="W1414: recorded drift baseline (ci/ROUNDS_DRIFT_BASELINE.tsv); fails on new drift")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.sessions or not os.path.isdir(a.sessions):
        print("--sessions DIR is required (the host's session records); --help explains why")
        return 2
    months, cnt, drift, np, dup = audit(a.sessions, a.ledger, a.chars)
    print("prompts %d (%d duplicate records merged)" % (np, dup))
    print("substantive replies (>=%d chars), four report parts by heading, by month:" % a.chars)
    tot = got = 0
    for m in sorted(months):
        n, k = months[m]
        tot += n
        got += k
        print("   %s  %3d/%3d (%.0f%%)" % (m, k, n, 100.0 * k / n))
    print("   total  %d/%d (%.0f%%)" % (got, tot, 100.0 * got / max(1, tot)))
    print("replies that say 四项报告 without the four parts: %s" % dict(cnt) if cnt else "none")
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
    if a.baseline:
        try:
            base = load_baseline(a.baseline)
        except (OSError, ValueError) as e:
            print("ROUNDS_DRIFT: FAIL (cannot read baseline %s: %s)" % (a.baseline, e))
            return 2
        ok, line = drift_verdict(drift, tot, base)
        print(line)
        if not ok:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
