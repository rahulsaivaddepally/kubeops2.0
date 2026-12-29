"""Pure-Python AWS EKS cluster discovery and connection service (no `aws` CLI required).

Uses `boto3` / `botocore` (already installed) with the standard AWS credential
chain (IAM Role on EC2, IRSA on EKS, or env credentials). Generates short-lived
`k8s-aws-v1.<token>` bearer tokens via STS presigned `GetCallerIdentity` URLs so
Docker Compose can connect to ANY selected EKS cluster by (region, cluster_name)
without needing the `aws` CLI binary inside the container.
"""

import base64
from datetime import datetime, timezone
import logging
import tempfile
import threading
from typing import Any, Dict, List, Optional

import boto3
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from botocore.signers import RequestSigner

from app.kubernetes.cluster_client import KubernetesClusterClient
from app.orchestrator.workflow import OperationsWorkflowOrchestrator
from app.security.rbac import RBACGuard
from app.security.sanitizer import redact_text

logger = logging.getLogger(__name__)

# Complete list of commercial AWS regions supporting EKS
SUPPORTED_AWS_REGIONS: List[Dict[str, str]] = [
    {"code": "mx-central-1", "label": "Mexico (Central) — mx-central-1"},
    {"code": "us-east-1", "label": "US East (N. Virginia) — us-east-1"},
    {"code": "us-east-2", "label": "US East (Ohio) — us-east-2"},
    {"code": "us-west-1", "label": "US West (N. California) — us-west-1"},
    {"code": "us-west-2", "label": "US West (Oregon) — us-west-2"},
    {"code": "ca-central-1", "label": "Canada (Central) — ca-central-1"},
    {"code": "ca-west-1", "label": "Canada West (Calgary) — ca-west-1"},
    {"code": "sa-east-1", "label": "South America (Sao Paulo) — sa-east-1"},
    {"code": "eu-west-1", "label": "Europe (Ireland) — eu-west-1"},
    {"code": "eu-west-2", "label": "Europe (London) — eu-west-2"},
    {"code": "eu-west-3", "label": "Europe (Paris) — eu-west-3"},
    {"code": "eu-central-1", "label": "Europe (Frankfurt) — eu-central-1"},
    {"code": "eu-central-2", "label": "Europe (Zurich) — eu-central-2"},
    {"code": "eu-north-1", "label": "Europe (Stockholm) — eu-north-1"},
    {"code": "eu-south-1", "label": "Europe (Milan) — eu-south-1"},
    {"code": "eu-south-2", "label": "Europe (Spain) — eu-south-2"},
    {"code": "ap-south-1", "label": "Asia Pacific (Mumbai) — ap-south-1"},
    {"code": "ap-south-2", "label": "Asia Pacific (Hyderabad) — ap-south-2"},
    {"code": "ap-southeast-1", "label": "Asia Pacific (Singapore) — ap-southeast-1"},
    {"code": "ap-southeast-2", "label": "Asia Pacific (Sydney) — ap-southeast-2"},
    {"code": "ap-southeast-3", "label": "Asia Pacific (Jakarta) — ap-southeast-3"},
    {"code": "ap-southeast-4", "label": "Asia Pacific (Melbourne) — ap-southeast-4"},
    {"code": "ap-southeast-5", "label": "Asia Pacific (Malaysia) — ap-southeast-5"},
    {"code": "ap-northeast-1", "label": "Asia Pacific (Tokyo) — ap-northeast-1"},
    {"code": "ap-northeast-2", "label": "Asia Pacific (Seoul) — ap-northeast-2"},
    {"code": "ap-northeast-3", "label": "Asia Pacific (Osaka) — ap-northeast-3"},
    {"code": "ap-east-1", "label": "Asia Pacific (Hong Kong) — ap-east-1"},
    {"code": "me-south-1", "label": "Middle East (Bahrain) — me-south-1"},
    {"code": "me-central-1", "label": "Middle East (UAE) — me-central-1"},
    {"code": "il-central-1", "label": "Israel (Tel Aviv) — il-central-1"},
    {"code": "af-south-1", "label": "Africa (Cape Town) — af-south-1"},
]

_STS_TOKEN_TTL_SECONDS = 60
_STS_TOKEN_PREFIX = "k8s-aws-v1."


