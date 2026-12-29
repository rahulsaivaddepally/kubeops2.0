# ============================================================================
# Seed ONE failure scenario into `dev-team` on `kind-kubeops`.
# Usage:
#   .\scripts\kind\seed.ps1 crashloop
#   .\scripts\kind\seed.ps1 imagepull
#   .\scripts\kind\seed.ps1 pending
#   .\scripts\kind\seed.ps1 oomkilled
# ============================================================================
param(
  [Parameter(Mandatory = $true)]
  [ValidateSet("crashloop", "imagepull", "pending", "oomkilled")]
  [string]$Scenario
)
$ErrorActionPreference = "Stop"

$Context = "kind-kubeops"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path

$map = @{
  crashloop = "kubernetes\kind\scenarios\scenario-1-crashloop.yaml"
  imagepull = "kubernetes\kind\scenarios\scenario-2-imagepull.yaml"
  pending   = "kubernetes\kind\scenarios\scenario-3-pending.yaml"
  oomkilled = "kubernetes\kind\scenarios\scenario-4-oomkilled.yaml"
}

$file = Join-Path $RepoRoot $map[$Scenario]
Write-Host "==> Seeding scenario '$Scenario' into dev-team on $Context..."
& kubectl --context $Context apply -f $file
if ($LASTEXITCODE -ne 0) { throw "Failed to apply $file" }

Write-Host "==> Current dev-team pods:"
& kubectl --context $Context -n dev-team get pods -o wide
