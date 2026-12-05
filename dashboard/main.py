"""Project Sentinel — real detect → diagnose → approve → execute → verify loop.

Run locally:
    uvicorn main:app --reload --port 8000

The dashboard talks to `/api/*`. The same process serves the built SPA when
`frontend/dist` exists, so production is one origin and one deploy.
"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

import ask
import collector
import db
import landing
import lifecycle
import rca
import report
import ui_adapter
import victim_client
from config import settings
from models import (
    AskAnswer,
    AskRequest,
    CreateServerRequest,
    DashboardSnapshot,
    Incident,
    RemediateRequest,
    ServiceNode,
    SimulateFailureRequest,
    SystemSettings,
    UpdateSettingsRequest,
)
from runtime import runtime

DIST = Path(__file__).resolve().parent / "frontend" / "dist"
if not DIST.exists():
    # local dev layout: backend/ next to frontend/
    DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    closed = db.sweep_active()
    if closed:
        print(f"[startup] closed {closed} incident(s) a previous run left mid-flight")
    task = asyncio.create_task(collector.run())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="TRIVORA 2026 · Project Sentinel", version="2.0.0", lifespan=lifespan)

_origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins or ["*"],
    allow_credentials="*" not in _origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _incident_or_404(iid: str) -> dict:
    inc = db.get_incident(iid)
    if not inc:
        raise HTTPException(404, "incident not found")
    return inc


# --------------------------------------------------------------------------- #
# health / snapshot
# --------------------------------------------------------------------------- #
@app.get("/api/health")
def health() -> dict:
    return {
        "ok": True,
        "service": "project-sentinel",
        "victim_url": settings.victim_url,
        "action_mode": settings.action_mode,
        "poll_seconds": settings.poll_seconds,
        "threshold_pct": runtime.mem_warn_pct,
        "last_poll": db.get_meta("last_poll"),
        "last_error": db.get_meta("last_error"),
        "llm": bool(settings.openai_api_key),
        "model": settings.openai_model,
    }


@app.get("/health")
def health_alias() -> dict:
    return health()


@app.get("/api/dashboard", response_model=DashboardSnapshot)
def dashboard() -> DashboardSnapshot:
    return ui_adapter.snapshot()


@app.post("/api/tick", response_model=DashboardSnapshot)
def tick() -> DashboardSnapshot:
    """The UI's 6s refresh. The collector owns sampling; this only reads."""
    return ui_adapter.snapshot()


@app.get("/api/stats")
def stats() -> dict:
    incs = db.list_incidents(200)
    recovered = [i for i in incs if i["status"] == "recovered"]
    mttr = (
        sum(i["updated_at"] - i["created_at"] for i in recovered) / len(recovered)
        if recovered
        else None
    )
    return {
        "total": len(incs),
        "recovered": len(recovered),
        "failed": sum(1 for i in incs if i["status"] == "failed"),
        "active": db.active_incident() is not None,
        "avg_recovery_s": round(mttr, 1) if mttr else None,
        "last_error": db.get_meta("last_error"),
    }


# --------------------------------------------------------------------------- #
# service + logs
# --------------------------------------------------------------------------- #
@app.get("/api/services")
def services() -> list[dict]:
    return [ui_adapter._server().model_dump()]


@app.get("/api/services/{sid}/metrics")
def service_metrics(sid: str, limit: int = 150) -> list[dict]:
    if sid != settings.service_id:
        raise HTTPException(404, "unknown service")
    return db.recent_samples(max(1, min(limit, 500)))


@app.get("/api/services/{sid}/logs")
async def service_logs(sid: str) -> dict:
    if sid != settings.service_id:
        raise HTTPException(404, "unknown service")
    try:
        data = await victim_client.logs()
    except Exception as e:
        raise HTTPException(502, f"victim unreachable: {e}") from e
    return {"lines": data.get("lines", [])}


# --------------------------------------------------------------------------- #
# incidents
# --------------------------------------------------------------------------- #
@app.get("/api/incidents")
def incidents(limit: int = 50) -> list[dict]:
    return db.list_incidents(max(1, min(limit, 200)))


@app.get("/api/incidents/{iid}", response_model=Incident)
def incident(iid: str) -> Incident:
    return ui_adapter._incident(_incident_or_404(iid))


@app.post("/api/incidents/simulate", response_model=Incident)
async def simulate(req: SimulateFailureRequest) -> Incident:
    """Arm the one fault the victim really has: the memory leak.

    Returns immediately with an `arming` incident. The collector upgrades the
    same incident when the live metric window crosses the threshold, so the
    drawer keeps its id while the real detection happens.
    """
    if req.scenario != "memory_leak":
        raise HTTPException(
            400,
            "the live victim exposes one real fault: memory_leak. "
            "Other scenarios are not wired to a real failure path.",
        )
    existing = db.active_incident()
    if existing:
        return ui_adapter._incident(existing)
    try:
        victim = await victim_client.admin_leak()
    except Exception as e:
        raise HTTPException(502, f"victim unreachable: {e}") from e
    inc = collector.arm({"phase": "armed", "victim": victim})
    db.append_action(inc["id"], {"ts": time.time(), "step": "arm", "detail": "operator armed the fault from the dashboard"})
    return ui_adapter._incident(db.get_incident(inc["id"]) or inc)


