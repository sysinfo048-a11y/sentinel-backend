# Full-loop rehearsal against ANY deployment (local or Render).
# Usage:
#   powershell -File rehearsal.ps1
#   powershell -File rehearsal.ps1 -Victim https://shopeasy-victim.onrender.com -Backend https://sentinel-dashboard.onrender.com
param(
    [string]$Victim  = "http://127.0.0.1:8123",
    [string]$Backend = "http://127.0.0.1:8124",
    [int]$DetectTimeoutS = 300,
    [int]$RecoverTimeoutS = 180
)

$ErrorActionPreference = "Stop"

function Line($msg) { Write-Host $msg }
function Pulse() {
    # One real user request, so the latency column is measured.
    try { return (Invoke-RestMethod "$Victim/api/products").served_in_ms } catch { return -1 }
}

Line "=== 1. health ==="
$bh = Invoke-RestMethod "$Backend/api/health"
Line ("backend  ok={0} mode={1} victim={2} llm={3}" -f $bh.ok, $bh.action_mode, $bh.victim_url, $bh.llm)
$vh = Invoke-RestMethod "$Victim/health"
Line ("victim   status={0} mem={1}% uptime={2}s" -f $vh.status, $vh.mem_pct, $vh.uptime_s)

Line ""
Line "=== 2. baseline (10s, no fault) ==="
for ($i = 0; $i -lt 5; $i++) {
    $lat = Pulse
    $m = Invoke-RestMethod "$Victim/metrics"
    Line ("  t+{0}s mem={1}% rss={2}MB latency={3}ms" -f ($i * 2), $m.mem_pct, $m.mem_mb, $lat)
    Start-Sleep -Seconds 2
}

Line ""
Line "=== 3. arm the real fault ON THE SHOP (dashboard untouched) ==="
# Snapshot the ids that already exist, so the watcher below can only latch onto
# the incident this run creates - never an older one left over from a previous
# run (a stale Escalated row is still "not Resolved" and used to fool this).
$snapPre = Invoke-RestMethod "$Backend/api/dashboard"
$beforeIds = @($snapPre.incidents | ForEach-Object { $_.id })
Line ("  incidents already on record: {0}" -f $beforeIds.Count)
# The collector keeps exactly one active incident. A stale one from an earlier
# run would swallow this rehearsal's fault, so close anything still open first.
$stale = @($snapPre.incidents | Where-Object { $_.status -in @("Analyzing", "Awaiting Approval") })
foreach ($a in $stale) {
    try {
        Invoke-RestMethod -Method Post "$Backend/api/incidents/$($a.id)/reject" | Out-Null
        Line ("  closed stale incident {0} ({1})" -f $a.id, $a.status)
    } catch {
        Line ("  could not close stale {0}: {1}" -f $a.id, $_.Exception.Message)
    }
}
# Reset first so the leak starts from a clean heap, then press the shop's own
# button the way a person would: POST /demo/leak. The dashboard is never told.
# HttpClient with redirects off: Windows PowerShell 5.1's Invoke-WebRequest
# throws a NullReferenceException parsing this route's 303 response.
# Windows PowerShell 5.1 does not load System.Net.Http by default.
Add-Type -AssemblyName System.Net.Http
$handler = New-Object System.Net.Http.HttpClientHandler
$handler.AllowAutoRedirect = $false
$http = New-Object System.Net.Http.HttpClient($handler)
$r1 = $http.PostAsync("$Victim/demo/reset", $null).Result
$r2 = $http.PostAsync("$Victim/demo/leak", $null).Result
Line ("  shop reset HTTP {0}, leak HTTP {1}" -f [int]$r1.StatusCode, [int]$r2.StatusCode)
$m0 = Invoke-RestMethod "$Victim/metrics"
Line ("  shop leaking={0} mem={1}%" -f $m0.leak_active, $m0.mem_pct)
Line "  nobody has touched the dashboard - the incident must appear by itself"

