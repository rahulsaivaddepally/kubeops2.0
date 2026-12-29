# ============================================================================
# Reset all seeded failure scenarios in `dev-team` on `kind-kubeops`
# (preserves platform pods, sample-healthy-app, and test-team/protected-billing-api).
# ============================================================================
$ErrorActionPreference = "Stop"

$Context = "kind-kubeops"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$ScenarioDir = Join-Path $RepoRoot "kubernetes\kind\scenarios"

Write-Host "==> Removing seeded failure scenarios from dev-team on $Context..."
& kubectl --context $Context delete -f $ScenarioDir --ignore-not-found=true
if ($LASTEXITCODE -ne 0) { throw "Failed to delete scenario manifests." }

Write-Host "==> Remaining dev-team pods:"
& kubectl --context $Context -n dev-team get pods
