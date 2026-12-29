# Architecture & Beginner Concepts Guide

Welcome! If you are new to DevOps, AWS, Kubernetes, Python APIs, or AI agents, start here. This guide explains **every technology and file** in plain English.

---

## 1. What Is This Project & Why Build It?

When applications run in Kubernetes, things break: a container keeps crashing (`CrashLoopBackOff`), someone pushed a typo in an image tag (`ImagePullBackOff`), a pod asks for more memory than any server has (`Pending`), or an app runs out of RAM (`OOMKilled`).

Normally an engineer manually runs dozens of `kubectl` commands, reads logs, compares YAML files, checks security rules, fixes the file, and checks recovery. **This platform automates the investigation and safely proposes a fix — while keeping a human firmly in charge before anything is changed.**

---

## 2. Core Concepts Explained Simply

| Term | Plain-English Meaning |
|------|-----------------------|
| **Docker** | Packages an app and everything it needs (Python, libraries, settings) into a portable box called a **container image** so it runs the same everywhere. |
| **Kubernetes (K8s)** | A system that runs, restarts, scales, and connects containers across one or more servers (called **nodes**). |
| **AWS EKS** | **Amazon Elastic Kubernetes Service** — AWS manages the Kubernetes control plane for you, and your containers run on EC2 worker nodes. |
| **Namespace** | A virtual folder inside Kubernetes that isolates teams and apps. Here: `k8s-ops` (our platform), `dev-team` (allowed to fix), `test-team` (read-only / protected). |
| **Pod & Deployment** | A **Pod** runs one or more containers. A **Deployment** tells Kubernetes how many replicas of a Pod to keep alive and what image/CPU/memory to use. |
| **FastAPI** | A modern, fast Python web framework that exposes **REST API endpoints** (URLs like `/api/cluster/overview`) for the React dashboard. |
| **AI Agent** | A focused Python module with one clear job (for example, "read cluster state" or "validate security rules"). Splitting work into agents makes the system safer and easier to test. |
| **LangGraph** | A library that connects agents into a **controlled step-by-step graph** with saved state, conditional branches, and a pause point for human approval. |
| **RBAC** | **Role-Based Access Control** — rules telling Kubernetes *who* can *read* or *modify* *which* resources in *which* namespace. |
| **Prometheus & Grafana** | **Prometheus** collects numeric time-series metrics (CPU, memory, restarts). **Grafana** draws dashboards and charts from Prometheus data. |

---

## 3. How the Six AI Agents Communicate

```mermaid
flowchart TD
    U[Operator clicks Run Diagnosis] --> A1["Agent 1: Discovery Agent\n(Namespaces, Pods, Events, Logs, YAML)"]
    A1 --> A2["Agent 2: Diagnostics Agent\n(Failure Type, Root Cause, Evidence, Severity)"]
    A2 --> A3["Agent 3: Capacity Agent\n(Requests/Limits + Optional Prometheus Metrics)"]
    A3 --> A4["Agent 4: Manifest Agent\n(Old vs Proposed YAML + Patch + Explanations)"]
    A4 --> A5["Agent 5: Policy Agent\n(RBAC, Security Rules, Resource Bounds)"]
    A5 -->|Blocked| FR[Final Report - No Changes]
    A5 -->|Passed| HA["Human Approval Gate\n(Paused & Saved in PostgreSQL)"]
    HA -->|Rejected| FR
    HA -->|Approved| EX["Isolated Remediation Executor\n(Re-checks Approval + RBAC + Policy)"]
    EX --> A6["Agent 6: Verification Agent\n(Rollout, Pod Readiness, Restarts, /health)"]
    A6 --> FR2[Final Recovery Report & Audit Log]
```

**How data flows:**
1. The **React dashboard** sends REST requests to **FastAPI** (never directly to Kubernetes!).
2. **FastAPI** calls the **LangGraph orchestrator** (`backend/app/orchestrator/workflow.py`).
3. LangGraph passes a shared state dictionary (`OperationsState`) from Agent 1 → Agent 5.
4. Every agent works on **real evidence** returned by the official Kubernetes Python client (or explicitly tagged `mock` data during local learning).
5. **Agent 5 (Policy Agent)** blocks any unsafe proposal (e.g., `privileged: true`, excessive memory, wrong namespace).
6. The workflow **pauses** and saves `state_snapshot` in **PostgreSQL** (`diagnostic_reports` table).
7. When a human clicks **Approve & Remediate** in the Approval Center, FastAPI saves an `ApprovalRecord`, calls the isolated **RemediationExecutor** (which re-checks approval, RBAC, and policy *again* server-side), applies the scoped `Deployment` patch, and runs **Agent 6 (Verification Agent)**.

---

## 4. Folder & File Guide

### Root
- `docker-compose.yml` — Starts PostgreSQL, backend, frontend, and sample-app locally with one command.
- `.env.example` — Template listing every configuration variable (safe to commit; never put real keys in `.env.example`).
- `.gitignore` — Keeps `.env`, virtualenvs, `node_modules`, and local `.db` files out of Git.

