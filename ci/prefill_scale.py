#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""prefill_scale -- measure prefill rate from the engine's own timings, not from HTTP timing.

Why this exists (W1301).  Three separate things had been poisoning every prefill number
this project ever took from the client side:

  1. THE CLIENT'S "TTFT" WAS NEVER A TTFT.  This model streams a `reasoning_content`
     delta before any `content` delta, so a test for `delta.content` never fires and the
     probe silently fell back to the total duration.  Measured: 4 chunks per call, the
     first token arriving in `{"delta": {"reasoning_content": "We"}}`.
  2. THE PREFIX CACHE WAS IN THE MEASUREMENT.  prefill_probe.py reused one prompt per
     length cell across its n repeats; the cell median was therefore a cache hit.  The
     tell: identical 1246-token prompt -> 2405 ms cold, then 106 ms and 114 ms (-95.6%).
  3. SINGLE-POINT tok/TTFT MIXES IN A ~800 ms FIXED COST, so "prefill tok/s" grew with
     prompt length (5,002 at 1242 tok -> 18,651 at 4859) -- a throughput cannot grow with
     the amount of work.

The fix is not a better client-side clock.  The engine already reports the truth in the
last SSE frame:

    "timings": {"cache_n": 0, "prompt_n": 58, "prompt_ms": 830.3,
                "prompt_per_token_ms": 14.316, "prompt_per_second": 69.9,
                "predicted_n": 3, "predicted_ms": 111.0, ...}

`prompt_ms` is prefill time inside the engine (no HTTP, no template, no decode), and
`cache_n` is how many prompt tokens came from the prefix cache -- which makes "this
sample was cold" an assertion rather than an assumption.  This tool reads those, and
refuses to fit a line if any sample shows a non-zero cache_n.

    ttft_ms  =  F  +  s * prompt_n          (fitted over the length sweep)
    prefill rate = 1000 / s   [tok/s]        F = engine-side fixed cost

Resolution is reported as the run's own floor: the samples are split odd/even, each half
is fitted, and the gap between the two slopes is the noise.  A candidate must move the
rate by more than that gap to count.

Usage:
  prefill_scale.py                                  # 512/1024/2048/4096, n=7
  prefill_scale.py --n 9 --lens 512,2048,4096
  prefill_scale.py --out /tmp/a.tsv --label arm-A
