"""Phase 5 regression tests: workflow cleanup, config hygiene, Bedrock model ID, and UI feature checks."""

from pathlib import Path

from app.config import Settings
from app.orchestrator.workflow import OperationsWorkflowOrchestrator

ROOT = Path(__file__).resolve().parent.parent


# --- 5.1: Vitest test setup file registers ResizeObserver stub ---

def test_vitest_setup_file_defines_resize_observer():
    setup = ROOT / "frontend/src/test-setup.js"
    vite_cfg = (ROOT / "frontend/vite.config.js").read_text(encoding="utf-8")
    assert setup.exists()
    assert "ResizeObserver" in setup.read_text(encoding="utf-8")
    assert "test-setup.js" in vite_cfg


# --- 5.2: History page has Incidents & Verifications tabs plus filters ---

def test_history_page_has_incidents_verifications_and_filters():
    src = (ROOT / "frontend/src/pages/History.jsx").read_text(encoding="utf-8")
    assert "getHistoryIncidents" in src
    assert "getHistoryVerifications" in src
    assert "namespace" in src.lower()
    assert "severity" in src.lower()
    assert "outcome" in src.lower()


# --- 5.3: Approval Center confirm, per-item comments, failure banner, policy warnings, no full unmount ---

def test_approval_center_improvements():
    src = (ROOT / "frontend/src/pages/ApprovalCenter.jsx").read_text(encoding="utf-8")
    assert "commentsById" in src
    assert "confirm" in src.lower()
    assert "banner-danger" in src
    assert "policy_warnings" in src
    assert "loadedOnce" in src


# --- 5.4: Top-bar Run Diagnosis refreshes Diagnostics page even when already on it ---

def test_topbar_run_diagnosis_dispatches_refresh_event():
    layout = (ROOT / "frontend/src/components/Layout.jsx").read_text(encoding="utf-8")
    diag = (ROOT / "frontend/src/pages/Diagnostics.jsx").read_text(encoding="utf-8")
    assert "k8sops:diagnosis-created" in layout
    assert "k8sops:diagnosis-created" in diag


# --- 5.5: YamlDiffViewer uses real line diff (LCS / diff_text), not Set comparison ---

def test_yaml_diff_viewer_does_not_use_set_comparison():
    src = (ROOT / "frontend/src/components/YamlDiffViewer.jsx").read_text(encoding="utf-8")
    assert "new Set(" not in src
    assert "diffText" in src


# --- 5.6: AI Analysis report selector & YAML page error handling on report switch ---

def test_ai_analysis_selector_and_yaml_switch_error_handling():
    ai = (ROOT / "frontend/src/pages/AIAnalysis.jsx").read_text(encoding="utf-8")
    yaml_page = (ROOT / "frontend/src/pages/YamlRecommendations.jsx").read_text(encoding="utf-8")
    assert "<select" in ai
    assert "try {" in yaml_page.split("const loadYaml")[1].split("useEffect")[0]
    assert "catch (" in yaml_page.split("const loadYaml")[1].split("useEffect")[0]


# --- 5.7: Remove unused settings & unreachable remediation placeholder node ---

def test_unused_settings_and_placeholder_node_removed():
    assert "debug" not in Settings.model_fields
    assert "default_operator_name" not in Settings.model_fields
    assert not hasattr(OperationsWorkflowOrchestrator, "_node_remediation_placeholder")


# --- 5.8: Default Bedrock model ID is not EOL Claude 3.5 Sonnet v1 ---

def test_default_bedrock_model_is_not_eol():
    eol_id = "anthropic.claude-3-5-sonnet-20240620-v1:0"
    cfg = Settings(database_url="sqlite:///:memory:")
    assert cfg.bedrock_model_id != eol_id
    for rel in (
        ".env.example",
        "docker-compose.yml",
        "kubernetes/backend/configmap.yaml",
        "helm/application/values.yaml",
    ):
        assert eol_id not in (ROOT / rel).read_text(encoding="utf-8"), f"EOL model ID still in {rel}"
