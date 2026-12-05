# Sentinel — AIOps closed loop

Sentinel watches a live service from the outside, explains what is breaking,
waits for a human, fixes it, and proves the fix. No seeded data, no animation.

The product is `dashboard/`: one FastAPI process that serves the built React
dashboard and the `/api/*` surface. `render.yaml` deploys exactly that.

```
dashboard/
  main.py          /api/* routes + SPA fallback + SSE stream
  collector.py     2s poll loop: fetch victim metrics, run detector, drive lifecycle
  detector.py      explainable rules over the measured window (no ML black box)
  rca.py           OpenAI-compatible LLM (Gemini 3.5 Flash Lite default) + deterministic fallback
  executor.py      http_reset | render | command, with fallback and a written reason
  verifier.py      3 consecutive clean checks or the incident fails
  lifecycle.py     arming → detected → diagnosed → approved → executing → recovering → recovered
  db.py            SQLite (WAL) incident store
  ui_adapter.py    stored state → the dashboard contract in docs/API_CONTRACT.md
  frontend/dist/   the built dashboard (Vite + React + TS + Tailwind)
app/               earlier API-only iteration, kept for history
```

## The loop

1. `POST /api/incidents/simulate {"scenario":"memory_leak"}` → victim `POST /admin/leak`.
2. Detector: memory ≥ `MEM_WARN_PCT` on 3 of the last 4 samples with a rising
   trend and flat request count → `diagnosed`.
3. RCA: metrics + the victim's own log lines go to the model; the diagnosis
   carries evidence bullets and a confidence score. No key → same structure,
   source `rule_fallback`.
4. `POST /api/incidents/{id}/remediate` with `approvedByHuman: true` → executor.
5. Verifier: 3 clean checks (status ok, memory < 70%, probe < 800 ms) →
   `recovered` with before/after memory, latency, CPU and MTTR.

## Run

```powershell
cd dashboard
$env:VICTIM_URL="http://127.0.0.1:8123"; $env:VICTIM_ADMIN_TOKEN="demo-token"
$env:ACTION_MODE="http_reset"; $env:DB_PATH="local.db"
uvicorn main:app --port 8124
```

Open `http://127.0.0.1:8124`. The victim lives in the separate `shopeasy-victim`
repo; its `/metrics`, `/health`, `/logs` and `/admin/*` are the only surface
Sentinel touches.

## Env

| key | default | note |
|---|---|---|
| `VICTIM_URL` | `http://localhost:8080` | public base URL of the watched service |
| `VICTIM_ADMIN_TOKEN` | — | sent as `X-Admin-Token` on remediation |
| `ACTION_MODE` | `http_reset` | `render` needs `RENDER_API_KEY` + `RENDER_SERVICE_ID` |
| `OPENAI_API_KEY` | — | absent → rule fallback |
| `OPENAI_BASE_URL` | Gemini OpenAI-compat | swap for Groq/OpenAI without code change |
| `OPENAI_MODEL` | `gemini-3.5-flash-lite` | |
| `MEM_WARN_PCT` | `75` | detection threshold |
| `POLL_SECONDS` | `2` | collector cadence |
| `VERIFY_TIMEOUT_S` | `120` | verification budget |