Line ""
Line "=== 4. wait for the dashboard to notice on its own (max ${DetectTimeoutS}s) ==="
$t0 = Get-Date
$inc = $null
$cur = $null
$status = "none"
while (((Get-Date) - $t0).TotalSeconds -lt $DetectTimeoutS) {
    Start-Sleep -Seconds 2
    $snap = Invoke-RestMethod "$Backend/api/dashboard"
    if (-not $inc) {
        $fresh = @($snap.incidents | Where-Object { $_.id -notin $beforeIds })
        if ($fresh.Count -gt 0) {
            $inc = $fresh[0]
            Line ("  auto-detected incident {0} at t+{1}s - no dashboard action taken" -f $inc.id, [int]((Get-Date) - $t0).TotalSeconds)
        }
    }
    if ($inc) {
        $cur = $snap.incidents | Where-Object { $_.id -eq $inc.id } | Select-Object -First 1
        $status = $cur.status
        $eta = if ($null -ne $cur.etaSeconds) { "$($cur.etaSeconds)s" } else { "n/a" }
        Line ("  t+{0}s status={1} mem={2}% eta={3} latency={4}ms" -f [int]((Get-Date) - $t0).TotalSeconds, $status, $snap.servers[0].memory, $eta, (Pulse))
        if ($status -eq "Awaiting Approval") { break }
        if ($status -in @("Resolved", "Escalated", "Rejected")) { break }
    } else {
        Line ("  t+{0}s watching shop mem={1}% - no incident yet" -f [int]((Get-Date) - $t0).TotalSeconds, $snap.servers[0].memory)
    }
}
if ($status -ne "Awaiting Approval") {
    throw "incident never reached the approval gate (last status: $status)"
}

Line ""
Line "=== 5. diagnosis ==="
Line ("  title       : {0}" -f $cur.title)
Line ("  severity    : {0}" -f $cur.severity)
Line ("  root cause  : {0}" -f $cur.rootCauseSummary)
Line ("  model       : {0}" -f $cur.aiModelUsed)
Line ("  confidence  : {0}" -f $cur.agentPipeline[1].confidence)
Line ("  action      : {0} ({1})" -f $cur.recommendedActions[0].title, $cur.recommendedActions[0].command)
Line "  evidence    :"
$cur.evidenceLogs | ForEach-Object { Line ("    - {0}" -f $_) }

Line ""
Line "=== 6. approve (human gate) ==="
Invoke-RestMethod -Method Post -ContentType "application/json" `
    -Uri "$Backend/api/incidents/$($inc.id)/remediate" `
    -Body '{"actionId":"restart-service","approvedByHuman":true}' | Out-Null
Line "  approved"

Line ""
Line "=== 7. wait for execution + verification (max ${RecoverTimeoutS}s) ==="
$t1 = Get-Date
$final = $null
while (((Get-Date) - $t1).TotalSeconds -lt $RecoverTimeoutS) {
    Start-Sleep -Seconds 2
    $snap = Invoke-RestMethod "$Backend/api/dashboard"
    $final = $snap.incidents | Where-Object { $_.id -eq $inc.id } | Select-Object -First 1
    Line ("  t+{0}s status={1} mem={2}%" -f [int]((Get-Date) - $t1).TotalSeconds, $final.status, $snap.servers[0].memory)
    if ($final.status -in @("Resolved", "Escalated")) { break }
}

Line ""
Line "=== 8. verdict ==="
if ($final.status -ne "Resolved") {
    Line ("  FAILED - status {0}" -f $final.status)
    exit 1
}
$v = $final.verification
Line ("  memory  {0}% -> {1}%" -f $v.preActionMemory, $v.postActionMemory)
Line ("  latency {0}ms -> {1}ms" -f $v.preActionLatencyMs, $v.postActionLatencyMs)
Line ("  cpu     {0}% -> {1}%" -f $v.preActionCpu, $v.postActionCpu)
Line ("  {0}" -f $v.summary)
Line ("  incident MTTR: {0}s" -f $final.mttrSeconds)
if ($final.impact) {
    Line ("  impact  : {0} min down, {1} orders at risk, INR {2} saved vs manual" -f $final.impact.minutesDown, $final.impact.ordersAtRisk, $final.impact.savedInr)
}
Line ""
Line "  PASS"
