# AWS EKS Deployment Guide (Console + CloudShell Beginner Edition)

> **Important:** Nothing in this repository creates AWS resources automatically. Follow these steps manually in your own AWS account when you are ready. Always check AWS pricing (EKS control plane + EC2 worker nodes + ALB incur hourly charges) and delete resources when finished practicing.

---

## Step 1: Create ECR Repositories (AWS Management Console)

Amazon ECR stores your Docker container images privately.

1. Open **AWS Management Console** → search **ECR** → **Repositories** → **Create repository**.
2. Create these **3 private repositories** (keep Image Tag Mutability = `Mutable`, Scan on push = `Enabled`):
   - `k8s-ops-backend`
   - `k8s-ops-frontend`
   - `k8s-ops-sample-app`
3. Copy your **12-digit AWS Account ID** from the top-right account menu and your chosen region (example: `us-east-1`).

---

## Step 2: Create the EKS Cluster (AWS Management Console)

1. Search **EKS** → **Add cluster** → **Create**.
2. **Name:** `k8s-ops-cluster`
3. **Kubernetes version:** Select a current supported version (e.g. `1.31`).
4. **Cluster IAM role:** Create/select the standard EKS Cluster Role (`AmazonEKSClusterPolicy`).
5. **Networking:** Select a VPC with at least **2 subnets in different Availability Zones** and enable public + private endpoint access (for easy beginner learning with CloudShell).
6. Click **Next** through add-ons (keep CoreDNS, kube-proxy, VPC CNI) → **Create**. (Takes ~10–15 minutes.)

---

## Step 3: Create an EC2 Managed Node Group (AWS Management Console)

1. Once the cluster is **Active**, open it → **Compute** tab → **Add node group**.
2. **Name:** `k8s-ops-workers`
3. **Node IAM role:** Role with `AmazonEKSWorkerNodePolicy`, `AmazonEKS_CNI_Policy`, `AmazonEC2ContainerRegistryReadOnly`.
4. **Instance type:** `t3.medium` (recommended minimum for backend + frontend + Postgres + monitoring).
5. **Scaling:** Desired = `2`, Min = `1`, Max = `3`.
6. Click **Create**. (Takes ~3–5 minutes.)

---

## Step 4: Build & Push Docker Images (No Docker Daemon in CloudShell!)

**AWS CloudShell does NOT include a local Docker daemon**, so `docker build` will not work inside CloudShell. Use **one of these two methods**:

### Method A (Recommended): GitHub Actions with AWS IAM OIDC (Zero Static Keys!)
1. In **AWS IAM Console** → **Identity providers** → **Add provider**:
   - Type: `OpenID Connect`
   - Provider URL: `https://token.actions.githubusercontent.com`
   - Audience: `sts.amazonaws.com`
2. Create an IAM Role (e.g. `github-actions-ecr-push`) trusted by that OIDC provider scoped to your GitHub repo (`repo:YOUR_ORG/YOUR_REPO:*`), and attach `AmazonEC2ContainerRegistryPowerUser`.
3. In your GitHub repo → **Settings → Secrets and variables → Actions** → create secret:
   - `AWS_GITHUB_OIDC_ROLE_ARN` = ARN of that role.
4. Push to `main` (or trigger **Actions → CI & Build/Push to AWS ECR → Run workflow**). All 3 images are tested, built, and pushed to ECR automatically!

### Method B: AWS CodeBuild
1. Open **AWS CodeBuild** → **Create build project** connected to your GitHub repository.
2. Enable **Privileged** mode (required for Docker builds in CodeBuild).
3. Use a build environment image `aws/codebuild/standard:7.0`.
4. Attach ECR push permissions to the CodeBuild service role and run `./scripts/build-and-push.sh` inside the build.

*(If you have Docker Desktop on your own laptop, you can also run `./scripts/build-and-push.sh` locally.)*

---

