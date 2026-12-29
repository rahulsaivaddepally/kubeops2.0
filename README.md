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

```bash
# Python backend & multi-agent tests (from repository root)
pytest -v

# React dashboard tests (requires Node 20+)
cd frontend && npm test
```
