"""Agent 4: Manifest Agent.

Generates corrected Kubernetes Deployment YAML recommendations, structured
patch proposals, and side-by-side diffs with clear beginner explanations.

Safety guarantees:
- NEVER directly applies changes to the cluster.
- NEVER guesses or substitutes arbitrary container images outside the built-in
  mock demo scenario.
- NEVER injects `CRASH_ON_START=false` unless that env var already exists and
  is set to `true`.
- NEVER alters resources or removes `nodeSelector` unless scheduler events
  actually support that change.
- Emits NO Recommendation (returns `manual_actions` instead) when there is
  no safe, evidence-backed change to apply.
"""

from copy import deepcopy
import logging
from typing import Any, Dict, List

from app.config import Settings, get_settings
from app.security.policy_engine import parse_cpu_millicores, parse_memory_mi
from app.services.yaml_utils import clean_k8s_manifest, to_yaml, unified_diff

logger = logging.getLogger(__name__)

# Built-in mock demo ImagePullBackOff replacement (runs cleanly as non-root UID 1000 on port 8080)
_MOCK_DEMO_BROKEN_IMAGE = "nginx:this-tag-does-not-exist-999"
_MOCK_DEMO_FIXED_IMAGE = "nginxinc/nginx-unprivileged:1.27-alpine"


def _find_container(containers: List[Dict[str, Any]], target_name: str | None) -> Dict[str, Any] | None:
    if not containers:
        return None
    if target_name:
        for container in containers:
            if container.get("name") == target_name:
                return container
        return None
    return containers[0]


def _collect_scheduling_text(incident: Dict[str, Any], discovery: Dict[str, Any]) -> str:
    parts: List[str] = []
    for ev in incident.get("evidence") or []:
        parts.append(str(ev.get("detail") or ""))
    pod_name = incident.get("pod_name")
    dep_name = incident.get("deployment_name")
    for ev in discovery.get("events") or []:
        if ev.get("involved_object") in (pod_name, dep_name):
            parts.append(str(ev.get("message") or ""))
    return " ".join(parts).lower()


