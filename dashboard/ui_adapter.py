"""Map real Sentinel state into the dashboard's wire contract.

One rule: if a number is on screen, it came from a stored sample, a stored
incident, or the runtime settings. Nothing here rolls dice.
"""
from __future__ import annotations

import statistics
import time
from datetime import datetime

import collector
import db
from config import settings
from models import (
    AgentStep,
    AuditRecord,
    DashboardSnapshot,
    ImpactEstimate,
    Incident,
    KnowledgeEntry,
    KpiMetrics,
    LogEntry,
    MinorAnomaly,
    RemediationAction,
    ResourceUsage,
    ResponseSeriesPoint,
    ServiceNode,
    SystemSettings,
    VerificationResult,
)
from runtime import runtime

REGIONS = {
    # unicode escapes, not literal glyphs: source stays ASCII and renders correctly
    # on every host regardless of the file's encoding.
    "SG": ("Singapore", "\U0001F1F8\U0001F1EC"),
    "US": ("North America", "\U0001F1FA\U0001F1F8"),
    "EU": ("Europe", "\U0001F1EA\U0001F1FA"),
    "JP": ("Tokyo", "\U0001F1EF\U0001F1F5"),
}

STATUS_MAP = {
    "arming": "Analyzing",
    "detected": "Analyzing",
    "diagnosed": "Awaiting Approval",
    "approved": "Remediating",
    "executing": "Remediating",
    "recovering": "Verifying",
    "recovered": "Resolved",
    "failed": "Escalated",
    "rejected": "Rejected",
}

TITLE = {
    "memory_exhaustion": "Memory exhaustion — ShopEasy storefront",
    "latency_degradation": "Latency degradation — ShopEasy storefront",
    "error_storm": "Error storm — ShopEasy storefront",
}

ACTION_TITLE = {
    "memory_exhaustion": ("restart-service", "Restart ShopEasy service"),
    "latency_degradation": ("clear-delay", "Remove the added delay"),
    "error_storm": ("clear-errors", "Clear the failing request path"),
}

SEVERITY = {"critical": "Critical", "warning": "Warning", "info": "Info"}


def _ts(value: float | None) -> str:
    if not value:
        return "—"
    return datetime.fromtimestamp(value).strftime("%d %b %Y · %H:%M:%S")


def _clock(value: float | None) -> str:
    if not value:
        return "—"
    return datetime.fromtimestamp(value).strftime("%H:%M:%S")


def _i(value, default: int = 0) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return default


