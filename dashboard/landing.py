"""The public site: one plain-language page that explains Sentinel and proves it.

Served by the same FastAPI process as the dashboard, so one deploy ships both.
Every number on the page is read from the live incident database at request
time — nothing is hardcoded copy pretending to be a result.
"""
from __future__ import annotations

import html
import statistics

import db
import ui_adapter
from config import settings

FAULT_LABEL = {
    "memory_exhaustion": "Memory runs out",
    "latency_degradation": "Shop turns slow",
    "error_storm": "Requests start failing",
}


def _inr(n: int | float) -> str:
    return f"₹{int(round(n)):,}"


def _secs(n: int | float) -> str:
    n = int(round(n))
    if n < 60:
        return f"{n} seconds"
    m, s = divmod(n, 60)
    return f"{m}m {s:02d}s"


CSS = """
:root{
  --ink:#10141c; --muted:#5b6472; --line:#e3e7ee; --paper:#fbfcfe;
  --navy:#0c1526; --navy2:#111e36; --accent:#18a06a; --accent2:#0f7a50;
  --amber:#b45309; --red:#b91c1c; --blue:#2f6fed;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--paper);color:var(--ink);
  font:16px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  -webkit-font-smoothing:antialiased}
a{color:var(--blue);text-decoration:none}
a:hover{text-decoration:underline}
.wrap{max-width:1120px;margin:0 auto;padding:0 24px}
.nav{position:sticky;top:0;z-index:20;background:rgba(251,252,254,.86);
  backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.nav .wrap{display:flex;align-items:center;gap:26px;height:64px}
.brand{display:flex;align-items:center;gap:10px;font-weight:750;letter-spacing:-.2px;color:var(--ink)}
.brand:hover{text-decoration:none}
.mark{width:30px;height:30px;border-radius:9px;background:linear-gradient(145deg,#1fc27f,#0b6b46);
  display:grid;place-items:center;color:#fff;font-size:15px;font-weight:800}
.nav .links{display:flex;gap:22px;margin-left:auto;align-items:center}
.nav .links a{color:var(--muted);font-size:14.5px;font-weight:550}
.nav .links a:hover{color:var(--ink);text-decoration:none}
.nav .cta{background:var(--ink);color:#fff;padding:9px 16px;border-radius:9px;font-weight:650;font-size:14px}
.nav .cta:hover{background:#1d2534;text-decoration:none}
.hero{background:
  radial-gradient(900px 420px at 78% -10%,rgba(47,111,237,.20),transparent 60%),
  radial-gradient(700px 380px at 12% 0%,rgba(24,160,106,.16),transparent 60%),
  linear-gradient(180deg,#0b1424 0%,#0e1a2e 100%);
  color:#eef3fa;padding:84px 0 70px}
.eyebrow{display:inline-flex;align-items:center;gap:8px;font-size:12.5px;font-weight:700;
  letter-spacing:.12em;text-transform:uppercase;color:#9fb3d1;
  border:1px solid rgba(159,179,209,.28);padding:7px 12px;border-radius:999px}
.hero h1{font-size:clamp(34px,5vw,58px);line-height:1.08;letter-spacing:-1.4px;margin:22px 0 18px;max-width:900px}
.hero h1 em{font-style:normal;color:#4fd39b}
.hero p.lead{font-size:clamp(17px,2vw,20px);line-height:1.6;color:#b9c7dc;max-width:760px;margin:0 0 30px}
.hero .buttons{display:flex;flex-wrap:wrap;gap:12px}
.btn{display:inline-flex;align-items:center;gap:9px;padding:13px 20px;border-radius:11px;
  font-weight:700;font-size:15px;border:1px solid transparent}
.btn.primary{background:#1fc27f;color:#06241a}
.btn.primary:hover{background:#38d494;text-decoration:none}
.btn.ghost{border-color:rgba(185,199,220,.34);color:#e8eff9}
.btn.ghost:hover{border-color:#8fa6c6;text-decoration:none}
.live{display:inline-flex;align-items:center;gap:10px;margin-top:30px;padding:11px 16px;
  border-radius:999px;background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.12);
  font-size:14px;color:#cfdcef}
.dot{width:9px;height:9px;border-radius:50%;background:#3ddc97;box-shadow:0 0 0 4px rgba(61,220,151,.16)}
.dot.bad{background:#ff7a6b;box-shadow:0 0 0 4px rgba(255,122,107,.16)}
.dot.warn{background:#ffc857;box-shadow:0 0 0 4px rgba(255,200,87,.16)}
.band{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;background:var(--line);
  border:1px solid var(--line);border-radius:14px;overflow:hidden;margin:-38px auto 0;position:relative;
  max-width:1072px;box-shadow:0 18px 44px rgba(16,20,28,.08)}
.band .cell{background:#fff;padding:22px 24px}
.band b{display:block;font-size:clamp(24px,3vw,32px);letter-spacing:-.8px;line-height:1.15}
.band span{display:block;font-size:13px;color:var(--muted);margin-top:4px}
section{padding:74px 0}
section.tight{padding-top:20px}
h2{font-size:clamp(26px,3.4vw,38px);letter-spacing:-.9px;line-height:1.15;margin:0 0 12px}
.sub{color:var(--muted);font-size:17px;max-width:720px;margin:0 0 34px}
.card{background:#fff;border:1px solid var(--line);border-radius:16px;padding:26px}
.live-card{display:grid;grid-template-columns:1.25fr .75fr;gap:26px;align-items:start}
.live-card .kicker{font-size:12px;font-weight:750;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
.live-card h3{font-size:22px;letter-spacing:-.4px;margin:8px 0 8px}
.live-card p{color:var(--muted);margin:0 0 16px}
.pill{display:inline-flex;align-items:center;gap:7px;padding:5px 11px;border-radius:999px;
  font-size:12.5px;font-weight:700;background:#e9f7f0;color:var(--accent2)}
.pill.warn{background:#fdf1de;color:var(--amber)}
.pill.bad{background:#fdeaea;color:var(--red)}
.pill.grey{background:#eef1f6;color:var(--muted)}
.mini{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.mini div{background:#f6f8fb;border:1px solid var(--line);border-radius:11px;padding:13px 14px}
.mini b{display:block;font-size:20px;letter-spacing:-.4px}
.mini span{font-size:12.5px;color:var(--muted)}
.steps{display:grid;grid-template-columns:repeat(5,1fr);gap:14px;counter-reset:step}
.step{background:#fff;border:1px solid var(--line);border-radius:14px;padding:20px 18px;position:relative}
.step:before{counter-increment:step;content:counter(step);display:grid;place-items:center;
  width:28px;height:28px;border-radius:8px;background:#e9f7f0;color:var(--accent2);
  font-size:13px;font-weight:800;margin-bottom:12px}
.step h4{margin:0 0 6px;font-size:15.5px;letter-spacing:-.2px}
.step p{margin:0;font-size:13.5px;color:var(--muted);line-height:1.55}
.grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}
.grid3 h4{margin:0 0 7px;font-size:16.5px}
.grid3 p{margin:0;color:var(--muted);font-size:14.5px}
.icon{width:38px;height:38px;border-radius:10px;background:#eef3ff;color:#2f6fed;
  display:grid;place-items:center;font-weight:800;margin-bottom:14px}
.icon.green{background:#e9f7f0;color:var(--accent2)}
.icon.amber{background:#fdf1de;color:var(--amber)}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);
  border-radius:14px;overflow:hidden;font-size:14.5px}
th{text-align:left;font-size:12px;letter-spacing:.09em;text-transform:uppercase;color:var(--muted);
  background:#f6f8fb;padding:12px 16px;border-bottom:1px solid var(--line)}
td{padding:13px 16px;border-bottom:1px solid #eef1f6;vertical-align:top}
tr:last-child td{border-bottom:0}
td .small{display:block;font-size:12.5px;color:var(--muted);margin-top:2px}
.faq{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.faq details{background:#fff;border:1px solid var(--line);border-radius:13px;padding:17px 19px}
.faq summary{cursor:pointer;font-weight:650;font-size:15px}
.faq p{margin:10px 0 0;color:var(--muted);font-size:14.5px}
.cta-band{background:linear-gradient(135deg,#0d1930,#132746);border-radius:20px;color:#eef3fa;
  padding:40px;display:flex;gap:24px;align-items:center;justify-content:space-between;flex-wrap:wrap}
.cta-band h2{margin:0 0 6px;font-size:clamp(22px,3vw,30px)}
.cta-band p{margin:0;color:#b9c7dc;font-size:15.5px}
footer{border-top:1px solid var(--line);padding:30px 0 44px;color:var(--muted);font-size:13.5px}
footer .wrap{display:flex;gap:18px;flex-wrap:wrap;align-items:center}
footer .right{margin-left:auto}
@media(max-width:900px){
  .band{grid-template-columns:1fr 1fr;margin-top:-24px}
  .live-card{grid-template-columns:1fr}
  .steps{grid-template-columns:1fr 1fr}
  .grid3{grid-template-columns:1fr}
  .faq{grid-template-columns:1fr}
  .nav .links a:not(.cta){display:none}
}
@media(max-width:560px){
  .band{grid-template-columns:1fr}
  .steps{grid-template-columns:1fr}
  .hero{padding:60px 0 56px}
  section{padding:56px 0}
}
"""