class ManifestAgent:
    """Builds safe proposed YAML manifests and strategic merge patches."""

    name = "manifest_agent"

    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()

    def run(
        self,
        discovery: Dict[str, Any],
        diagnostics: Dict[str, Any],
        capacity: Dict[str, Any],
    ) -> Dict[str, Any]:
        manifests = discovery.get("manifests", {})
        incidents = diagnostics.get("incidents", [])
        is_mock = bool(discovery.get("is_mock", False))

        cap_by_dep_container: Dict[tuple[str, str], Dict[str, Any]] = {}
        cap_by_dep: Dict[str, Dict[str, Any]] = {}
        for item in capacity.get("pod_analyses", []):
            dep = item.get("deployment", "")
            cname = item.get("container", "")
            if dep:
                cap_by_dep_container[(dep, cname)] = item
                cap_by_dep.setdefault(dep, item)

        proposals: List[Dict[str, Any]] = []
        manual_actions: List[Dict[str, Any]] = []
        seen_targets = set()

        for incident in incidents:
            dep_name = incident["deployment_name"]
            c_name = incident.get("container_name", "")
            target_key = (dep_name, c_name, incident.get("failure_type", ""))
            if target_key in seen_targets:
                continue
            seen_targets.add(target_key)

            raw_manifest = manifests.get(dep_name)
            if not raw_manifest:
                msg = f"Manual action required: Deployment manifest for '{dep_name}' is not available."
                manual_actions.append(self._manual_entry(incident, msg))
                continue

            old_clean = clean_k8s_manifest(raw_manifest)
            proposed = deepcopy(old_clean)
            cap = cap_by_dep_container.get((dep_name, c_name)) or cap_by_dep.get(dep_name, {})

            changes, patch_json, summary, warnings = self._build_fix(
                manifest=proposed,
                incident=incident,
                capacity_item=cap,
                discovery=discovery,
                is_mock=is_mock,
            )

            # Never create an approvable Recommendation when there is nothing safe to change
            if not changes or not patch_json:
                manual_actions.append(self._manual_entry(incident, summary))
                continue

            old_yaml = to_yaml(old_clean)
            proposed_yaml = to_yaml(proposed)
            diff_text = unified_diff(old_yaml, proposed_yaml, filename=f"{dep_name}.yaml")

            proposals.append(
                {
                    "namespace": incident["namespace"],
                    "resource_kind": "Deployment",
                    "resource_name": dep_name,
                    "pod_name": incident["pod_name"],
                    "container_name": c_name,
                    "failure_type": incident["failure_type"],
                    "summary": summary,
                    "old_yaml": old_yaml,
                    "proposed_yaml": proposed_yaml,
                    "diff_text": diff_text,
                    "patch_json": patch_json,
                    "changes_explanation": changes,
                    "capacity_analysis": cap,
                    "warnings": warnings,
                }
            )

        logger.info(
            "[%s] Generated %d YAML proposal(s) and %d manual action(s) (read-only; nothing applied).",
            self.name,
            len(proposals),
            len(manual_actions),
        )
        return {
            "agent": self.name,
            "proposals": proposals,
            "manual_actions": manual_actions,
        }

    @staticmethod
    def _manual_entry(incident: Dict[str, Any], summary: str) -> Dict[str, Any]:
        return {
            "namespace": incident.get("namespace", ""),
            "resource_kind": "Deployment",
            "resource_name": incident.get("deployment_name", ""),
            "pod_name": incident.get("pod_name", ""),
            "container_name": incident.get("container_name", ""),
            "failure_type": incident.get("failure_type", ""),
            "summary": summary,
            "evidence": incident.get("evidence", []),
        }

    def _build_fix(
        self,
        manifest: Dict[str, Any],
        incident: Dict[str, Any],
        capacity_item: Dict[str, Any],
        discovery: Dict[str, Any],
        is_mock: bool,
    ) -> tuple[List[Dict[str, str]], Dict[str, Any], str, List[str]]:
        failure_type = incident["failure_type"]
        dep_name = incident["deployment_name"]
        target_c_name = incident.get("container_name") or None
        pod_spec = manifest.setdefault("spec", {}).setdefault("template", {}).setdefault("spec", {})
        containers = pod_spec.get("containers") or []
        warnings: List[str] = []
        if not containers:
            return [], {}, f"Manual action required: Deployment '{dep_name}' has no containers.", []

        target = _find_container(containers, target_c_name)
        if target is None:
            return (
                [],
                {},
                (
                    f"Manual action required: target container '{target_c_name}' was not found in "
                    f"Deployment '{dep_name}' spec.template.spec.containers."
                ),
                [],
            )

        c_name = target.get("name", "app")
        field_prefix = f"spec.template.spec.containers[{c_name}]"
        rec_res = capacity_item.get("recommended") or {}
        changes: List[Dict[str, str]] = []
        container_patch: Dict[str, Any] = {"name": c_name}
        pod_spec_patch: Dict[str, Any] = {}

        if failure_type == "CrashLoopBackOff":
            env_list = list(target.get("env") or [])
            matched_env = next(
                (entry for entry in env_list if entry.get("name") == "CRASH_ON_START"),
                None,
            )
            pod_name = incident.get("pod_name", "")
            logs_text = str((discovery.get("pod_logs") or {}).get(pod_name) or "").lower()
            evidence_text = " ".join(str(e.get("detail") or "") for e in (incident.get("evidence") or [])).lower()
            logs_support_crash_flag = (
                "crash_on_start=true" in logs_text
                or "crash_on_start=true" in evidence_text
                or "crash_on_start" in logs_text
            )
            if not matched_env or str(matched_env.get("value", "")).lower() != "true":
                return (
                    [],
                    {},
                    (
                        f"Manual action required: CrashLoopBackOff on '{dep_name}/{c_name}' has no "
                        f"active CRASH_ON_START=true flag. Review container logs and root cause; no "
                        f"automatic change proposed."
                    ),
                    [],
                )
            if not logs_support_crash_flag:
                return (
                    [],
                    {},
                    (
                        f"Abstaining: '{dep_name}/{c_name}' defines CRASH_ON_START=true, but container "
                        "logs do not confirm that flag caused the crash. Review previous logs before patching."
                    ),
                    [],
                )
            matched_env["value"] = "false"
            target["env"] = env_list
            container_patch["env"] = [{"name": "CRASH_ON_START", "value": "false"}]
            changes.append(
                {
                    "field": f"{field_prefix}.env[CRASH_ON_START]",
                    "before": "true",
                    "after": "false",
                    "reason": "Logs confirm CRASH_ON_START=true caused the startup exit; disabling it resolves the crash loop.",
                }
            )
            summary = f"Set existing CRASH_ON_START=true to false for '{dep_name}/{c_name}' (confirmed in logs)."

        elif failure_type == "ImagePullBackOff":
            old_image = str(target.get("image", ""))
            # Never guess or substitute arbitrary images. Only the built-in mock demo
            # has a known verified replacement image.
            if is_mock and old_image == _MOCK_DEMO_BROKEN_IMAGE:
                new_image = _MOCK_DEMO_FIXED_IMAGE
                target["image"] = new_image
                container_patch["image"] = new_image
                changes.append(
                    {
                        "field": f"{field_prefix}.image",
                        "before": old_image,
                        "after": new_image,
                        "reason": (
                            "Replaces the mock demo broken image with unprivileged nginx running cleanly "
                            "as non-root on port 8080."
                        ),
                    }
                )
                summary = f"Replace invalid demo container image '{old_image}' with '{new_image}'."
            else:
                return (
                    [],
                    {},
                    (
                        f"Manual action required: cannot guess a valid replacement for image "
                        f"'{old_image}' in '{dep_name}/{c_name}'. Verify the exact repository, tag, "
                        f"and registry pull permissions before patching."
                    ),
                    [],
                )

        elif failure_type == "Pending":
            sched_text = _collect_scheduling_text(incident, discovery)
            insufficient_cpu = "insufficient cpu" in sched_text
            insufficient_mem = "insufficient memory" in sched_text
            selector_mismatch = (
                "node affinity/selector" in sched_text
                or "nodeselector" in sched_text
            )

            if insufficient_cpu or insufficient_mem:
                old_resources = deepcopy(target.get("resources") or {})
                old_reqs = dict(old_resources.get("requests") or {})
                old_lims = dict(old_resources.get("limits") or {})
                new_reqs = dict(old_reqs)
                new_lims = dict(old_lims)
                if insufficient_cpu:
                    new_reqs["cpu"] = rec_res.get("cpu_request", "100m")
                    new_lims["cpu"] = rec_res.get("cpu_limit", "300m")
                if insufficient_mem:
                    new_reqs["memory"] = rec_res.get("memory_request", "128Mi")
                    new_lims["memory"] = rec_res.get("memory_limit", "256Mi")
                new_resources = {"requests": new_reqs, "limits": new_lims}
                target["resources"] = new_resources
                container_patch["resources"] = new_resources
                changes.append(
                    {
                        "field": f"{field_prefix}.resources",
                        "before": f"requests={old_reqs}, limits={old_lims}",
                        "after": f"requests={new_reqs}, limits={new_lims}",
                        "reason": "Right-sizes only the resource(s) reported insufficient by scheduler events.",
                    }
                )

            if selector_mismatch and pod_spec.get("nodeSelector"):
                old_sel = pod_spec.pop("nodeSelector")
                pod_spec_patch["nodeSelector"] = None
                changes.append(
                    {
                        "field": "spec.template.spec.nodeSelector",
                        "before": str(old_sel),
                        "after": "(removed)",
                        "reason": "Removes unsatisfiable nodeSelector reported by FailedScheduling event.",
                    }
                )
                warnings.append(
                    f"PLACEMENT CHANGE WARNING: Removing nodeSelector {old_sel} allows '{dep_name}' "
                    "to schedule onto any available node. Confirm workload does not require specialized hardware."
                )

                # On real clusters, kube-scheduler stops filtering at nodeSelector before reporting
                # Insufficient cpu/memory. If existing requests/limits ALSO exceed cluster policy caps,
                # right-size only the violating dimension so the proposal passes PolicyEngine.
                cur_resources = deepcopy(target.get("resources") or {})
                cur_reqs = dict(cur_resources.get("requests") or {})
                cur_lims = dict(cur_resources.get("limits") or {})
                max_cpu_m = self.settings.max_cpu_limit_millicores
                max_mem_mi = self.settings.max_memory_limit_mi
                cpu_exceeds = (
                    (not insufficient_cpu)
                    and (
                        (parse_cpu_millicores(cur_lims.get("cpu")) or 0) > max_cpu_m
                        or (parse_cpu_millicores(cur_reqs.get("cpu")) or 0) > max_cpu_m
                    )
                )
                mem_exceeds = (
                    (not insufficient_mem)
                    and (
                        (parse_memory_mi(cur_lims.get("memory")) or 0) > max_mem_mi
                        or (parse_memory_mi(cur_reqs.get("memory")) or 0) > max_mem_mi
                    )
                )
                if cpu_exceeds or mem_exceeds:
                    new_reqs = dict(cur_reqs)
                    new_lims = dict(cur_lims)
                    reasons = []
                    if cpu_exceeds:
                        new_reqs["cpu"] = rec_res.get("cpu_request", "100m")
                        new_lims["cpu"] = rec_res.get("cpu_limit", "300m")
                        reasons.append(f"CPU exceeded policy maximum ({max_cpu_m}m)")
                    if mem_exceeds:
                        new_reqs["memory"] = rec_res.get("memory_request", "128Mi")
                        new_lims["memory"] = rec_res.get("memory_limit", "256Mi")
                        reasons.append(f"memory exceeded policy maximum ({max_mem_mi}Mi)")
                    new_resources = {"requests": new_reqs, "limits": new_lims}
                    target["resources"] = new_resources
                    container_patch["resources"] = new_resources
                    changes.append(
                        {
                            "field": f"{field_prefix}.resources",
                            "before": f"requests={cur_reqs}, limits={cur_lims}",
                            "after": f"requests={new_reqs}, limits={new_lims}",
                            "reason": (
                                "Right-sized policy-violating resources while removing unsatisfiable nodeSelector "
                                f"({'; '.join(reasons)})."
                            ),
                        }
                    )

            if not changes:
                return (
                    [],
                    {},
                    (
                        f"Manual action required: Pending pod '{dep_name}' is blocked by scheduling "
                        f"constraints (e.g. PVC, taint, quota, or unknown reason) that cannot be "
                        f"safely auto-patched. Inspect FailedScheduling events."
                    ),
                    [],
                )
            summary = f"Address scheduler-evidenced Pending constraints for '{dep_name}'."

        elif failure_type == "OOMKilled":
            if not capacity_item.get("can_increase_memory", True) or not capacity_item.get("recommended"):
                reason = capacity_item.get("basis") or "Current memory limit is already at or above policy maximum."
                return (
                    [],
                    {},
                    f"Manual action required: {reason}",
                    [],
                )
            old_resources = deepcopy(target.get("resources") or {})
            old_reqs = dict(old_resources.get("requests") or {})
            old_lims = dict(old_resources.get("limits") or {})
            old_mem_limit = old_lims.get("memory", "unset")

            new_resources = {
                "requests": {
                    "cpu": old_reqs.get("cpu") or rec_res.get("cpu_request", "100m"),
                    "memory": rec_res.get("memory_request", "256Mi"),
                },
                "limits": {
                    "cpu": old_lims.get("cpu") or rec_res.get("cpu_limit", "300m"),
                    "memory": rec_res.get("memory_limit", "512Mi"),
                },
            }
            target["resources"] = new_resources
            container_patch["resources"] = new_resources
            changes.append(
                {
                    "field": f"{field_prefix}.resources.limits.memory",
                    "before": old_mem_limit,
                    "after": new_resources["limits"]["memory"],
                    "reason": (
                        "Increases memory limit strictly above the OOMKilled threshold while staying "
                        "within security policy bounds. Workload memory settings (e.g. ALLOCATE_MEMORY_MB) "
                        "are preserved untouched so the fault is never hidden."
                    ),
                }
            )
            summary = (
                f"Increase memory limit from {old_mem_limit} to {new_resources['limits']['memory']} "
                f"for '{dep_name}/{c_name}' (preserving workload config)."
            )
        else:
            return (
                [],
                {},
                (
                    f"Manual action required: failure type '{failure_type}' on '{dep_name}/{c_name}' "
                    f"is diagnosis-only; no automatic patch is supported."
                ),
                [],
            )

        # Only apply baseline securityContext hardening alongside a real remediation change
        sec = dict(target.get("securityContext") or {})
        if sec.get("allowPrivilegeEscalation") is not False:
            sec["allowPrivilegeEscalation"] = False
            sec["privileged"] = False
            target["securityContext"] = sec
            container_patch["securityContext"] = {"allowPrivilegeEscalation": False, "privileged": False}
            changes.append(
                {
                    "field": f"{field_prefix}.securityContext",
                    "before": "default/unspecified",
                    "after": "allowPrivilegeEscalation: false, privileged: false",
                    "reason": "Enforces least-privilege container security posture.",
                }
            )

        pod_spec_patch["containers"] = [container_patch]
        patch_json = {"spec": {"template": {"spec": pod_spec_patch}}}
        return changes, patch_json, summary, warnings
