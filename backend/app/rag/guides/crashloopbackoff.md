# Troubleshooting Guide: CrashLoopBackOff

## Summary
`CrashLoopBackOff` is a **restart symptom**, not a root cause. Kubernetes repeatedly restarts a container that exits non-zero or fails its liveness probe with exponential backoff.

## Evidence to Check
- `lastState.terminated.exitCode` and `reason` (e.g. `1` app error, `126/127` missing binary, `137` SIGKILL/OOM).
- **Previous** container logs (`kubectl logs --previous`).
- Warning events (`Unhealthy` liveness probe failures, `BackOff`).

## Safe Remediation
- Fix the specific root cause confirmed by logs (e.g. flip `CRASH_ON_START=true` to `false` ONLY when logs explicitly confirm that flag caused exit).
- If logs show dependency connection failure, missing env var, or no actionable clue, **abstain** from automated patching and escalate with collected evidence.

## Verification
- Confirm rollout reaches desired ready replicas, restart count stabilizes at 0 on new pods, and Service `/health` returns HTTP 2xx.