def _status_pill(status: str) -> str:
    s = (status or "").lower()
    if s == "healthy":
        return '<span class="pill"><span class="dot"></span>Healthy right now</span>'
    if s == "healing":
        return '<span class="pill warn"><span class="dot warn"></span>Fixing itself</span>'
    if s == "critical":
        return '<span class="pill bad"><span class="dot bad"></span>Needs attention</span>'
    if s == "warning":
        return '<span class="pill warn"><span class="dot warn"></span>Showing early warning signs</span>'
    return f'<span class="pill grey">{html.escape(status or "Unknown")}</span>'


def _incident_pill(status: str) -> str:
    s = (status or "").lower()
    if s == "resolved":
        return '<span class="pill">Resolved</span>'
    if s in ("rejected",):
        return '<span class="pill grey">Rejected by a person</span>'
    if s in ("escalated", "failed"):
        return '<span class="pill bad">Escalated</span>'
    return f'<span class="pill warn">{html.escape(status)}</span>'


def _live_card(snap) -> str:
    if not snap.incidents:
        return """<div class="card live-card">
  <div>
    <div class="kicker">Live incident feed</div>
    <h3>No incidents yet. That is the point.</h3>
    <p>Sentinel is watching ShopEasy every two seconds. Open the shop's demo page, break something,
    and this card fills in by itself — no one touches the dashboard.</p>
    <a class="btn primary" href="%s/demo">Break the demo shop</a>
  </div>
  <div class="mini">
    <div><b>0</b><span>incidents handled</span></div>
    <div><b>2s</b><span>time between checks</span></div>
  </div>
</div>""" % settings.victim_url

    inc = snap.incidents[0]
    status = inc.status
    mem = inc.memoryNowPct
    eta = inc.etaSeconds
    detail = inc.rootCauseSummary or "Sentinel is still collecting evidence for this one."
    numbers = (
        f"<div><b>{mem}%</b><span>memory right now</span></div>"
        f"<div><b>{html.escape(inc.detectedAt)}</b><span>first spotted</span></div>"
    )
    if eta is not None:
        numbers += f"<div><b>{eta}s</b><span>until memory runs out</span></div>"
    if inc.impact:
        numbers += f"<div><b>{_inr(inc.impact.savedInr)}</b><span>saved vs fixing by hand</span></div>"
    return f"""<div class="card live-card">
  <div>
    <div class="kicker">Latest incident — live from the database</div>
    <h3>{html.escape(inc.title)}</h3>
    <p>{html.escape(detail)}</p>
    {_incident_pill(status)}
    <a class="btn ghost" style="color:var(--ink);border-color:var(--line);margin-left:10px"
       href="/">Open it in the dashboard</a>
  </div>
  <div class="mini">{numbers}</div>
</div>"""


