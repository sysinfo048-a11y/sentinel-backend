"""Response models for the Sentinel dashboard.

These mirror `frontend/src/types.ts` exactly. Every value is filled from real
telemetry, the real incident store, or the real runtime settings by
`ui_adapter.py`. No random numbers.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


NodeStatus = Literal["Healthy", "Warning", "Critical", "Healing"]
IncidentStatus = Literal[
    "Active",
    "Analyzing",
    "Awaiting Approval",
    "Remediating",
    "Verifying",
    "Resolved",
    "Rejected",
    "Escalated",
]
Severity = Literal["Critical", "Warning", "Info"]
RiskLevel = Literal["low", "medium", "high"]


class ServiceNode(BaseModel):
    id: str
    name: str
    region: str
    regionCode: Literal["SG", "US", "EU", "JP"]
    flag: str
    role: str
    status: NodeStatus
    cpu: int
    memory: int
    disk: int
    networkMbps: float
    uptime: float
    responseMs: int
    replicas: int = 1
    version: str = "v1.4.0"
    dependencies: list[str] = Field(default_factory=list)
    anomalyScore: float = 0.0
    lastChecked: str = "no sample yet"


class ResponseSeriesPoint(BaseModel):
    label: str
    timestamp: str
    latencyMs: int
    memoryPct: int
    anomaly: bool = False
    anomalyReason: Optional[str] = None


class LogEntry(BaseModel):
    id: str
    timestamp: str
    serviceId: str
    region: str
    level: Literal["INFO", "WARN", "ERROR", "CRITICAL"]
    message: str
    correlationId: str
    latencyMs: int
    anomalyFlag: bool = False


class AgentStep(BaseModel):
    agent: Literal["Monitor Agent", "RCA Investigator", "Remediation Planner", "Verification Agent"]
    status: Literal["completed", "running", "pending", "awaiting_approval"]
    timestamp: str
    summary: str
    evidence: list[str] = Field(default_factory=list)
    confidence: float = 0.0


class RemediationAction(BaseModel):
    id: str
    title: str
    description: str
    command: str
    riskLevel: RiskLevel
    requiresApproval: bool
    estimatedMttrSec: int
    status: Literal["recommended", "approved", "executed", "rolled_back", "failed"] = "recommended"
    executedAt: Optional[str] = None
    executedBy: Optional[str] = None
    outcome: Optional[str] = None


class VerificationResult(BaseModel):
    verified: bool
    checkedAt: str
    preActionLatencyMs: int
    postActionLatencyMs: int
    preActionCpu: int
    postActionCpu: int
    preActionMemory: int
    postActionMemory: int
    summary: str
    fallbackSuggested: Optional[str] = None


class ImpactEstimate(BaseModel):
    """Money math straight off the incident clock. Assumptions are printed."""

    minutesDown: float
    ordersAtRisk: int
    revenueAtRiskInr: int
    savedInr: int
    assumption: str


class Incident(BaseModel):
    id: str
    title: str
    scenario: str
    severity: Severity
    serviceId: str
    region: str
    status: IncidentStatus
    detectedAt: str
    resolvedAt: Optional[str] = None
    detectionMethod: str
    anomalyScore: float
    zScore: float
    rootCauseSummary: str
    aiModelUsed: str
    evidenceLogs: list[str] = Field(default_factory=list)
    affectedDependencies: list[str] = Field(default_factory=list)
    agentPipeline: list[AgentStep] = Field(default_factory=list)
    recommendedActions: list[RemediationAction] = Field(default_factory=list)
    verification: Optional[VerificationResult] = None
    mttrSeconds: Optional[int] = None
    memoryNowPct: int = 0
    etaSeconds: Optional[int] = None
    impact: Optional[ImpactEstimate] = None


class KnowledgeEntry(BaseModel):
    id: str
    pattern: str
    serviceType: str
    rootCause: str
    recommendedFix: str
    successRate: float
    occurrences: int
    avgMttrSec: int
    lastResolved: str


class AuditRecord(BaseModel):
    id: str
    timestamp: str
    actor: str
    action: str
    targetService: str
    incidentId: Optional[str] = None
    riskLevel: RiskLevel
    status: str
    details: str


class MinorAnomaly(BaseModel):
    id: str
    message: str
    serviceId: str
    region: str
    severity: Severity
    timestamp: str


class ResourceUsage(BaseModel):
    cpuLoad: int
    memory: int
    diskIo: int
    networkTx: float
    networkMbps: float


class KpiMetrics(BaseModel):
    activeServers: int
    activeServersDelta: str
    avgCpuLoad: int
    avgCpuDelta: str
    memoryUsage: int
    memoryDelta: str
    networkMbps: float
    networkDelta: str
    globalUptime: float
    mttrAvgSec: int
    autoHealedCount: int
    moneySavedInr: int = 0
    ordersProtected: int = 0


class SystemSettings(BaseModel):
    autonomousMode: bool = False
    requireApprovalForHighRisk: bool = True
    anomalySensitivity: Literal["standard", "strict", "relaxed"] = "standard"
    aiProvider: str = "Rule-based RCA"
    geminiConfigured: bool = False


class DashboardSnapshot(BaseModel):
    kpis: KpiMetrics
    responseTimeSeries: list[ResponseSeriesPoint]
    resourceUsage: ResourceUsage
    minorAnomalies: list[MinorAnomaly]
    servers: list[ServiceNode]
    incidents: list[Incident]
    logs: list[LogEntry]
    knowledgeBase: list[KnowledgeEntry]
    auditTrail: list[AuditRecord]
    settings: SystemSettings
    victimUrl: str = ""


class SimulateFailureRequest(BaseModel):
    scenario: Literal[
        "memory_leak",
        "cpu_spike",
        "db_pool_exhaustion",
        "bad_deployment",
        "disk_io_saturation",
    ] = "memory_leak"
    serviceId: Optional[str] = None


class CreateServerRequest(BaseModel):
    id: str
    regionCode: Literal["SG", "US", "EU", "JP"] = "US"
    role: str = "Microservice Worker"


class RemediateRequest(BaseModel):
    actionId: str
    approvedByHuman: bool = False
    simulateFailure: bool = False


class UpdateSettingsRequest(BaseModel):
    autonomousMode: Optional[bool] = None
    requireApprovalForHighRisk: Optional[bool] = None
    anomalySensitivity: Optional[Literal["standard", "strict", "relaxed"]] = None


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)


class AskAnswer(BaseModel):
    answer: str
    model: str
    source: Literal["llm", "rule_fallback"]
    citations: list[str] = Field(default_factory=list)
