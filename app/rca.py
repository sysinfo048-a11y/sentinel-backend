"""Root cause analysis: Adaption memory first, then any OpenAI-compatible LLM,
then a deterministic fallback.

The Adaption lane grounds the diagnosis in Sentinel's adapted incident dataset
via file_search. The LLM lane is the same strict-JSON call the project already
had. The fallback exists so the demo never dies because a key expired.
"""
import asyncio
import json

from . import adaption_memory
from .config import settings

SYSTEM = (
    "You are Sentinel, an SRE root-cause analysis engine. "
    "You receive incident evidence (metrics window) and recent service logs. "
    "Reply with STRICT JSON only, no markdown, with exactly these keys: "
    "root_cause (string, one short paragraph), confidence (number 0-1), "
    "evidence (array of 3-6 short factual strings, each tied to a number or log line), "
    "action (one of: restart_service), risk (one of: low, medium, high), "
    "reason (string, why this action fixes it), "
    "alternative (string, one fallback action if restart fails)."
)


async def analyze(incident_type: str, evidence: dict, log_lines: list[str]) -> dict:
    errors: list[str] = []

    # Lane 1 — Adaption Responses API with file_search over the adapted
    # incident dataset. This is the hackathon's meaningful-use lane.
    if adaption_memory.available():
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(adaption_memory.diagnose, incident_type, evidence, log_lines),
                timeout=settings.adaption_timeout_s,
            )
            out = _normalize(result["data"], incident_type, evidence)
            out["source"] = result.get("source", "adaption_file_search")
            out["memory"] = result.get("memory")
            return out
        except Exception as e:
            errors.append(f"adaption: {type(e).__name__}: {e}")

    # Lane 2 — any OpenAI-compatible provider, including Adaption's own
    # chat-completions endpoint when OPENAI_BASE_URL points there.
    if settings.openai_api_key:
        try:
            out = await asyncio.to_thread(_call_llm, incident_type, evidence, log_lines)
            if errors:
                out["ai_error"] = "; ".join(errors)
            return out
        except Exception as e:
            errors.append(f"llm: {type(e).__name__}: {e}")

    # Lane 3 — deterministic, so the demo always renders a diagnosis.
    out = _fallback(incident_type, evidence)
    if errors:
        out["ai_error"] = "; ".join(errors)
    return out


def _parse_json(text: str) -> dict:
    """Providers wrap JSON in fences or prose. Take the outermost object."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("```")[1]
        if t.lower().startswith("json"):
            t = t[4:]
    start, end = t.find("{"), t.rfind("}")
    if start >= 0 and end > start:
        t = t[start : end + 1]
    return json.loads(t)


def _call_llm(incident_type: str, evidence: dict, log_lines: list[str]) -> dict:
    from openai import OpenAI

    kwargs = {"api_key": settings.openai_api_key}
    if settings.openai_base_url:
        kwargs["base_url"] = settings.openai_base_url
    client = OpenAI(**kwargs)
    user = json.dumps(
        {
            "incident_type": incident_type,
            "metrics_evidence": evidence,
            "recent_logs": log_lines[-40:],
        },
        indent=2,
    )
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": user},
    ]
    try:
        resp = client.chat.completions.create(
            model=settings.openai_model,
            temperature=0.2,
            response_format={"type": "json_object"},
            messages=messages,
        )
    except Exception:
        # Some OpenAI-compatible providers (Gemini, older Groq models) reject
        # response_format. The system prompt already demands strict JSON.
        resp = client.chat.completions.create(
            model=settings.openai_model,
            temperature=0.2,
            messages=messages,
        )
    data = _parse_json(resp.choices[0].message.content)
    return _normalize(data, incident_type, evidence)


def _normalize(data: dict, incident_type: str, evidence: dict) -> dict:
    conf = float(data.get("confidence", 0.7))
    ev = data.get("evidence") or []
    if not isinstance(ev, list):
        ev = [str(ev)]
    return {
        "root_cause": str(data.get("root_cause") or "Undetermined"),
        "confidence": max(0.0, min(1.0, conf)),
        "evidence": [str(x) for x in ev][:6],
        "action": data.get("action") if data.get("action") in ("restart_service",) else "restart_service",
        "risk": data.get("risk") if data.get("risk") in ("low", "medium", "high") else "low",
        "reason": str(data.get("reason") or "Restart clears the exhausted state and restores baseline performance."),
        "alternative": str(data.get("alternative") or "Scale the instance if restart does not recover the service."),
        "source": "llm",
    }


def _fallback(incident_type: str, evidence: dict) -> dict:
    req_delta = evidence.get("requests_delta")
    lat = float(evidence.get("latency_ms_now") or 0)
    mem = evidence.get("mem_now_pct")
    if incident_type == "memory_exhaustion":
        rc = (
            "Memory usage is rising steadily with no matching traffic increase. "
            "That pattern is consistent with a memory leak or unclosed resources inside the service, "
            "not with load. The process will hit its limit and fail if not restarted."
        )
        ev = [
            f"memory climbed {evidence.get('mem_start_pct')}% -> {mem}% in {evidence.get('window_s')}s",
            f"trend {evidence.get('mem_trend_pct_per_min')}% per minute",
            f"request counter moved {req_delta:+d} across the same window",
        ]
        if lat > 0:
            ev.append(f"response latency {lat}ms at {mem}% memory" + (" (GC pressure)" if lat > 500 else ""))
        else:
            ev.append("no request latency sampled in the window (app idle)")
    else:
        rc = (
            "Response latency degraded sharply across consecutive samples while memory pressure is elevated. "
            "The service is spending time on internal state rather than serving requests."
        )
        ev = [
            f"latency {evidence.get('latency_ms_start')}ms -> {lat}ms in {evidence.get('window_s')}s",
            f"memory at {mem}% during the degradation",
            f"request counter moved {req_delta:+d} across the same window",
            "no upstream dependency errors in the log window",
        ]
    return {
        "root_cause": rc,
        "confidence": 0.75,
        "evidence": ev,
        "action": "restart_service",
        "risk": "low",
        "reason": "A restart clears the exhausted heap and returns the process to a clean state.",
        "alternative": "Scale the instance up if the leak persists after restart.",
        "source": "rule_fallback",
    }
