#!/usr/bin/env bash
# ============================================================================
# Deploy the Intelligent Kubernetes Operations Platform to AWS EKS.
# Usage:
#   export AWS_ACCOUNT_ID=123456789012
#   export AWS_REGION=us-east-1
#   export IMAGE_TAG=1.0.0
#   ./scripts/deploy.sh
# ============================================================================
set -euo pipefail

AWS_REGION="${AWS_REGION:-us-east-1}"
AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-}"
IMAGE_TAG="${IMAGE_TAG:-1.0.0}"
INSTALL_MONITORING="${INSTALL_MONITORING:-false}"

if [[ -z "$AWS_ACCOUNT_ID" ]]; then
  echo "ERROR: Set AWS_ACCOUNT_ID first (example: export AWS_ACCOUNT_ID=123456789012)"
  exit 1
fi

ECR="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"

echo "1/6 Applying namespaces..."
kubectl apply -f kubernetes/namespaces/namespaces.yaml

echo "2/6 Applying least-privilege namespace-scoped RBAC..."
kubectl apply -f kubernetes/rbac/readonly-discovery-rbac.yaml
kubectl apply -f kubernetes/rbac/remediation-rbac.yaml

echo "3/6 Applying PostgreSQL database (dev/demo StatefulSet)..."
kubectl apply -f kubernetes/database/postgres.yaml

echo "4/6 Applying backend & frontend ConfigMaps, Services, and Deployments..."
kubectl apply -f kubernetes/backend/configmap.yaml
if ! kubectl -n k8s-ops get secret k8s-ops-backend-secrets >/dev/null 2>&1; then
  echo "ERROR: Secret 'k8s-ops-backend-secrets' does not exist in namespace 'k8s-ops'."
  echo "Create it securely before deploying (do NOT apply placeholder secrets):"
  echo "  kubectl -n k8s-ops create secret generic k8s-ops-backend-secrets \\"
  echo "    --from-literal=DATABASE_URL='postgresql+psycopg://USER:PASS@postgres.k8s-ops.svc.cluster.local:5432/k8sops' \\"
  echo "    --from-literal=API_AUTH_TOKEN=\"\$(openssl rand -hex 24)\""
  echo "Or sync it from AWS Secrets Manager using External Secrets Operator."
  exit 1
fi

sed "s|YOUR_AWS_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com/k8s-ops-backend:1.0.0|${ECR}/k8s-ops-backend:${IMAGE_TAG}|g" \
  kubernetes/backend/deployment.yaml | kubectl apply -f -
kubectl apply -f kubernetes/backend/service.yaml

sed "s|YOUR_AWS_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com/k8s-ops-frontend:1.0.0|${ECR}/k8s-ops-frontend:${IMAGE_TAG}|g" \
  kubernetes/frontend/deployment.yaml | kubectl apply -f -
kubectl apply -f kubernetes/frontend/service.yaml

echo "5/6 Deploying baseline sample apps (dev-team healthy + test-team protected)..."
sed "s|YOUR_AWS_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com/k8s-ops-sample-app:1.0.0|${ECR}/k8s-ops-sample-app:${IMAGE_TAG}|g" \
  kubernetes/sample-app/deployment.yaml | kubectl apply -f -
kubectl apply -f kubernetes/sample-app/service.yaml

echo "6/6 Applying Ingress..."
kubectl apply -f kubernetes/ingress/ingress.yaml

if [[ "${INSTALL_MONITORING}" == "true" ]] && command -v helm >/dev/null 2>&1; then
  echo "Installing optional Prometheus, Grafana, and Metrics Server via Helm..."
  helm repo add prometheus-community https://prometheus-community.github.io/helm-charts || true
  helm repo add metrics-server https://kubernetes-sigs.github.io/metrics-server/ || true
  helm repo update
  helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
    -n monitoring --create-namespace -f kubernetes/monitoring/values-kube-prometheus-stack.yaml
  helm upgrade --install metrics-server metrics-server/metrics-server \
    -n kube-system -f kubernetes/monitoring/values-metrics-server.yaml
  kubectl apply -f kubernetes/monitoring/grafana-dashboard-configmap.yaml
fi

echo "Deployment submitted! Run ./scripts/verify.sh to check pod health and RBAC boundaries."
