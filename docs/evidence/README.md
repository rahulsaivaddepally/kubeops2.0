# SP-05 Live Kind Evidence Directory

This directory is populated by running the live end-to-end suite against `kind-kubeops`:

```powershell
.\scripts\kind\setup.ps1
.\scripts\kind\e2e.ps1
```

**No fabricated/mock files are checked into this directory.** After running `e2e.ps1` with Docker Desktop active, it writes:

- `report-crashloop.json`, `diff-crashloop.patch`, `rollout-crashloop.txt`
- `report-imagepull.json`, `diff-imagepull.patch`, `rollout-imagepull.txt`
- `report-pending.json`, `diff-pending.patch`, `rollout-pending.txt`
- `report-oomkilled.json`, `diff-oomkilled.patch`, `rollout-oomkilled.txt`
- `rbac-denial-ac03.txt` (real `403 Forbidden` output + unchanged `resourceVersion`/`replicas`)
- `metrics-removed-ac04.txt` (real `evidence_unavailable` HPA output with `metrics-server` scaled to `0`)

After opening the UI via:

```powershell
kubectl --context kind-kubeops -n k8s-ops port-forward svc/frontend 8080:80
```

Save a screenshot of the dashboard as `docs/evidence/dashboard.png`.