"""
import argparse
import json
import random
import statistics
import sys
import time
import urllib.request
import uuid

DEFAULT_URL = "http://127.0.0.1:8090"

WORDS = """ginger harbor lantern meadow thistle quarry ripple saddle timber velvet willow
abacus basalt cinder dapple ember fathom girder hollow indigo jasper kernel lattice
magnet nectar oblong pewter quiver rafter sable tundra umber vellum walrus yarrow zephyr
anvil beacon cobbler dagger easel fable gable heron idiom juggler kettle ledger mortar
nickel opal pillar quill riddle stencil trellis usher vessel wicker yardstick zinnia
almond bramble chestnut drizzle eggshell flaxen granite hazel ivory juniper kelp linen
marble nutmeg olive pebble quartz russet saffron topaz umber violet wheat yew zinc
archer bellow chisel dredge elapse flagon gristle hasten inlay jostle kindle lozenge
mildew nimbus outcrop parsnip quench rampart spindle tassel upland varnish whittle
yonder zealous bicker clatter dimple garland hustle inkling jubilee kestrel lumber
mantel nuzzle orchard plinth quarrel rascal scabbard thimble unravel wander zipper
bluff cavern dune estuary fjord glacier heath isthmus jungle knoll lagoon marsh
oasis prairie ridge savanna tributary valley wetland canyon delta escarpment""".split()


def make_prompt(target_tokens, nonce):
    """Roughly target_tokens, and guaranteed to share no prefix with any other sample.

    The nonce comes first: a prefix cache matches from token 0, so one differing leading
    token is enough to make the match length zero.  `cache_n == 0` in the reply is the
    proof that it worked.
    """
    n = max(4, int(target_tokens * 0.78))
    return "ref %s: %s" % (nonce, " ".join(random.choice(WORDS) for _ in range(n)))


def ask(url, prompt, max_tokens=1, timeout=300):
    """One streaming call; returns the engine's own timings plus the wall clock."""
    body = json.dumps({"model": "probe",
                       "messages": [{"role": "user", "content": prompt}],
                       "max_tokens": max_tokens, "temperature": 0, "stream": True,
                       "stream_options": {"include_usage": True}}).encode()
    req = urllib.request.Request(url + "/v1/chat/completions", data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    first_tok = None
    out = dict(prompt_n=0, cache_n=None, prompt_ms=None, pps=None,
               pred_n=0, pred_ms=None, pred_pps=None, usage_ptok=0, cached_tok=None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            p = line[5:].strip()
            if p == "[DONE]":
                break
            try:
                d = json.loads(p)
            except ValueError:
                continue
            ch = (d.get("choices") or [{}])[0]
            if first_tok is None and ((ch.get("delta") or {}).get("content")
                                      or (ch.get("delta") or {}).get("reasoning_content")):
                first_tok = time.perf_counter() - t0
            t = d.get("timings") or {}
            if t:
                out["prompt_n"] = t.get("prompt_n", out["prompt_n"])
                out["cache_n"] = t.get("cache_n", out["cache_n"])
                out["prompt_ms"] = t.get("prompt_ms", out["prompt_ms"])
                out["pps"] = t.get("prompt_per_second", out["pps"])
                out["pred_n"] = t.get("predicted_n", out["pred_n"])
                out["pred_ms"] = t.get("predicted_ms", out["pred_ms"])
                out["pred_pps"] = t.get("predicted_per_second", out["pred_pps"])
            u = d.get("usage") or {}
            if u:
                out["usage_ptok"] = u.get("prompt_tokens", out["usage_ptok"])
                det = u.get("prompt_tokens_details") or {}
                out["cached_tok"] = det.get("cached_tokens", out["cached_tok"])
    out["wall_ms"] = (time.perf_counter() - t0) * 1000.0
    out["first_tok_ms"] = (first_tok * 1000.0) if first_tok is not None else None
    return out


def fit(xs, ys):
    """Least squares y = a + b*x; returns (a, b, r2)."""
    n = len(xs)
    if n < 3:
        return (float("nan"),) * 3
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if not sxx:
        return (float("nan"),) * 3
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    a = my - b * mx
    ss_res = sum((y - (a + b * x)) ** 2 for x, y in zip(xs, ys))
    ss_tot = sum((y - my) ** 2 for y in ys)
    return a, b, (1.0 - ss_res / ss_tot if ss_tot else float("nan"))


def med(xs):
    return statistics.median(xs) if xs else float("nan")


def cv(xs):
    if len(xs) < 2:
        return 0.0
    m = statistics.fmean(xs)
    return 100.0 * statistics.stdev(xs) / m if m else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--lens", default="512,1024,2048,4096")
    ap.add_argument("--n", type=int, default=7)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--out")
    ap.add_argument("--label", default="run")
    a = ap.parse_args()
    lens = [int(x) for x in a.lens.split(",") if x.strip()]

    for i in range(a.warmup):
        ask(a.url, make_prompt(256, "warm%d" % i))
    print("prefill_scale %s  url=%s  n=%d  lens=%s   (source: engine timings)" %
          (a.label, a.url, a.n, lens))

    rows = []
    warm_violations = 0
    for tgt in lens:
        pms, pps, ns, caches = [], [], [], []
        for k in range(a.n):
            nonce = uuid.uuid4().hex[:12]
            r = ask(a.url, make_prompt(tgt, nonce))
            if r["prompt_ms"] is None:
                print("  cfg %-5d  sample %d: no timings in reply -- engine too old?" % (tgt, k))
                return 2
            c = r["cache_n"] if r["cache_n"] is not None else -1
            if c != 0:
                warm_violations += 1
            pms.append(r["prompt_ms"])
            pps.append(r["pps"] or 0.0)
            ns.append(r["prompt_n"])
            caches.append(c)
            rows.append((a.label, tgt, k, r["prompt_n"], r["cache_n"], r["prompt_ms"],
                         r["pps"] or 0.0, r["wall_ms"], r["first_tok_ms"] or 0.0,
                         r["pred_pps"] or 0.0))
        print("  cfg %-5d  prompt_n med %5d  prompt_ms med %8.1f  CV %5.1f%%  "
              "engine pps med %6.0f  cache_n=%s" %
              (tgt, int(med(ns)), med(pms), cv(pms), med(pps),
               "0" if set(caches) == {0} else sorted(set(caches))))

    xs = [r[3] for r in rows]
    ys = [r[5] for r in rows]
    fa, fb, fr2 = fit(xs, ys)
    h1 = [r for i, r in enumerate(rows) if i % 2 == 0]
    h2 = [r for i, r in enumerate(rows) if i % 2 == 1]
    _, b1, _ = fit([r[3] for r in h1], [r[5] for r in h1])
    _, b2, _ = fit([r[3] for r in h2], [r[5] for r in h2])
    gap = 100.0 * abs(b1 - b2) / statistics.fmean([b1, b2]) if b1 and b2 else float("nan")
    print()
    print("  fit   prompt_ms = %.1f + %.4f * prompt_n     r2 = %.4f" % (fa, fb, fr2))
    print("  => prefill rate = %.0f tok/s      fixed cost = %.0f ms" % (1000.0 / fb, fa))
    print("  half-split slopes %.4f vs %.4f ms/tok  => run floor %.1f%%" % (b1, b2, gap))
    if warm_violations:
        print("  *** REFUSE: %d/%d samples had cache_n != 0 -- the prefix cache is in the "
              "measurement, do not use this fit ***" % (warm_violations, len(rows)))
    else:
        print("  all %d samples cold (cache_n == 0) -- fit is usable" % len(rows))

    if a.out:
        with open(a.out, "w") as f:
            f.write("label\ttarget\tsample\tprompt_n\tcache_n\tprompt_ms\tpps\t"
                    "wall_ms\tfirst_tok_ms\tpred_pps\n")
            for r in rows:
                f.write("%s\t%d\t%d\t%d\t%d\t%.2f\t%.1f\t%.1f\t%.1f\t%.2f\n" % r)
            f.write("#fit\t%.1f\t%.5f\t%.4f\t%.1f\t%d\n" % (fa, fb, fr2, gap, warm_violations))
        print("  wrote %s" % a.out)
    return 0 if not warm_violations else 3


if __name__ == "__main__":
    sys.exit(main())
