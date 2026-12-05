# Sentinel — AIOps closed loop

Sentinel watches a live service from the outside, explains what is breaking,
waits for a human, fixes it, and proves the fix. No seeded data, no animation.

The product is `dashboard/`: one FastAPI process that serves the built React
dashboard and the `/api/*` surface. `render.yaml` deploys exactly that.

```
dashboard/
  main.py          /api/* routes + SPA fallback + SSE stream + ask + report
  collector.py     2s poll loop: fetch victim metrics, run detector, drive lifecycle
  detector.py      explainable rules over the measured window (no ML black box)
  rca.py           OpenAI-compatible LLM (Gemini 3.5 Flash Lite default) + deterministic
                   fallback + token-by-token SSE stream (stream_explain)
  ask.py           grounded incident Q&A: answers only from the stored evidence,
                   cites the exact numbers it used
  report.py        one-file self-contained HTML postmortem (timeline, evidence,
                   before/after, money saved)
  executor.py      http_reset | render | command, with fallback and a written reason
  verifier.py      3 consecutive clean checks or the incident fails
  lifecycle.py     arming → detected → diagnosed → approved → executing → recovering → recovered
  db.py            SQLite (WAL) incident store
  ui_adapter.py    stored state → the dashboard contract in docs/API_CONTRACT.md,
                   plus crash ETA (least-squares slope over the last 16 samples)
                   and ₹ impact (orders/min × AOV × time down)
  frontend/dist/   the built dashboard (Vite + React + TS + Tailwind)
app/               earlier API-only iteration, kept for history
```

## The loop

1. **The fault starts on the shop.** The storefront has its own `/demo` page
   with *Start a memory leak*. Sentinel is not told; the collector finds it by
   watching `/metrics`.
2. **Detect** — ≥75% for 3 of the last 4 samples, rising trend, flat traffic.
   The incident opens itself and the dashboard drawer auto-opens.
3. **Diagnose** — the RCA engine reads the metric window and the victim's own
   log lines. Every incident also carries a crash ETA and a ₹ impact estimate.
4. **Approve** — nothing executes until a human clicks Approve. *No, don't
   touch it* writes `Rejected` to the audit trail and leaves the shop alone.
5. **Execute + verify** — `http_reset` (or Render restart) then 3 consecutive
   checks: ok, memory < 70%, probe < 800 ms.
6. **After** — streaming RCA replay, *Ask about this incident* grounded Q&A,
   and a downloadable HTML postmortem with the before/after numbers.

## Routes

| method | path | what it does |
|---|---|---|
| GET | `/api/health` | ok, action mode, victim URL, `llm` key present |
| POST | `/api/tick` | run one collector pass now (used by tests) |
| GET | `/api/dashboard` | the full dashboard snapshot (incidents, KPIs, audit) |
| POST | `/api/incidents/{id}/remediate` | human approval → execute → verify |
| POST | `/api/incidents/{id}/reject` | record the human "no" |
| POST | `/api/incidents/{id}/ask` | grounded Q&A over that incident's evidence |
| GET | `/api/incidents/{id}/explain/stream` | SSE token stream of the RCA |
| GET | `/api/incidents/{id}/report` | self-contained HTML postmortem download |
| POST | `/api/settings` | runtime thresholds (stored, applied next tick) |

## Deploy

One click: [Deploy sentinel-dashboard to Render](https://dashboard.render.com/blueprint/new?repo=https://github.com/sysinfo048-a11y/sentinel-backend)

`render.yaml` creates the free web service, prompts for `VICTIM_ADMIN_TOKEN`
(the shop's admin token) and `OPENAI_API_KEY` (optional — the rule fallback
runs without it), and points `VICTIM_URL` at the live shop. Health check is
`/api/health`; `llm: true` in that payload confirms the model key is live.

## Verify it

`tests/rehearsal.ps1` drives the whole loop against any deployment and prints
every stage:

```powershell
powershell -File tests/rehearsal.ps1 `
  -Victim https://shopeasy-victim.onrender.com `
  -Backend https://sentinel-dashboard.onrender.com
```

It presses the shop's own fault button, waits for the dashboard to notice on
its own, checks the gate, approves, waits for verification, and exits non-zero
unless the incident ends `Resolved`.
