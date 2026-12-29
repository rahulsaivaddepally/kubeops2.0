# Step-by-Step Beginner Local Setup Guide

This guide walks you through running the platform on your own computer. **Every command tells you what it does, where to run it, why it is needed, what output to expect, and how to fix common errors.**

---

## Option A: Run Backend & Tests Locally with Python 3.12 (Recommended First Step on Windows)

### Command 1: Move into the `backend` folder
- **Where:** Windows PowerShell inside the project root (`KUBER`).
- **Command:**
  ```powershell
  cd backend
  ```
- **Why:** Backend dependencies and `app/` live inside `backend/`.
- **Expected output:** Your prompt ends with `\KUBER\backend>`.

### Command 2: Create a Python virtual environment
- **Where:** PowerShell in `KUBER\backend`.
- **Command:**
  ```powershell
  py -3.12 -m venv .venv
  ```
- **Why:** Creates an isolated Python folder so this project's packages do not conflict with other projects on your PC.
- **Expected output:** Returns silently with no error; a `.venv` folder appears.
- **Troubleshooting:** If `py -3.12` is not found, install Python 3.12 from https://www.python.org/downloads/ and check "Add Python to PATH".

### Command 3: Activate the virtual environment
- **Where:** PowerShell in `KUBER\backend`.
- **Command:**
  ```powershell
  .\.venv\Scripts\Activate.ps1
  ```
- **Why:** Tells PowerShell to use packages inside `.venv`.
- **Expected output:** Your prompt starts with `(.venv)`.
- **Troubleshooting:** If PowerShell says scripts are disabled, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once and retry.

### Command 4: Install Python packages
- **Where:** PowerShell in `KUBER\backend` with `(.venv)` active.
- **Command:**
  ```powershell
  pip install -r requirements.txt
  ```
- **Why:** Installs FastAPI, LangGraph, Kubernetes client, SQLAlchemy, Alembic, Pydantic, Pytest, etc.
- **Expected output:** Ends with `Successfully installed ...`.

### Command 5: Run automated tests
- **Where:** PowerShell from the **project root** (`cd ..` back to `KUBER`).
- **Command:**
  ```powershell
  cd ..
  pytest -v
  ```
- **Why:** Verifies all 6 AI agents, policy security rules, RBAC cross-namespace denial, LangGraph approval pause/resume, and FastAPI endpoints.
- **Expected output:** All tests show `PASSED` in green.

### Command 6: Start the FastAPI backend in Mock Demo Mode
- **Where:** PowerShell in `KUBER\backend` with `(.venv)` active.
- **Command:**
  ```powershell
  cd backend
  $env:K8S_MODE="mock"
  $env:AI_PROVIDER="mock"
  $env:DATABASE_URL="sqlite:///./k8s_ops.db"
  uvicorn app.main:app --reload --port 8000
  ```
- **Why:** Starts the REST API server using the built-in simulated cluster (all 4 failure scenarios in `dev-team` + protected app in `test-team`) and a local SQLite database file.
- **Expected output:** `Uvicorn running on http://127.0.0.1:8000`.
- **Verify:** Open http://localhost:8000/docs in your browser to see and test every API endpoint interactively!

---

## Option B: Run the React Dashboard Locally (Requires Node.js 20+)

1. Install Node.js 20 LTS from https://nodejs.org/.
2. Open a **second** terminal in `KUBER\frontend`:
   ```powershell
   npm install
   ```
   - **What/Why:** Downloads React, Vite, Recharts, and icons listed in `package.json`.
   - **Expected output:** `added ... packages` and a `node_modules` folder.
3. Start the Vite dev server:
   ```powershell
   npm run dev
   ```
   - **What/Why:** Launches the live dashboard and proxies `/api/*` requests to FastAPI on port `8000`.
   - **Expected output:** `Local: http://localhost:5173/`.
4. Open http://localhost:5173/ and click **Run Diagnosis (dev-team)** in the top right!

---

## Option C: Run Everything (Including PostgreSQL) with Docker Compose

1. Install **Docker Desktop** from https://www.docker.com/products/docker-desktop/.
2. In the project root (`KUBER`):
   ```powershell
   Copy-Item .env.example .env
   docker compose up --build
   ```
   - **What/Why:** Builds the backend, frontend, and sample-app Docker images and starts PostgreSQL 16. On startup, the backend automatically applies Alembic migrations (`alembic upgrade head`).
   - **Expected output:** Containers `k8sops-postgres`, `k8sops-backend`, `k8sops-frontend`, and `k8sops-sample-app` show healthy/started.
3. Visit http://localhost:8080 for the dashboard and http://localhost:8000/docs for the API.
4. Stop everything later with:
   ```powershell
   docker compose down
   ```

---

## Option D: Running Alembic Database Migrations (PostgreSQL)

- **Where:** `KUBER\backend` with `DATABASE_URL` pointing to your running PostgreSQL database.
- **Command:**
  ```powershell
  alembic upgrade head
  ```
- **Why:** Applies `database/migrations/versions/0001_initial_schema.py` safely and tracks schema versions.
- **Expected output:** `Running upgrade  -> 0001_initial_schema, Initial schema...`.
- **Troubleshooting:** If connection is refused, confirm PostgreSQL is running (`docker compose ps`) and `DATABASE_URL` matches your password.

---

## Switching from Mock Mode to Real AI Providers

Edit `.env` (never commit `.env` to Git):

- **AWS Bedrock:**
  ```env
  AI_PROVIDER=bedrock
  AWS_REGION=us-east-1
  BEDROCK_MODEL_ID=global.anthropic.claude-sonnet-4-6
  ```
  (On EKS, attach an IAM role via IRSA with `bedrock:InvokeModel` permission.)

- **External OpenAI-Compatible API:**
  ```env
  AI_PROVIDER=openai_compatible
  LLM_API_BASE_URL=https://api.openai.com/v1
  LLM_API_KEY=your-key-here
  LLM_MODEL=gpt-4o-mini
  ```