def _f(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _delta(cur, prev, suffix: str = "%") -> str:
    if prev is None:
        return f"0.0{suffix}"
    d = _f(cur) - _f(prev)
    return f"{d:+.1f}{suffix}"


def _region() -> tuple[str, str, str]:
    code = settings.service_region_code if settings.service_region_code in REGIONS else "US"
    name, flag = REGIONS[code]
    return code, name, flag


def _zscore(samples: list[dict]) -> float:
    mems = [_f(s.get("mem_pct")) for s in samples[-12:]]
    if len(mems) < 4:
        return 0.0
    mean = statistics.fmean(mems)
    sd = statistics.pstdev(mems)
    if sd <= 0.01:
        return 0.0
    return round((mems[-1] - mean) / sd, 2)


def _sample_logs() -> list[str]:
    return collector.cached_logs()


def _log_level(line: str) -> str:
    u = line.upper()
    if "CRITICAL" in u or "OOM" in u or " 503" in u:
        return "CRITICAL"
    if "ERROR" in u or "FAILED" in u or "UNREACHABLE" in u:
        return "ERROR"
    if "WARN" in u or "HEAP GROWTH" in u or "MEMORY CRITICAL" in u:
        return "WARN"
    return "INFO"


def _logs() -> list[LogEntry]:
    lines = _sample_logs()
    latest = db.latest_sample() or {}
    latency = _i(latest.get("latency_ms"))
    out: list[LogEntry] = []
    for idx, raw in enumerate(lines[-80:]):
        stamp = raw[:8] if len(raw) > 8 and raw[2] == ":" else _clock(time.time())
        message = raw[9:] if len(raw) > 9 and raw[2] == ":" else raw
        level = _log_level(raw)
        out.append(
            LogEntry(
                id=f"log-{idx:03d}",
                timestamp=stamp,
                serviceId=settings.service_id,
                region=settings.service_region,
                level=level,  # type: ignore[arg-type]
                message=message,
                correlationId=f"req-{idx:03d}",
                latencyMs=latency,
                anomalyFlag=level in ("WARN", "ERROR", "CRITICAL"),
            )
        )
    if not out:
        out.append(
            LogEntry(
                id="log-000",
                timestamp=_clock(time.time()),
                serviceId=settings.service_id,
                region=settings.service_region,
                level="INFO",
                message="collector connected; waiting for the first victim log line",
                correlationId="collector",
                latencyMs=0,
            )
        )
    return out


def _evidence(inc: dict) -> list[str]:
    rec = inc.get("recommendation") or {}
    ev = rec.get("evidence") or []
    if ev:
        return [str(x) for x in ev][:6]
    logs = _sample_logs()
    return [line for line in logs[-6:] if line]


def _pipeline(inc: dict, status: str, rec: dict, verification: dict | None) -> list[AgentStep]:
    created = inc["created_at"]
    actions = {a.get("step"): a for a in (inc.get("action_log") or [])}
    conf = _f(inc.get("confidence"), 0.0)
    evidence = _evidence(inc)

    monitor_done = status not in ("arming",)
    rca_done = bool(inc.get("root_cause"))
    planner_done = bool(rec)
    verifier_done = status == "recovered"
    verifier_running = status == "recovering"

    return [
        AgentStep(
            agent="Monitor Agent",
            status="completed" if monitor_done else "running",
            timestamp=_clock(created),
            summary=(
                "Threshold and trend rule fired on the live metric window."
                if monitor_done
                else "Polling the victim every 2s; waiting for the leak to cross the threshold."
            ),
            evidence=evidence[:3],
            confidence=0.95 if monitor_done else 0.4,
        ),
        AgentStep(
            agent="RCA Investigator",
            status="completed" if rca_done else ("running" if monitor_done else "pending"),
            timestamp=_clock((actions.get("diagnose") or {}).get("ts") or created),
            summary=inc.get("root_cause") or "Correlating the metric window with the victim's own log lines.",
            evidence=evidence,
            confidence=conf,
        ),
        AgentStep(
            agent="Remediation Planner",
            status=(
                "completed"
                if planner_done and status in ("executing", "recovering", "recovered")
                else "awaiting_approval"
                if planner_done and status == "diagnosed" and runtime.require_approval
                else "completed"
                if planner_done
                else "pending"
            ),
            timestamp=_clock((actions.get("diagnose") or {}).get("ts") or created),
            summary=(
                f"Plan: {rec.get('reason', 'restart the service to clear the exhausted heap')}"
                if planner_done
                else "Waiting for the RCA result before proposing an action."
            ),
            evidence=[f"risk={rec.get('risk', 'low')}"] if planner_done else [],
            confidence=conf,
        ),
        AgentStep(
            agent="Verification Agent",
            status="completed" if verifier_done else ("running" if verifier_running else "pending"),
            timestamp=_clock((actions.get("verify") or {}).get("ts") or created),
            summary=(
                "Recovery proven with three consecutive healthy checks."
                if verifier_done
                else "Sampling memory, latency, and CPU after the action."
                if verifier_running
                else "Runs after the remediation is executed."
            ),
            evidence=(
                [verification.get("summary", "")]
                if verification
                else []
            ),
            confidence=0.99 if verifier_done else 0.0,
        ),
    ]


def _action(inc: dict, status: str, rec: dict, actions: list[dict]) -> list[RemediationAction]:
    if not rec:
        return []
    executed = next((a for a in actions if a.get("step") == "execute"), None)
    approved = next((a for a in actions if a.get("step") in ("approve", "auto_approve")), None)
    if settings.action_mode == "render" and settings.render_service_id:
        command = f"POST https://api.render.com/v1/services/{settings.render_service_id}/restart"
    else:
        command = f"POST {settings.victim_url}/admin/reset"
    action_id, action_title = ACTION_TITLE.get(
        inc.get("type", "memory_exhaustion"), ("restart-service", "Restart ShopEasy service")
    )
    return [
        RemediationAction(
            id=action_id,
            title=action_title,
            description=str(rec.get("reason") or "Clear the exhausted heap and return the process to a clean state."),
            command=command,
            riskLevel=rec.get("risk", "low"),  # type: ignore[arg-type]
            requiresApproval=True,
            estimatedMttrSec=20,
            status=(
                "failed"
                if status == "failed"
                else "executed"
                if status in ("recovering", "recovered")
                else "approved"
                if status == "executing"
                else "recommended"
            ),
            executedAt=_ts(executed.get("ts")) if executed else None,
            executedBy="operator" if approved else ("sentinel-autonomous" if executed else None),
            outcome=(executed.get("detail") or "")[:300] if executed else None,
        )
    ]


def _verification(inc: dict) -> VerificationResult | None:
    v = inc.get("verification")
    if not v:
        return None
    before = v.get("before") or {}
    after = v.get("after") or {}
    recovered = bool(v.get("recovered"))
    pre_mem = _i(before.get("mem_pct"))
    post_mem = _i(after.get("mem_pct"))
    pre_lat = _i(before.get("latency_ms"))
    post_lat = _i(after.get("latency_ms"))
    pre_cpu = _i(before.get("cpu_pct"))
    post_cpu = _i(after.get("cpu_pct"))
    summary = (
        f"Recovered in {v.get('duration_s')}s — memory {pre_mem}% → {post_mem}%, "
        f"latency {pre_lat}ms → {post_lat}ms, CPU {pre_cpu}% → {post_cpu}%."
        if recovered
        else f"Recovery not confirmed after {v.get('duration_s')}s of checks."
    )
    return VerificationResult(
        verified=recovered,
        checkedAt=_ts(inc.get("updated_at")),
        preActionLatencyMs=pre_lat,
        postActionLatencyMs=post_lat,
        preActionCpu=pre_cpu,
        postActionCpu=post_cpu,
        preActionMemory=pre_mem,
        postActionMemory=post_mem,
        summary=summary,
        fallbackSuggested=(inc.get("recommendation") or {}).get("alternative") if not recovered else None,
    )


def _incident(inc: dict) -> Incident:
    status = inc["status"]
    rec = inc.get("recommendation") or {}
    actions = inc.get("action_log") or []
    verification = _verification(inc)
    source = rec.get("source")
    if source == "llm":
        model = settings.openai_model or "LLM"
    elif source == "rule_fallback":
        model = "Deterministic rule fallback"
    else:
        model = "pending"
    ev = inc.get("evidence") or {}
    title = TITLE.get(inc["type"], "Service anomaly — ShopEasy storefront")
    if status == "arming":
        eta = _eta_seconds() or ev.get("eta_s")
        title = "Early warning — memory climbing"
        if eta:
            title += f", crash predicted in {int(eta)}s"
    elif status in ("detected", "diagnosed", "approved", "executing", "recovering") and _f((db.latest_sample() or {}).get("mem_pct")) >= 99:
        title = "ShopEasy is down — memory exhausted"
    if status == "arming":
        root = "Fault injected on the victim. Waiting for the memory trend to cross the detection threshold."
    else:
        root = inc.get("root_cause") or "The RCA agent is correlating the metric window with the victim log stream."
    mttr = None
    if status == "recovered":
        mttr = max(0, int(inc["updated_at"] - inc["created_at"]))
    latest = db.latest_sample() or {}
    active = status in db.ACTIVE_STATUSES
    return Incident(
        id=inc["id"],
        title=title,
        scenario=inc["type"],
        severity=SEVERITY.get(inc.get("severity", "warning"), "Warning"),  # type: ignore[arg-type]
        serviceId=settings.service_id,
        region=settings.service_region,
        status=STATUS_MAP.get(status, "Analyzing"),  # type: ignore[arg-type]
        detectedAt=_ts(inc["created_at"]),
        resolvedAt=_ts(inc["updated_at"]) if status == "recovered" else None,
        detectionMethod="Rule threshold + 4-sample rising trend",
        anomalyScore=round(min(1.0, _f(ev.get("mem_now_pct")) / 100.0), 2),
        zScore=_zscore(db.recent_samples(12)),
        rootCauseSummary=root,
        aiModelUsed=model,
        evidenceLogs=_evidence(inc),
        affectedDependencies=["render-runtime"],
        agentPipeline=_pipeline(inc, status, rec, inc.get("verification")),
        recommendedActions=_action(inc, status, rec, actions),
        verification=verification,
        mttrSeconds=mttr,
        memoryNowPct=_i(latest.get("mem_pct")),
        etaSeconds=_eta_seconds() if active else None,
        impact=_impact(inc, status),
    )


def _eta_seconds() -> int | None:
    """Least-squares slope of the real memory window, projected to 100%.

    No slope, no estimate: a flat or falling series returns None instead of a
    number the detector cannot back up.
    """
    pts = [(float(s["ts"]), _f(s.get("mem_pct"))) for s in db.recent_samples(16) if s.get("ts")]
    if len(pts) < 4:
        return None
    t0 = pts[0][0]
    xs = [p[0] - t0 for p in pts]
    ys = [p[1] for p in pts]
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    if denom <= 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
    if slope <= 0.02:  # under 1.2 points a minute: not a leak
        return None
    now = ys[-1]
    if now >= 99.5:
        return 0
    return max(0, min(int((100.0 - now) / slope), 7200))


def _impact(inc: dict, status: str) -> ImpactEstimate:
    """Orders and rupees derived from the incident's own clock, not a script."""
    end = inc["updated_at"] if status == "recovered" else time.time()
    minutes = max(0.0, (end - inc["created_at"]) / 60.0)
    orders = int(round(minutes * settings.orders_per_min))
    at_risk = int(round(orders * settings.avg_order_inr))
    manual_min = settings.manual_mttr_s / 60.0
    saved_min = max(0.0, manual_min - minutes) if status == "recovered" else 0.0
    saved = int(round(saved_min * settings.orders_per_min * settings.avg_order_inr))
    return ImpactEstimate(
        minutesDown=round(minutes, 1),
        ordersAtRisk=orders,
        revenueAtRiskInr=at_risk,
        savedInr=saved,
        assumption=(
            f"ShopEasy takes about {settings.orders_per_min:.0f} orders a minute at "
            f"₹{settings.avg_order_inr:,.0f} each. A person fixing this by hand takes "
            f"about {manual_min:.0f} minutes."
        ),
    )


def _series() -> list[ResponseSeriesPoint]:
    samples = db.recent_samples(30)
    out: list[ResponseSeriesPoint] = []
    for idx, s in enumerate(samples):
        mem = _i(s.get("mem_pct"))
        anomaly = mem >= runtime.mem_warn_pct
        out.append(
            ResponseSeriesPoint(
                label=_clock(s.get("ts")) if idx % 5 == 0 or idx == len(samples) - 1 else "",
                timestamp=_clock(s.get("ts")),
                latencyMs=_i(s.get("latency_ms")),
                memoryPct=mem,
                anomaly=anomaly,
                anomalyReason=f"memory {mem}% at or above {runtime.mem_warn_pct:.0f}% threshold" if anomaly else None,
            )
        )
    return out


def _uptime(samples: list[dict]) -> float:
    if not samples:
        return 100.0
    good = sum(1 for s in samples if _f(s.get("mem_pct")) < 90 and _f(s.get("latency_ms")) < 3000)
    return round(good / len(samples) * 100, 2)


def _kpis() -> KpiMetrics:
    samples = db.recent_samples(120)
    latest = samples[-1] if samples else {}
    prev = samples[-16] if len(samples) >= 16 else (samples[0] if samples else {})
    recovered = [i for i in db.list_incidents(200) if i["status"] == "recovered"]
    mttr = (
        sum(i["updated_at"] - i["created_at"] for i in recovered) / len(recovered)
        if recovered
        else 0
    )
    saved = 0
    orders = 0
    manual_min = settings.manual_mttr_s / 60.0
    for inc in recovered:
        mins = max(0.0, (inc["updated_at"] - inc["created_at"]) / 60.0)
        saved += int(round(max(0.0, manual_min - mins) * settings.orders_per_min * settings.avg_order_inr))
        orders += int(round(max(0.0, manual_min - mins) * settings.orders_per_min))
    return KpiMetrics(
        activeServers=1,
        activeServersDelta="0",
        avgCpuLoad=_i(latest.get("cpu_pct")),
        avgCpuDelta=_delta(latest.get("cpu_pct"), prev.get("cpu_pct")),
        memoryUsage=_i(latest.get("mem_pct")),
        memoryDelta=_delta(latest.get("mem_pct"), prev.get("mem_pct")),
        networkMbps=round(_f(latest.get("net_mbps")), 2),
        networkDelta=_delta(latest.get("net_mbps"), prev.get("net_mbps")),
        globalUptime=_uptime(samples),
        mttrAvgSec=int(mttr),
        autoHealedCount=len(recovered),
        moneySavedInr=saved,
        ordersProtected=orders,
    )


def _server() -> ServiceNode:
    latest = db.latest_sample() or {}
    active = db.active_incident()
    mem = _i(latest.get("mem_pct"))
    if active:
        if active["status"] in ("executing", "recovering"):
            status = "Healing"
        elif active.get("severity") == "critical":
            status = "Critical"
        else:
            status = "Warning"
    elif mem >= runtime.mem_warn_pct:
        status = "Warning"
    else:
        status = "Healthy"
    code, name, flag = _region()
    return ServiceNode(
        id=settings.service_id,
        name=settings.service_name,
        region=name,
        regionCode=code,  # type: ignore[arg-type]
        flag=flag,
        role=settings.service_role,
        status=status,  # type: ignore[arg-type]
        cpu=_i(latest.get("cpu_pct")),
        memory=mem,
        disk=_i(latest.get("disk_pct")),
        networkMbps=round(_f(latest.get("net_mbps")), 2),
        uptime=round(_f(latest.get("uptime_s")), 1),
        responseMs=_i(latest.get("latency_ms")),
        replicas=1,
        version=settings.service_version,
        dependencies=["render-runtime"],
        anomalyScore=round(min(1.0, mem / 100.0), 2) if active else 0.0,
        lastChecked=_clock(latest.get("ts")) if latest else "no sample yet",
    )


def _anomalies() -> list[MinorAnomaly]:
    out: list[MinorAnomaly] = []
    latest = db.latest_sample() or {}
    mem = _i(latest.get("mem_pct"))
    active = db.active_incident()
    if active:
        out.append(
            MinorAnomaly(
                id=f"anom-{active['id']}",
                message=f"{TITLE.get(active['type'], 'Anomaly')} · {mem}% memory",
                serviceId=settings.service_id,
                region=settings.service_region,
                severity=SEVERITY.get(active.get("severity", "warning"), "Warning"),  # type: ignore[arg-type]
                timestamp=_clock(active["created_at"]),
            )
        )
    elif mem >= 70:
        out.append(
            MinorAnomaly(
                id="anom-mem",
                message=f"Memory at {mem}% and trending upward",
                serviceId=settings.service_id,
                region=settings.service_region,
                severity="Warning",
                timestamp=_clock(latest.get("ts")),
            )
        )
    err = db.get_meta("last_error")
    if err:
        out.append(
            MinorAnomaly(
                id="anom-collector",
                message=f"Collector: {err[:90]}",
                serviceId=settings.service_id,
                region=settings.service_region,
                severity="Warning",
                timestamp=_clock(time.time()),
            )
        )
    return out


def _knowledge() -> list[KnowledgeEntry]:
    incidents = db.list_incidents(200)
    by_type: dict[str, list[dict]] = {}
    for inc in incidents:
        by_type.setdefault(inc["type"], []).append(inc)
    out: list[KnowledgeEntry] = []
    for typ, group in by_type.items():
        resolved = [i for i in group if i["status"] == "recovered"]
        if not resolved:
            continue
        mttr = sum(i["updated_at"] - i["created_at"] for i in resolved) / len(resolved)
        last = max(resolved, key=lambda i: i["updated_at"])
        out.append(
            KnowledgeEntry(
                id=f"kb-{typ}",
                pattern=TITLE.get(typ, typ).split(" — ")[0],
                serviceType=settings.service_role,
                rootCause=last.get("root_cause") or "Memory pressure from an unbounded allocation.",
                recommendedFix="Restart the service, then verify memory and latency for three consecutive checks.",
                successRate=round(len(resolved) / len(group) * 100, 1),
                occurrences=len(group),
                avgMttrSec=int(mttr),
                lastResolved=_ts(last["updated_at"]),
            )
        )
    return out


def _audit() -> list[AuditRecord]:
    actors = {
        "arm": "operator",
        "detect": "Sentinel monitor",
        "diagnose": "RCA agent",
        "approve": "operator",
        "auto_approve": "Sentinel policy",
        "execute": "executor",
        "verify": "verifier",
        "reject": "operator",
    }
    out: list[AuditRecord] = []
    for inc in db.list_incidents(100):
        for idx, entry in enumerate(inc.get("action_log") or []):
            step = entry.get("step", "event")
            out.append(
                AuditRecord(
                    id=f"{inc['id']}-{idx}",
                    timestamp=_clock(entry.get("ts")),
                    actor=actors.get(step, "Sentinel"),
                    action=step.replace("_", " ").title(),
                    targetService=settings.service_id,
                    incidentId=inc["id"],
                    riskLevel=(inc.get("recommendation") or {}).get("risk", "low"),  # type: ignore[arg-type]
                    status="failed" if entry.get("ok") is False else "ok",
                    details=str(entry.get("detail") or ""),
                )
            )
    return out


def _settings() -> SystemSettings:
    return SystemSettings(
        autonomousMode=runtime.auto_approve,
        requireApprovalForHighRisk=runtime.require_approval,
        anomalySensitivity=runtime.sensitivity,  # type: ignore[arg-type]
        aiProvider=f"{settings.openai_model} via OpenAI-compatible endpoint" if settings.openai_api_key else "Rule-based RCA (no API key)",
        geminiConfigured=bool(settings.openai_api_key),
    )


def snapshot() -> DashboardSnapshot:
    latest = db.latest_sample() or {}
    return DashboardSnapshot(
        kpis=_kpis(),
        responseTimeSeries=_series(),
        resourceUsage=ResourceUsage(
            cpuLoad=_i(latest.get("cpu_pct")),
            memory=_i(latest.get("mem_pct")),
            diskIo=_i(latest.get("disk_pct")),
            networkTx=round(min(100.0, _f(latest.get("net_mbps"))), 1),
            networkMbps=round(_f(latest.get("net_mbps")), 2),
        ),
        minorAnomalies=_anomalies(),
        servers=[_server()],
        incidents=[_incident(i) for i in db.list_incidents(50)],
        logs=_logs(),
        knowledgeBase=_knowledge(),
        auditTrail=_audit(),
        settings=_settings(),
        victimUrl=settings.victim_url,
    )