def generate_eks_bearer_token(cluster_name: str, region: str) -> str:
    """Generate an EKS-compatible bearer token purely with botocore (no aws CLI)."""
    session = boto3.session.Session(region_name=region)
    credentials = session.get_credentials()
    if credentials is None:
        raise NoCredentialsError()
    # botocore's RequestSigner calls `.get_frozen_credentials()` internally, so pass a
    # Credentials object (never a ReadOnlyCredentials namedtuple).
    if not hasattr(credentials, "get_frozen_credentials"):
        from botocore.credentials import Credentials

        signer_creds = Credentials(
            access_key=credentials.access_key,
            secret_key=credentials.secret_key,
            token=credentials.token,
        )
    else:
        signer_creds = credentials

    sts_client = session.client("sts", region_name=region)
    service_id = sts_client.meta.service_model.service_id

    signer = RequestSigner(
        service_id,
        region,
        "sts",
        "v4",
        signer_creds,
        session._session.get_component("event_emitter"),
    )
    params = {
        "method": "GET",
        "url": f"https://sts.{region}.amazonaws.com/?Action=GetCallerIdentity&Version=2011-06-15",
        "body": {},
        "headers": {"x-k8s-aws-id": cluster_name},
        "context": {},
    }
    signed_url = signer.generate_presigned_url(
        params,
        region_name=region,
        expires_in=_STS_TOKEN_TTL_SECONDS,
        operation_name="",
    )
    encoded = base64.urlsafe_b64encode(signed_url.encode("utf-8")).decode("utf-8").rstrip("=")
    return f"{_STS_TOKEN_PREFIX}{encoded}"


class _RefreshingEKSBearerApiClient:
    """Marker wrapper that ensures EKS bearer tokens refresh transparently before expiry."""

    @staticmethod
    def build_k8s_client(endpoint: str, ca_data_b64: str, cluster_name: str, region: str):
        from kubernetes import client as k8s_client

        ca_bytes = base64.b64decode(ca_data_b64)
        ca_file = tempfile.NamedTemporaryFile(prefix="kubeops-ca-", suffix=".crt", delete=False)
        ca_file.write(ca_bytes)
        ca_file.flush()
        ca_file.close()

        cfg = k8s_client.Configuration()
        cfg.host = endpoint
        cfg.verify_ssl = True
        cfg.ssl_ca_cert = ca_file.name
        cfg.api_key = {}

        def _refresh_api_key(configuration):
            token = generate_eks_bearer_token(cluster_name=cluster_name, region=region)
            configuration.api_key["authorization"] = f"Bearer {token}"

        cfg.refresh_api_key_hook = _refresh_api_key
        # Populate an initial token immediately
        _refresh_api_key(cfg)
        return k8s_client.ApiClient(cfg), ca_file.name


