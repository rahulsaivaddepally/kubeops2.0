# Troubleshooting Guide: Pending Pods

## Summary
A `Pending` pod has not been bound to any cluster node by `kube-scheduler`.

## Evidence to Check
- `FailedScheduling` warning events on the pod.
- Specific predicate reported: `node affinity/selector`, `Insufficient cpu`, `Insufficient memory`, `untolerated taint`, `unbound immediate PersistentVolumeClaims`, or `exceeded quota`.

## Safe Remediation
- Derive the cause strictly from `FailedScheduling` text; **abstain** when no clear evidence exists.
- Never blindly overwrite resources for PVC, taint, or quota issues.
- When removing an unsatisfiable `nodeSelector`, warn explicitly that **placement constraints are being relaxed**.
- Run `dry_run="All"` and ensure requests remain within namespace `ResourceQuota` and `LimitRange`.

## Verification
- Confirm pod is scheduled onto a node, reaches `Running` + `Ready`, and Service `/health` returns HTTP 2xx.
