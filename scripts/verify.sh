#!/usr/bin/env bash
# ============================================================================
# Verify deployment health AND prove least-privilege RBAC boundaries.
# ============================================================================
set -euo pipefail

echo "=== Pods in k8s-ops ==="
kubectl -n k8s-ops get pods -o wide

echo ""
echo "=== Pods in dev-team (remediation allowed) ==="
kubectl -n dev-team get pods -o wide

echo ""
echo "=== Pods in test-team (READ-ONLY / protected) ==="
kubectl -n test-team get pods -o wide

echo ""
echo "=== RBAC Verification: k8s-ops-discovery (read-only) ==="
echo -n "Can GET pods in test-team? (expected: yes) -> "
kubectl auth can-i get pods -n test-team --as=system:serviceaccount:k8s-ops:k8s-ops-discovery || true

echo -n "Can PATCH deployments in dev-team? (expected: no) -> "
kubectl auth can-i patch deployments -n dev-team --as=system:serviceaccount:k8s-ops:k8s-ops-discovery || true

echo ""
echo "=== RBAC Verification: k8s-ops-remediator (dev-team patch only) ==="
echo -n "Can PATCH deployments in dev-team? (expected: yes) -> "
kubectl auth can-i patch deployments -n dev-team --as=system:serviceaccount:k8s-ops:k8s-ops-remediator || true

echo -n "Can PATCH deployments in test-team? (expected: no) -> "
kubectl auth can-i patch deployments -n test-team --as=system:serviceaccount:k8s-ops:k8s-ops-remediator || true

echo -n "Can DELETE deployments in dev-team? (expected: no) -> "
kubectl auth can-i delete deployments -n dev-team --as=system:serviceaccount:k8s-ops:k8s-ops-remediator || true

echo -n "Can GET secrets in dev-team? (expected: no) -> "
kubectl auth can-i get secrets -n dev-team --as=system:serviceaccount:k8s-ops:k8s-ops-remediator || true

echo ""
echo "=== Services & Ingress ==="
kubectl -n k8s-ops get svc,ingress
