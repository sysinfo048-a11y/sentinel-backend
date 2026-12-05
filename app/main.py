"""Sentinel backend — detect, diagnose, approve, execute, verify.

Run:  uvicorn app.main:app --port 8000
"""
import asyncio
import json
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from . import adaption_memory, db, detector, executor, rca, verifier, victim_client
from .config import settings

SERVICE_ID = "sentinel-victim"
_tasks: set[asyncio.Task] = set()


async def collector() -> None:
    """Poll the victim every N seconds; open an incident when the window is anomalous."""
    while True:
        try:
            m = await victim_client.metrics()
            db.add_sample(m)
            db.set_meta("last_poll", str(time.time()))
            db.set_meta("last_error", "")

            if not db.active_incident():
                anomaly = detector.evaluate(db.recent_samples(20))
                if anomaly:
                    inc = db.create_incident(SERVICE_ID, anomaly)
                    db.append_action(
                        inc["id"],
                        {"ts": time.time(), "step": "detect", "detail": f"{anomaly['type']} ({anomaly['severity']})"},
                    )
                    logs = (await victim_client.logs()).get("lines", [])
                    result = await rca.analyze(anomaly["type"], anomaly["evidence"], logs)
                    db.update_incident(
                        inc["id"],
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
                            "memory": result.get("memory"),
                        },
                    )
                    detail = f"source={result.get('source')} confidence={result['confidence']}"
                    memory = result.get("memory") or {}
                    if memory:
                        detail += f" memory_hits={memory.get('citations', 0)}"
                    db.append_action(
                        inc["id"],
                        {"ts": time.time(), "step": "diagnose", "detail": detail},
                    )
        except Exception as e:
            db.set_meta("last_error", str(e))
        await asyncio.sleep(settings.poll_seconds)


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
        {"mem_pct": before.get("mem_pct"), "latency_ms": before.get("latency_ms")} if before else None
    )
    v = await verifier.verify(before_view)
    db.append_action(
        iid,
        {"ts": time.time(), "step": "verify", "detail": "recovered" if v["recovered"] else "recovery not confirmed"},
    )
    db.update_incident(iid, status="recovered" if v["recovered"] else "failed", verification=v)

    # Close the Adaption loop: every resolved incident becomes a memory row.
    # No network call here; the next sync uploads the grown corpus.
    try:
        stored = adaption_memory.remember(db.get_incident(iid))
        db.append_action(
            iid,
            {"ts": time.time(), "step": "memory", "detail": f"incident added to Adaption corpus ({stored.get('rows', 0)} rows)"},
        )
    except Exception as e:
        db.append_action(iid, {"ts": time.time(), "step": "memory", "detail": f"not stored: {e}"})


def service_view() -> dict:
    m = db.latest_sample()
    inc = db.active_incident()
    if inc:
        status = "critical" if inc["severity"] == "critical" else "warning"
    elif m and float(m.get("mem_pct") or 0) >= settings.mem_warn_pct:
        status = "warning"
    else:
        status = "healthy"
    return {
        "id": SERVICE_ID,
        "name": "ShopEasy",
        "url": settings.victim_url,
        "status": status,
        "metrics": {
            k: m.get(k)
            for k in ("ts", "mem_pct", "mem_mb", "cpu_pct", "latency_ms", "requests", "errors", "leak_active")
        }
        if m
        else None,
        "active_incident_id": inc["id"] if inc else None,
    }


def snapshot() -> dict:
    return {
        "ts": time.time(),
        "service": service_view(),
        "active_incident": db.active_incident(),
        "incidents": db.list_incidents(10),
        "stats": stats_view(),
    }


def stats_view() -> dict:
    incs = db.list_incidents(200)
    recovered = [i for i in incs if i["status"] == "recovered"]
    mttr = (
        sum(i["updated_at"] - i["created_at"] for i in recovered) / len(recovered) if recovered else None
    )
    return {
        "total": len(incs),
        "recovered": len(recovered),
        "failed": sum(1 for i in incs if i["status"] == "failed"),
        "active": db.active_incident() is not None,
        "avg_recovery_s": round(mttr, 1) if mttr else None,
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    task = asyncio.create_task(collector())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="Sentinel", lifespan=lifespan)

_origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins or ["*"],
    allow_credentials="*" not in _origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def root():
    return {"service": "sentinel-backend", "docs": "/docs", "health": "/api/health"}


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "victim_url": settings.victim_url,
        "poll_seconds": settings.poll_seconds,
        "action_mode": settings.action_mode,
        "last_poll": db.get_meta("last_poll"),
        "last_error": db.get_meta("last_error"),
        "adaption": adaption_memory.status(),
    }


@app.get("/health")
def health_alias():
    """Plain /health for platform probes and curl."""
    return health()


@app.get("/api/services")
def services():
    return [service_view()]


@app.get("/api/services/{sid}/metrics")
def service_metrics(sid: str, limit: int = 150):
    if sid != SERVICE_ID:
        raise HTTPException(404, "unknown service")
    return db.recent_samples(max(1, min(limit, 500)))


@app.get("/api/services/{sid}/logs")
async def service_logs(sid: str):
    """The service's own log lines, proxied so the dashboard has one origin."""
    if sid != SERVICE_ID:
        raise HTTPException(404, "unknown service")
    try:
        data = await victim_client.logs()
    except Exception as e:
        raise HTTPException(502, f"victim unreachable: {e}")
    return {"lines": data.get("lines", [])}


@app.get("/api/incidents")
def incidents(limit: int = 50):
    return db.list_incidents(max(1, min(limit, 200)))


@app.get("/api/incidents/{iid}")
def incident(iid: str):
    inc = db.get_incident(iid)
    if not inc:
        raise HTTPException(404, "incident not found")
    return inc


@app.post("/api/incidents/{iid}/investigate")
async def investigate(iid: str):
    inc = db.get_incident(iid)
    if not inc:
        raise HTTPException(404, "incident not found")
    if inc["status"] not in ("detected", "diagnosed"):
        raise HTTPException(409, f"cannot investigate in status {inc['status']}")
    logs = (await victim_client.logs()).get("lines", [])
    result = await rca.analyze(inc["type"], inc.get("evidence") or {}, logs)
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
            "memory": result.get("memory"),
        },
    )
    detail = f"source={result.get('source')}"
    memory = result.get("memory") or {}
    if memory:
        detail += f" memory_hits={memory.get('citations', 0)}"
    db.append_action(iid, {"ts": time.time(), "step": "investigate", "detail": detail})
    return db.get_incident(iid)


@app.post("/api/incidents/{iid}/approve")
async def approve(iid: str):
    inc = db.get_incident(iid)
    if not inc:
        raise HTTPException(404, "incident not found")
    if inc["status"] != "diagnosed":
        raise HTTPException(409, f"cannot approve in status {inc['status']}")
    db.update_incident(iid, status="executing")
    db.append_action(iid, {"ts": time.time(), "step": "approve", "detail": "human approval received"})
    task = asyncio.create_task(run_incident(iid))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return db.get_incident(iid)


@app.post("/api/incidents/{iid}/reject")
def reject(iid: str):
    inc = db.get_incident(iid)
    if not inc:
        raise HTTPException(404, "incident not found")
    if inc["status"] not in ("detected", "diagnosed"):
        raise HTTPException(409, f"cannot reject in status {inc['status']}")
    db.update_incident(iid, status="rejected")
    db.append_action(iid, {"ts": time.time(), "step": "reject", "detail": "human rejected the recommendation"})
    return db.get_incident(iid)


@app.get("/api/stats")
def stats():
    return stats_view()


@app.get("/api/memory")
async def memory():
    """Adaption memory state, for the dashboard and the demo judge view."""
    state = adaption_memory.status()
    if adaption_memory.available():
        try:
            state["remote"] = await asyncio.wait_for(
                asyncio.to_thread(adaption_memory.remote_status),
                timeout=8,
            )
        except Exception as e:
            state["remote"] = {"error": f"{type(e).__name__}: {e}"}
    return state


@app.post("/api/demo/inject")
async def demo_inject():
    """Demo control: start the memory leak on the victim. One click from the UI."""
    try:
        data = await victim_client.admin_leak()
    except Exception as e:
        raise HTTPException(502, f"victim unreachable: {e}")
    return {"ok": True, "victim": data}


@app.post("/api/demo/reset")
async def demo_reset():
    """Demo control: clear the fault without a restart (used to reset between runs)."""
    try:
        data = await victim_client.admin_reset()
    except Exception as e:
        raise HTTPException(502, f"victim unreachable: {e}")
    return {"ok": True, "victim": data}


@app.get("/api/stream")
async def stream():
    async def gen():
        while True:
            yield f"data: {json.dumps(snapshot())}\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
