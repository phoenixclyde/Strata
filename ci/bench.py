#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""strata-ci bench -- one experiment, recorded as data instead of a shell script.

Why this exists: every A/B we ran so far lived in a bash script and its conclusion lived
in a markdown file.  Nothing was reproducible and nothing fed back into a regression gate.
This writes one JSON per run (code version, binary, env, n samples, per-sample metrics,
median + coefficient of variation) so two runs can be compared later, on the record.

The one rule it enforces: report the noise.  A delta smaller than ~2x the CV of the same
run is not a result (measured here: phase-table hc swings +/-30%).

Usage:
  bench.py --n 12 [--tokens 128] [--label hc-probe] [--url http://127.0.0.1:8090]

Exit code 0 on success; the JSON path is printed last.
"""
import argparse
import json
import os
import shlex
import statistics
import subprocess
import time
import urllib.request

# W1300: this used to be one frozen path (strata-huihui-ud-iq4_xs.json), which stopped existing when
# the model changed -- so the decode bench died on a metadata read before it ever sent a request, and
# the failure looked like "the bench is broken" rather than "the path is stale".  Take it from the
# environment, default to whatever the production config currently is.
# W1458: the active model pointer (per-model config sets: strata-qwen38flash-udq4kxl-v2.json / strata-dsv41-iq1_m.json)
CFG = os.environ.get("STRATA_CFG") or "/home/albus/strata166/data/strata-active.json"
RUNS = "/home/albus/strata166/ci/state/runs"


def _bench_repo():
    """W1380/P1640: the git identity stamped into every run JSON used to come from a
    hard-coded checkout (/home/albus/strata166/pr/strata-fork) while the deploy path used
    another (/home/albus/w1376/repo).  The hard-coded one sat at W1359b (db22b7bb3), so
    runs after W1376 recorded a git_head 257 commits behind the engine they measured.
    Resolve the same way ci/config.sh does: STRATA_REPO wins, then the host-local
    override next to this file, then the canonical checkout."""
    r = os.environ.get("STRATA_REPO")
    if r:
        return r
    hl = os.path.join(os.path.dirname(os.path.abspath(__file__)), "host.local.sh")
    try:
        with open(hl, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("REPO="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return "/home/albus/strata166/pr/strata-fork"


REPO = _bench_repo()
# W1305: two prompt kinds, because the one below flatters the drafter.  "Count from 1 to 40" is a
# near-deterministic continuation, so the spec chain accepts almost everything (measured 2026-12-07:
# 4.9-5.3 tokens/window, 86.9 tok/s).  Prose gets 2.6-2.9 tokens/window and ~44 tok/s on the same
# engine, and that is what real traffic looks like (the engine log's own 3016 requests: 21.4 ms/token).
# Keep "count" as the default so old runs stay comparable, and say in the JSON which one was used.
# W1306: --unique used to append its nonce to the user's own question, which changed the answer: with a
# nonce "Count from 1 to 40" measured 3.61 tokens/window against 4.9-5.1 for the same prompt without one,
# i.e. the flag erased the very difference the two prompt kinds exist to show.  The nonce now rides in a
# system line instead, leaving the question byte-identical.
PROMPTS = {
    "count": "Count from 1 to 40, one number per line.",
    "prose": ("Explain, in plain prose of about one hundred and fifty words, how a hash table resolves "
              "collisions and what the trade-offs are between chaining and open addressing."),
}
PROMPT = PROMPTS["count"]


def sh(cmd, default=""):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True,
                              timeout=30).stdout.strip() or default
    except Exception:                                    # noqa: BLE001
        return default


def ask(url, tokens, prompt=None, system=None):
    msgs = ([{"role": "system", "content": system}] if system else []) + \
           [{"role": "user", "content": prompt or PROMPT}]
    body = json.dumps({
        "model": "bench",
        "messages": msgs,
        "max_tokens": tokens,
        "temperature": 0,
        "stream": False,
    }).encode()
    req = urllib.request.Request(url + "/v1/chat/completions", data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=300) as r:
        d = json.loads(r.read())
    dt = time.perf_counter() - t0
    u = d.get("usage", {})
    comp = u.get("completion_tokens", 0)
    # W1459: engine-reported timings (strata-dsv41 returns them); None when the server sends none.
    eng = None
    try:
        tm = d.get("timings") or {}
        pn = int(tm.get("predicted_n", 0) or 0)
        pms = float(tm.get("predicted_ms", 0.0) or 0.0)
        if pn > 0 and pms > 0:
            eng = {
                "predicted_n": pn, "predicted_ms": round(pms, 3),
                "predicted_ms_per_token": round(pms / pn, 3),
                "predicted_per_second": tm.get("predicted_per_second"),
                "prompt_n": tm.get("prompt_n"), "prompt_ms": tm.get("prompt_ms"),
                "prompt_per_second": tm.get("prompt_per_second"),
                "cache_n": tm.get("cache_n"),
                "draft_n": tm.get("draft_n"), "draft_n_accepted": tm.get("draft_n_accepted"),
            }
    except Exception:                                    # noqa: BLE001
        eng = None
    return dt, comp, (comp / dt if dt else 0.0), eng


def stats(xs):
    if not xs:
        return {}
    m = statistics.median(xs)
    sd = statistics.pstdev(xs) if len(xs) > 1 else 0.0
    return {"n": len(xs), "median": round(m, 3), "mean": round(statistics.fmean(xs), 3),
            "sd": round(sd, 3), "cv_pct": round(100 * sd / m, 2) if m else None,
            "min": round(min(xs), 3), "max": round(max(xs), 3),
            "iqr": round(statistics.quantiles(xs, n=4)[2] - statistics.quantiles(xs, n=4)[0], 3)
            if len(xs) > 3 else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=12)
    ap.add_argument("--warmup", type=int, default=2,
                    help="samples to discard: the first request after an idle spell carries ~2.3 s "
                         "of GPU clock ramp + cache warmup (measured: 30.5 tok/s vs 66-70 after)")
    ap.add_argument("--tokens", type=int, default=128)
    ap.add_argument("--label", default="bench")
    ap.add_argument("--prompt-kind", choices=sorted(PROMPTS), default="count",
                    help="count = the original 1..40 task (a near-deterministic continuation, the drafter "
                         "accepts far more than on real text); prose = an explanatory paragraph")
    ap.add_argument("--unique", action="store_true",
                    help="give every request a different system line, so no two samples share a prefix. "
                         "The user's question is never touched: appending a nonce to it (the first version of "
                         "this flag) changed the answer itself -- 'Count from 1 to 40' with a nonce stops "
                         "counting, and measured 3.6 tokens/window instead of 4.9")
    ap.add_argument("--url", default="http://127.0.0.1:8090")
    a = ap.parse_args()

    cfg = json.load(open(CFG))
    run = {
        "run_id": time.strftime("%Y%m%dT%H%M%S") + "-" + a.label,
        "label": a.label,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "git_head": sh("git -C %s rev-parse HEAD" % shlex.quote(REPO)),
        "git_branch": sh("git -C %s rev-parse --abbrev-ref HEAD" % shlex.quote(REPO)),
        "git_tag": sh("git -C %s describe --exact-match --tags HEAD" % shlex.quote(REPO)) or None,
        "dirty": bool(sh("git -C %s status --porcelain --untracked-files=no" % shlex.quote(REPO))),
        "exe": cfg.get("exe"),
        "exe_md5": sh("md5sum %s | cut -d' ' -f1" % cfg.get("exe", "").replace(
            "/data", "/home/albus/strata166/data")),
        "env": dict(sorted((cfg.get("env") or {}).items())),
        "cfg_md5": sh("md5sum " + CFG + " | cut -d' ' -f1"),
        "workload": {"prompt": PROMPTS[a.prompt_kind], "prompt_kind": a.prompt_kind,
                     "unique": bool(a.unique), "unique_mode": "system" if a.unique else None,
                     "max_tokens": a.tokens, "temperature": 0},
        "samples": [],
    }

    print("run_id : %s" % run["run_id"])
    print("exe    : %s (%s)" % (run["exe"], run["exe_md5"][:12]))
    print("n      : %d x %d tokens\n" % (a.n, a.tokens))

    for i in range(a.n):
        prompt = PROMPTS[a.prompt_kind]
        system = None
        if a.unique:   # a fresh prefix without touching the question: the nonce goes in the system line
            system = "Session reference %06x. Answer the user's question as asked." % (
                (int(time.time_ns()) // 1000 + i * 7919) % 0xFFFFFF)
        dt, comp, tps, eng = ask(a.url, a.tokens, prompt, system)
        run["samples"].append({"dt_s": round(dt, 3), "completion_tokens": comp,
                               "tok_s": round(tps, 3), "engine": eng})
        print("  #%02d  %6.2f s  %3d tok  %6.2f tok/s" % (i + 1, dt, comp, tps))

    run["metrics"] = {}
    warm = run["samples"][a.warmup:]
    run["warmup_discarded"] = a.warmup
    run["metrics"]["tok_s"] = stats([s["tok_s"] for s in warm])
    run["metrics"]["dt_s"] = stats([s["dt_s"] for s in warm])
    run["metrics"]["tok_s_all_including_warmup"] = stats([s["tok_s"] for s in run["samples"]])
    # W1459: engine-side decode ms/token (warmup discarded) when the server reports timings.
    ems = [s["engine"]["predicted_ms_per_token"] for s in warm if s.get("engine")]
    if ems:
        em = stats(ems)
        em["cv_mean_pct"] = round(100.0 * em["sd"] / em["mean"], 3) if em["mean"] else None
        em["metric"] = "predicted_ms / predicted_n from the response timings (engine-side decode)"
        run["metrics"]["engine_ms_per_token"] = em
        e_accept = sum(s["engine"]["draft_n_accepted"] or 0 for s in warm if s.get("engine"))
        e_draft = sum(s["engine"]["draft_n"] or 0 for s in warm if s.get("engine"))
        run["metrics"]["draft_accept"] = {"accepted": e_accept, "draft": e_draft,
                                          "pct": round(100.0 * e_accept / e_draft, 2) if e_draft else None}

    m = run["metrics"]["tok_s"]
    print("\n--- after discarding %d warmup sample(s) ---" % a.warmup)
    print("tok/s: median %.2f  mean %.2f  sd %.2f  CV %.2f%%  range %.2f-%.2f"
          % (m["median"], m["mean"], m["sd"], m["cv_pct"], m["min"], m["max"]))
    print("=> a change is a result only if it exceeds ~2x CV = %.1f%%"
          % (2 * m["cv_pct"]))
    w = run["metrics"]["tok_s_all_including_warmup"]
    print("(with warmup it would look like CV %.2f%% -- that is the trap)" % w["cv_pct"])
    if "engine_ms_per_token" in run["metrics"]:
        em = run["metrics"]["engine_ms_per_token"]
        print("engine ms/token: median %.2f  mean %.2f  sd %.2f  CV(mean) %.2f%%  n=%d"
              % (em["median"], em["mean"], em["sd"], em["cv_mean_pct"], em["n"]))
        da = run["metrics"].get("draft_accept") or {}
        if da.get("draft"):
            print("drafts accepted: %d of %d (%.1f%%)" % (da["accepted"], da["draft"], da["pct"]))

    os.makedirs(RUNS, exist_ok=True)
    p = os.path.join(RUNS, run["run_id"] + ".json")
    with open(p, "w") as f:
        json.dump(run, f, indent=2)
    print("\nwritten: %s" % p)


if __name__ == "__main__":
    main()
