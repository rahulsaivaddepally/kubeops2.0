# ============================================================================
# SP-05 Kind Lab Teardown Script (Windows PowerShell)
# Deletes ONLY the `kubeops` Kind cluster and local generated secrets file.
# ============================================================================
$ErrorActionPreference = "Stop"

$ClusterName = "kubeops"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$SecretsFile = Join-Path $RepoRoot ".kind-secrets.local"

if (-not (Get-Command kind -ErrorAction SilentlyContinue)) {
  throw "Required command 'kind' is not installed or not on PATH."
}

$existing = & kind get clusters 2>$null
if ($existing -contains $ClusterName) {
  Write-Host "==> Deleting Kind cluster '$ClusterName'..."
  & kind delete cluster --name $ClusterName
  if ($LASTEXITCODE -ne 0) { throw "kind delete cluster failed." }
} else {
  Write-Host "==> Kind cluster '$ClusterName' does not exist; nothing to delete."
}

if (Test-Path $SecretsFile) {
  Remove-Item $SecretsFile -Force
  Write-Host "==> Removed local runtime secrets file .kind-secrets.local"
}

Write-Host "Teardown complete."