## Step 5: Connect AWS CloudShell to Your EKS Cluster

Open **AWS CloudShell** (terminal icon `>_` in the top bar of the AWS Console).

### Connect `kubectl`
```bash
aws eks update-kubeconfig --region us-east-1 --name k8s-ops-cluster
kubectl get nodes
```
- **What/Why:** Configures `kubectl` inside CloudShell to talk to your EKS cluster.
- **Expected output:** Both `t3.medium` EC2 worker nodes show `STATUS = Ready`.

### Deploy the Platform
```bash
git clone https://github.com/YOUR_ORG/YOUR_REPO.git
cd YOUR_REPO
export AWS_ACCOUNT_ID=YOUR_12_DIGIT_ACCOUNT_ID
export AWS_REGION=us-east-1
export IMAGE_TAG=latest
chmod +x scripts/*.sh
./scripts/deploy.sh
```
- **What/Why:** Creates namespaces, least-privilege RBAC, PostgreSQL, backend, frontend, baseline sample apps, and Ingress.
- **Expected output:** Ends with `Deployment submitted! Run ./scripts/verify.sh...`.

### Verify Health & RBAC Boundaries
```bash
./scripts/verify.sh
```
- **Expected output:**
  - Pods in `k8s-ops`, `dev-team`, and `test-team` are `Running`.
  - `k8s-ops-discovery`: `get pods` in `test-team` → **`yes`**, `patch deployments` in `dev-team` → **`no`**
  - `k8s-ops-remediator`: `patch deployments` in `dev-team` → **`yes`**, `patch deployments` in `test-team` → **`no`**, `delete deployments` → **`no`**, `get secrets` → **`no`**

*(Note: `scripts/deploy.sh` intentionally refuses to auto-apply placeholder secrets; create `k8s-ops-backend-secrets` with a strong `DATABASE_URL` and `API_AUTH_TOKEN` first. Also verify Bedrock model access for `global.anthropic.claude-sonnet-4-6` in your target AWS region if switching `AI_PROVIDER=bedrock`.)*

---

## Step 6: Optional — Install Prometheus, Grafana & Metrics Server (CloudShell)

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo add metrics-server https://kubernetes-sigs.github.io/metrics-server/
helm repo update

helm upgrade --install metrics-server metrics-server/metrics-server \
  -n kube-system -f kubernetes/monitoring/values-metrics-server.yaml

helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  -n monitoring --create-namespace -f kubernetes/monitoring/values-kube-prometheus-stack.yaml

kubectl apply -f kubernetes/monitoring/grafana-dashboard-configmap.yaml
```

*(Note: Core diagnosis works even before you install Prometheus!)*

---

## Step 7: Deploy & Test the 4 Failure Scenarios in `dev-team`

Use `scripts/deploy-scenarios.sh` so `YOUR_AWS_ACCOUNT_ID` placeholders in Scenarios 1 and 4 are replaced with your real ECR repository URL:

```bash
export AWS_ACCOUNT_ID=YOUR_12_DIGIT_ACCOUNT_ID
export AWS_REGION=us-east-1      # or mx-central-1
export IMAGE_TAG=latest
./scripts/deploy-scenarios.sh all   # or: 1 | 2 | 3 | 4
```

Wait ~30–60 seconds, then check:
```bash
kubectl -n dev-team get pods
```
Open the dashboard, click **Run Diagnosis (dev-team)**, inspect the evidence & YAML diffs, approve a fix in **Approval Center**, and watch **Verification** confirm recovery!

Clean up the 4 failure scenarios when done:
```bash
./scripts/cleanup.sh
```

---

## Step 8: Deleting AWS Resources (Stop Charges!)

When finished practicing:
1. Run `./scripts/cleanup.sh --all` in CloudShell.
2. In **EKS Console**, delete the **node group** first, then delete the **EKS cluster**.
3. In **ECR Console**, delete the 3 repositories if no longer needed.
