# Troubleshooting Guide: Readiness Probe Failure

## Summary
A pod can be `Running` yet `Ready: False` when its container fails readiness probes. Kubernetes removes the pod IP from Service endpoints until readiness passes.

## Evidence to Check
- Container status (`phase=Running`, `state=running`, `ready=False`).
- `Unhealthy` warning events citing `Readiness probe failed` and HTTP status code (e.g. `503`).
- Container logs for dependency errors, slow initialization, or failing `/health` checks.

## Safe Remediation
- Inspect the `/health` endpoint dependency (database, config, startup delay) before modifying probe thresholds.
- Never mask a broken `/health` handler by deleting the readiness probe.

## Verification
- Confirm `ready=True` on all active pods, desired replicas match ready replicas, and Service `/health` returns HTTP 2xx.
