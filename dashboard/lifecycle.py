"""Incident lifecycle: approve -> execute -> verify -> close.

Shared by the REST API and the collector's autonomous path so both go through
the exact same code. The action log is written before and after every step.
"""
import asyncio
import time

import db
import executor
import verifier

_tasks: set[asyncio.Task] = set()


async def run_incident(iid: str) -> None:
    inc = db.get_incident(iid)
    if not inc:
        return
    before = db.latest_sample()
    rec = inc.get("recommendation") or {}
    result = await executor.execute(rec.get("action", "restart_service"))
    db.append_action(
        iid,
        {"ts": time.time(), "step": "execute", "ok": result["ok"], "detail": "; ".join(str(x) for x in result["log"])},
    )
    if not result["ok"]:
        db.update_incident(iid, status="failed")
        return
    db.update_incident(iid, status="recovering")
    before_view = (
        {
            "mem_pct": before.get("mem_pct"),
            "latency_ms": before.get("latency_ms"),
            "cpu_pct": before.get("cpu_pct"),
            "error_rate": before.get("error_rate"),
        }
        if before
        else None
    )
    v = await verifier.verify(before_view)
    db.append_action(
        iid,
        {"ts": time.time(), "step": "verify", "detail": "recovered" if v["recovered"] else "recovery not confirmed"},
    )
    db.update_incident(iid, status="recovered" if v["recovered"] else "failed", verification=v)


async def approve_incident(iid: str) -> dict:
    inc = db.get_incident(iid)
    if not inc:
        raise KeyError("incident not found")
    if inc["status"] != "diagnosed":
        raise ValueError(f"cannot approve in status {inc['status']}")
    db.update_incident(iid, status="executing")
    db.append_action(iid, {"ts": time.time(), "step": "approve", "detail": "human approval received"})
    task = asyncio.create_task(run_incident(iid))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return db.get_incident(iid)  # type: ignore[return-value]