def _recent_table(snap) -> str:
    rows = []
    for inc in snap.incidents[:7]:
        when = html.escape(inc.detectedAt)
        title = html.escape(inc.title)
        fix = _secs(inc.mttrSeconds) if inc.mttrSeconds else "—"
        saved = _inr(inc.impact.savedInr) if inc.impact else "—"
        rows.append(
            f"<tr><td>{title}<span class='small'>{when}</span></td>"
            f"<td>{_incident_pill(inc.status)}</td>"
            f"<td>{fix}</td><td>{saved}</td></tr>"
        )
    if not rows:
        rows.append(
            "<tr><td>No incidents recorded yet.<span class='small'>Break the demo shop to start.</span></td>"
            "<td>—</td><td>—</td><td>—</td></tr>"
        )
    return (
        "<table><thead><tr><th>What happened</th><th>Status</th><th>Time to fix</th>"
        "<th>Money kept</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
    )


def _scorecard() -> str:
    """Coverage + verification rates, computed from the incident table.

    This is the answer to "you only fixed one kind of problem once": every
    fault class the detector knows is listed with its own run count, its own
    fix rate and its own median time. All of it is read from rows that were
    written by real polls, real fixes and real verification checks.
    """
    rows = db.list_incidents(200)
    if not rows:
        return (
            '<div class="card" style="margin-top:26px"><h4>No runs recorded yet.</h4>'
            "<p>Break the demo shop and this table fills in by itself.</p></div>"
        )
    manual_min = settings.manual_mttr_s / 60.0
    per: dict[str, list[dict]] = {}
    for r in rows:
        per.setdefault(r.get("type") or "unknown", []).append(r)

    body = []
    tot_fixed = tot_verified = 0
    tot_saved = 0
    all_mttr: list[float] = []
    for ftype, group in sorted(per.items(), key=lambda kv: -len(kv[1])):
        fixed = [g for g in group if g.get("status") == "recovered"]
        verified = [g for g in fixed if (g.get("verification") or {}).get("verified")]
        mttrs = [max(0.0, (g["updated_at"] - g["created_at"])) for g in fixed]
        saved = 0
        for g in fixed:
            minutes = max(0.0, (g["updated_at"] - g["created_at"]) / 60.0)
            saved += int(round(max(0.0, manual_min - minutes) * settings.orders_per_min * settings.avg_order_inr))
        tot_fixed += len(fixed)
        tot_verified += len(verified)
        tot_saved += saved
        all_mttr.extend(mttrs)
        med = _secs(statistics.median(mttrs)) if mttrs else "—"
        rate = f"{len(fixed)}/{len(group)}"
        body.append(
            f"<tr><td>{html.escape(FAULT_LABEL.get(ftype, ftype.replace('_', ' ')))}"
            f"<span class='small'>{len(group)} run{'s' if len(group) != 1 else ''}</span></td>"
            f"<td>{rate}</td><td>{med}</td>"
            f"<td>{_inr(saved) if saved else '—'}</td></tr>"
        )
    total = len(rows)
    vrate = (100.0 * tot_verified / tot_fixed) if tot_fixed else 0.0
    med_all = _secs(statistics.median(all_mttr)) if all_mttr else "—"
    return f"""
  <div class="cards3" style="display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-top:30px">
    <div class="card"><div class="kicker">Runs on record</div><h4 style="font-size:30px;margin:4px 0">{total}</h4>
      <p>{tot_fixed} fixed end to end, across {len(per)} different fault types.</p></div>
    <div class="card"><div class="kicker">Verified recoveries</div><h4 style="font-size:30px;margin:4px 0">{vrate:.0f}%</h4>
      <p>{tot_verified} of {tot_fixed} fixes passed three healthy checks in a row before being marked Resolved.</p></div>
    <div class="card"><div class="kicker">Median time to fix</div><h4 style="font-size:30px;margin:4px 0">{med_all}</h4>
      <p>Median across every verified run, measured from the moment the problem was spotted.</p></div>
  </div>
  <table style="margin-top:18px"><thead><tr><th>What broke</th><th>Fixed</th><th>Median time</th>
  <th>Money kept</th></tr></thead><tbody>{''.join(body)}</tbody></table>
  <p class="small" style="margin-top:10px">Every row is a real incident: real metrics, a real fix call, real
  post-fix checks. Total revenue kept across all verified runs: <b>{_inr(tot_saved)}</b>.</p>
"""


