"""Anomaly detection: rules over the metric window, tuned for the demo fault.

Rule-based on purpose: explainable to a judge, zero training time. The LLM does
the diagnosis, not the thresholding. The threshold is runtime-tunable so the
sensitivity control on the settings screen changes real behavior.
"""
from runtime import runtime


def evaluate(samples: list[dict]) -> dict | None:
    if len(samples) < 4:
        return None
    recent = samples[-4:]
    mems = [float(s.get("mem_pct") or 0) for s in recent]
    lats = [float(s.get("latency_ms") or 0) for s in recent]
    window_s = max(recent[-1]["ts"] - recent[0]["ts"], 1.0)

    if sum(1 for m in mems if m >= runtime.mem_warn_pct) >= 3 and mems[-1] > mems[0]:
        trend = (mems[-1] - mems[0]) / window_s * 60
        req_delta = int(recent[-1].get("requests") or 0) - int(recent[0].get("requests") or 0)
        return {
            "type": "memory_exhaustion",
            "severity": "critical" if mems[-1] >= 92 else "warning",
            "evidence": {
                "window_s": round(window_s, 1),
                "mem_start_pct": round(mems[0], 1),
                "mem_now_pct": round(mems[-1], 1),
                "mem_trend_pct_per_min": round(trend, 1),
                "mem_limit_mb": 512,
                "latency_ms_now": round(lats[-1], 1),
                "requests_delta": req_delta,
                "errors_now": int(recent[-1].get("errors") or 0),
                "samples": len(recent),
            },
        }

    if all(l >= 1200 for l in lats):
        req_delta = int(recent[-1].get("requests") or 0) - int(recent[0].get("requests") or 0)
        return {
            "type": "latency_degradation",
            "severity": "critical" if lats[-1] >= 2500 else "warning",
            "evidence": {
                "window_s": round(window_s, 1),
                "latency_ms_start": round(lats[0], 1),
                "latency_ms_now": round(lats[-1], 1),
                "mem_pct_now": round(mems[-1], 1),
                "requests_delta": req_delta,
                "errors_now": int(recent[-1].get("errors") or 0),
                "samples": len(recent),
            },
        }
    return None
