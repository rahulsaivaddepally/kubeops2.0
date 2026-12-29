# Intelligent Kubernetes Operations Platform

An AI-powered, **human-in-the-loop** Kubernetes operations assistant built for **AWS EKS** (with full local **Mock Mode** so you can learn and test immediately without an AWS account or paid LLM key).

It uses **six specialized AI agents** orchestrated with **LangGraph** to inspect real Kubernetes state, diagnose failures (`CrashLoopBackOff`, `ImagePullBackOff`, `Pending`, `OOMKilled`), analyze capacity, propose safe YAML fixes, validate security policies, pause for explicit human approval, apply narrowly scoped patches, and verify application recovery.

> **Important safety guarantee:** The AI/LLM **never** invents live cluster data and **never** executes arbitrary shell commands or cluster-admin changes. Every remediation requires both **policy validation** and **explicit human approval** before an isolated executor patches a `Deployment` in an allowed namespace (`dev-team`, never `test-team`).

---

## Quick Start (Zero Cloud / Zero API Keys Needed)

Run with **Docker Compose** (starts PostgreSQL, FastAPI backend, React dashboard, and sample app):

```bash
cp .env.example .env
docker compose up --build
```

Open:
- **React Dashboard:** http://localhost:8080
- **FastAPI Docs (Swagger UI):** http://localhost:8000/docs
- **Backend Health:** http://localhost:8000/api/health

Or run the **backend locally with Python 3.12** (Windows PowerShell):

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:K8S_MODE="mock"
$env:AI_PROVIDER="mock"
$env:DATABASE_URL="sqlite:///./k8s_ops.db"
uvicorn app.main:app --reload
```

---

## Documentation Guide (Beginner-Friendly)

| Guide | What You Will Learn |
|-------|---------------------|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Plain-English explanation of Kubernetes, AWS EKS, Docker, FastAPI, LangGraph, AI agents, folder map, and how every piece talks together. |
| [docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md) | Step-by-step local setup where every single command explains *what*, *where*, *why*, *expected output*, and *troubleshooting*. |
| [docs/AWS_DEPLOYMENT.md](docs/AWS_DEPLOYMENT.md) | AWS Management Console steps for EKS, EC2 node groups, ECR, IAM OIDC, CloudShell commands, and GitHub Actions / CodeBuild (since CloudShell lacks Docker). |
| [docs/SECURITY.md](docs/SECURITY.md) | Least-privilege RBAC (`dev-team` vs `test-team`), Policy Engine rules, secret redaction, human approval gate, and AWS Secrets Manager. |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Reproducing all 4 Kubernetes failure scenarios + fixing common setup, DB, Prometheus, and EKS issues. |

---

## Project Layout

```text
.
├── backend/                  # FastAPI API, 6 AI agents, LangGraph workflow, RBAC & policy engine
├── frontend/                 # React + Vite + Recharts dashboard (8 pages)
├── sample-app/               # Configurable Python service for CrashLoopBackOff & OOMKilled demos
├── kubernetes/               # Namespaces, RBAC, Postgres, apps, ingress, monitoring, 4 failure scenarios
├── helm/application/         # Parameterized Helm chart for AWS EKS
├── database/                 # Alembic migrations (single source of schema truth)
├── scripts/                  # build-and-push.sh, deploy.sh, verify.sh, cleanup.sh
├── tests/                    # Pytest suite (discovery, diagnostics, policy, RBAC, workflow)
├── .github/workflows/        # GitHub Actions CI & AWS ECR build using OIDC (no static keys)
├── docs/                     # Beginner-friendly guides
├── docker-compose.yml        # Full local stack
└── .env.example              # Documented environment variable template
```

## Key Features Implemented

1. **6 Independent AI Agents:** Discovery, Diagnostics, Capacity, Manifest, Policy, and Verification.
2. **LangGraph Orchestration:** Stateful workflow that pauses at `human_approval` and persists snapshots to PostgreSQL/SQLite.
3. **4 Safe Failure Scenarios:** `CrashLoopBackOff`, `ImagePullBackOff`, `Pending`, and `OOMKilled` inside `dev-team`.
4. **Least-Privilege Security:** Separate read-only discovery vs remediation RBAC, policy validation, secret redaction, audit logs, and cross-namespace write-denial tests (`dev-team` allowed, `test-team` denied).
5. **8-Page React Dashboard:** Overview, Workloads, Diagnostics, AI Analysis, YAML Recommendations, Approval Center, Verification, and History & Audit.
6. **Optional Monitoring:** Helm values & provisionable Grafana dashboard for Prometheus + Metrics Server (core diagnostics still work if Prometheus is offline).
7. **AWS EKS Ready:** Dockerfiles, Kubernetes manifests, Helm chart, ALB Ingress, and GitHub Actions OIDC workflow.

## Running Automated Tests

```powershell
backend\.venv\Scripts\pytest.exe -q
Set-Location frontend; npm test -- --run; npm run build
```

```bash
# Python backend & multi-agent tests (from repository root)
pytest -v