@app.post("/api/incidents/{iid}/remediate", response_model=Incident)
async def remediate(iid: str, req: RemediateRequest) -> Incident:
    inc = _incident_or_404(iid)
    if req.actionId not in ("restart-service", "clear-errors", "clear-delay"):
        raise HTTPException(400, f"unknown action: {req.actionId}")
    if inc["status"] != "diagnosed":
        raise HTTPException(409, f"cannot execute in status {inc['status']}")
    if runtime.require_approval and not req.approvedByHuman:
        raise HTTPException(403, "human approval is required for this action")
    await lifecycle.approve_incident(iid)
    return ui_adapter._incident(db.get_incident(iid) or inc)


@app.post("/api/incidents/{iid}/rollback/{action_id}", response_model=Incident)
def rollback(iid: str, action_id: str) -> Incident:
    raise HTTPException(
        409,
        "rollback is not part of the real remediation path: the action is a "
        "service restart, and recovery is verified before the incident closes.",
    )


@app.post("/api/incidents/{iid}/reject", response_model=Incident)
def reject(iid: str) -> Incident:
    inc = _incident_or_404(iid)
    if inc["status"] not in ("arming", "detected", "diagnosed"):
        raise HTTPException(409, f"cannot reject in status {inc['status']}")
    db.update_incident(iid, status="rejected")
    db.append_action(iid, {"ts": time.time(), "step": "reject", "detail": "operator rejected the recommendation"})
    return ui_adapter._incident(db.get_incident(iid) or inc)


@app.post("/api/incidents/{iid}/ask", response_model=AskAnswer)
async def ask_incident(iid: str, req: AskRequest) -> AskAnswer:
    """Answer a question using only this incident's stored evidence."""
    inc = _incident_or_404(iid)
    out = await ask.ask_async(inc, req.question.strip())
    return AskAnswer(
        answer=str(out["answer"]),
        model=str(out["model"]),
        source=out["source"],
        citations=[str(c) for c in out.get("citations", [])],
    )


@app.get("/api/incidents/{iid}/report")
def incident_report(iid: str) -> HTMLResponse:
    """Downloadable postmortem: one file, no network needed to open it."""
    inc = _incident_or_404(iid)
    body = report.build(inc)
    return HTMLResponse(
        body,
        headers={"Content-Disposition": f'attachment; filename="sentinel-{iid}.html"'},
    )


@app.get("/api/incidents/{iid}/explain/stream")
async def explain_stream(iid: str) -> StreamingResponse:
    """Server-sent tokens from the real model; deterministic text if it fails."""
    inc = _incident_or_404(iid)

    async def gen():
        try:
            async for token in rca.stream_explain(inc):
                yield f"data: {json.dumps({'t': token})}\n\n"
        except Exception as e:  # a broken model call must not kill the drawer
            note = f" Live explanation stopped: {str(e)[:120]}"
            yield f"data: {json.dumps({'t': note})}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --------------------------------------------------------------------------- #
# settings
# --------------------------------------------------------------------------- #
@app.patch("/api/settings", response_model=SystemSettings)
def update_settings(req: UpdateSettingsRequest) -> SystemSettings:
    if req.autonomousMode is not None:
        runtime.auto_approve = req.autonomousMode
    if req.requireApprovalForHighRisk is not None:
        runtime.require_approval = req.requireApprovalForHighRisk
    if req.anomalySensitivity is not None:
        runtime.set_sensitivity(req.anomalySensitivity)
    return ui_adapter._settings()


# --------------------------------------------------------------------------- #
# demo controls (curl / rehearsal)
# --------------------------------------------------------------------------- #
@app.post("/api/demo/inject")
async def demo_inject() -> dict:
    try:
        data = await victim_client.admin_leak()
    except Exception as e:
        raise HTTPException(502, f"victim unreachable: {e}") from e
    return {"ok": True, "victim": data}


@app.post("/api/demo/reset")
async def demo_reset() -> dict:
    try:
        data = await victim_client.admin_reset()
    except Exception as e:
        raise HTTPException(502, f"victim unreachable: {e}") from e
    return {"ok": True, "victim": data}


@app.get("/api/stream")
async def stream() -> StreamingResponse:
    async def gen():
        while True:
            yield f"data: {json.dumps(ui_adapter.snapshot().model_dump(), default=str)}\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/servers", response_model=ServiceNode)
def add_server(req: CreateServerRequest) -> ServiceNode:
    raise HTTPException(
        409,
        "this deployment monitors one real service. Adding synthetic nodes "
        "would put fake servers on the dashboard.",
    )


# --------------------------------------------------------------------------- #
# public site
# --------------------------------------------------------------------------- #
@app.get("/site", response_class=HTMLResponse)
def public_site() -> HTMLResponse:
    """One plain-language page for judges: pitch, live numbers, proof, answers."""
    return HTMLResponse(landing.render())


# --------------------------------------------------------------------------- #
# console (single-origin: dark operations UI served from static_ui/)
# --------------------------------------------------------------------------- #
UI_FILE = Path(__file__).resolve().parent / "static_ui" / "index.html"

if DIST.exists():
    if (DIST / "assets").exists():
        app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(UI_FILE.read_text(encoding="utf-8"))


@app.get("/classic")
def classic():
    """The previous React console, kept reachable for comparison."""
    if DIST.exists():
        return FileResponse(DIST / "index.html")
    return HTMLResponse(UI_FILE.read_text(encoding="utf-8"))


@app.get("/{path:path}")
def spa(path: str):
    if DIST.exists():
        candidate = DIST / path
        if candidate.is_file():
            return FileResponse(candidate)
    return HTMLResponse(UI_FILE.read_text(encoding="utf-8"))
