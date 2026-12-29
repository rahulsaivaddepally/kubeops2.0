"""Agent 5: Policy Agent.

Validates every proposed Kubernetes manifest against RBAC namespace permissions,
security rules (no privileged containers, no hostNetwork/hostPath, no dangerous
capabilities, no plaintext secrets), and resource limits BEFORE human approval.
"""

import logging
from typing import Any, Dict, List

from app.security.policy_engine import PolicyEngine

logger = logging.getLogger(__name__)


class PolicyAgent:
    """Rejects unsafe or unauthorized manifest proposals before remediation."""

    name = "policy_agent"

    def __init__(self, policy_engine: PolicyEngine | None = None):
        self.policy = policy_engine or PolicyEngine()

    def run(self, manifest_output: Dict[str, Any]) -> Dict[str, Any]:
        proposals = manifest_output.get("proposals", [])
        validated: List[Dict[str, Any]] = []
        blocked_count = 0

        for proposal in proposals:
            result = self.policy.validate_manifest_yaml(
                yaml_text=proposal.get("proposed_yaml", ""),
                target_namespace=proposal.get("namespace"),
            )
            enriched = dict(proposal)
            enriched["policy_passed"] = result.passed
            enriched["policy_violations"] = [v.to_dict() for v in result.violations]
            merged_warnings = list(proposal.get("warnings") or []) + list(result.warnings)
            enriched["policy_warnings"] = merged_warnings
            if not result.passed:
                blocked_count += 1
            validated.append(enriched)

        all_passed = blocked_count == 0
        logger.info(
            "[%s] Validated %d proposal(s): %d passed, %d blocked.",
            self.name,
            len(validated),
            len(validated) - blocked_count,
            blocked_count,
        )
        return {
            "agent": self.name,
            "all_passed": all_passed,
            "blocked_count": blocked_count,
            "validated_proposals": validated,
        }
