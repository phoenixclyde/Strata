#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""d4_gate_v2.py -- D4 numeric gate v2 (statistical equivalence + same-caliber baseline).

W1487.  Replaces the retired "fixed top-1 >= 99%" hard line with the v2 rules in
ci/D4_GATE_V2.json:

  L1 hard rejects (REJECT)
    - max_abs_logit_diff > 0.05 over every position's full-vocabulary final logits
    - count(flip & top1_top2_margin > 1.0) > 0
  L1 review (REVIEW, not reject)
    - KL(candidate || baseline) > max(0.01, baseline_KL * 1.5)
  L2 statistical equivalence (REVIEW when violated)
    - McNemar one-sided: candidate's paired hit rate is not significantly worse than
      baseline (p >= 0.05).  Paired binary outcome = top-1 token == target next token.
    - Mann-Whitney one-sided: at flip positions (candidate argmax != baseline argmax),
      the candidate's top1-top2 margin is not significantly MORE confident than the
      baseline's margin there (p >= 0.05).
  L3 diagnostics (report only, never reject)
    - top1_agreement (warn < 0.97), top5_overlap (warn < 0.90), flip_margin_histogram
      with buckets [0, 0.01, 0.05, 0.2, 1.0, inf).

Inputs are two score runs made by the same caliber:
  * `--score` TSV (+ `.seg.json`) for each arm: gives positions, targets, top-1 and the
    top-64 log-probs.  With only the TSVs the tool runs in `tsv-top64-fallback` mode and
    marks the missing full-logit evidence as REVIEW (never auto-PASS).
  * optional full-vocabulary float32 logit dumps (`--baseline-logits PREFIX`,
    `--candidate-logits PREFIX`): PREFIX.<segment-index>.f32, rows in TSV line order
    (produced by STRATA_SCORE_LOGITS=<PREFIX> with the same --score run).  This enables
    the exact L1 max_abs_logit_diff and exact full-vocab KL.

Hand-written statistics: no scipy / statsmodels dependency.  numpy is used only to
stream the full-vocabulary dump efficiently when present.

Exit code: 0 for PASS, 3 for REVIEW, 2 for REJECT, 1 for a usage/input error.
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import io
import json
import math
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.normpath(os.path.join(HERE, "..", "..", "ci", "D4_GATE_V2.json"))
BUCKET_LABELS = ["0-0.01", "0.01-0.05", "0.05-0.2", "0.2-1.0", ">=1.0"]


def load_config(path: str) -> dict:
    with io.open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if cfg.get("schema") != "strata-d4-gate-v2/1":
        raise ValueError("unexpected config schema: %r" % cfg.get("schema"))
    for k in ("L1", "L2", "L3", "evidence"):
        if k not in cfg:
            raise ValueError("config missing section %s" % k)
    return cfg


