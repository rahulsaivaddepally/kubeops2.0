# ============================================================================
# SP-05 Kind Lab Setup Script (Windows PowerShell)
# Idempotent: creates `kind-kubeops`, builds & loads local images, generates
# runtime secrets, applies namespaces/RBAC/quotas/pgvector/backend/frontend,
# installs metrics-server + kube-prometheus-stack + Grafana dashboard, and
# waits for all rollouts.
#
# Usage:
#   .\scripts\kind\setup.ps1
# ============================================================================
$ErrorActionPreference = "Stop"

$ClusterName = "kubeops"
$Context = "kind-$ClusterName"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path

function Assert-Cmd([string]$Name) {
  if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
    throw "Required command '$Name' is not installed or not on PATH."
  }
}

function Invoke-Kubectl {
  param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Args)
  & kubectl --context $Context @Args
  if ($LASTEXITCODE -ne 0) {
    throw "kubectl failed: kubectl --context $Context $($Args -join ' ')"
  }
}

function Invoke-Helm {
  param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Args)
  & helm --kube-context $Context @Args
  if ($LASTEXITCODE -ne 0) {
    throw "helm failed: helm --kube-context $Context $($Args -join ' ')"
  }
}

function New-RandomSecret([int]$Length = 32) {
  $bytes = New-Object byte[] $Length
  [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  return ([Convert]::ToBase64String($bytes) -replace '[^A-Za-z0-9]', '').Substring(0, [Math]::Min(28, $Length))
}

Write-Host "==> Checking prerequisites..."
Assert-Cmd "docker"
Assert-Cmd "kind"
Assert-Cmd "kubectl"
Assert-Cmd "helm"

& docker info *> $null
if ($LASTEXITCODE -ne 0) {
  throw "Docker daemon is not running. Start Docker Desktop (WSL 2 backend) and re-run this script."
}

# 1. Create Kind cluster if not already present
$existing = & kind get clusters 2>$null
if (-not ($existing -contains $ClusterName)) {
  Write-Host "==> Creating Kind cluster '$ClusterName'..."
  & kind create cluster --name $ClusterName --config (Join-Path $RepoRoot "kubernetes\kind\kind-config.yaml")
  if ($LASTEXITCODE -ne 0) { throw "kind create cluster failed." }
} else {
  Write-Host "==> Kind cluster '$ClusterName' already exists; reusing."
}

# Confirm context exists and responds
Invoke-Kubectl cluster-info

# 2. Build local container images
Write-Host "==> Building local Docker images..."
& docker build -t k8s-ops-backend:kind (Join-Path $RepoRoot "backend")
if ($LASTEXITCODE -ne 0) { throw "Backend docker build failed." }

& docker build -t k8s-ops-frontend:kind (Join-Path $RepoRoot "frontend")
if ($LASTEXITCODE -ne 0) { throw "Frontend docker build failed." }

& docker build -t k8s-ops-sample-app:kind (Join-Path $RepoRoot "sample-app")
if ($LASTEXITCODE -ne 0) { throw "Sample-app docker build failed." }

# 3. Load local images into Kind nodes (no external registry required)
Write-Host "==> Loading images into Kind cluster '$ClusterName'..."
& kind load docker-image k8s-ops-backend:kind k8s-ops-frontend:kind k8s-ops-sample-app:kind --name $ClusterName
if ($LASTEXITCODE -ne 0) { throw "kind load docker-image failed." }

# 4. Namespaces, RBAC, Quotas, and Services
Write-Host "==> Applying namespaces, least-privilege RBAC, and quotas..."
Invoke-Kubectl apply -f (Join-Path $RepoRoot "kubernetes\namespaces\namespaces.yaml")
Invoke-Kubectl apply -f (Join-Path $RepoRoot "kubernetes\rbac\readonly-discovery-rbac.yaml")
Invoke-Kubectl apply -f (Join-Path $RepoRoot "kubernetes\rbac\remediation-rbac.yaml")
Invoke-Kubectl apply -f (Join-Path $RepoRoot "kubernetes\kind\quotas.yaml")
Invoke-Kubectl apply -f (Join-Path $RepoRoot "kubernetes\backend\service.yaml")
Invoke-Kubectl apply -f (Join-Path $RepoRoot "kubernetes\frontend\service.yaml")

# 5. Generate runtime secrets (never committed to Git)
$SecretsFile = Join-Path $RepoRoot ".kind-secrets.local"
if (Test-Path $SecretsFile) {
  $secretData = Get-Content $SecretsFile | ConvertFrom-Json
  $PgPass = $secretData.POSTGRES_PASSWORD
  $ApiToken = $secretData.API_AUTH_TOKEN
  $GrafanaPass = $secretData.GRAFANA_ADMIN_PASSWORD
  Write-Host "==> Reusing existing local runtime secrets from .kind-secrets.local"
} else {
  $PgPass = New-RandomSecret 32
  $ApiToken = New-RandomSecret 36
  $GrafanaPass = New-RandomSecret 24
  @{
    POSTGRES_PASSWORD      = $PgPass
    API_AUTH_TOKEN         = $ApiToken
    GRAFANA_ADMIN_PASSWORD = $GrafanaPass
  } | ConvertTo-Json | Set-Content -Path $SecretsFile -Encoding UTF8
  Write-Host "==> Generated fresh runtime secrets (saved to gitignored .kind-secrets.local)"
}

$DbUrl = "postgresql+psycopg://k8sops:${PgPass}@postgres.k8s-ops.svc.cluster.local:5432/k8sops"

Write-Host "==> Creating Kubernetes Secrets in k8s-ops..."
$pgSecretYaml = & kubectl --context $Context -n k8s-ops create secret generic postgres-credentials `
  --from-literal=POSTGRES_DB=k8sops `
  --from-literal=POSTGRES_USER=k8sops `
  --from-literal=POSTGRES_PASSWORD=$PgPass `
  --dry-run=client -o yaml
$pgSecretYaml | & kubectl --context $Context apply -f -
if ($LASTEXITCODE -ne 0) { throw "Failed to apply postgres-credentials secret." }

$beSecretYaml = & kubectl --context $Context -n k8s-ops create secret generic k8s-ops-backend-secrets `
  --from-literal=DATABASE_URL=$DbUrl `
  --from-literal=API_AUTH_TOKEN=$ApiToken `
  --from-literal=LLM_API_KEY="" `
  --dry-run=client -o yaml
$beSecretYaml | & kubectl --context $Context apply -f -
if ($LASTEXITCODE -ne 0) { throw "Failed to apply k8s-ops-backend-secrets secret." }

# 6. Deploy PostgreSQL (pgvector), platform backend/frontend, and sample apps
Write-Host "==> Deploying PostgreSQL (pgvector/pgvector:pg16)..."
Invoke-Kubectl apply -f (Join-Path $RepoRoot "kubernetes\kind\postgres.yaml")
Invoke-Kubectl -n k8s-ops rollout status statefulset/postgres --timeout=180s

Write-Host "==> Deploying KubeOps backend and frontend..."
Invoke-Kubectl apply -f (Join-Path $RepoRoot "kubernetes\kind\platform.yaml")
Invoke-Kubectl -n k8s-ops rollout status deployment/k8s-ops-backend --timeout=180s
Invoke-Kubectl -n k8s-ops rollout status deployment/k8s-ops-frontend --timeout=180s

Write-Host "==> Deploying sample healthy app (dev-team) and protected app (test-team)..."
Invoke-Kubectl apply -f (Join-Path $RepoRoot "kubernetes\kind\sample-apps.yaml")
Invoke-Kubectl -n dev-team rollout status deployment/sample-healthy-app --timeout=120s
Invoke-Kubectl -n test-team rollout status deployment/protected-billing-api --timeout=120s

# 7. Install metrics-server and lightweight kube-prometheus-stack + Grafana dashboard
Write-Host "==> Configuring Helm repositories..."
& helm repo add metrics-server https://kubernetes-sigs.github.io/metrics-server/ --force-update | Out-Null
& helm repo add prometheus-community https://prometheus-community.github.io/helm-charts --force-update | Out-Null
& helm repo update | Out-Null

Write-Host "==> Installing metrics-server (Kind insecure kubelet TLS)..."
Invoke-Helm upgrade --install metrics-server metrics-server/metrics-server `
  --namespace kube-system `
  -f (Join-Path $RepoRoot "kubernetes\kind\values-metrics-server.yaml") `
  --wait --timeout 180s

Write-Host "==> Installing lightweight Prometheus & Grafana..."
Invoke-Helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack `
  --namespace monitoring --create-namespace `
  -f (Join-Path $RepoRoot "kubernetes\kind\values-kube-prometheus-stack.yaml") `
  --set "grafana.adminPassword=$GrafanaPass" `
  --wait --timeout 300s

Invoke-Kubectl apply -f (Join-Path $RepoRoot "kubernetes\monitoring\grafana-dashboard-configmap.yaml")

Write-Host ""
Write-Host "============================================================================"
Write-Host "Kind lab '$Context' is READY!"
Write-Host "UI port-forward:"
Write-Host "  kubectl --context $Context -n k8s-ops port-forward svc/frontend 8080:80"
Write-Host "Open http://localhost:8080 and enter the X-API-Token from .kind-secrets.local"
Write-Host "Grafana port-forward:"
Write-Host "  kubectl --context $Context -n monitoring port-forward svc/kube-prometheus-stack-grafana 3000:80"
Write-Host "Seed one failure scenario:"
Write-Host "  .\scripts\kind\seed.ps1 crashloop   # or imagepull | pending | oomkilled"
Write-Host "============================================================================"