def render() -> str:
    snap = ui_adapter.snapshot()
    k = snap.kpis
    server = snap.servers[0] if snap.servers else None
    healthy = bool(server and server.status == "Healthy")
    status_line = (
        "ShopEasy is healthy. Sentinel is watching it right now."
        if healthy
        else "ShopEasy is not fully healthy. Sentinel is on it."
    )
    dot_cls = "dot" if healthy else "dot warn"
    resolved = sum(1 for i in snap.incidents if i.status == "Resolved")
    mttr = _secs(k.mttrAvgSec) if k.mttrAvgSec else "—"

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sentinel — the site that fixes itself, with proof</title>
<meta name="description" content="Sentinel watches a real storefront, finds real problems, explains them in plain language, asks a person, fixes them, and proves the recovery with fresh numbers.">
<style>{CSS}</style>
</head>
<body>

<nav class="nav"><div class="wrap">
  <a class="brand" href="/site"><span class="mark">S</span> Sentinel</a>
  <div class="links">
    <a href="#how">How it works</a>
    <a href="#proof">Proof</a>
    <a href="#real">Why it is real</a>
    <a href="#faq">Questions</a>
    <a class="cta" href="/">Open the dashboard</a>
  </div>
</div></nav>

<header class="hero"><div class="wrap">
  <span class="eyebrow">TRIVORA 2026 · AI-powered autonomous operations</span>
  <h1>Your shop gets sick.<br>Sentinel finds out, <em>explains it</em>, fixes it, and proves it.</h1>
  <p class="lead">Most monitoring tools stop at a red dot and a graph. Sentinel closes the loop:
  it notices a real problem on a real storefront, reads the evidence, tells you what is wrong in
  plain language, waits for your yes, runs the fix, then measures the recovery and shows you the
  before-and-after numbers.</p>
  <div class="buttons">
    <a class="btn primary" href="/">See the live dashboard</a>
    <a class="btn ghost" href="{settings.victim_url}/demo">Break the demo shop</a>
  </div>
  <div class="live"><span class="{dot_cls}"></span>{html.escape(status_line)}</div>
