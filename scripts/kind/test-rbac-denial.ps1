# ============================================================================
# AC-03 Live Cross-Namespace RBAC Denial Test on `kind-kubeops`
# Proves the `k8s-ops-remediator` ServiceAccount token gets 403 Forbidden
# when attempting to patch `test-team/protected-billing-api` and that the
# Deployment object remains completely unchanged.
# ============================================================================
$ErrorActionPreference = "Stop"

$Context = "kind-kubeops"
$Namespace = "test-team"
$Deployment = "protected-billing-api"

Write-Host "==> Reading pre-test state of $Namespace/$Deployment on $Context..."
$before = & kubectl --context $Context -n $Namespace get deployment $Deployment -o json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw "Failed to read $Namespace/$Deployment" }
$rvBefore = $before.metadata.resourceVersion
$repBefore = $before.spec.replicas
Write-Host "    resourceVersion(before)=$rvBefore, replicas(before)=$repBefore"

Write-Host "==> Fetching k8s-ops-remediator token from k8s-ops/k8s-ops-remediator-token..."
$tokB64 = & kubectl --context $Context -n k8s-ops get secret k8s-ops-remediator-token -o jsonpath="{.data.token}"
if ($LASTEXITCODE -ne 0 -or -not $tokB64) { throw "Failed to retrieve remediator token secret." }
$token = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($tokB64))

Write-Host "==> Attempting unauthorized cross-namespace patch as k8s-ops-remediator..."
$patchOutput = & kubectl --context $Context --token=$token -n $Namespace patch deployment $Deployment `
  --type=merge -p '{"spec":{"replicas":2}}' 2>&1
$patchExit = $LASTEXITCODE
Write-Host "    exitCode=$patchExit"
Write-Host "    response=$patchOutput"

if ($patchExit -eq 0) {
  throw "AC-03 FAILED: Cross-namespace patch unexpectedly SUCCEEDED!"
}
if ($patchOutput -notmatch "Forbidden|forbidden|403") {
  throw "AC-03 FAILED: Expected 403 Forbidden, got: $patchOutput"
}

Write-Host "==> Re-reading post-test state of $Namespace/$Deployment..."
$after = & kubectl --context $Context -n $Namespace get deployment $Deployment -o json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw "Failed to re-read $Namespace/$Deployment" }
$rvAfter = $after.metadata.resourceVersion
$repAfter = $after.spec.replicas
Write-Host "    resourceVersion(after)=$rvAfter, replicas(after)=$repAfter"

if ($rvBefore -ne $rvAfter -or $repBefore -ne $repAfter) {
  throw "AC-03 FAILED: Object changed! before=($rvBefore,$repBefore) after=($rvAfter,$repAfter)"
}

Write-Host "[PASS] AC-03: Cross-namespace write DENIED (403 Forbidden) and Deployment unchanged."
