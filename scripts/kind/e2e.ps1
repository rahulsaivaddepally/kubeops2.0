# ============================================================================
# SP-05 End-to-End Verification Script on `kind-kubeops` (Windows PowerShell)
#
# Runs against a LIVE Kind cluster (fails loudly on any failure):
#   1. For each fault (crashloop, imagepull, pending, oomkilled):
#      reset -> seed -> wait for failure -> diagnose -> approve -> verify <= 180s
#      Saves real report JSON, manifest diff, and rollout output to docs/evidence/
#   2. Runs AC-03 cross-namespace RBAC negative test against test-team (403 + unchanged)
#   3. Runs AC-04 metrics-removed test (scales metrics-server to 0, verifies
#      Capacity/HPA returns evidence_unavailable and no usage numbers, then restores)
#
# Prerequisite:
#   .\scripts\kind\setup.ps1 must have completed successfully.
# ============================================================================
$ErrorActionPreference = "Stop"

$Context = "kind-kubeops"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$EvidenceDir = Join-Path $RepoRoot "docs\evidence"
$SecretsFile = Join-Path $RepoRoot ".kind-secrets.local"
$BaseUrl = "http://127.0.0.1:18080"

if (-not (Test-Path $SecretsFile)) {
  throw "Missing .kind-secrets.local. Run .\scripts\kind\setup.ps1 first."
}
$Secrets = Get-Content $SecretsFile | ConvertFrom-Json
$Headers = @{
  "X-API-Token"  = $Secrets.API_AUTH_TOKEN
  "Content-Type" = "application/json"
}

New-Item -ItemType Directory -Force -Path $EvidenceDir | Out-Null

function Invoke-Api([string]$Method, [string]$Path, $Body = $null) {
  $params = @{
    Method      = $Method
    Uri         = "${BaseUrl}${Path}"
    Headers     = $Headers
    TimeoutSec  = 60
  }
  if ($null -ne $Body) {
    $params.Body = ($Body | ConvertTo-Json -Depth 10)
  }
  return Invoke-RestMethod @params
}

function Wait-ForPodFailure([string]$Deployment, [string]$ExpectedPattern, [int]$TimeoutSec = 120) {
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  while ((Get-Date) -lt $deadline) {
    $out = & kubectl --context $Context -n dev-team get pods -l "app=$Deployment" --no-headers 2>$null
    if ($out -match $ExpectedPattern) {
      Write-Host "    Observed failure state: $out"
      return
    }
    Start-Sleep -Seconds 3
  }
  throw "Timed out waiting for $Deployment to match '$ExpectedPattern' (last: $out)"
}

# Start a temporary port-forward to the frontend nginx proxy (exposes /api/ + UI)
Write-Host "==> Starting temporary port-forward to svc/frontend on 127.0.0.1:18080..."
$pf = Start-Process -FilePath "kubectl" `
  -ArgumentList @("--context", $Context, "-n", "k8s-ops", "port-forward", "svc/frontend", "18080:80") `
  -PassThru -NoNewWindow