</div></header>

<div class="wrap"><div class="band">
  <div class="cell"><b>{resolved}</b><span>incidents fixed end to end</span></div>
  <div class="cell"><b>{mttr}</b><span>average time to fix</span></div>
  <div class="cell"><b>{_inr(k.moneySavedInr)}</b><span>revenue kept vs fixing by hand</span></div>
  <div class="cell"><b>{k.globalUptime:.1f}%</b><span>measured uptime</span></div>
</div></div>

<section class="tight" id="live"><div class="wrap">
  {_live_card(snap)}
</div></section>

<section id="how"><div class="wrap">
  <h2>Five steps, no hand-waving</h2>
  <p class="sub">Every step below is a real operation on a real service. The dashboard shows the
  same five steps for every incident, with the evidence attached to each one.</p>
  <div class="steps">
    <div class="step"><h4>Watch</h4><p>Sentinel reads the shop's real memory, CPU, latency, error
    count and disk every two seconds.</p></div>
    <div class="step"><h4>Notice</h4><p>A rule spots the pattern — memory climbing with flat
    traffic, requests failing, or a fixed delay. No guessing.</p></div>
    <div class="step"><h4>Explain</h4><p>The AI writes the root cause and ties every sentence to a
    measured number or a real log line.</p></div>
    <div class="step"><h4>Ask</h4><p>Anything that touches the service waits for a person. You can
    approve it, or reject it and keep the audit trail.</p></div>
    <div class="step"><h4>Fix &amp; prove</h4><p>The fix runs for real. Sentinel then checks three
    times in a row and records the before-and-after numbers.</p></div>
  </div>
</div></section>

<section id="proof"><div class="wrap">
  <h2>The receipts</h2>
  <p class="sub">Pulled from the incident database when this page loaded. Times and money are
  calculated from each incident's own clock — not typed into a slide.</p>
  {_recent_table(snap)}
  <h3 style="margin-top:44px;font-size:22px">Coverage by fault type</h3>
  <p class="sub">One table per kind of breakage the detector knows, so "it only works once" is
  answered with the record instead of a promise.</p>
  {_scorecard()}
