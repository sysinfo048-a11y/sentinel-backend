"""HTTP client for the victim service. Every number here is real."""
import httpx

from config import settings

TIMEOUT = httpx.Timeout(30.0)


async def metrics() -> dict:
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.get(f"{settings.victim_url}/metrics")
        r.raise_for_status()
        return r.json()


async def health() -> dict:
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.get(f"{settings.victim_url}/health")
        r.raise_for_status()
        return r.json()


async def logs() -> dict:
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.get(f"{settings.victim_url}/logs")
        r.raise_for_status()
        return r.json()


async def admin_reset() -> dict:
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post(
            f"{settings.victim_url}/admin/reset",
            headers={"X-Admin-Token": settings.victim_admin_token},
        )
        r.raise_for_status()
        return r.json()


async def admin_leak() -> dict:
    """Demo control: start the fault. The backend proxies it so the browser
    never talks to the victim origin directly (one origin, one CORS surface)."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post(
            f"{settings.victim_url}/admin/leak",
            headers={"X-Admin-Token": settings.victim_admin_token},
        )
        r.raise_for_status()
        return r.json()


async def probe() -> dict:
    """One real user request. The verifier uses this so the 'after' latency is a
    measured request, not a stale rolling average left over from the fault."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.get(f"{settings.victim_url}/api/products")
        r.raise_for_status()
        data = r.json()
        return {"ok": r.status_code == 200, "latency_ms": float(data.get("served_in_ms") or 0.0)}
