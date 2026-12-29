#!/usr/bin/env bash
# ============================================================================
# Deploy one or all failure scenarios into `dev-team` with real ECR images.
# Usage:
#   export AWS_ACCOUNT_ID=123456789012
#   export AWS_REGION=us-east-1
#   export IMAGE_TAG=1.0.0
#   ./scripts/deploy-scenarios.sh all      # or: 1 | 2 | 3 | 4
# ============================================================================
set -euo pipefail

SCENARIO="${1:-all}"
AWS_REGION="${AWS_REGION:-us-east-1}"
AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-}"
IMAGE_TAG="${IMAGE_TAG:-1.0.0}"

apply_with_ecr() {
  local file="$1"
  if grep -q "YOUR_AWS_ACCOUNT_ID" "$file"; then
    if [[ -z "$AWS_ACCOUNT_ID" ]]; then
      echo "ERROR: Set AWS_ACCOUNT_ID before deploying '$file' (example: export AWS_ACCOUNT_ID=123456789012)"
      exit 1
    fi
    local ecr="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
    sed "s|YOUR_AWS_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com/k8s-ops-sample-app:1.0.0|${ecr}/k8s-ops-sample-app:${IMAGE_TAG}|g" \
      "$file" | kubectl apply -f -
  else
    kubectl apply -f "$file"
  fi
}

case "$SCENARIO" in
  1) apply_with_ecr kubernetes/failure-scenarios/scenario-1-crashloop.yaml ;;
  2) apply_with_ecr kubernetes/failure-scenarios/scenario-2-imagepull.yaml ;;
  3) apply_with_ecr kubernetes/failure-scenarios/scenario-3-pending.yaml ;;
  4) apply_with_ecr kubernetes/failure-scenarios/scenario-4-oomkilled.yaml ;;
  all)
    apply_with_ecr kubernetes/failure-scenarios/scenario-1-crashloop.yaml
    apply_with_ecr kubernetes/failure-scenarios/scenario-2-imagepull.yaml
    apply_with_ecr kubernetes/failure-scenarios/scenario-3-pending.yaml
    apply_with_ecr kubernetes/failure-scenarios/scenario-4-oomkilled.yaml
    ;;
  *)
    echo "Usage: $0 [1|2|3|4|all]"
    exit 1
    ;;
esac

echo "Scenario(s) applied. Check pods with: kubectl -n dev-team get pods"
