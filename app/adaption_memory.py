"""Adaption AI incident memory for Sentinel.

Two lanes, one story:

1. Adaptive Data (offline) turns Sentinel's incident corpus into an improved,
   indexed dataset. The seed corpus ships with realistic memory-leak and
   latency-degradation incidents; every recovered incident appends a new row.
2. Responses API (online) runs the RCA call with `file_search` over that
   adapted dataset, so each new diagnosis is grounded in similar incidents
   that already happened. The response includes the search queries and the
   matched rows, which the dashboard can show as "memory hits".

The SDK is imported lazily: Sentinel still boots and diagnoses on the rule
fallback when `adaption` is not installed or no key is set.
"""
from __future__ import annotations

import csv
import hashlib
import json
import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import httpx

from . import db
from .config import settings

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MEMORY_CSV = DATA_DIR / "incident_memory.csv"
SEED_CSV = DATA_DIR / "incident_memory_seed.csv"
UPLOAD_CSV = DATA_DIR / "incident_memory_upload.csv"
ENV_SNIPPET = DATA_DIR / "adaption.env"

COLUMNS = ["prompt", "completion", "incident_type", "outcome", "service", "created_at"]

MEMORY_SYSTEM = (
    "You are Sentinel's SRE incident memory. "
    "You receive incident evidence (a metrics window and recent service logs). "
    "First search the adapted incident dataset for similar past incidents, then "
    "answer using what those incidents and their resolutions showed. "
    "Reply with STRICT JSON only, no markdown, with exactly these keys: "
    "root_cause (string, one short paragraph), confidence (number 0-1), "
    "evidence (array of 3-6 short factual strings, each tied to a number or log line), "
    "action (one of: restart_service), risk (one of: low, medium, high), "
    "reason (string, why this action fixes it), "
    "alternative (string, one fallback action if restart fails)."
)

BLUEPRINT = (
    "You are Sentinel's incident memory. Every completion is strict JSON for an SRE "
    "incident with keys root_cause, confidence, evidence, action, risk, reason, "
    "alternative, outcome. Evidence strings must cite numbers or log lines from the "
    "prompt. action is restart_service. No markdown, no prose outside the JSON object."
)


# --------------------------------------------------------------------------- #
# config / state
# --------------------------------------------------------------------------- #

def _client():
    """Create the Adaption client. Imported lazily so the app runs without the SDK."""
    if not settings.adaption_api_key:
        raise RuntimeError("ADAPTION_API_KEY is not set")
    from adaption import Adaption

    return Adaption(api_key=settings.adaption_api_key)


def _meta(key: str, default: str = "") -> str:
    try:
        return db.get_meta(key, default)
    except Exception:
        # The CLI can call status() before db.init(), or the DB can be missing.
        return default


def dataset_id() -> str:
    return (settings.adaption_dataset_id or _meta("adaption_dataset_id")).strip()


def available() -> bool:
    """True when the online memory lane can be attempted."""
    return bool(settings.adaption_api_key and dataset_id())


def status() -> dict:
    did = dataset_id()
    return {
        "configured": bool(settings.adaption_api_key),
        "dataset_id": did or None,
        "ready": bool(did),
        "model": settings.adaption_model,
        "mode": "file_search" if available() else "off",
        "memory_rows": count_rows(MEMORY_CSV),
        "seed_rows": count_rows(SEED_CSV),
    }