### `backend/app/`
- `main.py` — Creates the FastAPI app, initializes DB tables, sets CORS, registers API routes.
- `config.py` — Reads environment variables using Pydantic Settings.
- `logging_config.py` — Readable logs with automatic redaction of tokens, passwords, and AWS keys.
- `api/routes_health.py` — `/api/health`, `/api/health/ready`, `/api/system/info`.
- `api/routes_cluster.py` — Discovery endpoints for namespaces, deployments, pods, services, events, logs, metrics, and RBAC test checks.
- `api/routes_workflows.py` — Starts LangGraph diagnosis runs and returns reports + YAML diffs.
- `api/routes_approvals.py` — Lists pending approvals, approves/rejects recommendations, resumes remediation.
- `api/routes_history.py` — Returns diagnostic reports, incidents, remediations, verifications, and audit logs.
- `agents/discovery_agent.py` — Agent 1: gathers workloads, events, logs, manifests, requests/limits.
- `agents/diagnostics_agent.py` — Agent 2: detects CrashLoopBackOff, ImagePullBackOff, Pending, OOMKilled.
- `agents/capacity_agent.py` — Agent 3: analyzes CPU/memory and tags every value as `actual` vs `estimate`.
- `agents/manifest_agent.py` — Agent 4: builds corrected YAML & diffs (never applies changes).
- `agents/policy_agent.py` — Agent 5: validates proposals against security & RBAC policy.
- `agents/verification_agent.py` — Agent 6: checks rollout, pods, restarts, and `/health`.
- `orchestrator/state.py` & `orchestrator/workflow.py` — LangGraph state graph + PostgreSQL pause/resume.
- `kubernetes/cluster_client.py` — Official Kubernetes Python client + clearly labeled mock mode.
- `security/rbac.py` — Namespace-scoped access guard (`dev-team` writable, `test-team` read-only).
- `security/policy_engine.py` — Deterministic manifest security validator.
- `security/remediation_executor.py` — Isolated gatekeeper that executes approved Deployment patches.
- `security/sanitizer.py` — Redacts secrets from logs, env vars, and audit logs.
- `database/session.py`, `models.py`, `schemas.py` — SQLAlchemy engine, 8 ORM tables, and Pydantic schemas.
- `services/llm_service.py` — Supports `mock`, AWS Bedrock (`bedrock`), and external OpenAI-compatible APIs.
- `services/prometheus_service.py` — Optional Prometheus client (gracefully returns offline if unset).
- `services/audit_service.py` & `yaml_utils.py` — Audit writer and YAML diff helpers.

### `frontend/src/`
- `services/api.js` — All REST calls to FastAPI.
- `components/` — Sidebar/topbar `Layout`, `StatusBadge`, `LoadingState`, `ErrorState`, `EmptyState`, `YamlDiffViewer`, `WorkflowStepper`.
- `pages/` — `Overview`, `Workloads`, `Diagnostics`, `AIAnalysis`, `YamlRecommendations`, `ApprovalCenter`, `Verification`, `History`.

### `sample-app/`
- `app.py` — Small Python FastAPI service with `/health`, `/metrics`, `CRASH_ON_START`, and `ALLOCATE_MEMORY_MB` switches for safe failure demos.

### `kubernetes/`, `helm/`, `database/`, `scripts/`, `.github/`, `tests/`
- `kubernetes/namespaces/` — `k8s-ops`, `dev-team`, `test-team`, `monitoring`.
- `kubernetes/rbac/` — Separate read-only discovery Role/RoleBinding and `dev-team`-only remediation Role/RoleBinding.
- `kubernetes/failure-scenarios/` — 4 independent, low-resource YAML files for CrashLoopBackOff, ImagePullBackOff, Pending, and OOMKilled.
- `kubernetes/monitoring/` — Helm values for Prometheus/Grafana & Metrics Server + provisionable Grafana dashboard JSON.
- `helm/application/` — Configurable Helm chart for deploying backend/frontend/RBAC/ingress on EKS.
- `database/migrations/` — Alembic migrations (single source of schema truth).
- `scripts/` — Shell helpers for build/push, deploy, RBAC verify, and cleanup.
- `.github/workflows/build-and-push.yml` — Automated tests + AWS ECR push via secure OIDC.
- `tests/` & `backend/tests/` — Automated Pytest suites proving discovery, diagnostics, policy, RBAC denial, workflow pause/resume, and API endpoints.

---

## 5. How Human Approval & Recovery Verification Work

1. After Agent 5 finishes, the LangGraph node `human_approval` sets `status = "awaiting_approval"` and saves the complete state into PostgreSQL. **Nothing is modified.**
2. In the **Approval Center**, an operator inspects the exact YAML diff, policy status, and change explanations.
3. Clicking **Reject** records the rejection and closes the report cleanly with zero cluster changes.
4. Clicking **Approve & Remediate** inserts an `ApprovalRecord`, triggers `RemediationExecutor` (which re-checks approval, RBAC, and policy), patches the `Deployment`, runs **Agent 6 (Verification Agent)** to check replica readiness, pod phases, restarts, and `/health`, and saves a recovery report.

---

## 6. How Prometheus & Grafana Fit In

- **Optional:** The platform diagnoses all 4 failure scenarios using Kubernetes API events, statuses, and logs **even if Prometheus is not installed**.
- When installed via Helm (`kubernetes/monitoring/values-kube-prometheus-stack.yaml`), the Capacity Agent queries real CPU/memory usage and marks those values `actual` instead of `estimate`.
- Grafana automatically loads `kubernetes/monitoring/grafana-dashboard-configmap.yaml` showing CPU, memory, pod phases, container restarts, and deployment replica health.