try {
  Start-Sleep -Seconds 4
  $health = Invoke-RestMethod -Uri "${BaseUrl}/api/health" -TimeoutSec 10
  if ($health.status -ne "ok") { throw "Backend health check failed: $($health | ConvertTo-Json)" }

  $scenarios = @(
    @{ Name = "crashloop"; Deployment = "crashloop-demo"; Pattern = "CrashLoopBackOff|Error"; FailureType = "CrashLoopBackOff"; OverrideImage = $null },
    @{ Name = "imagepull"; Deployment = "imagepull-demo"; Pattern = "ImagePullBackOff|ErrImagePull"; FailureType = "ImagePullBackOff"; OverrideImage = "nginxinc/nginx-unprivileged:1.27-alpine" },
    @{ Name = "pending";   Deployment = "pending-demo";   Pattern = "Pending"; FailureType = "Pending"; OverrideImage = $null },
    @{ Name = "oomkilled"; Deployment = "oomkilled-demo"; Pattern = "OOMKilled|CrashLoopBackOff|Error"; FailureType = "OOMKilled"; OverrideImage = $null }
  )

  foreach ($s in $scenarios) {
    Write-Host ""
    Write-Host "=== Scenario: $($s.Name) ($($s.Deployment)) ==="
    & (Join-Path $PSScriptRoot "reset.ps1")
    & (Join-Path $PSScriptRoot "seed.ps1") $s.Name

    Wait-ForPodFailure -Deployment $s.Deployment -ExpectedPattern $s.Pattern -TimeoutSec 120

    Write-Host "--> Running diagnosis on dev-team/$($s.Deployment)..."
    $report = Invoke-Api -Method "POST" -Path "/api/workflows/diagnose" -Body @{
      namespace         = "dev-team"
      target_deployment = $s.Deployment
    }
    $report | ConvertTo-Json -Depth 15 | Set-Content -Path (Join-Path $EvidenceDir "report-$($s.Name).json") -Encoding UTF8

    $inc = $report.incidents | Where-Object { $_.deployment_name -eq $s.Deployment } | Select-Object -First 1
    if (-not $inc) { throw "Scenario $($s.Name) FAILED: no incident detected." }
    if ($inc.failure_type -ne $s.FailureType) {
      throw "Scenario $($s.Name) FAILED: expected $($s.FailureType), got $($inc.failure_type)"
    }
    Write-Host "    Detected: $($inc.failure_type) (severity=$($inc.severity))"

    $rec = $null
    if ($s.OverrideImage) {
      Write-Host "--> Submitting operator-supplied verified image override: $($s.OverrideImage)..."
      $ovr = Invoke-Api -Method "POST" -Path "/api/approvals/image-override" -Body @{
        report_id   = $report.id
        incident_id = $inc.id
        new_image   = $s.OverrideImage
      }
      if (-not $ovr.policy_passed) { throw "Image override blocked by policy: $($ovr | ConvertTo-Json)" }
      if (-not $ovr.dry_run_passed) { throw "Image override dry-run failed: $($ovr.dry_run_message)" }
      $recId = $ovr.recommendation_id
      $ovr.diff_text | Set-Content -Path (Join-Path $EvidenceDir "diff-$($s.Name).patch") -Encoding UTF8
    } else {
      $rec = $report.recommendations | Where-Object { $_.resource_name -eq $s.Deployment } | Select-Object -First 1
      if (-not $rec) { throw "Scenario $($s.Name) FAILED: no recommendation generated." }
      if (-not $rec.policy_passed) { throw "Scenario $($s.Name) FAILED: blocked by policy: $($rec.policy_violations | ConvertTo-Json)" }
      if (-not $rec.dry_run_passed) { throw "Scenario $($s.Name) FAILED: dry run failed: $($rec.dry_run_message)" }
      $recId = $rec.id
      $rec.diff_text | Set-Content -Path (Join-Path $EvidenceDir "diff-$($s.Name).patch") -Encoding UTF8
    }

    Write-Host "--> Approving recommendation #$recId (async 180s verification)..."
    $approve = Invoke-Api -Method "POST" -Path "/api/approvals/${recId}/approve?async_verify=true" -Body @{
      comment = "SP-05 E2E verified approval"
    }
    if ($approve.remediation.status -ne "succeeded") {
      throw "Scenario $($s.Name) FAILED: remediation status=$($approve.remediation.status) error=$($approve.remediation.error)"
    }

    $verDeadline = (Get-Date).AddSeconds(180)
    $verState = $null
    while ((Get-Date) -lt $verDeadline) {
      $verState = Invoke-Api -Method "GET" -Path "/api/workflows/$($report.id)/verification"
      if ($verState.verification_state -eq "completed") { break }
      Start-Sleep -Seconds 3
    }
    if ($verState.verification_state -ne "completed") {
      throw "Scenario $($s.Name) FAILED: verification did not complete within 180s."
    }
    $vItem = $verState.verifications | Where-Object { $_.deployment_name -eq $s.Deployment } | Select-Object -Last 1
    if (-not $vItem -or -not $vItem.resolved) {
      throw "Scenario $($s.Name) FAILED: deployment not resolved: $($verState | ConvertTo-Json -Depth 10)"
    }

    $rolloutOut = & kubectl --context $Context -n dev-team get deploy,pods -l "app=$($s.Deployment)" -o wide
    @(
      "Scenario: $($s.Name)",
      "Report ID: $($report.id)",
      "Revision: $($approve.remediation.revision_before) -> $($approve.remediation.revision_after)",
      "Dry-run: $($approve.remediation.dry_run_result)",
      "Health: $($vItem.health_check_status)",
      "Recovery: $($vItem.recovery_report)",
      "",
      ($rolloutOut -join "`n")
    ) -join "`n" | Set-Content -Path (Join-Path $EvidenceDir "rollout-$($s.Name).txt") -Encoding UTF8
    Write-Host "[PASS] Scenario $($s.Name) resolved & verified!"
  }

  # AC-03: Cross-namespace RBAC negative test
  Write-Host ""
  Write-Host "=== AC-03: Cross-namespace RBAC Denial Test ==="
  $rbacOut = & (Join-Path $PSScriptRoot "test-rbac-denial.ps1") *>&1 | Out-String
  $rbacOut | Set-Content -Path (Join-Path $EvidenceDir "rbac-denial-ac03.txt") -Encoding UTF8
  Write-Host $rbacOut

  # AC-04: Metrics-removed test
  Write-Host ""
  Write-Host "=== AC-04: Metrics-Removed Degraded HPA Test ==="
  & kubectl --context $Context -n kube-system scale deployment metrics-server --replicas=0
  if ($LASTEXITCODE -ne 0) { throw "Failed to scale metrics-server to 0." }
  try {
    & kubectl --context $Context -n kube-system wait --for=delete pod -l k8s-app=metrics-server --timeout=90s | Out-Null
    $ac04Report = Invoke-Api -Method "POST" -Path "/api/workflows/diagnose" -Body @{
      namespace         = "dev-team"
      target_deployment = "sample-healthy-app"
    }
    $hpaList = $ac04Report.state_snapshot.capacity.hpa_recommendations
    $ac04Text = $hpaList | ConvertTo-Json -Depth 10
    $ac04Text | Set-Content -Path (Join-Path $EvidenceDir "metrics-removed-ac04.txt") -Encoding UTF8
    if (-not $hpaList -or ($hpaList | Where-Object { $_.available -eq $true })) {
      throw "AC-04 FAILED: HPA should NOT be available when metrics-server is scaled to 0! Output: $ac04Text"
    }
    Write-Host "[PASS] AC-04: HPA marked evidence_unavailable with metrics-server removed."
  } finally {
    & kubectl --context $Context -n kube-system scale deployment metrics-server --replicas=1
    & kubectl --context $Context -n kube-system rollout status deployment/metrics-server --timeout=120s
  }

  Write-Host ""
  Write-Host "============================================================================"
  Write-Host "[PASS] ALL SP-05 Kind E2E checks succeeded!"
  Write-Host "Evidence written to: $EvidenceDir"
  Write-Host "Remember to capture a dashboard screenshot as docs\evidence\dashboard.png"
  Write-Host "============================================================================"
} finally {
  if ($pf -and -not $pf.HasExited) {
    Stop-Process -Id $pf.Id -Force -ErrorAction SilentlyContinue
  }
}
