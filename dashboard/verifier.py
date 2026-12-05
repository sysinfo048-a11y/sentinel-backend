"""Post-action verification: did the fix actually work? Proof, not assumption."""
import asyncio
import time

import victim_client
from config import settings


async def verify(before: dict | None = None) -> dict:
    t0 = time.time()
    good_streak = 0
    checks: list[dict] = []

    while time.time() - t0 < settings.verify_timeout_s:
        try:
            h = await victim_client.health()
            m = await victim_client.metrics()
            p = await victim_client.probe()
            ok = (
                h.get("status") == "ok"
                and float(m.get("mem_pct") or 0) < 70
                and float(m.get("error_rate") or 0) == 0
                and p["latency_ms"] < 800
            )
            checks.append(
                {
                    "t": round(time.time() - t0, 1),
                    "ok": ok,
                    "mem_pct": m.get("mem_pct"),
                    "latency_ms": round(p["latency_ms"], 1),
                    "cpu_pct": m.get("cpu_pct"),
                    "error_rate": m.get("error_rate"),
                }
            )
            good_streak = good_streak + 1 if ok else 0
            if good_streak >= 3:
                return {
                    "recovered": True,
                    "duration_s": round(time.time() - t0, 1),
                    "before": before,
                    "after": {
                        "mem_pct": m.get("mem_pct"),
                        "latency_ms": round(p["latency_ms"], 1),
                        "cpu_pct": m.get("cpu_pct"),
                        "error_rate": m.get("error_rate"),
                    },
                    "checks": checks,
                }
        except Exception as e:
            checks.append({"t": round(time.time() - t0, 1), "error": str(e)})
            good_streak = 0
        await asyncio.sleep(2)

    return {
        "recovered": False,
        "duration_s": round(time.time() - t0, 1),
        "before": before,
        "after": None,
        "checks": checks,
    }