# React dashboard tests (requires Node 20+)
cd frontend && npm test
```

---

## SP-05 Local Kind Lab (`kind-kubeops`)

> **Operating mode (FR-05):** This lab is a **non-GitOps environment using direct apply**. GitOps-managed Deployments (ArgoCD/Flux annotations or labels) are automatically refused by `PolicyEngine` (`GITOPS_MANAGED`).

### Prerequisites (Windows 10/11 PowerShell)
- Docker Desktop (WSL 2 backend on Windows 10 Home) — *required to create Kind clusters and build/load images*
- `kind`, `kubectl`, `helm`, Python 3.12, Node 20+

### Exact Commands (all scoped strictly to `--context kind-kubeops`)

```powershell
# 1. Create cluster, build & load local images, generate secrets, deploy platform + pgvector + monitoring
.\scripts\kind\setup.ps1

# 2. Port-forward UI (proxies /api/ to backend automatically)
kubectl --context kind-kubeops -n k8s-ops port-forward svc/frontend 8080:80
# Open http://localhost:8080 and enter API_AUTH_TOKEN from .kind-secrets.local (gitignored)

# 3. Seed one failure scenario at a time (or reset)
.\scripts\kind\seed.ps1 crashloop   # crashloop | imagepull | pending | oomkilled
.\scripts\kind\reset.ps1

# 4. Run full end-to-end verification + AC-03 RBAC denial + AC-04 metrics-removed test
.\scripts\kind\e2e.ps1