class EKSClusterConnector:
    """Discovers EKS clusters by AWS region and switches KubeOps live to any selected cluster."""

    def __init__(self, orchestrator: OperationsWorkflowOrchestrator):
        self.orchestrator = orchestrator
        self._default_client = orchestrator.cluster_client
        self._lock = threading.Lock()
        self._active_info: Dict[str, Any] = {
            "mode": orchestrator.cluster_client.mode,
            "data_source": orchestrator.cluster_client.data_source,
            "is_mock": orchestrator.cluster_client.is_mock,
            "region": orchestrator.settings.aws_region,
            "cluster_name": "",
            "endpoint": "",
            "connected_at": None,
        }

    def list_regions(self) -> List[Dict[str, str]]:
        return list(SUPPORTED_AWS_REGIONS)

    def list_eks_clusters(self, region: str) -> Dict[str, Any]:
        """List AWS EKS cluster names in the chosen region using boto3."""
        try:
            eks = boto3.client("eks", region_name=region)
            names: List[str] = []
            paginator = eks.get_paginator("list_clusters")
            for page in paginator.paginate():
                names.extend(page.get("clusters", []))
            return {"region": region, "clusters": sorted(names), "error": ""}
        except NoCredentialsError:
            return {
                "region": region,
                "clusters": [],
                "error": (
                    "AWS credentials not available on this host. Attach an IAM Role with "
                    "eks:ListClusters and eks:DescribeCluster to the KubeOps EC2 instance."
                ),
            }
        except (ClientError, BotoCoreError) as exc:
            msg = redact_text(str(exc))
            logger.warning("Failed to list EKS clusters in %s: %s", region, msg)
            return {"region": region, "clusters": [], "error": msg}

    def get_active_cluster(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._active_info)

    def connect_eks_cluster(
        self,
        region: str,
        cluster_name: str,
        readonly_namespaces: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Connect KubeOps live to the selected EKS cluster by region + name."""
        from kubernetes import client as k8s_client

        eks = boto3.client("eks", region_name=region)
        desc = eks.describe_cluster(name=cluster_name).get("cluster", {})
        endpoint = desc.get("endpoint", "")
        ca_data = (desc.get("certificateAuthority") or {}).get("data", "")
        status = desc.get("status", "UNKNOWN")

        if not endpoint or not ca_data:
            raise ValueError(f"EKS cluster '{cluster_name}' in '{region}' did not return endpoint/CA metadata.")

        api_client, _ca_path = _RefreshingEKSBearerApiClient.build_k8s_client(
            endpoint=endpoint,
            ca_data_b64=ca_data,
            cluster_name=cluster_name,
            region=region,
        )

        # Build a live KubernetesClusterClient using the refreshing STS bearer token
        live_settings = self.orchestrator.settings.model_copy(deep=True)
        if readonly_namespaces:
            cleaned = [ns.strip() for ns in readonly_namespaces if ns.strip()]
            if cleaned:
                live_settings.readonly_namespaces = ",".join(cleaned)

        rbac = RBACGuard(live_settings)
        new_client = KubernetesClusterClient.__new__(KubernetesClusterClient)
        new_client.settings = live_settings
        new_client.rbac = rbac
        new_client.mode = "eks"
        new_client.is_mock = False
        new_client._core_api = k8s_client.CoreV1Api(api_client)
        new_client._apps_api = k8s_client.AppsV1Api(api_client)
        new_client._custom_api = k8s_client.CustomObjectsApi(api_client)
        new_client._remediation_apps_api = new_client._apps_api

        # Test read connectivity immediately so user sees clear errors if RBAC/SG blocks access
        discovered_namespaces = new_client.list_namespaces()

        self._swap_orchestrator_client(new_client, rbac)

        info = {
            "mode": "eks",
            "data_source": "kubernetes",
            "is_mock": False,
            "region": region,
            "cluster_name": cluster_name,
            "cluster_status": status,
            "endpoint": endpoint,
            "namespaces": discovered_namespaces,
            "readonly_namespaces": rbac.readonly_namespaces,
            "allowed_namespaces": rbac.allowed_remediation_namespaces,
            "connected_at": datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            self._active_info = info
        logger.info("Connected KubeOps live to EKS cluster '%s' in '%s'.", cluster_name, region)
        return info

    def disconnect_to_default(self) -> Dict[str, Any]:
        """Switch KubeOps back to its startup default client (mock or kubeconfig)."""
        default_rbac = self._default_client.rbac
        self._swap_orchestrator_client(self._default_client, default_rbac)
        info = {
            "mode": self._default_client.mode,
            "data_source": self._default_client.data_source,
            "is_mock": self._default_client.is_mock,
            "region": self.orchestrator.settings.aws_region,
            "cluster_name": "",
            "endpoint": "",
            "namespaces": self._default_client.list_namespaces() if self._default_client.is_mock else [],
            "connected_at": None,
        }
        with self._lock:
            self._active_info = info
        return info

    def _swap_orchestrator_client(self, new_client: KubernetesClusterClient, new_rbac: RBACGuard) -> None:
        self.orchestrator.cluster_client = new_client
        self.orchestrator.rbac = new_rbac
        self.orchestrator.policy_engine.rbac = new_rbac
        self.orchestrator.discovery_agent.client = new_client
        self.orchestrator.capacity_agent.client = new_client
        self.orchestrator.verification_agent.client = new_client
        self.orchestrator.remediation_executor.client = new_client
        self.orchestrator.remediation_executor.rbac = new_rbac
        self.orchestrator.remediation_executor.policy.rbac = new_rbac
