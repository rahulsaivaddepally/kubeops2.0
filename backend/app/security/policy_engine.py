"""Deterministic Kubernetes manifest security and compliance policy engine.

Validates every proposed manifest BEFORE human approval and again inside the
remediation executor immediately before applying any patch.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import re

import yaml

from app.config import Settings, get_settings
from app.security.rbac import RBACGuard
from app.security.sanitizer import is_sensitive_key

DANGEROUS_CAPABILITIES = {"ALL", "SYS_ADMIN", "NET_ADMIN", "SYS_PTRACE", "SYS_MODULE", "DAC_OVERRIDE"}
GITOPS_KEY_PREFIXES = (
    "argocd.argoproj.io/",
    "fluxcd.io/",
    "kustomize.toolkit.fluxcd.io/",
    "helm.toolkit.fluxcd.io/",
)


def extract_image_registry(image: str) -> str:
    """Return the normalized registry host for a container image reference."""
    raw = (image or "").strip().split("@", 1)[0]
    first_segment = raw.split("/", 1)[0] if "/" in raw else ""
    if first_segment and ("." in first_segment or ":" in first_segment or first_segment == "localhost"):
        return first_segment.lower()
    if "/" in raw and first_segment == "k8s-ops":
        return "k8s-ops"
    return "docker.io"


def is_gitops_managed(manifest: Dict[str, Any]) -> Optional[str]:
    """Return the matching GitOps annotation/label key if workload is GitOps-managed."""
    metadata = manifest.get("metadata") or {}
    for bucket in (metadata.get("annotations") or {}, metadata.get("labels") or {}):
        for key in bucket.keys():
            key_s = str(key)
            if key_s.startswith(GITOPS_KEY_PREFIXES):
                return key_s
    return None


def parse_cpu_millicores(value: str | int | float | None) -> Optional[int]:
    """Parse Kubernetes CPU string (e.g. '250m', '1', '0.5') to integer millicores."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw.endswith("m"):
        return int(float(raw[:-1]))
    return int(float(raw) * 1000)


