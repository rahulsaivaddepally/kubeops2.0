# Troubleshooting Guide: OOMKilled

## Summary
`OOMKilled` means the container exceeded its cgroup memory limit and the Linux kernel terminated it (`exitCode: 137`, `reason: OOMKilled`).

## Evidence to Check
- `lastState.terminated.reason == "OOMKilled"` and current pod is failing (do not flag healthy recovered pods).
- Configured memory request/limit vs. actual usage from Metrics Server or Prometheus (if available).
- `OOMKilling` warning events.

## Safe Remediation
- Raise the memory limit strictly above the killed limit (e.g. `128Mi` → `512Mi` for the demo workload) while staying within `MAX_MEMORY_LIMIT_MI` and namespace quota.
- **Do not** reduce workload memory settings (such as `ALLOCATE_MEMORY_MB`) to mask the underlying requirement.

## Verification
- Confirm pod runs steadily without `OOMKilled` terminations, desired replicas are ready, and Service `/health` returns HTTP 2xx.
