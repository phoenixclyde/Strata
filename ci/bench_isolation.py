#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bench_isolation -- a perf number is only a perf number if nobody else was using the card.

W1360, machine-owner's note: "another session is using the model".  On 2026-12-12 that was measurable
-- the production engine served 8 requests between 20:06Z and 20:17Z while this round was being
written (prompts 1.3K-20K, 39-43 tok/s, conversation-cache reuse 15-18K tokens), so /metrics counters
(cache parks 33->41, evictions 5->9, VRAM free 870->869 MiB) and the log length moved *between two
probes of the same round*.  Descriptive reporting survives that; a benchmark does not.

Three cases this guards, all seen in this project's history:

  * a warm background request changes the phase, so an A/B arm reads 1-2% off (W809: "相位会迁移")
  * the cache is parked/evicted mid-run, so prefill "reuse" differs between arms
  * the log/telemetry is sampled while a request is in flight, so a decode rate is really a mixed one

Usage (the window is the two calls, not one):

    python3 ci/bench_isolation.py --check --stamp /tmp/bench.stamp     # before the run
    ... the run ...
    python3 ci/bench_isolation.py --verify --stamp /tmp/bench.stamp    # after the run

Exit codes: 0 isolated, 1 not isolated (busy, or a foreign request arrived), 2 cannot read the metrics.
It never retries and never waits silently: a bench that starts while the card is busy must say so.

    python3 ci/bench_isolation.py --self-test          # offline, on recorded payloads
"""
import argparse
import json
import os
import sys
import urllib.request

DEFAULT_URL = os.environ.get("STRATA_METRICS", "http://127.0.0.1:8090/metrics")


def fetch(url, timeout=12):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:                                   # noqa: BLE001 - any network/protocol shape
        return {"__error__": str(e)[:200]}


def parse(d):
    """-> dict(state, queued, requests, prompt_tokens, output_tokens) or {'error': ...}."""
    if not isinstance(d, dict) or d.get("__error__"):
        return {"error": (d or {}).get("__error__", "not an object")}
    live = d.get("live") or {}
    tot = d.get("totals") or {}
    cc = d.get("conversation_cache") or {}
    if "requests" not in tot:
        return {"error": "no totals.requests in payload (wrong endpoint?)"}
    return {
        "state": live.get("state"),
        "queued": int(live.get("queued") or 0),
        "requests": int(tot.get("requests") or 0),
        "prompt_tokens": int(tot.get("prompt_tokens") or 0),
        "output_tokens": int(tot.get("output_tokens") or 0),
        "parks": int(cc.get("parks") or 0),
        "evictions": int(cc.get("evictions") or 0),
    }


def verdict_check(m):
    if "error" in m:
        return 2, "BENCH_ISO: FAIL cannot read the metrics: %s" % m["error"]
    if m["state"] != "idle" or m["queued"]:
        return 1, ("BENCH_ISO: BUSY -- state=%s queued=%d; a benchmark started now measures someone "
                   "else's request, not the change" % (m["state"], m["queued"]))
    return 0, "BENCH_ISO: OK idle, %d request(s) served so far" % m["requests"]


def verdict_verify(m, stamp):
    if "error" in m:
        return 2, "BENCH_ISO: FAIL cannot read the metrics: %s" % m["error"]
    d = m["requests"] - stamp["requests"]
    cache_moved = (m["parks"], m["evictions"]) != (stamp.get("parks"), stamp.get("evictions"))
    if d != 0:
        return 1, ("BENCH_ISO: FOREIGN -- %d request(s) were served during the window (prompt tokens "
                   "+%d); the run is not a measurement" % (d, m["prompt_tokens"] - stamp["prompt_tokens"]))
    if cache_moved:
        return 1, ("BENCH_ISO: FOREIGN -- the conversation cache moved (parks %s->%s, evictions %s->%s) "
                   "without a request count change; something else touched the cache"
                   % (stamp.get("parks"), m["parks"], stamp.get("evictions"), m["evictions"]))
    return 0, "BENCH_ISO: OK isolated -- no request and no cache event in the window"


def self_test():
    ok = [0, 0]

    def case(name, cond, detail=""):
        ok[0] += 1
        if cond:
            ok[1] += 1
            print("  ok   %s" % name)
        else:
            print("  FAIL %s %s" % (name, detail))

    base = {"live": {"state": "idle", "queued": 0},
            "totals": {"requests": 45, "prompt_tokens": 775988, "output_tokens": 136308},
            "conversation_cache": {"parks": 41, "evictions": 9}}
    busy = json.loads(json.dumps(base))
    busy["live"]["state"] = "decode"
    queued = json.loads(json.dumps(base))
    queued["live"]["queued"] = 1
    later = json.loads(json.dumps(base))
    later["totals"]["requests"] = 46
    later["totals"]["prompt_tokens"] += 2000
    parked = json.loads(json.dumps(base))
    parked["conversation_cache"]["parks"] = 42

    case("idle is isolated", verdict_check(parse(base))[0] == 0)
    case("a decode in flight is BUSY, not a baseline", verdict_check(parse(busy))[0] == 1)
    case("a queued request is BUSY too", verdict_check(parse(queued))[0] == 1)
    case("an unreadable payload is rc 2, never OK", verdict_check(parse({"__error__": "connection refused"}))[0] == 2)
    case("a payload without totals.requests is refused", parse({"live": {"state": "idle"}}).get("error") is not None)

    s = parse(base)
    case("the same counters verify as isolated", verdict_verify(parse(base), s)[0] == 0)
    case("one foreign request fails the window", verdict_verify(parse(later), s)[0] == 1)
    case("a cache park without a request still fails the window", verdict_verify(parse(parked), s)[0] == 1)
    case("the message says how many foreign requests",
         "1 request(s)" in verdict_verify(parse(later), s)[1])

    print("SELFTEST: %d/%d cases pass" % (ok[1], ok[0]))
    return 0 if ok[1] == ok[0] else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--metrics-file", help="read a recorded payload instead of the network (fixtures)")
    ap.add_argument("--stamp", default="/tmp/strata_bench.stamp")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    d = json.load(open(a.metrics_file, encoding="utf-8")) if a.metrics_file else fetch(a.url)
    m = parse(d)
    if a.verify:
        if not os.path.exists(a.stamp):
            print("BENCH_ISO: FAIL no stamp at %s -- run --check before the bench" % a.stamp)
            return 2
        stamp = json.load(open(a.stamp, encoding="utf-8"))
        rc, line = verdict_verify(m, stamp)
        print(line)
        return rc
    rc, line = verdict_check(m)
    print(line)
    if rc == 0:
        with open(a.stamp, "w", encoding="utf-8") as fh:
            json.dump(m, fh)
        print("       stamp written: %s" % a.stamp)
    return rc


if __name__ == "__main__":
    sys.exit(main())