def parse_memory_mi(value: str | int | float | None) -> Optional[int]:
    """Parse Kubernetes memory string (e.g. '128Mi', '1Gi', '512M') to integer MiB."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([KMGTE]i?)?", raw)
    if not match:
        return None
    num = float(match.group(1))
    unit = match.group(2) or ""
    factors = {
        "": 1 / (1024 * 1024),
        "Ki": 1 / 1024,
        "Mi": 1,
        "Gi": 1024,
        "Ti": 1024 * 1024,
        "K": 1000 / (1024 * 1024),
        "M": (1000 * 1000) / (1024 * 1024),
        "G": (1000 * 1000 * 1000) / (1024 * 1024),
    }
    return int(num * factors.get(unit, 1))


@dataclass
class PolicyViolation:
    rule: str
    severity: str  # critical | high | medium
    message: str

    def to_dict(self) -> Dict[str, str]:
        return {"rule": self.rule, "severity": self.severity, "message": self.message}


@dataclass
class PolicyResult:
    passed: bool
    violations: List[PolicyViolation] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "violations": [v.to_dict() for v in self.violations],
            "warnings": self.warnings,
        }


class PolicyEngine:
    """Checks security posture, RBAC namespace scope, and resource bounds."""

    def __init__(self, settings: Settings | None = None, rbac: RBACGuard | None = None):
        self.settings = settings or get_settings()
        self.rbac = rbac or RBACGuard(self.settings)

    def validate_manifest_yaml(self, yaml_text: str, target_namespace: Optional[str] = None) -> PolicyResult:
        violations: List[PolicyViolation] = []
        warnings: List[str] = []

        if not yaml_text or not yaml_text.strip():
            return PolicyResult(
                passed=False,
                violations=[PolicyViolation("EMPTY_MANIFEST", "critical", "Proposed YAML manifest is empty.")],
            )

        try:
            manifest = yaml.safe_load(yaml_text)
        except yaml.YAMLError as exc:
            return PolicyResult(
                passed=False,
                violations=[PolicyViolation("INVALID_YAML", "critical", f"Invalid YAML syntax: {exc}")],
            )

        if not isinstance(manifest, dict):
            return PolicyResult(
                passed=False,
                violations=[PolicyViolation("INVALID_MANIFEST_ROOT", "critical", "YAML manifest must be a mapping object.")],
            )

        return self.validate_manifest_dict(manifest, target_namespace=target_namespace, warnings=warnings)

    def validate_manifest_dict(
        self,
        manifest: Dict[str, Any],
        target_namespace: Optional[str] = None,
        warnings: Optional[List[str]] = None,
    ) -> PolicyResult:
        violations: List[PolicyViolation] = []
        warn_list = list(warnings or [])

        kind = str(manifest.get("kind", "")).strip()
        metadata = manifest.get("metadata") or {}
        manifest_ns = str(metadata.get("namespace") or "").strip()
        namespace = str(target_namespace or manifest_ns).strip()

        if target_namespace and manifest_ns and manifest_ns != str(target_namespace).strip():
            violations.append(
                PolicyViolation(
                    "NAMESPACE_MISMATCH",
                    "critical",
                    (
                        f"Manifest metadata.namespace ('{manifest_ns}') does not match "
                        f"target namespace ('{target_namespace}')."
                    ),
                )
            )

        if not namespace:
            violations.append(
                PolicyViolation("MISSING_NAMESPACE", "high", "Manifest must explicitly specify metadata.namespace.")
            )
        else:
            decision = self.rbac.can_remediate(namespace=namespace, resource_kind=kind or "Unknown", verb="patch")
            if not decision.allowed:
                violations.append(PolicyViolation("RBAC_DENIED", "critical", decision.reason))

        if kind != "Deployment":
            violations.append(
                PolicyViolation(
                    "DISALLOWED_KIND",
                    "critical",
                    f"Only 'Deployment' manifests may be modified automatically; got '{kind or 'None'}'.",
                )
            )
            return PolicyResult(passed=False, violations=violations, warnings=warn_list)

        spec = manifest.get("spec") or {}
        template = spec.get("template") or {}
        pod_spec = template.get("spec") or {}

        # FR-05: Refuse direct patching on GitOps-managed workloads
        gitops_key = is_gitops_managed(manifest)
        if gitops_key:
            violations.append(
                PolicyViolation(
                    "GITOPS_MANAGED",
                    "critical",
                    (
                        f"Deployment is GitOps-managed (marker '{gitops_key}'). Direct cluster patching is "
                        "refused in this non-GitOps lab — submit a PR to the Git repository instead."
                    ),
                )
            )

        # NFR-02: Enforce lab replica cap
        replicas = spec.get("replicas")
        max_reps = int(getattr(self.settings, "max_replicas", 4))
        if replicas is not None and int(replicas) > max_reps:
            violations.append(
                PolicyViolation(
                    "REPLICA_CAP_EXCEEDED",
                    "high",
                    f"Deployment replicas ({replicas}) exceeds lab quota cap (MAX_REPLICAS={max_reps}).",
                )
            )

        # Pod-level host escape checks
        for flag in ("hostNetwork", "hostPID", "hostIPC"):
            if pod_spec.get(flag) is True:
                violations.append(
                    PolicyViolation(
                        f"FORBIDDEN_{flag.upper()}",
                        "critical",
                        f"Pod spec field '{flag}: true' is prohibited by security policy.",
                    )
                )

        # Check volumes for hostPath mounts
        for vol in pod_spec.get("volumes") or []:
            if isinstance(vol, dict) and "hostPath" in vol:
                violations.append(
                    PolicyViolation(
                        "FORBIDDEN_HOSTPATH",
                        "critical",
                        f"Volume '{vol.get('name', 'unnamed')}' uses forbidden hostPath mount.",
                    )
                )

        containers = pod_spec.get("containers") or []
        init_containers = pod_spec.get("initContainers") or []
        if not containers:
            violations.append(
                PolicyViolation("NO_CONTAINERS", "critical", "Deployment must define at least one container.")
            )

        pod_sec = pod_spec.get("securityContext") or {}
        all_containers = [
            (c, "container") for c in containers
        ] + [
            (c, "initContainer") for c in init_containers
        ] + [
            (c, "ephemeralContainer") for c in (pod_spec.get("ephemeralContainers") or [])
        ]
        for container, c_kind in all_containers:
            name = container.get("name", "unnamed")
            label = f"{c_kind} '{name}'"
            sec = container.get("securityContext") or {}

            if sec.get("privileged") is True:
                violations.append(
                    PolicyViolation(
                        "PRIVILEGED_CONTAINER",
                        "critical",
                        f"{label} must not run with privileged: true.",
                    )
                )

            if sec.get("allowPrivilegeEscalation") is True:
                violations.append(
                    PolicyViolation(
                        "PRIVILEGE_ESCALATION",
                        "high",
                        f"{label} must not enable allowPrivilegeEscalation: true.",
                    )
                )

            run_as_user = sec.get("runAsUser", pod_sec.get("runAsUser"))
            if run_as_user == 0:
                violations.append(
                    PolicyViolation(
                        "RUN_AS_ROOT",
                        "high",
                        f"{label} must not explicitly run as UID 0 (root).",
                    )
                )

            caps = (sec.get("capabilities") or {}).get("add") or []
            bad_caps = sorted({str(c).upper() for c in caps} & DANGEROUS_CAPABILITIES)
            if bad_caps:
                violations.append(
                    PolicyViolation(
                        "DANGEROUS_CAPABILITIES",
                        "critical",
                        f"{label} requests forbidden Linux capabilities: {', '.join(bad_caps)}.",
                    )
                )

            # Image tag warning & approved registry check
            image = str(container.get("image", ""))
            if not image:
                violations.append(
                    PolicyViolation("MISSING_IMAGE", "high", f"{label} has no container image.")
                )
            else:
                if image.endswith(":latest") or ":" not in image.split("/")[-1]:
                    warn_list.append(
                        f"{label} image '{image}' uses ':latest' or no explicit tag. Prefer pinned version tags in production."
                    )
                registry = extract_image_registry(image)
                approved = getattr(self.settings, "approved_registry_list", [])
                if approved and registry not in approved:
                    violations.append(
                        PolicyViolation(
                            "UNAPPROVED_REGISTRY",
                            "high",
                            f"{label} image registry '{registry}' is not in approved registries ({', '.join(approved)}).",
                        )
                    )

            # Secret-looking plaintext env check
            for env in container.get("env") or []:
                env_name = str(env.get("name", ""))
                env_value = env.get("value")
                if env_value and env_value != "[REDACTED]" and is_sensitive_key(env_name) and "valueFrom" not in env:
                    violations.append(
                        PolicyViolation(
                            "PLAINTEXT_SECRET_ENV",
                            "high",
                            f"{label} defines sensitive env var '{env_name}' as plaintext. Use valueFrom/Secrets Manager.",
                        )
                    )

            # Resource requests & limits checks (required for regular & init containers)
            if c_kind == "ephemeralContainer":
                continue

            resources = container.get("resources") or {}
            requests = resources.get("requests") or {}
            limits = resources.get("limits") or {}

            if not requests.get("cpu") or not requests.get("memory"):
                violations.append(
                    PolicyViolation(
                        "MISSING_RESOURCE_REQUESTS",
                        "high",
                        f"{label} must specify both CPU and memory resource requests.",
                    )
                )

            if not limits.get("cpu") or not limits.get("memory"):
                violations.append(
                    PolicyViolation(
                        "MISSING_RESOURCE_LIMITS",
                        "high",
                        f"{label} must specify both CPU and memory resource limits.",
                    )
                )

            cpu_limit_m = parse_cpu_millicores(limits.get("cpu"))
            if cpu_limit_m is not None and cpu_limit_m > self.settings.max_cpu_limit_millicores:
                violations.append(
                    PolicyViolation(
                        "CPU_LIMIT_EXCEEDED",
                        "high",
                        (
                            f"{label} CPU limit ({cpu_limit_m}m) exceeds policy maximum "
                            f"({self.settings.max_cpu_limit_millicores}m)."
                        ),
                    )
                )

            mem_limit_mi = parse_memory_mi(limits.get("memory"))
            if mem_limit_mi is not None and mem_limit_mi > self.settings.max_memory_limit_mi:
                violations.append(
                    PolicyViolation(
                        "MEMORY_LIMIT_EXCEEDED",
                        "high",
                        (
                            f"{label} memory limit ({mem_limit_mi}Mi) exceeds policy maximum "
                            f"({self.settings.max_memory_limit_mi}Mi)."
                        ),
                    )
                )

            cpu_req_m = parse_cpu_millicores(requests.get("cpu"))
            if cpu_req_m is not None and cpu_limit_m is not None and cpu_req_m > cpu_limit_m:
                violations.append(
                    PolicyViolation(
                        "CPU_REQUEST_GT_LIMIT",
                        "high",
                        f"{label} CPU request ({cpu_req_m}m) cannot exceed limit ({cpu_limit_m}m).",
                    )
                )

            mem_req_mi = parse_memory_mi(requests.get("memory"))
            if mem_req_mi is not None and mem_limit_mi is not None and mem_req_mi > mem_limit_mi:
                violations.append(
                    PolicyViolation(
                        "MEMORY_REQUEST_GT_LIMIT",
                        "high",
                        f"{label} memory request ({mem_req_mi}Mi) cannot exceed limit ({mem_limit_mi}Mi).",
                    )
                )

        # Reject nodeSelector targeting invalid/non-existent demo labels if empty key
        node_selector = pod_spec.get("nodeSelector") or {}
        if any(not str(k).strip() for k in node_selector.keys()):
            violations.append(
                PolicyViolation("INVALID_NODE_SELECTOR", "medium", "nodeSelector contains an empty key.")
            )

        return PolicyResult(passed=len(violations) == 0, violations=violations, warnings=warn_list)
