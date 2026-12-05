"""Anomaly detection: rules over the metric window, tuned for the demo faults.

Rule-based on purpose: explainable to a judge, zero training time. The LLM does
the diagnosis, not the thresholding. The threshold is runtime-tunable so the
sensitivity control on the settings screen changes real behavior.

Three faults, three rules, checked in the order that produces the clearest
diagnosis: error storm first (requests are literally failing), then memory
exhaustion, then pure latency degradation.
"""
from runtime import runtime


def evaluate(samples: list[dict]) -> dict | None:
    if len(samples) < 4:
        return None
    recent = samples[-4:]
    mems = [float(s.get("mem_pct") or 0) for s in recent]
    lats = [float(s.get("latency_ms") or 0) for s in recent]
    errs = [int(s.get("errors") or 0) for s in recent]
    reqs = [int(s.get("requests") or 0) for s in recent]
    window_s = max(recent[-1]["ts"] - recent[0]["ts"], 1.0)

    # -- error storm -------------------------------------------------------- #
    err_delta = errs[-1] - errs[0]
    req_delta = reqs[-1] - reqs[0]
    reported_rate = max(float(s.get("error_rate") or 0) for s in recent)
    if reported_rate > 0 and err_delta >= 2:
        ratio = (err_delta / req_delta * 100) if req_delta > 0 else reported_rate * 100
        return {
            "type": "error_storm",
            "severity": "critical" if ratio >= 40 else "warning",
            "evidence": {
                "window_s": round(window_s, 1),
                "errors_delta": err_delta,
                "requests_delta": req_delta,
                "error_ratio_pct": round(ratio, 1),
                "reported_rate_pct": round(reported_rate * 100, 1),
                "mem_pct_now": round(mems[-1], 1),
                "latency_ms_now": round(lats[-1], 1),
                "samples": len(recent),
            },
        }

    # -- memory exhaustion -------------------------------------------------- #
    if sum(1 for m in mems if m >= runtime.mem_warn_pct) >= 3 and mems[-1] > mems[0]:
        trend = (mems[-1] - mems[0]) / window_s * 60
        return {
            "type": "memory_exhaustion",
            "severity": "critical" if mems[-1] >= 92 else "warning",
            "evidence": {
                "window_s": round(window_s, 1),
                "mem_start_pct": round(mems[0], 1),
                "mem_now_pct": round(mems[-1], 1),
                "mem_trend_pct_per_min": round(trend, 1),
                "mem_limit_mb": int(recent[-1].get("mem_limit_mb") or 512),
                "latency_ms_now": round(lats[-1], 1),
                "requests_delta": req_delta,
                "errors_delta": err_delta,
                "samples": len(recent),
            },
        }

    # -- latency degradation ------------------------------------------------ #
    # The shop reports the real injected delay, and the measured rolling
    # latency must agree with it. Two independent signals, no guessing.
    reported_delay = max(float(s.get("slow_ms") or 0) for s in recent)
    if reported_delay > 0 and lats[-1] >= 100:
        return {
            "type": "latency_degradation",
            "severity": "critical" if lats[-1] >= 1200 else "warning",
            "evidence": {
                "window_s": round(window_s, 1),
                "latency_ms_start": round(lats[0], 1),
                "latency_ms_now": round(lats[-1], 1),
                "injected_delay_ms": round(reported_delay, 1),
                "mem_pct_now": round(mems[-1], 1),
                "requests_delta": req_delta,
                "errors_now": errs[-1],
                "samples": len(recent),
            },
        }
    return None