def _md5_file(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ----------------------------------------------------------------------------- score TSV
def read_score_run(tsv_path: str) -> dict:
    seg_path = tsv_path + ".seg.json"
    with io.open(tsv_path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    with io.open(seg_path, encoding="utf-8") as f:
        segs = json.load(f)["segments"]
    out = []
    for s in segs:
        rows = []
        for line in lines[int(s["first_line"]):int(s["end_line"])]:
            fld = line.split("\t")
            if len(fld) < 8 + 5:
                raise ValueError("%s: short TSV line: %r" % (tsv_path, line[:80]))
            topk = []
            for z in fld[8:]:
                tid, _, lp = z.partition(":")
                if not tid or not lp:
                    continue
                topk.append((int(tid), float(lp)))
            rows.append({
                "pos": int(fld[0]),
                "tgt": int(fld[1]),
                "top1": int(fld[3]),
                "top1_logp": float(fld[4]),
                "hit": int(fld[5]),
                "topk": topk,
            })
        out.append({"name": s["name"], "first_line": int(s["first_line"]),
                    "end_line": int(s["end_line"]), "n": len(rows), "rows": rows})
    return {"path": tsv_path, "md5": _md5_file(tsv_path), "segments": out}


def _check_aligned(base: dict, cand: dict) -> None:
    if len(base["segments"]) != len(cand["segments"]):
        raise ValueError("baseline/candidate segment count differs")
    for sb, sc in zip(base["segments"], cand["segments"]):
        if sb["name"] != sc["name"] or sb["n"] != sc["n"]:
            raise ValueError("segment mismatch: %r/%d vs %r/%d" % (sb["name"], sb["n"], sc["name"], sc["n"]))
        for rb, rc in zip(sb["rows"], sc["rows"]):
            if rb["pos"] != rc["pos"] or rb["tgt"] != rc["tgt"]:
                raise ValueError("position/target mismatch at %s pos %d" % (sb["name"], rb["pos"]))


# ----------------------------------------------------------------------------- statistics
def mcnemar_onesided_p(b: int, c: int) -> float:
    """Exact one-sided McNemar: H1 b > c; p = P(X >= b), X ~ Bin(b+c, 1/2)."""
    n = b + c
    if n == 0 or b <= c:
        return 1.0
    s = sum(math.comb(n, k) for k in range(b, n + 1))
    return min(1.0, s / float(2 ** n))


def mannwhitney_greater_p(x, y) -> float:
    """One-sided Mann-Whitney rank-sum (H1: x stochastically greater than y).

    Normal approximation with tie correction and continuity correction."""
    n1, n2 = len(x), len(y)
    if n1 == 0 or n2 == 0:
        return 1.0
    combo = sorted([(float(v), 0) for v in x] + [(float(v), 1) for v in y], key=lambda t: t[0])
    n = n1 + n2
    ranks = [0.0] * n
    i = 0
    tie_term = 0.0
    while i < n:
        j = i
        while j < n and combo[j][0] == combo[i][0]:
            j += 1
        avg = (i + j + 1) / 2.0
        for k in range(i, j):
            ranks[k] = avg
        t = j - i
        tie_term += t ** 3 - t
        i = j
    r1 = sum(ranks[k] for k in range(n) if combo[k][1] == 0)
    u = r1 - n1 * (n1 + 1) / 2.0
    mu = n1 * n2 / 2.0
    if n > 1:
        var = n1 * n2 * ((n + 1) - tie_term / float(n * (n - 1))) / 12.0
    else:
        var = 0.0
    if var <= 0.0:
        return 1.0
    z = (u - mu - 0.5) / math.sqrt(var)   # continuity correction toward H1
    return max(0.0, min(1.0, 0.5 * math.erfc(z / math.sqrt(2.0))))


def margin_histogram(values, edges) -> dict:
    e = [float(v) if not (isinstance(v, str) and v == "inf") else float("inf") for v in edges]
    counts = [0] * (len(e) - 1)
    for v in values:
        v = float(v)
        if v < e[0]:
            counts[0] += 1
            continue
        idx = bisect.bisect_right(e, v) - 1
        if idx < 0:
            idx = 0
        if idx >= len(counts):
            idx = len(counts) - 1
        counts[idx] += 1
    return {lab: c for lab, c in zip(BUCKET_LABELS[:len(counts)], counts)}


# ----------------------------------------------------------------------------- TSV fallback
def metrics_from_tsv(base: dict, cand: dict, cfg: dict) -> dict:
    """Top-64 TSV metrics (same formula as quant_quality.compare) -- diagnostic/fallback."""
    n = agree = b_only = c_only = hits_b = hits_c = 0
    kl_sum = 0.0
    margins_b, margins_c = [], []
    top5_sum = 0.0
    for sb, sc in zip(base["segments"], cand["segments"]):
        for rb, rc in zip(sb["rows"], sc["rows"]):
            n += 1
            agree += int(rb["top1"] == rc["top1"])
            kb = dict(rb["topk"])
            kc = dict(rc["topk"])
            floor = min(v for _, v in rc["topk"]) if rc["topk"] else -30.0
            pb = [math.exp(v) for _, v in rb["topk"]]
            pc = [math.exp(kc.get(tid, floor)) for tid, _ in rb["topk"]]
            s1, s2 = sum(pb), sum(pc)
            if s1 > 0 and s2 > 0:
                kl_sum += sum((x / s1) * math.log((x / s1) / (y / s2))
                              for x, y in zip(pb, pc) if x > 0 and y > 0)
            if len(rb["topk"]) >= 2:
                margins_b.append(rb["topk"][0][1] - rb["topk"][1][1])
                margins_c.append(rc["topk"][0][1] - rc["topk"][1][1] if len(rc["topk"]) >= 2 else 0.0)
            tb = {t for t, _ in rb["topk"][:5]}
            tc = {t for t, _ in rc["topk"][:5]}
            if tb:
                top5_sum += len(tb & tc) / float(len(tb))
            ok_b = rb["hit"] == 1 or rb["top1"] == rb["tgt"]
            ok_c = rc["hit"] == 1 or rc["top1"] == rc["tgt"]
            hits_b += int(ok_b)
            hits_c += int(ok_c)
            if ok_b and not ok_c:
                b_only += 1
            if ok_c and not ok_b:
                c_only += 1
    flips_b, flips_c, flip_max = [], [], []
    for sb, sc in zip(base["segments"], cand["segments"]):
        for rb, rc in zip(sb["rows"], sc["rows"]):
            if rb["top1"] == rc["top1"]:
                continue
            mb = rb["topk"][0][1] - rb["topk"][1][1] if len(rb["topk"]) >= 2 else 0.0
            mc = rc["topk"][0][1] - rc["topk"][1][1] if len(rc["topk"]) >= 2 else 0.0
            flips_b.append(mb)
            flips_c.append(mc)
            flip_max.append(max(mb, mc))
    nf = len(flip_max)
    hm = sum(1 for v in flip_max if v > float(cfg["L1"]["flip_margin_abs"]))
    return {
        "evidence_mode": "tsv-top64-fallback",
        "positions": n,
        "max_abs_logit_diff": None,
        "kl_mean": kl_sum / n if n else float("nan"),
        "top1_agreement": agree / n if n else float("nan"),
        "top5_overlap": top5_sum / n if n else float("nan"),
        "flips": nf,
        "flip_rate": nf / n if n else float("nan"),
        "high_margin_flips": hm,
        "flip_margin_histogram": margin_histogram(flip_max, cfg["L3"]["flip_margin_buckets"]),
        "flip_margins": {"baseline_median": _median(flips_b), "candidate_median": _median(flips_c),
                         "max_margin_median": _median(flip_max)},
        "mcnemar": {"baseline_only_correct": b_only, "candidate_only_correct": c_only,
                    "baseline_correct": hits_b, "candidate_correct": hits_c,
                    "p": mcnemar_onesided_p(b_only, c_only)},
        "mannwhitney": {"n": nf, "p": mannwhitney_greater_p(flips_c, flips_b),
                        "h1": "candidate flip margin > baseline flip margin"},
        "_margin_lists": (flips_b, flips_c),
    }


def _median(v):
    if not v:
        return None
    v = sorted(v)
    k = len(v)
    return v[k // 2] if k % 2 else 0.5 * (v[k // 2 - 1] + v[k // 2])


# ----------------------------------------------------------------------------- full logits
def _dump_shape(prefix: str, seg_index: int, n_rows: int):
    """Return (path, vocab) for PREFIX.<seg_index>.f32 carrying n_rows * vocab float32."""
    path = "%s.%d.f32" % (prefix, seg_index)
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    size = os.path.getsize(path)
    if n_rows <= 0 or size % (n_rows * 4) != 0:
        raise ValueError("%s: size %d is not n_rows(%d) * vocab * 4" % (path, size, n_rows))
    return path, size // (n_rows * 4)


def metrics_from_logits(base: dict, cand: dict, base_prefix: str, cand_prefix: str, cfg: dict) -> dict:
    try:
        import numpy as np
    except ImportError:
        raise SystemExit("full-logit mode needs numpy (or run without --*-logits for TSV fallback)")
    agree = top5_sum = n = 0
    kl_sum = 0.0
    max_abs = 0.0
    var_sum = 0.0
    flips_b, flips_c, flip_max = [], [], []
    b_only = c_only = hits_b = hits_c = 0
    for si, (sb, sc) in enumerate(zip(base["segments"], cand["segments"])):
        n_rows = sb["n"]
        pb_path, v1 = _dump_shape(base_prefix, si, n_rows)
        pc_path, v2 = _dump_shape(cand_prefix, si, n_rows)
        if v1 != v2:
            raise ValueError("vocab differs: baseline %d vs candidate %d" % (v1, v2))
        v = v1
        chunk = max(1, min(32, int(4_000_000 // max(1, v))))
        fb = np.memmap(pb_path, dtype=np.float32, mode="r", shape=(n_rows, v))
        fc = np.memmap(pc_path, dtype=np.float32, mode="r", shape=(n_rows, v))
        for r0 in range(0, n_rows, chunk):
            r1 = min(n_rows, r0 + chunk)
            xb = fb[r0:r1].astype(np.float64)
            xc = fc[r0:r1].astype(np.float64)
            d = np.abs(xc - xb)
            if d.size:
                m = float(d.max())
                if m > max_abs:
                    max_abs = m
                var_sum += float(np.mean((xc - xb) ** 2)) * (r1 - r0)
            mb = xb.max(axis=1, keepdims=True)
            mc = xc.max(axis=1, keepdims=True)
            lb = xb - mb
            lc = xc - mc
            eb = np.exp(lb)
            ec = np.exp(lc)
            sb_ = eb.sum(axis=1, keepdims=True)
            sc_ = ec.sum(axis=1, keepdims=True)
            logpb = lb - np.log(sb_)
            logpc = lc - np.log(sc_)
            probs_b = eb / sb_
            kl = np.sum(probs_b * (logpb - logpc), axis=1)
            kl_sum += float(kl.sum())
            t1b = np.argmax(xb, axis=1)
            t1c = np.argmax(xc, axis=1)
            part_b = np.partition(xb, -2, axis=1)
            part_c = np.partition(xc, -2, axis=1)
            mg_b = part_b[:, -1] - part_b[:, -2]
            mg_c = part_c[:, -1] - part_c[:, -2]
            top5b = np.argpartition(xb, -5, axis=1)[:, -5:]
            top5c = np.argpartition(xc, -5, axis=1)[:, -5:]
            rows_b = sb["rows"][r0:r1]
            rows_c = sc["rows"][r0:r1]
            for k in range(r1 - r0):
                n += 1
                row_b = rows_b[k]
                tgt = row_b["tgt"]
                ab, ac = int(t1b[k]), int(t1c[k])
                ok_b = (ab == tgt)
                ok_c = (ac == tgt)
                hits_b += int(ok_b)
                hits_c += int(ok_c)
                if ok_b and not ok_c:
                    b_only += 1
                if ok_c and not ok_b:
                    c_only += 1
                if ab == ac:
                    agree += 1
                else:
                    mbv, mcv = float(mg_b[k]), float(mg_c[k])
                    flips_b.append(mbv)
                    flips_c.append(mcv)
                    flip_max.append(max(mbv, mcv))
                setb = set(int(x) for x in top5b[k])
                setc = set(int(x) for x in top5c[k])
                top5_sum += len(setb & setc) / float(max(1, len(setb)))
        del fb, fc
    nf = len(flip_max)
    hm = sum(1 for v in flip_max if v > float(cfg["L1"]["flip_margin_abs"]))
    return {
        "evidence_mode": "full-logits",
        "positions": n,
        "max_abs_logit_diff": max_abs,
        "max_abs_logit_diff_rms": math.sqrt(var_sum / n) if n else float("nan"),
        "kl_mean": kl_sum / n if n else float("nan"),
        "top1_agreement": agree / n if n else float("nan"),
        "top5_overlap": top5_sum / n if n else float("nan"),
        "flips": nf,
        "flip_rate": nf / n if n else float("nan"),
        "high_margin_flips": hm,
        "flip_margin_histogram": margin_histogram(flip_max, cfg["L3"]["flip_margin_buckets"]),
        "flip_margins": {"baseline_median": _median(flips_b), "candidate_median": _median(flips_c),
                         "max_margin_median": _median(flip_max)},
        "mcnemar": {"baseline_only_correct": b_only, "candidate_only_correct": c_only,
                    "baseline_correct": hits_b, "candidate_correct": hits_c,
                    "p": mcnemar_onesided_p(b_only, c_only)},
        "mannwhitney": {"n": nf, "p": mannwhitney_greater_p(flips_c, flips_b),
                        "h1": "candidate flip margin > baseline flip margin"},
        "_margin_lists": (flips_b, flips_c),
    }


# ----------------------------------------------------------------------------- evaluation
def evaluate(metrics: dict, cfg: dict, baseline_kl: float) -> dict:
    l1, l2, l3, ev = cfg["L1"], cfg["L2"], cfg["L3"], cfg["evidence"]
    fails, reviews = [], []
    max_abs = metrics.get("max_abs_logit_diff")
    if max_abs is None:
        reviews.append("L1 max_abs_logit_diff 缺失（仅 top-64 TSV，无全词表 logits dump）→ %s"
                       % ev.get("missing_max_abs_verdict", "REVIEW"))
    elif float(max_abs) > float(l1["max_abs_logit_diff"]):
        fails.append("L1 max_abs_logit_diff %.6f > %.4f" % (float(max_abs), float(l1["max_abs_logit_diff"])))
    hm = int(metrics.get("high_margin_flips", 0))
    if hm > 0:
        fails.append("L1 high-margin flips %d > 0 (flip & margin > %.2f)" % (hm, float(l1["flip_margin_abs"])))
    kl_limit = max(float(l1["kl_floor"]), float(baseline_kl) * float(l1["kl_baseline_factor"]))
    kl = float(metrics.get("kl_mean", float("nan")))
    if not (kl <= kl_limit):
        reviews.append("L1 KL %.6f > max(%.4f, %.2f*baseline_kl=%.6f) = %.6f"
                       % (kl, float(l1["kl_floor"]), float(l1["kl_baseline_factor"]), baseline_kl, kl_limit))
    p_mc = float(metrics["mcnemar"]["p"])
    if p_mc < float(l2["alpha"]):
        reviews.append("L2 McNemar one-sided p=%.6g < %.3g (candidate significantly worse)"
                       % (p_mc, float(l2["alpha"])))
    p_mw = float(metrics["mannwhitney"]["p"])
    if p_mw < float(l2["alpha"]):
        reviews.append("L2 Mann-Whitney one-sided p=%.6g < %.3g (candidate flip margins more confident)"
                       % (p_mw, float(l2["alpha"])))
    if metrics.get("evidence_mode") != "full-logits" and ev.get("require_full_logits_for_pass", True):
        reviews.append("evidence: no full-vocab logits dump -> cannot auto-PASS (missing L1 full-logits evidence)")
    if int(metrics.get("positions", 0)) < int(ev.get("min_positions", 4)):
        fails.append("positions %d < min_positions %d" % (int(metrics.get("positions", 0)),
                                                         int(ev.get("min_positions", 4))))
    top1 = float(metrics.get("top1_agreement", float("nan")))
    top5 = float(metrics.get("top5_overlap", float("nan")))
    diag_warn = []
    if not (top1 >= float(l3["top1_agreement_warn"])):
        diag_warn.append("top1_agreement %.4f < %.2f (yellow, diagnostic only)"
                         % (top1, float(l3["top1_agreement_warn"])))
    if not (top5 >= float(l3["top5_overlap_warn"])):
        diag_warn.append("top5_overlap %.4f < %.2f (yellow, diagnostic only)"
                         % (top5, float(l3["top5_overlap_warn"])))
    verdict = "REJECT" if fails else ("REVIEW" if reviews else "PASS")
    return {
        "verdict": verdict,
        "reasons": fails + reviews,
        "checks": [
            {"layer": "L1", "metric": "max_abs_logit_diff", "value": max_abs,
             "threshold": l1["max_abs_logit_diff"],
             "status": "missing" if max_abs is None else ("reject" if float(max_abs) > float(l1["max_abs_logit_diff"]) else "pass")},
            {"layer": "L1", "metric": "high_margin_flips", "value": hm, "threshold": 0,
             "status": "reject" if hm > 0 else "pass"},
            {"layer": "L1", "metric": "kl_mean", "value": kl, "threshold": kl_limit,
             "baseline_kl": baseline_kl, "status": "review" if not (kl <= kl_limit) else "pass"},
            {"layer": "L2", "metric": "mcnemar_p_onesided", "value": p_mc, "threshold": l2["alpha"],
             "status": "review" if p_mc < float(l2["alpha"]) else "pass"},
            {"layer": "L2", "metric": "mannwhitney_p_onesided", "value": p_mw, "threshold": l2["alpha"],
             "status": "review" if p_mw < float(l2["alpha"]) else "pass"},
            {"layer": "L3", "metric": "top1_agreement", "value": top1, "warn_below": l3["top1_agreement_warn"],
             "status": "warn" if not (top1 >= float(l3["top1_agreement_warn"])) else "ok", "hard": False},
            {"layer": "L3", "metric": "top5_overlap", "value": top5, "warn_below": l3["top5_overlap_warn"],
             "status": "warn" if not (top5 >= float(l3["top5_overlap_warn"])) else "ok", "hard": False},
        ],
        "diagnostics": {
            "top1_agreement": top1, "top1_warn": not (top1 >= float(l3["top1_agreement_warn"])),
            "top5_overlap": top5, "top5_warn": not (top5 >= float(l3["top5_overlap_warn"])),
            "flip_margin_histogram": metrics.get("flip_margin_histogram", {}),
            "warnings": diag_warn,
        },
        "baseline_kl": baseline_kl,
        "kl_limit": kl_limit,
        "config_schema": cfg.get("schema"),
    }


def run_gate(base_tsv: str, cand_tsv: str, cfg: dict, base_logits: str = None,
             cand_logits: str = None, baseline_kl: float = 0.0) -> dict:
    base = read_score_run(base_tsv)
    cand = read_score_run(cand_tsv)
    _check_aligned(base, cand)
    if base_logits and cand_logits:
        metrics = metrics_from_logits(base, cand, base_logits, cand_logits, cfg)
    else:
        metrics = metrics_from_tsv(base, cand, cfg)
    ev = evaluate(metrics, cfg, baseline_kl)
    m = dict(metrics)
    m.pop("_margin_lists", None)
    return {
        "schema": "strata-d4-gate-v2-result/1",
        "inputs": {
            "baseline_tsv": base["path"], "baseline_md5": base["md5"],
            "candidate_tsv": cand["path"], "candidate_md5": cand["md5"],
            "baseline_logits": base_logits, "candidate_logits": cand_logits,
        },
        "metrics": m,
        "evaluation": ev,
        "verdict": ev["verdict"],
    }


# ----------------------------------------------------------------------------- selftest
def _selftest() -> int:
    bad = []
    # McNemar exact
    p = mcnemar_onesided_p(10, 1)   # (11 + 1) / 2^11
    if abs(p - 12.0 / 2048.0) > 1e-12:
        bad.append("mcnemar b=10,c=1 p=%r" % p)
    if mcnemar_onesided_p(5, 5) != 1.0 or mcnemar_onesided_p(1, 5) != 1.0:
        bad.append("mcnemar not-worse must be 1.0")
    # Mann-Whitney
    p0 = mannwhitney_greater_p([1, 2, 3, 4, 5, 6, 7, 8], [1, 2, 3, 4, 5, 6, 7, 8])
    if not (0.4 < p0 <= 1.0):
        bad.append("mw identical p=%r" % p0)
    p1 = mannwhitney_greater_p([11, 12, 13, 14, 15, 16, 17, 18], [1, 2, 3, 4, 5, 6, 7, 8])
    if not (p1 < 0.01):
        bad.append("mw shifted p=%r" % p1)
    # histogram
    h = margin_histogram([0.0, 0.005, 0.02, 0.1, 0.5, 3.0], [0.0, 0.01, 0.05, 0.2, 1.0, "inf"])
    if h != {"0-0.01": 2, "0.01-0.05": 1, "0.05-0.2": 1, "0.2-1.0": 1, ">=1.0": 1}:
        bad.append("histogram %r" % h)
    # evaluate: top1 diagnostic only
    base_m = {"evidence_mode": "full-logits", "positions": 1000, "max_abs_logit_diff": 0.01,
              "kl_mean": 0.005, "top1_agreement": 0.90, "top5_overlap": 0.80,
              "high_margin_flips": 0, "flip_margin_histogram": {},
              "mcnemar": {"p": 0.5}, "mannwhitney": {"p": 0.5}}
    cfg = load_config(DEFAULT_CONFIG)
    r = evaluate(base_m, cfg, 0.0)
    if r["verdict"] != "PASS":
        bad.append("top1=0.90 must not reject: %s %s" % (r["verdict"], r["reasons"]))
    r = evaluate(dict(base_m, max_abs_logit_diff=0.06), cfg, 0.0)
    if r["verdict"] != "REJECT":
        bad.append("max_abs 0.06 must REJECT: %s" % r["verdict"])
    r = evaluate(dict(base_m, high_margin_flips=1), cfg, 0.0)
    if r["verdict"] != "REJECT":
        bad.append("high-margin flip must REJECT: %s" % r["verdict"])
    r = evaluate(dict(base_m, kl_mean=0.02), cfg, 0.0)
    if r["verdict"] != "REVIEW":
        bad.append("KL over limit must REVIEW: %s" % r["verdict"])
    r = evaluate(dict(base_m, kl_mean=0.02), cfg, 0.02)   # baseline_kl*1.5 = 0.03
    if r["verdict"] != "PASS":
        bad.append("KL compared with baseline_kl*1.5 must PASS: %s" % r["verdict"])
    r = evaluate(dict(base_m, mcnemar={"p": 0.001}), cfg, 0.0)
    if r["verdict"] != "REVIEW":
        bad.append("mcnemar p<0.05 must REVIEW: %s" % r["verdict"])
    r = evaluate(dict(base_m, mannwhitney={"p": 0.001}), cfg, 0.0)
    if r["verdict"] != "REVIEW":
        bad.append("mw p<0.05 must REVIEW: %s" % r["verdict"])
    r = evaluate(dict(base_m, max_abs_logit_diff=None, evidence_mode="tsv-top64-fallback"), cfg, 0.0)
    if r["verdict"] != "REVIEW":
        bad.append("missing full-logits must REVIEW: %s" % r["verdict"])
    if bad:
        print("D4_GATE_V2 SELFTEST FAIL: " + " | ".join(bad))
        return 1
    print("D4_GATE_V2 SELFTEST PASS (%d fixtures)" % 11)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--config", default=os.environ.get("STRATA_D4_V2_CONFIG") or DEFAULT_CONFIG)
    ap.add_argument("--baseline", help="baseline score TSV")
    ap.add_argument("--candidate", help="candidate score TSV")
    ap.add_argument("--baseline-logits", help="baseline full-vocab logits PREFIX (PREFIX.<seg>.f32)")
    ap.add_argument("--candidate-logits", help="candidate full-vocab logits PREFIX")
    ap.add_argument("--baseline-kl", type=float, default=0.0,
                    help="baseline_KL measured on the same caliber (v0.2.46 self/floor = 0.0)")
    ap.add_argument("--out", help="write JSON result here")
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    if not a.baseline or not a.candidate:
        ap.error("--baseline and --candidate are required (or use --selftest)")
    cfg = load_config(a.config)
    res = run_gate(a.baseline, a.candidate, cfg, a.baseline_logits, a.candidate_logits, a.baseline_kl)
    text = json.dumps(res, indent=1, ensure_ascii=False)
    if a.out:
        with io.open(a.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    ev = res["evaluation"]
    m = res["metrics"]
    print("verdict: %s" % res["verdict"])
    print("evidence_mode=%s positions=%d flips=%d (%.3f%%) high_margin_flips=%d"
          % (m["evidence_mode"], m["positions"], m["flips"], 100.0 * m["flip_rate"], m["high_margin_flips"]))
    print("max_abs_logit_diff=%s kl_mean=%.6f (limit %.6f, baseline_kl %.6f) top1_agreement=%.5f top5_overlap=%.5f"
          % ("n/a" if m["max_abs_logit_diff"] is None else ("%.6f" % m["max_abs_logit_diff"]),
             m["kl_mean"], ev["kl_limit"], ev["baseline_kl"], m["top1_agreement"], m["top5_overlap"]))
    print("mcnemar b=%d c=%d p=%.6g  mannwhitney n=%d p=%.6g"
          % (m["mcnemar"]["baseline_only_correct"], m["mcnemar"]["candidate_only_correct"], m["mcnemar"]["p"],
             m["mannwhitney"]["n"], m["mannwhitney"]["p"]))
    print("flip_margin_histogram: %s" % json.dumps(m["flip_margin_histogram"]))
    for r in ev["reasons"]:
        print("reason: %s" % r)
    return {"PASS": 0, "REVIEW": 3, "REJECT": 2}[res["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
