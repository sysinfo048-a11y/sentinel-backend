"""Root cause analysis: LLM when a key is present, deterministic fallback when not.

The LLM is constrained to strict JSON so the dashboard never parses prose.
The fallback exists so the demo never dies because a key expired.
"""
import asyncio
import json

from config import settings

SYSTEM = (
    "You are Sentinel, an SRE root-cause analysis engine. "
    "You receive incident evidence (metrics window) and recent service logs. "
    "Reply with STRICT JSON only, no markdown, with exactly these keys: "
    "root_cause (string, one short paragraph), confidence (number 0-1), "
    "evidence (array of 3-6 short factual strings, each tied to a number or log line), "
    "action (one of: restart_service, clear_fault), risk (one of: low, medium, high), "
    "reason (string, why this action fixes it), "
    "alternative (string, one fallback action if the first fails)."
)


async def analyze(incident_type: str, evidence: dict, log_lines: list[str]) -> dict:
    if settings.openai_api_key:
        try:
            return await asyncio.to_thread(_call_llm, incident_type, evidence, log_lines)
        except Exception as e:
            out = _fallback(incident_type, evidence)
            out["ai_error"] = str(e)
            return out
    return _fallback(incident_type, evidence)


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
        "action": data.get("action") if data.get("action") in ("restart_service", "clear_fault") else "restart_service",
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
        action = "restart_service"
        reason = "A restart clears the exhausted heap and returns the process to a clean state."
        alternative = "Scale the instance up if the leak persists after restart."
    elif incident_type == "error_storm":
        rc = (
            "A large share of customer requests is failing with server errors while the process is "
            "still up and answering. That points at a fault inside the request path, not at a dead "
            "host or a network problem. The failing share is measured, not estimated."
        )
        ev = [
            f"{evidence.get('errors_delta')} errors out of {evidence.get('requests_delta')} requests in {evidence.get('window_s')}s",
            f"error ratio {evidence.get('error_ratio_pct')}% (service reports {evidence.get('reported_rate_pct')}%)",
            f"memory at {mem}% and latency at {lat}ms, so the process itself is alive",
            "the service is still returning real 500 pages to customers",
        ]
        action = "clear_fault"
        reason = "Clearing the injected failure path stops the 500s and lets every request succeed again."
        alternative = "Roll back the last release if errors return after the fault is cleared."
    else:
        rc = (
            "Every response is being delayed by a fixed amount while memory and error rate stay flat. "
            "A constant added delay with healthy resources is a code or configuration fault in the "
            "request path, not saturation and not load."
        )
        ev = [
            f"latency {evidence.get('latency_ms_start')}ms -> {lat}ms in {evidence.get('window_s')}s",
            f"the service reports a fixed {evidence.get('injected_delay_ms')}ms delay on every request",
            f"memory at {mem}% and error count flat, so this is not resource pressure",
            f"request counter moved {req_delta:+d} across the same window",
        ]
        action = "clear_fault"
        reason = "Removing the injected delay returns response times to baseline without a restart."
        alternative = "Restart the service if the delay survives the fault clear."
    return {
        "root_cause": rc,
        "confidence": 0.75,
        "evidence": ev,
        "action": action,
        "risk": "low",
        "reason": reason,
        "alternative": alternative,
        "source": "rule_fallback",
    }


# --------------------------------------------------------------------------- #
# live explanation stream
# --------------------------------------------------------------------------- #
EXPLAIN_SYSTEM = (
    "You are Sentinel, explaining one incident out loud to a shop owner who is not "
    "technical. Use only the evidence given. Speak in plain, short sentences. Name "
    "the real numbers. Say what happened, why the fix works, and what was verified. "
    "Never invent a metric. Under 110 words. No markdown, no lists, no headings."
)


def _explain_prompt(inc: dict) -> list[dict]:
    import ask as ask_mod

    ctx = ask_mod.context(inc)
    return [
        {"role": "system", "content": EXPLAIN_SYSTEM},
        {
            "role": "user",
            "content": "INCIDENT EVIDENCE:\n" + json.dumps(ctx, indent=2, default=str)
            + "\n\nExplain this incident.",
        },
    ]


async def _stream_llm(inc: dict):
    import httpx

    base = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
    url = base + "/chat/completions"
    payload = {
        "model": settings.openai_model,
        "temperature": 0.3,
        "stream": True,
        "messages": _explain_prompt(inc),
    }
    headers = {"Authorization": f"Bearer {settings.openai_api_key}"}
    async with httpx.AsyncClient(timeout=60.0) as client:
        async with client.stream("POST", url, json=payload, headers=headers) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    obj = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or [{}]
                delta = choices[0].get("delta") or {}
                token = delta.get("content")
                if token:
                    yield token


def _explain_fallback(inc: dict) -> str:
    ev = inc.get("evidence") or {}
    ver = inc.get("verification") or {}
    before = ver.get("before") or {}
    after = ver.get("after") or {}
    parts = [str(inc.get("root_cause") or "Sentinel detected rising memory pressure on ShopEasy.")]
    if ev.get("mem_start_pct") is not None:
        parts.append(
            f"Memory climbed from {ev.get('mem_start_pct')}% to {ev.get('mem_now_pct')}% "
            f"at {ev.get('mem_trend_pct_per_min')}% a minute while requests moved "
            f"{int(ev.get('requests_delta') or 0):+d}, so the traffic was not the cause."
        )
    if inc.get("status") == "recovered" and ver:
        parts.append(
            f"The fix restarted the service. Memory fell from {before.get('mem_pct')}% to "
            f"{after.get('mem_pct')}% and page speed went from {before.get('latency_ms')}ms to "
            f"{after.get('latency_ms')}ms, checked three times before the incident closed."
        )
    else:
        parts.append("The fix has not been verified yet, so Sentinel is not claiming recovery.")
    return " ".join(parts)


async def stream_explain(inc: dict):
    """Yield real model tokens; fall back to the stored explanation if the call fails."""
    if settings.openai_api_key:
        produced = False
        try:
            async for token in _stream_llm(inc):
                produced = True
                yield token
            if produced:
                return
        except Exception:
            if produced:
                return
    text = _explain_fallback(inc)
    for word in text.split(" "):
        yield word + " "
        await asyncio.sleep(0.025)
