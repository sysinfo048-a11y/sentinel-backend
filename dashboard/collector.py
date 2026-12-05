"""The real polling loop.

Every 2 seconds: read the victim's actual metrics, store the sample, run the
rule detector over the real window, and drive the incident lifecycle. When the
LLM key is configured the diagnosis comes from the model; otherwise the
deterministic fallback writes it. Either way the numbers under the diagnosis
are measured, not generated.
"""
import asyncio
import time

import db
import detector
import lifecycle
import rca
import victim_client
from config import settings
from runtime import runtime

_logs: list[str] = []
_logs_at: float = 0.0


def cached_logs() -> list[str]:
    return _logs


def cached_logs_age() -> float:
    return round(time.time() - _logs_at, 1) if _logs_at else -1.0


async def refresh_logs(force: bool = False) -> list[str]:
    global _logs, _logs_at
    if not force and time.time() - _logs_at < 4:
        return _logs
    try:
        _logs = (await victim_client.logs()).get("lines", [])
        _logs_at = time.time()
    except Exception:
        pass
    return _logs


async def diagnose(iid: str, incident_type: str, evidence: dict) -> None:
    """Run RCA and write the result. Safe to call again after a failed attempt."""
    logs = await refresh_logs(force=True)
    result = await rca.analyze(incident_type, evidence, logs)
    db.update_incident(
        iid,
        status="diagnosed",
        root_cause=result["root_cause"],
        confidence=result["confidence"],
        recommendation={
            "action": result["action"],
            "risk": result["risk"],
            "reason": result["reason"],
            "alternative": result["alternative"],
            "evidence": result["evidence"],
            "source": result.get("source", "llm"),
            "ai_error": result.get("ai_error"),
        },
    )
    db.append_action(
        iid,
        {
            "ts": time.time(),
            "step": "diagnose",
            "detail": f"source={result.get('source')} confidence={result['confidence']}",
        },
    )
    if runtime.autonomous:
        try:
            await lifecycle.approve_incident(iid)
            db.append_action(
                iid,
                {"ts": time.time(), "step": "auto_approve", "detail": "autonomous mode executed the plan"},
            )
        except Exception as e:
            db.append_action(
                iid,
                {"ts": time.time(), "step": "auto_approve", "detail": f"not executed: {e}"},
            )


def _early_warning() -> dict | None:
    """Create the "it is going to crash" incident before the threshold.

    The detector only speaks once memory crosses the hard line. A demo where
    the first sign of trouble is the crash is a worse demo than reality: the
    climb is visible for a minute before that. This returns a warning anomaly
    as soon as the leak is on and memory has risen for three checks straight,
    so the dashboard can warn a person while there is still time to act.
    """
    s = db.recent_samples(6)
    if len(s) < 3:
        return None
    tail = s[-3:]
    if not tail[-1].get("leak_active"):
        return None
    mems = [float(x.get("mem_pct") or 0) for x in tail]
    if mems[-1] < 60 or not (mems[0] < mems[1] < mems[2]):
        return None
    span = max(tail[-1]["ts"] - tail[0]["ts"], 1.0)
    slope = (mems[-1] - mems[0]) / span
    eta = int(max(0.0, (100.0 - mems[-1]) / slope)) if slope > 0 else None
    return {
        "type": "memory_exhaustion",
        "severity": "warning",
        "evidence": {
            "phase": "early_warning",
            "mem_now_pct": mems[-1],
            "mem_trend_pct_per_min": round(slope * 60, 1),
            "eta_s": eta,
            "samples": 3,
        },
    }


async def poll_once() -> dict | None:
    """One real poll. Returns the sample that was stored."""
    m = await victim_client.metrics()
    db.add_sample(m)
    db.set_meta("last_poll", str(time.time()))
    db.set_meta("last_error", "")
    await refresh_logs()

    active = db.active_incident()
    anomaly = detector.evaluate(db.recent_samples(20))

    if active:
        if active["status"] == "arming":
            age = time.time() - float(active.get("created_at") or 0)
            if age > 240 and not anomaly:
                db.update_incident(
                    active["id"],
                    status="failed",
                    verification={
                        "verified": False,
                        "summary": "The fault was cleared before it grew. This warning closed on its own.",
                        "checks": [],
                    },
                )
                db.append_action(
                    active["id"],
                    {"ts": time.time(), "step": "expire", "detail": "warning closed: fault cleared before threshold"},
                )
                return m
        if active["status"] == "arming" and anomaly:
            db.update_incident(
                active["id"],
                status="detected",
                severity=anomaly["severity"],
                evidence=anomaly["evidence"],
            )
            db.append_action(
                active["id"],
                {
                    "ts": time.time(),
                    "step": "detect",
                    "detail": f"{anomaly['type']} crossed {runtime.mem_warn_pct:.0f}% threshold",
                },
            )
            await diagnose(active["id"], anomaly["type"], anomaly["evidence"])
        elif active["status"] == "detected" and not active.get("recommendation"):
            await diagnose(active["id"], active["type"], active.get("evidence") or {})
        return m

    if anomaly:
        inc = db.create_incident(settings.service_id, anomaly)
        db.append_action(
            inc["id"],
            {
                "ts": time.time(),
                "step": "detect",
                "detail": f"{anomaly['type']} ({anomaly['severity']})",
            },
        )
        await diagnose(inc["id"], anomaly["type"], anomaly["evidence"])
        return m

    early = _early_warning()
    if early:
        inc = db.create_incident(settings.service_id, early)
        db.update_incident(inc["id"], status="arming")
        db.append_action(
            inc["id"],
            {
                "ts": time.time(),
                "step": "early_warning",
                "detail": (
                    f"memory at {early['evidence']['mem_now_pct']:.0f}% and climbing, "
                    f"predicted crash in {early['evidence']['eta_s']}s"
                ),
            },
        )
    return m


async def run() -> None:
    while True:
        try:
            await poll_once()
        except Exception as e:
            db.set_meta("last_error", f"{type(e).__name__}: {e}")
        await asyncio.sleep(settings.poll_seconds)


def arm(evidence: dict | None = None) -> dict:
    """Create the incident the moment the fault is armed.

    The detector later upgrades this same row instead of opening a second
    incident, so the drawer the operator opened never loses its id.
    """
    existing = db.active_incident()
    if existing:
        return existing
    anomaly = {
        "type": "memory_exhaustion",
        "severity": "warning",
        "evidence": evidence or {"phase": "armed", "note": "waiting for the leak to cross the threshold"},
    }
    inc = db.create_incident(settings.service_id, anomaly)
    db.update_incident(inc["id"], status="arming")
    db.append_action(inc["id"], {"ts": time.time(), "step": "arm", "detail": "memory leak injected on victim"})
    return db.get_incident(inc["id"])  # type: ignore[return-value]
