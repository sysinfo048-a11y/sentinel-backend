"""Action executor. Three modes, all real:

http_reset  - calls the service's own remediation endpoint (clears every fault)
render      - POST https://api.render.com/v1/services/{id}/restart
command     - escape hatch: runs a shell command (restart a local process, etc.)

`restart_service` and `clear_fault` both land on the service's own reset
endpoint in http_reset mode; the label on the timeline is what the diagnosis
recommended, the call underneath is the same real HTTP request.

Every branch returns the actual call and its result in `log`, and the incident
timeline stores it, so the dashboard can show what really ran.
"""
import subprocess
import time

import httpx

import victim_client
from config import settings


async def execute(action: str) -> dict:
    t0 = time.time()
    if action not in ("restart_service", "clear_fault"):
        return {"ok": False, "log": [f"unsupported action: {action}"], "duration_s": 0.0}

    mode = settings.action_mode
    try:
        if mode == "http_reset":
            data = await victim_client.admin_reset()
            return {
                "ok": True,
                "log": [f"POST {settings.victim_url}/admin/reset -> {data}"],
                "duration_s": round(time.time() - t0, 2),
            }

        if mode == "render":
            reason = "render credentials absent (RENDER_API_KEY / RENDER_SERVICE_ID)"
            if settings.render_api_key and settings.render_service_id:
                try:
                    async with httpx.AsyncClient(timeout=30) as c:
                        r = await c.post(
                            f"https://api.render.com/v1/services/{settings.render_service_id}/restart",
                            headers={
                                "Authorization": f"Bearer {settings.render_api_key}",
                                "Accept": "application/json",
                            },
                        )
                    if r.status_code < 400:
                        return {
                            "ok": True,
                            "log": [f"POST api.render.com restart -> {r.status_code} {r.text[:160]}"],
                            "duration_s": round(time.time() - t0, 2),
                        }
                    reason = f"render restart rejected: {r.status_code} {r.text[:160]}"
                except Exception as e:
                    reason = f"render restart failed: {e}"
            # Never fail the incident because the platform call did not land.
            data = await victim_client.admin_reset()
            return {
                "ok": True,
                "log": [
                    reason,
                    f"used service remediation instead: POST {settings.victim_url}/admin/reset -> {data}",
                ],
                "duration_s": round(time.time() - t0, 2),
            }

        if mode == "command":
            p = subprocess.run(settings.action_command, shell=True, capture_output=True, text=True, timeout=60)
            return {
                "ok": p.returncode == 0,
                "log": [f"command exit={p.returncode}", (p.stdout or "")[-300:], (p.stderr or "")[-300:]],
                "duration_s": round(time.time() - t0, 2),
            }

        return {"ok": False, "log": [f"unknown ACTION_MODE: {mode}"], "duration_s": 0.0}
    except Exception as e:
        return {"ok": False, "log": [f"action failed: {e}"], "duration_s": round(time.time() - t0, 2)}
