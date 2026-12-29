# Troubleshooting Guide: ImagePullBackOff

## Summary
`ImagePullBackOff` / `ErrImagePull` occurs when the kubelet cannot pull the container image referenced in the Pod spec.

## Evidence to Check
- Exact container image repository and tag (`spec.template.spec.containers[*].image`).
- Pod warning events (`Failed`, `BackOff`, `manifest unknown`, `pull access denied`).
- Registry reachability, `imagePullPolicy`, and `imagePullSecrets`.

## Safe Remediation
- **Never guess** a replacement image in live clusters.
- Require the operator to supply a verified image from an **approved registry** (`APPROVED_REGISTRIES`), validate with `PolicyEngine` and server-side `dry_run="All"`, then approve before applying.

## Verification
- Confirm new pod pulls image successfully, reaches `Running` + `Ready`, and Service `/health` returns HTTP 2xx.