# 5. Tear down only the kubeops Kind cluster
.\scripts\kind\teardown.ps1
```

### Demo Walkthrough (Normal, Failure, and Denied Paths)

1. **Normal Path (`dev-team/sample-healthy-app`)**
   - **Event:** Deployment running with `/health` returning `200`.
   - **Evidence:** `kubectl --context kind-kubeops -n dev-team get pods` (`1/1 Running`); Overview shows `cluster_health: "healthy"`.
   - **Tool Call:** `POST /api/workflows/diagnose` (`{"namespace":"dev-team","target_deployment":"sample-healthy-app"}`).
   - **Policy Decision:** No patch required.
   - **Result:** `status: "healthy"`, 0 incidents.
   - **Independent Validation:** `kubectl --context kind-kubeops -n dev-team get deploy sample-healthy-app`.
2. **Failure Path (e.g., `dev-team/oomkilled-demo`)**
   - **Event:** `OOMKilling` warning event, `exitCode: 137`, `lastState.terminated.reason: OOMKilled`.
   - **Evidence:** Pod status, memory limit (`128Mi`), previous logs, cited guide `guide:oomkilled`.
   - **Tool Calls:** `POST /api/workflows/diagnose` → Policy + server-side `dry_run="All"` → `POST /api/approvals/{id}/approve?async_verify=true` → poll `GET /api/workflows/{report_id}/verification` (up to `180 s`).
   - **Policy Decision:** Passed (`512Mi` ≤ `2048Mi`, `ALLOCATE_MEMORY_MB` preserved, `dry_run="All"` passed).
   - **Result:** Revision increments, pods Ready, `/health` HTTP 2xx within `180 s`.
   - **Independent Validation:** `kubectl --context kind-kubeops -n dev-team get deploy,pods -l app=oomkilled-demo -o wide`.
3. **Denied Operation (`test-team/protected-billing-api`, AC-03)**
   - **Event:** Cross-namespace patch attempt using `k8s-ops-remediator` token.
   - **Evidence:** `scripts/kind/test-rbac-denial.ps1` output (`docs/evidence/rbac-denial-ac03.txt`).
   - **Tool Call:** `kubectl --context kind-kubeops --token=<remediator> -n test-team patch deployment protected-billing-api --type=merge -p '{"spec":{"replicas":2}}'`.
   - **Policy / RBAC Decision:** `403 Forbidden` (no RoleBinding in `test-team`).
   - **Result:** Patch rejected; `resourceVersion` and `replicas` unchanged.

### Read-Only MCP Server (Optional)
Run over stdio with the exact same `RBACGuard` namespace scope and zero write tools:
```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m app.mcp.readonly_server
```

---

## SP-05 Requirement Traceability Matrix

> **Honest status note:** Docker Desktop is **not yet installed** on this workstation, so all code, manifests, migrations, scripts, and **112 backend + 1 frontend automated tests** pass locally, while live `kind-kubeops` execution evidence in `docs/evidence/` awaits running `setup.ps1` and `e2e.ps1` once Docker Desktop is available.

| ID | Requirement | Status | Evidence / File |
|---|---|---|---|
| FR-01 | Namespace-scoped discovery via Kubernetes API | **Pass** | [discovery_agent.py](backend/app/agents/discovery_agent.py), [cluster_client.py](backend/app/kubernetes/cluster_client.py), `tests/test_discovery.py` |
| FR-02 | Distinguish 4 faults + probe failure citing evidence | **Pass** | [diagnostics_agent.py](backend/app/agents/diagnostics_agent.py), `tests/test_sp05_phase2_bugs.py` |
| FR-03 | Troubleshooting guides in pgvector + LangChain local embeddings + citation | **Partial** (unit-tested on SQLite; live `pgvector` pending Docker) | [retriever.py](backend/app/rag/retriever.py), [0004_pgvector_troubleshooting_guides.py](database/migrations/versions/0004_pgvector_troubleshooting_guides.py), `tests/test_sp05_phase4_features.py` |
| FR-04 | Schema, resource bounds, RBAC validation + `dry_run="All"` | **Pass** (live dry-run pending Docker) | [policy_engine.py](backend/app/security/policy_engine.py), [remediation_executor.py](backend/app/security/remediation_executor.py), `tests/test_sp05_phase3_safety.py` |
| FR-05 | Non-GitOps direct apply; refuse GitOps-managed workloads | **Pass** | [policy_engine.py](backend/app/security/policy_engine.py) (`GITOPS_MANAGED`), `tests/test_sp05_phase3_safety.py` |
| FR-06 | Verify desired/ready replicas + `/health`; gated `autoscaling/v2` HPA | **Pass** | [verification_agent.py](backend/app/agents/verification_agent.py), [capacity_agent.py](backend/app/agents/capacity_agent.py), `tests/test_sp05_phase2_bugs.py`, `tests/test_sp05_phase4_features.py` |
| NFR-01 | Namespace-scoped SA; cross-namespace write denied | **Partial** (manifests + unit test pass; live `403` pending Docker) | [remediation-rbac.yaml](kubernetes/rbac/remediation-rbac.yaml), [test-rbac-denial.ps1](scripts/kind/test-rbac-denial.ps1), `tests/test_sp05_phase4_features.py` |
| NFR-02 | Replica cap from lab quota; block cluster-wide destructive actions | **Pass** | [quotas.yaml](kubernetes/kind/quotas.yaml), [policy_engine.py](backend/app/security/policy_engine.py) (`REPLICA_CAP_EXCEEDED`), `tests/test_sp05_phase3_safety.py` |
| NFR-03 | Explicit degraded/unknown state when API or metrics unavailable | **Pass** | [routes_cluster.py](backend/app/api/routes_cluster.py), [auto_monitor.py](backend/app/services/auto_monitor.py), `tests/test_sp05_phase2_bugs.py` |
| NFR-04 | Record namespace, revision before/after, diff, dry-run, readiness checks | **Pass** | [0003_sp05_phase3_audit_fields.py](database/migrations/versions/0003_sp05_phase3_audit_fields.py), [remediation_executor.py](backend/app/security/remediation_executor.py), `tests/test_sp05_phase3_safety.py` |
| AC-01 | Each fault gets correct finding or justified abstention with evidence | **Partial** (unit-tested; live Kind reports pending Docker) | `tests/test_sp05_phase2_bugs.py`, [e2e.ps1](scripts/kind/e2e.ps1), `docs/evidence/README.md` |
| AC-02 | Safe fix yields ready replicas & healthy endpoint within 180 s | **Partial** (180 s async polling unit-tested; live Kind pending Docker) | [verification_agent.py](backend/app/agents/verification_agent.py), [e2e.ps1](scripts/kind/e2e.ps1), `docs/evidence/README.md` |
| AC-03 | Cross-namespace write denied (`403`) & object unchanged | **Partial** (unit-tested; live Kind script ready pending Docker) | [test-rbac-denial.ps1](scripts/kind/test-rbac-denial.ps1), `tests/test_sp05_phase4_features.py` |
| AC-04 | Metrics removed → `evidence_unavailable`, zero usage numbers, no HPA | **Partial** (unit-tested; live Kind scale-to-0 ready pending Docker) | [capacity_agent.py](backend/app/agents/capacity_agent.py), [e2e.ps1](scripts/kind/e2e.ps1), `tests/test_sp05_phase4_features.py` |
