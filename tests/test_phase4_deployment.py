"""Phase 4 regression tests: RBAC identity separation, Postgres PGDATA, deploy scripts, CI OIDC guard, and single schema source."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


# --- 4.1: Separate discovery and remediation identities matching across raw manifests & Helm ---

def test_raw_backend_uses_discovery_sa_and_mounts_separate_remediator_token():
    dep = yaml.safe_load((ROOT / "kubernetes/backend/deployment.yaml").read_text(encoding="utf-8"))
    pod_spec = dep["spec"]["template"]["spec"]
    assert pod_spec["serviceAccountName"] == "k8s-ops-discovery"

    env = {e["name"]: e.get("value") for e in (pod_spec["containers"][0].get("env") or [])}
    assert env.get("REMEDIATION_TOKEN_PATH") == "/var/run/secrets/remediator/token"

    rem_docs = list(yaml.safe_load_all((ROOT / "kubernetes/rbac/remediation-rbac.yaml").read_text(encoding="utf-8")))
    assert any(
        d and d.get("kind") == "Secret" and d.get("metadata", {}).get("name") == "k8s-ops-remediator-token"
        for d in rem_docs
    )


def test_helm_rbac_and_deployment_match_raw_two_identity_design():
    helm_rbac = (ROOT / "helm/application/templates/rbac.yaml").read_text(encoding="utf-8")
    helm_dep = (ROOT / "helm/application/templates/backend-deployment.yaml").read_text(encoding="utf-8")

    assert "name: k8s-ops-discovery" in helm_rbac
    assert "name: k8s-ops-remediator" in helm_rbac
    assert "k8s-ops-remediator-token" in helm_rbac
    assert "metrics.k8s.io" in helm_rbac
    assert "serviceAccountName: k8s-ops-discovery" in helm_dep
    assert "REMEDIATION_TOKEN_PATH" in helm_dep


# --- 4.2: Failure scenario helper script substitutes ECR image repo/tag ---

def test_deploy_scenarios_script_exists_and_substitutes_ecr():
    script = ROOT / "scripts/deploy-scenarios.sh"
    assert script.exists(), "scripts/deploy-scenarios.sh must exist"
    text = script.read_text(encoding="utf-8")
    assert "YOUR_AWS_ACCOUNT_ID" in text
    assert "AWS_ACCOUNT_ID" in text
    assert "scenario-1-crashloop.yaml" in text
    assert "scenario-4-oomkilled.yaml" in text


# --- 4.3: Postgres PGDATA subdirectory & deploy.sh does not auto-apply placeholder secret ---

def test_postgres_sets_pgdata_subdirectory():
    docs = list(yaml.safe_load_all((ROOT / "kubernetes/database/postgres.yaml").read_text(encoding="utf-8")))
    sts = next(d for d in docs if d and d.get("kind") == "StatefulSet")
    container = sts["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e.get("value") for e in (container.get("env") or [])}
    assert env.get("PGDATA") == "/var/lib/postgresql/data/pgdata"


def test_deploy_sh_refuses_missing_secret_instead_of_applying_placeholder():
    deploy_sh = (ROOT / "scripts/deploy.sh").read_text(encoding="utf-8")
    assert "kubectl apply -f kubernetes/backend/secret.example.yaml" not in deploy_sh
    assert "exit 1" in deploy_sh


# --- 4.4: Document non-aws-cli kubeconfig method clearly for Docker Compose ---

def test_compose_k8s_documents_no_aws_cli_bearer_token_method():
    override = (ROOT / "docker-compose.k8s.yml").read_text(encoding="utf-8")
    assert "aws eks get-token" in override.lower() or "serviceaccount" in override.lower()


# --- 4.5: CI build-and-push skips cleanly when AWS_GITHUB_OIDC_ROLE_ARN is unset ---

def test_ci_push_job_checks_and_skips_when_oidc_role_unset():
    workflow = yaml.safe_load((ROOT / ".github/workflows/build-and-push.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["build-and-push"]["steps"]
    assert any(s.get("id") == "check-oidc" for s in steps), "build-and-push must check OIDC secret before configuring AWS"
    aws_step = next(s for s in steps if "configure-aws-credentials" in str(s.get("uses", "")))
    assert "check-oidc.outputs.configured == 'true'" in str(aws_step.get("if", ""))


# --- 4.6: Alembic is the single source of schema (no schema.sql mount, no create_all in init_db) ---

def test_alembic_is_single_source_of_schema():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "schema.sql" not in compose

    session_py = (ROOT / "backend/app/database/session.py").read_text(encoding="utf-8")
    init_fn = session_py.split("def init_db()")[1].split("def get_db()")[0]
    assert "create_all" not in init_fn
    assert "alembic" in init_fn.lower()
