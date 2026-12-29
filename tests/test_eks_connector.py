"""Tests for AWS Region + EKS Cluster discovery and live connection (no real AWS required)."""

import base64
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from botocore.exceptions import NoCredentialsError
from fastapi.testclient import TestClient

from app.config import get_settings
from app.kubernetes.cluster_client import reset_mock_cluster
from app.orchestrator.workflow import OperationsWorkflowOrchestrator
from app.services.eks_connector import EKSClusterConnector, generate_eks_bearer_token


def test_list_regions_includes_mx_central_1(test_settings, mock_client):
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=mock_client)
    connector = EKSClusterConnector(orch)
    codes = {r["code"] for r in connector.list_regions()}
    assert "mx-central-1" in codes
    assert "us-east-1" in codes


def test_list_eks_clusters_handles_missing_aws_credentials_gracefully(test_settings, mock_client):
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=mock_client)
    connector = EKSClusterConnector(orch)
    with patch("app.services.eks_connector.boto3.client") as mock_boto:
        mock_boto.return_value.get_paginator.side_effect = NoCredentialsError()
        res = connector.list_eks_clusters("mx-central-1")
    assert res["region"] == "mx-central-1"
    assert res["clusters"] == []
    assert "credentials" in res["error"].lower()


def test_list_namespaces_raises_on_401_unauthorized_instead_of_swallowing(test_settings):
    from kubernetes.client.exceptions import ApiException
    from app.kubernetes.cluster_client import KubernetesClusterClient
    from app.security.rbac import RBACGuard
    import pytest

    client = KubernetesClusterClient.__new__(KubernetesClusterClient)
    client.settings = test_settings
    client.rbac = RBACGuard(test_settings)
    client.is_mock = False
    client._core_api = MagicMock()
    client._core_api.list_namespace.side_effect = ApiException(status=401, reason="Unauthorized")

    with pytest.raises(PermissionError, match="401 Unauthorized"):
        client.list_namespaces()


def test_generate_eks_bearer_token_supports_readonly_credentials():
    from botocore.credentials import ReadOnlyCredentials

    ro_creds = ReadOnlyCredentials("AKIAFAKE", "FAKE", "TOKENTEST")
    with patch("app.services.eks_connector.boto3.session.Session") as mock_session_cls:
        sess = mock_session_cls.return_value
        sess.get_credentials.return_value = ro_creds
        sess.client.return_value.meta.service_model.service_id = "STS"
        sess._session.get_component.return_value = MagicMock()
        with patch("app.services.eks_connector.RequestSigner") as mock_signer:
            mock_signer.return_value.generate_presigned_url.return_value = "https://sts.eu-central-1.amazonaws.com/?sig=ok"
            token = generate_eks_bearer_token("quickbite-cluster", "eu-central-1")
    assert token.startswith("k8s-aws-v1.")


def test_generate_eks_bearer_token_returns_k8s_aws_v1_prefix():
    fake_creds = SimpleNamespace(access_key="AKIAFAKE", secret_key="FAKE", token=None)
    fake_creds.get_frozen_credentials = lambda: fake_creds
    with patch("app.services.eks_connector.boto3.session.Session") as mock_session_cls:
        sess = mock_session_cls.return_value
        sess.get_credentials.return_value = fake_creds
        sess.client.return_value.meta.service_model.service_id = "STS"
        sess._session.get_component.return_value = MagicMock()
        with patch("app.services.eks_connector.RequestSigner") as mock_signer:
            mock_signer.return_value.generate_presigned_url.return_value = "https://sts.mx-central-1.amazonaws.com/?sig=ok"
            token = generate_eks_bearer_token("my-eks", "mx-central-1")
    assert token.startswith("k8s-aws-v1.")
    decoded = base64.urlsafe_b64decode(token.split(".", 1)[1] + "==").decode("utf-8")
    assert "sts.mx-central-1.amazonaws.com" in decoded


def test_connect_and_disconnect_eks_cluster_swaps_orchestrator_client(test_settings, mock_client):
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=mock_client)
    connector = EKSClusterConnector(orch)

    fake_ca = base64.b64encode(b"FAKE-CA-CERT").decode("utf-8")
    with patch("app.services.eks_connector.boto3.client") as mock_boto, patch(
        "app.services.eks_connector._RefreshingEKSBearerApiClient.build_k8s_client"
    ) as mock_build, patch(
        "app.kubernetes.cluster_client.KubernetesClusterClient.list_namespaces",
        return_value=["microservices"],
    ):
        mock_boto.return_value.describe_cluster.return_value = {
            "cluster": {
                "endpoint": "https://ABC.gr7.mx-central-1.eks.amazonaws.com",
                "certificateAuthority": {"data": fake_ca},
                "status": "ACTIVE",
            }
        }
        mock_build.return_value = (MagicMock(), "/tmp/fake.crt")

        info = connector.connect_eks_cluster("mx-central-1", "demo-eks", readonly_namespaces=["microservices"])
        assert info["is_mock"] is False
        assert info["cluster_name"] == "demo-eks"
        assert info["region"] == "mx-central-1"
        assert orch.cluster_client.is_mock is False
        assert orch.discovery_agent.client is orch.cluster_client

        # Disconnect restores default mock client
        back = connector.disconnect_to_default()
        assert back["is_mock"] is True
        assert orch.cluster_client is mock_client


def test_eks_cluster_api_routes_require_token(tmp_path, monkeypatch):
    db_url = f"sqlite:///{(tmp_path / 'eks_api.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("K8S_MODE", "mock")
    monkeypatch.setenv("AI_PROVIDER", "mock")
    monkeypatch.setenv("API_AUTH_TOKEN", "eks-secret")
    monkeypatch.setenv("AUTO_MONITOR_ENABLED", "false")

    from app.api.deps import get_auto_monitor, get_eks_connector, get_orchestrator
    from app.database import session as db_session_module
    from app.main import app

    get_settings.cache_clear()
    get_orchestrator.cache_clear()
    get_auto_monitor.cache_clear()
    get_eks_connector.cache_clear()
    db_session_module.reconfigure_engine(db_url)
    reset_mock_cluster()

    headers = {"X-API-Token": "eks-secret"}
    with TestClient(app) as client:
        assert client.get("/api/clusters/regions").status_code == 401
        regions = client.get("/api/clusters/regions", headers=headers)
        assert regions.status_code == 200
        assert any(r["code"] == "mx-central-1" for r in regions.json()["regions"])

        active = client.get("/api/clusters/active", headers=headers)
        assert active.status_code == 200
        assert active.json()["is_mock"] is True