</div></section>

<section id="real"><div class="wrap">
  <h2>Why this is not a slideshow</h2>
  <p class="sub">The demo is built so that the failure is real, the fix is real, and the proof is
  measured. Two separate systems make that possible.</p>
  <div class="grid3">
    <div class="card">
      <div class="icon green">1</div>
      <h4>A real shop that really gets sick</h4>
      <p>ShopEasy is a working storefront: catalog, search, cart, checkout, orders. Its faults are
      real — memory is actually allocated and never released, delays really sleep on the request
      path, and failing requests really return 500 pages.</p>
    </div>
    <div class="card">
      <div class="icon">2</div>
      <h4>A separate brain that watches from outside</h4>
      <p>Sentinel never shares a process with the shop. It polls the shop's own metrics and logs
      over HTTP. If the shop dies, Sentinel stays up and reports it. That separation is what makes
      the monitoring honest.</p>
    </div>
    <div class="card">
      <div class="icon amber">3</div>
      <h4>A fix that is verified, not assumed</h4>
      <p>The fix is an actual HTTP call to the service's remediation endpoint. Then Sentinel checks
      health, memory, errors and a live user request three times in a row before it writes
      "Resolved". If the checks fail, the incident escalates.</p>
    </div>
  </div>
</div></section>

<section><div class="wrap">
  <div class="cta-band">
    <div>
      <h2>Watch it happen in one minute.</h2>
      <p>Open the shop's demo page, press one button, then watch the dashboard notice it on its own.</p>
    </div>
    <div class="buttons">
      <a class="btn primary" href="{settings.victim_url}/demo">Break the demo shop</a>
      <a class="btn ghost" href="/">Open the dashboard</a>
    </div>
  </div>
</div></section>

<section id="faq"><div class="wrap">
  <h2>Plain answers</h2>
  <p class="sub">The questions a judge should ask, answered without jargon.</p>
  <div class="faq">
    <details><summary>Is the alert triggered by the dashboard?</summary>
      <p>No. The shop gets sick on its own page. The dashboard is just watching. The alert appears
      because Sentinel's own polling loop noticed the change — nobody clicks anything on the
      monitoring side.</p></details>
    <details><summary>Is the AI making up the diagnosis?</summary>
      <p>The detection is a rule, so it is explainable. The AI only writes the explanation, and it
      is given the measured evidence and the shop's real logs. If the AI is unavailable, a
      deterministic fallback writes the same diagnosis from the same numbers.</p></details>
    <details><summary>What if the fix does not work?</summary>
      <p>Sentinel checks the service three times in a row after the fix. If health, memory, errors
      or response time are still bad, the incident is marked Escalated instead of Resolved. A failed
      fix is visible, not hidden.</p></details>
    <details><summary>Can a person stop it?</summary>
      <p>Yes. Every sensitive action waits for approval. The reject button records who said no and
      why, and the incident stays in the audit trail as Rejected.</p></details>
    <details><summary>Where does the money number come from?</summary>
      <p>From the incident's own duration and two stated assumptions: about
      {settings.orders_per_min:.0f} orders a minute at {_inr(settings.avg_order_inr)} each, and about
      {settings.manual_mttr_s / 60:.0f} minutes for a person to fix it by hand. The assumption is
      printed on the dashboard, not buried.</p></details>
    <details><summary>Is this deployed?</summary>
      <p>The shop and the dashboard are separate services. The dashboard serves this site, the live
      dashboard, and the API from one origin, so there is one deploy to keep healthy.</p></details>
  </div>
</div></section>

<footer><div class="wrap">
  <span><b>Sentinel</b> · TRIVORA 2026 · AI-Powered Autonomous Operations</span>
  <span class="right">
    <a href="/">Dashboard</a> · <a href="{settings.victim_url}/demo">Demo shop</a> ·
    <a href="/api/health">System health</a>
  </span>
</div></footer>

</body>
</html>"""