def count_rows(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        with path.open("r", newline="", encoding="utf-8") as f:
            return max(0, sum(1 for _ in csv.DictReader(f)))
    except Exception:
        return 0


# --------------------------------------------------------------------------- #
# online lane: Responses API + file_search
# --------------------------------------------------------------------------- #

def diagnose(incident_type: str, evidence: dict, log_lines: list[str]) -> dict:
    """Run one grounded RCA call. Returns {data, memory, source, response_id}."""
    did = dataset_id()
    if not did:
        raise RuntimeError("ADAPTION_DATASET_ID is not set (run scripts/adaption_memory.py sync)")

    client = _client()
    response = client.responses.create(
        model=settings.adaption_model,
        instructions=MEMORY_SYSTEM,
        input=_prompt(incident_type, evidence, log_lines),
        tools=[{"type": "file_search", "dataset_ids": [did], "search_mode": "hybrid"}],
        tool_choice={"type": "function", "name": "file_search"},
        temperature=0.2,
        max_output_tokens=1400,
    )
    text = getattr(response, "output_text", "") or ""
    if not text.strip():
        raise RuntimeError("Adaption returned an empty response")
    return {
        "data": _parse_json(text),
        "memory": _memory_from(response),
        "source": "adaption_file_search",
        "response_id": getattr(response, "id", None),
    }


def _prompt(incident_type: str, evidence: dict, log_lines: list[str]) -> str:
    return json.dumps(
        {
            "service": "ShopEasy",
            "incident_type": incident_type,
            "metrics_evidence": evidence,
            "recent_logs": log_lines[-40:],
        },
        indent=2,
        ensure_ascii=False,
    )


def _as_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    for name in ("to_dict", "model_dump"):
        fn = getattr(value, name, None)
        if callable(fn):
            try:
                return fn()
            except Exception:
                pass
    try:
        return dict(value)
    except Exception:
        return {}


def _memory_from(response: Any) -> dict:
    """Extract what the file_search actually did, for the incident UI."""
    queries: list[str] = []
    hits: list[dict] = []
    citations = 0

    for item in (getattr(response, "output", None) or []):
        d = _as_dict(item)
        if d.get("type") == "file_search_call":
            for q in (d.get("queries") or []):
                if q:
                    queries.append(str(q))
            for r in (d.get("results") or []):
                rd = _as_dict(r)
                text = (
                    rd.get("text")
                    or rd.get("content")
                    or rd.get("chunk")
                    or rd.get("body")
                    or ""
                )
                if not text and rd:
                    text = json.dumps(rd, ensure_ascii=False)
                hits.append({"score": rd.get("score"), "text": str(text)[:280]})
        for part in (d.get("content") or []):
            pd = _as_dict(part)
            for ann in (pd.get("annotations") or []):
                ad = _as_dict(ann)
                if ad.get("type") == "file_citation":
                    citations += 1

    return {
        "engine": "adaption_file_search",
        "queries": queries[:4],
        "hits": hits[:4],
        "citations": citations or len(hits),
    }


def _parse_json(text: str) -> dict:
    """Adaption models can wrap JSON in fences or prose. Take the outer object."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("```")[1]
        if t.lower().startswith("json"):
            t = t[4:]
    start, end = t.find("{"), t.rfind("}")
    if start >= 0 and end > start:
        t = t[start : end + 1]
    return json.loads(t)


# --------------------------------------------------------------------------- #
# write lane: close the loop after every incident
# --------------------------------------------------------------------------- #

def remember(incident: dict | None) -> dict:
    """Append a resolved incident to the local memory CSV.

    The next `sync` run uploads the corpus to Adaptive Data; no network call is
    made here, so the recovery path stays fast and cannot fail the incident.
    """
    if not incident:
        return {"ok": False, "reason": "empty incident"}

    rec = incident.get("recommendation") or {}
    ver = incident.get("verification") or {}
    if ver.get("recovered"):
        outcome = "recovered"
    elif incident.get("status") == "failed":
        outcome = "failed"
    else:
        outcome = str(incident.get("status") or "unknown")

    completion = {
        "root_cause": incident.get("root_cause") or "",
        "confidence": incident.get("confidence"),
        "evidence": rec.get("evidence") or [],
        "action": rec.get("action") or "restart_service",
        "risk": rec.get("risk") or "low",
        "reason": rec.get("reason") or "",
        "alternative": rec.get("alternative") or "",
        "outcome": outcome,
        "verification": ver,
    }
    row = {
        "prompt": _prompt(incident.get("type") or "memory_exhaustion", incident.get("evidence") or {}, []),
        "completion": json.dumps(completion, ensure_ascii=False),
        "incident_type": incident.get("type") or "",
        "outcome": outcome,
        "service": incident.get("service") or "ShopEasy",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    append_rows(MEMORY_CSV, [row])
    return {"ok": True, "path": str(MEMORY_CSV), "rows": count_rows(MEMORY_CSV)}


# --------------------------------------------------------------------------- #
# seed corpus
# --------------------------------------------------------------------------- #

_MEMORY_CAUSES = [
    "an unbounded per-session cache retaining response buffers after the client disconnects",
    "a request-scoped image thumbnail cache that is never evicted",
    "an event-listener registry that keeps every closed websocket's handler alive",
    "a metrics buffer that appends one sample per request without a retention cap",
    "session objects retained in a module-level dictionary after logout",
    "a background exporter holding references to every completed job payload",
]

_LATENCY_CAUSES = [
    "thread-pool saturation while garbage collection pauses grow with heap pressure",
    "lock contention in the session store under concurrent reads",
    "synchronous log flushing on the request path once the heap crosses 80%",
    "allocator contention caused by repeated large-object allocations",
    "upstream timeout retries queued behind a full worker pool",
    "image decoding running on the request thread during cache misses",
]


def _seed_memory(rng: random.Random, idx: int) -> dict:
    window = rng.randint(8, 30)
    mem_start = round(rng.uniform(70, 88), 1)
    mem_now = round(min(98.5, mem_start + rng.uniform(8, 24)), 1)
    trend = round((mem_now - mem_start) / window * 60, 1)
    limit = rng.choice([512, 512, 1024])
    latency = rng.choice([0, 0, 96, 180, 340, 520, 780])
    req_delta = rng.randint(0, 120)
    errors = rng.randint(0, 3)
    cause = _MEMORY_CAUSES[idx % len(_MEMORY_CAUSES)]

    logs = [
        f"gc: freed {rng.uniform(0.1, 1.8):.1f} MB, heap={mem_now:.1f}%",
        f"session_store size={rng.randint(800, 4200)} ttl=3600s",
        rng.choice(
            [
                "WARN response cache hit ratio dropped to 0.41",
                "WARN eviction queue empty while heap grows",
                "INFO requests served from warm workers",
                "WARN thumbnail cache entries=18240 limit=none",
            ]
        ),
        f"INFO requests_delta={req_delta:+d} errors={errors} window={window}s",
    ]
    confidence = round(rng.uniform(0.74, 0.93), 2)
    risk = "low" if mem_now < 93 else "medium"
    evidence = [
        f"memory climbed {mem_start}% -> {mem_now}% in {window}s",
        f"trend {trend}% per minute with requests_delta {req_delta:+d}",
        logs[0],
        f"heap limit {limit} MB; latency {latency}ms at current heap",
    ]
    reason = (
        "A restart clears the retained heap and returns the process to a clean state; "
        "the flat request count rules out traffic as the driver."
    )
    alternative = rng.choice(
        [
            "Raise the instance memory limit and cap the cache if the leak returns.",
            "Restart, then add an eviction cap to the cache named in the logs.",
            "Scale out one instance while the leak is instrumented and fixed.",
        ]
    )
    completion = {
        "root_cause": (
            f"Memory rises steadily with no matching traffic increase, consistent with {cause}. "
            "The process will hit its limit and fail if not restarted."
        ),
        "confidence": confidence,
        "evidence": evidence,
        "action": "restart_service",
        "risk": risk,
        "reason": reason,
        "alternative": alternative,
        "outcome": rng.choice(
            ["recovered_after_restart", "recovered_after_restart", "recovered_after_scale"]
        ),
    }
    return {
        "prompt": _prompt(
            "memory_exhaustion",
            {
                "window_s": window,
                "mem_start_pct": mem_start,
                "mem_now_pct": mem_now,
                "mem_trend_pct_per_min": trend,
                "mem_limit_mb": limit,
                "latency_ms_now": latency,
                "requests_delta": req_delta,
                "errors_now": errors,
                "samples": 4,
            },
            logs,
        ),
        "completion": json.dumps(completion, ensure_ascii=False),
        "incident_type": "memory_exhaustion",
        "outcome": completion["outcome"],
        "service": "ShopEasy",
        "created_at": _seed_time(idx),
    }


def _seed_latency(rng: random.Random, idx: int) -> dict:
    window = rng.randint(6, 20)
    lat_start = rng.randint(180, 1100)
    lat_now = rng.randint(1400, 4200)
    mem = round(rng.uniform(55, 92), 1)
    req_delta = rng.randint(0, 80)
    errors = rng.randint(0, 8)
    cause = _LATENCY_CAUSES[idx % len(_LATENCY_CAUSES)]

    logs = [
        f"WARN request took {lat_now}ms path=/checkout",
        f"gc pause {rng.randint(80, 420)}ms heap={mem:.1f}%",
        rng.choice(
            [
                "WARN worker pool active=32 idle=0 queue=17",
                "WARN session lock wait 640ms",
                "WARN upstream payment retry=2 elapsed=1180ms",
                "INFO cache miss decoded image on request thread",
            ]
        ),
        f"INFO requests_delta={req_delta:+d} errors={errors} window={window}s",
    ]
    confidence = round(rng.uniform(0.72, 0.91), 2)
    risk = "medium" if errors >= 4 else "low"
    evidence = [
        f"latency {lat_start}ms -> {lat_now}ms in {window}s",
        f"memory at {mem}% during the degradation",
        logs[1],
        f"requests_delta {req_delta:+d}; errors {errors} across the window",
    ]
    completion = {
        "root_cause": (
            f"Response latency degrades across consecutive samples while memory pressure is elevated, "
            f"consistent with {cause}. The service spends time on internal state instead of serving requests."
        ),
        "confidence": confidence,
        "evidence": evidence,
        "action": "restart_service",
        "risk": risk,
        "reason": (
            "Restarting clears the exhausted heap and stuck workers; the low request delta "
            "shows the slowdown is not explained by incoming load."
        ),
        "alternative": rng.choice(
            [
                "Scale the instance if latency returns after restart.",
                "Restart, then move image decode and log flush off the request path.",
                "Drain and recycle workers if the queue rebuilds immediately.",
            ]
        ),
        "outcome": rng.choice(
            ["recovered_after_restart", "recovered_after_restart", "recovered_after_scale"]
        ),
    }
    return {
        "prompt": _prompt(
            "latency_degradation",
            {
                "window_s": window,
                "latency_ms_start": lat_start,
                "latency_ms_now": lat_now,
                "mem_pct_now": mem,
                "requests_delta": req_delta,
                "errors_now": errors,
                "samples": 4,
            },
            logs,
        ),
        "completion": json.dumps(completion, ensure_ascii=False),
        "incident_type": "latency_degradation",
        "outcome": completion["outcome"],
        "service": "ShopEasy",
        "created_at": _seed_time(idx),
    }


def _seed_time(idx: int) -> str:
    base = datetime(2026, 10, 1, tzinfo=timezone.utc)
    return (base + timedelta(minutes=37 * idx)).isoformat()


def seed_rows(n: int = 120, seed: int = 42) -> list[dict]:
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        if i % 2 == 0:
            rows.append(_seed_memory(rng, i // 2))
        else:
            rows.append(_seed_latency(rng, i // 2))
    return rows


def write_seed(path: Path = SEED_CSV, n: int = 120, seed: int = 42) -> dict:
    rows = seed_rows(n=n, seed=seed)
    write_csv(path, rows)
    return {"path": str(path), "rows": len(rows)}


# --------------------------------------------------------------------------- #
# csv helpers
# --------------------------------------------------------------------------- #

def append_rows(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        if new:
            writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in COLUMNS})


def write_csv(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in COLUMNS})


def read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open("r", newline="", encoding="utf-8") as f:
        return [dict(r) for r in csv.DictReader(f)]


def default_sources() -> list[Path]:
    paths = [p for p in (SEED_CSV, MEMORY_CSV) if p.exists()]
    if not paths:
        write_seed()
        paths = [SEED_CSV]
    return paths


def merge_sources(paths: Iterable[Path], out: Path) -> dict:
    """Merge seed + runtime rows, dedupe by prompt hash, write the upload file."""
    seen: set[str] = set()
    merged: list[dict] = []
    for path in paths:
        for row in read_rows(Path(path)):
            key = hashlib.sha256((row.get("prompt") or "").encode("utf-8")).hexdigest()
            if key in seen:
                continue
            seen.add(key)
            merged.append(row)
    write_csv(out, merged)
    return {"path": str(out), "rows": len(merged), "sources": [str(p) for p in paths]}


# --------------------------------------------------------------------------- #
# Adaptive Data pipeline
# --------------------------------------------------------------------------- #

def sync(
    source_paths: Iterable[str | Path] | None = None,
    name: str | None = None,
    max_rows: int = 500,
    index_columns: list[str] | None = None,
    estimate_only: bool = False,
) -> dict:
    """Upload the incident corpus, run Adaptive Data, index it, and return the id."""
    paths = [Path(p) for p in source_paths] if source_paths else default_sources()
    merged = merge_sources(paths, UPLOAD_CSV)

    client = _client()
    created = client.datasets.create(
        source={"name": name or UPLOAD_CSV.name, "file_format": "csv"}
    )
    did = created.dataset_id
    instructions = getattr(created, "upload_instructions", None)
    if instructions is None:
        raise RuntimeError("Adaption did not return upload instructions")

    body = UPLOAD_CSV.read_bytes()
    # Do not add headers here: the presigned URL can be signed for a bare PUT.
    upload = httpx.put(instructions.url, content=body, timeout=120.0)
    upload.raise_for_status()
    client.datasets.upload.complete_by_id(
        did,
        file_size_bytes=len(body),
        sha256=hashlib.sha256(body).hexdigest(),
    )
    _wait_for_rows(client, did)

    adapt_kwargs = dict(
        column_mapping={
            "prompt": "prompt",
            "completion": "completion",
            "context": ["incident_type", "outcome"],
        },
        recipe_specification={
            "recipes": {
                "deduplication": True,
                "reasoning_traces": True,
                "prompt_rephrase": False,
            }
        },
        brand_controls={"blueprint": BLUEPRINT, "length": "detailed"},
        job_specification={"max_rows": max_rows},
    )

    estimate = client.datasets.adapt(did, estimate=True, **adapt_kwargs)
    if estimate_only:
        return {
            "dataset_id": did,
            "estimate_only": True,
            "estimated_minutes": estimate.estimated_minutes,
            "estimated_credits": estimate.estimated_credits_consumed,
            "rows": merged["rows"],
        }

    run = client.datasets.adapt(did, **adapt_kwargs)
    status_obj = client.datasets.wait_for_completion(did, timeout=7200)
    if getattr(status_obj, "status", "") == "failed":
        err = getattr(status_obj, "error_data", None)
        raise RuntimeError(f"Adaptive Data failed: {getattr(err, 'message', err)}")

    client.datasets.index(did, text_columns=index_columns or ["prompt", "completion"])
    index_obj = _wait_for_index(client, did)

    try:
        db.init()
        db.set_meta("adaption_dataset_id", did)
        db.set_meta("adaption_index_ready", "1")
    except Exception:
        # The CLI still succeeded; env vars are the deploy source of truth.
        pass

    _write_env_snippet(did)
    return {
        "dataset_id": did,
        "run_id": getattr(run, "run_id", None),
        "rows": merged["rows"],
        "index_status": getattr(index_obj, "status", None),
        "estimated_minutes": estimate.estimated_minutes,
        "estimated_credits": estimate.estimated_credits_consumed,
        "env_snippet": str(ENV_SNIPPET),
    }


def _wait_for_rows(client, did: str, timeout_s: int = 900) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        st = client.datasets.get_status(did)
        if getattr(st, "status", "") == "failed":
            err = getattr(st, "error_data", None)
            raise RuntimeError(f"dataset ingestion failed: {getattr(err, 'message', err)}")
        if getattr(st, "row_count", None) is not None:
            return
        time.sleep(5)
    raise TimeoutError("timed out waiting for dataset ingestion")


def _wait_for_index(client, did: str, timeout_s: int = 1800):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        idx = client.datasets.get_retrieval_index(did)
        state = getattr(idx, "status", "")
        if state == "succeeded":
            return idx
        if state == "failed":
            raise RuntimeError(f"retrieval index failed: {getattr(idx, 'error', 'unknown')}")
        time.sleep(5)
    raise TimeoutError("timed out waiting for the retrieval index")


def _write_env_snippet(did: str) -> None:
    ENV_SNIPPET.parent.mkdir(parents=True, exist_ok=True)
    ENV_SNIPPET.write_text(
        "# generated by scripts/adaption_memory.py sync\n"
        f"ADAPTION_DATASET_ID={did}\n"
        f"ADAPTION_MODEL={settings.adaption_model}\n",
        encoding="utf-8",
    )


# --------------------------------------------------------------------------- #
# optional lane: AutoScientist
# --------------------------------------------------------------------------- #

def train(dataset_id_value: str | None = None, model: str | None = None) -> dict:
    """Launch an AutoScientist run on the adapted dataset."""
    client = _client()
    did = dataset_id_value or dataset_id()
    if not did:
        raise RuntimeError("no dataset id; run sync first or pass --dataset-id")
    payload = {"dataset_id": did}
    if model:
        payload["model"] = model
    run = client.autoscientist.create(**payload)
    return {
        "experiment_id": run.id,
        "dataset_id": did,
        "model": getattr(run, "model", None),
        "status": getattr(run, "status", None),
    }


def train_status(experiment_id: str) -> dict:
    client = _client()
    run = client.autoscientist.get(experiment_id)
    return {
        "experiment_id": run.id,
        "status": getattr(run, "status", None),
        "iterations_completed": getattr(run, "iterations_completed", None),
        "best_win_rate": getattr(run, "best_win_rate", None),
        "download_available": getattr(run, "download_available", None),
        "error": getattr(run, "error", None),
    }


def remote_status() -> dict:
    did = dataset_id()
    if not did:
        return {"dataset_id": None, "status": "not_configured"}
    client = _client()
    st = client.datasets.get_status(did)
    out = {
        "dataset_id": did,
        "status": getattr(st, "status", None),
        "row_count": getattr(st, "row_count", None),
    }
    try:
        idx = client.datasets.get_retrieval_index(did)
        out["index_status"] = getattr(idx, "status", None)
        out["index_error"] = getattr(idx, "error", None)
    except Exception as e:
        out["index_status"] = f"error: {e}"
    return out
