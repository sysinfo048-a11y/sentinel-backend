"""Ask Sentinel about one incident, grounded in that incident's own records.

The model is never handed the whole dashboard — only the stored evidence for
the incident being asked about, so an answer that names a number is naming a
number this deployment actually measured. Without a key the deterministic
answer still quotes the same numbers, so the box never goes dead.
"""
from __future__ import annotations

import asyncio
import json

from config import settings

SYSTEM = (
    "You are Sentinel, an on-call engineer explaining one incident to a shop owner "
    "who is not technical. Answer ONLY from the evidence provided. Use short, plain "
    "sentences. Name real numbers from the evidence when they help. Never invent a "
    "metric, a timestamp, or a cause that is not in the evidence. If the evidence "
    "does not contain the answer, say plainly that Sentinel did not record that. "
    "Reply in under 90 words, no markdown, no bullet points."
)


def context(inc: dict) -> dict:
    ev = inc.get("evidence") or {}
    rec = inc.get("recommendation") or {}
    ver = inc.get("verification") or {}
    log = inc.get("action_log") or []
    return {
        "incident_id": inc.get("id"),
        "type": inc.get("type"),
        "status": inc.get("status"),
        "detected_at": inc.get("created_at"),
        "closed_at": inc.get("updated_at"),
        "detection_evidence": ev,
        "root_cause": inc.get("root_cause"),
        "confidence": inc.get("confidence"),
        "recommended_action": rec.get("action"),
        "why_it_works": rec.get("reason"),
        "risk": rec.get("risk"),
        "verification": ver,
        "steps_taken": [
            {"step": e.get("step"), "ok": e.get("ok"), "detail": str(e.get("detail") or "")[:300]}
            for e in log
        ],
    }


def ask(inc: dict, question: str) -> dict:
    ctx = context(inc)
    if settings.openai_api_key:
        try:
            return _call(ctx, question)
        except Exception as e:
            out = _fallback(ctx, question)
            out["ai_error"] = str(e)[:200]
            return out
    return _fallback(ctx, question)


def _call(ctx: dict, question: str) -> dict:
    from openai import OpenAI

    kwargs = {"api_key": settings.openai_api_key}
    if settings.openai_base_url:
        kwargs["base_url"] = settings.openai_base_url
    client = OpenAI(**kwargs)
    resp = client.chat.completions.create(
        model=settings.openai_model,
        temperature=0.2,
        messages=[
            {"role": "system", "content": SYSTEM},
            {
                "role": "user",
                "content": "INCIDENT EVIDENCE:\n"
                + json.dumps(ctx, indent=2, default=str)
                + "\n\nQUESTION: "
                + question,
            },
        ],
    )
    text = (resp.choices[0].message.content or "").strip()
    return {
        "answer": text or "Sentinel did not record an answer for that.",
        "model": settings.openai_model,
        "source": "llm",
        "citations": _citations(ctx),
    }


def _citations(ctx: dict) -> list[str]:
    ev = ctx.get("detection_evidence") or {}
    out: list[str] = []
    if ev.get("mem_start_pct") is not None and ev.get("mem_now_pct") is not None:
        out.append(f"memory {ev.get('mem_start_pct')}% -> {ev.get('mem_now_pct')}%")
    if ev.get("mem_trend_pct_per_min") is not None:
        out.append(f"trend {ev.get('mem_trend_pct_per_min')}%/min")
    if ev.get("latency_ms_now") is not None:
        out.append(f"latency {ev.get('latency_ms_now')}ms")
    if ev.get("requests_delta") is not None:
        out.append(f"requests {int(ev.get('requests_delta')):+d}")
    return out[:4]


def _fallback(ctx: dict, question: str) -> dict:
    """Answer the question people actually type, from stored numbers only."""
    ev = ctx.get("detection_evidence") or {}
    ver = ctx.get("verification") or {}
    q = question.lower()
    mem_now = ev.get("mem_now_pct")
    trend = ev.get("mem_trend_pct_per_min")
    req = ev.get("requests_delta")
    root = ctx.get("root_cause") or ""

    if any(w in q for w in ("why", "cause", "reason", "happen", "what went")):
        answer = root or "Sentinel recorded memory pressure but no written cause."
        if trend is not None and req is not None:
            answer += (
                f" Memory moved {trend}% a minute while the request count moved "
                f"{int(req):+d}, so traffic was not driving it."
            )
    elif any(w in q for w in ("fix", "repair", "restart", "what did you do", "action")):
        action = ctx.get("recommended_action") or "restart_service"
        did = (
            "restarted the ShopEasy service"
            if action == "restart_service"
            else "cleared the injected fault on the ShopEasy service"
        )
        why = ctx.get("why_it_works") or (
            "A restart clears the leaked memory."
            if action == "restart_service"
            else "Clearing the fault removes the added delay or the failing request path."
        )
        answer = f"Sentinel {did} ({action}). {why}"
    elif any(w in q for w in ("safe", "risk", "danger", "break")):
        answer = (
            f"The recommended action was rated {ctx.get('risk') or 'low'} risk. "
            "It changes one service, and Sentinel checks health, memory, errors and page "
            "speed afterwards before closing the incident."
        )
    elif any(w in q for w in ("how long", "time", "mttr", "minutes", "seconds")):
        start, end = ctx.get("detected_at"), ctx.get("closed_at")
        if start and end:
            answer = f"This incident stayed open for about {int(end - start)} seconds, start to verified fix."
        else:
            answer = "This incident has not closed yet, so Sentinel has no final duration."
    elif any(w in q for w in ("before", "after", "proof", "better", "result", "work")):
        if ver:
            answer = (
                f"Before the fix memory was {ver.get('before', {}).get('mem_pct')}% and page speed "
                f"{ver.get('before', {}).get('latency_ms')}ms. After it, memory was "
                f"{ver.get('after', {}).get('mem_pct')}% and page speed "
                f"{ver.get('after', {}).get('latency_ms')}ms. Recovery was "
                f"{'confirmed' if ver.get('recovered') else 'not confirmed'}."
            )
        else:
            answer = "There is no verified before-and-after yet. Sentinel only writes that block after the fix."
    else:
        answer = (
            f"Sentinel recorded this as a {ctx.get('type')} incident with status "
            f"{ctx.get('status')}. "
            + (f"Memory was at {mem_now}% when it was detected. " if mem_now is not None else "")
            + "I only answer from this incident's stored evidence."
        )
    return {
        "answer": answer,
        "model": "Deterministic rule fallback",
        "source": "rule_fallback",
        "citations": _citations(ctx),
    }


async def ask_async(inc: dict, question: str) -> dict:
    return await asyncio.to_thread(ask, inc, question)
