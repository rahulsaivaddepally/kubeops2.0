"""Read-only MCP (Model Context Protocol) JSON-RPC 2.0 server over stdio.

Exposes strictly read-only Kubernetes discovery tools enforcing the exact same
namespace-scoped RBACGuard limits as the FastAPI backend:
  - list_namespaces
  - list_deployments
  - list_pods
  - list_events
  - get_pod_logs

NO write, patch, update, delete, apply, or exec tools are registered.

Run over stdio:
  python -m app.mcp.readonly_server
"""

import json
import sys
from typing import Any, Dict, List

from app.config import Settings, get_settings
from app.kubernetes.cluster_client import KubernetesClusterClient
from app.security.rbac import RBACGuard

MCP_TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "list_namespaces",
        "description": "List Kubernetes namespaces allowed by read-only RBAC scope.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_deployments",
        "description": "List Deployments in an allowed namespace (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {"namespace": {"type": "string"}},
            "required": ["namespace"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_pods",
        "description": "List Pods and container statuses in an allowed namespace (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {"namespace": {"type": "string"}},
            "required": ["namespace"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_events",
        "description": "List Kubernetes Events in an allowed namespace (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {"namespace": {"type": "string"}},
            "required": ["namespace"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_pod_logs",
        "description": "Read redacted container logs (including previous logs) in an allowed namespace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string"},
                "pod_name": {"type": "string"},
                "container": {"type": "string"},
                "tail_lines": {"type": "integer", "minimum": 1, "maximum": 500},
            },
            "required": ["namespace", "pod_name"],
            "additionalProperties": False,
        },
    },
]


class ReadOnlyMCPServer:
    """Handles MCP JSON-RPC 2.0 requests with zero write capabilities."""

    def __init__(
        self,
        settings: Settings | None = None,
        cluster_client: KubernetesClusterClient | None = None,
        rbac: RBACGuard | None = None,
    ):
        self.settings = settings or get_settings()
        self.rbac = rbac or RBACGuard(self.settings)
        self.client = cluster_client or KubernetesClusterClient(settings=self.settings, rbac=self.rbac)

    def _require_read_access(self, namespace: str) -> None:
        decision = self.rbac.can_discover(namespace)
        if not decision.allowed:
            raise PermissionError(decision.reason)

    def call_tool(self, name: str, arguments: Dict[str, Any] | None = None) -> Dict[str, Any]:
        args = dict(arguments or {})
        if name == "list_namespaces":
            return {"data_source": self.client.data_source, "namespaces": self.client.list_namespaces()}
        if name == "list_deployments":
            ns = str(args.get("namespace", "")).strip()
            self._require_read_access(ns)
            return {"namespace": ns, "deployments": self.client.list_deployments(ns)}
        if name == "list_pods":
            ns = str(args.get("namespace", "")).strip()
            self._require_read_access(ns)
            return {"namespace": ns, "pods": self.client.list_pods(ns)}
        if name == "list_events":
            ns = str(args.get("namespace", "")).strip()
            self._require_read_access(ns)
            return {"namespace": ns, "events": self.client.list_events(ns)}
        if name == "get_pod_logs":
            ns = str(args.get("namespace", "")).strip()
            pod_name = str(args.get("pod_name", "")).strip()
            container = args.get("container")
            tail_lines = min(max(int(args.get("tail_lines", 100)), 1), 500)
            self._require_read_access(ns)
            logs = self.client.get_pod_logs(
                namespace=ns,
                pod_name=pod_name,
                container=str(container) if container else None,
                tail_lines=tail_lines,
            )
            return {"namespace": ns, "pod_name": pod_name, "logs": logs}
        raise ValueError(f"Unknown or disallowed MCP tool '{name}' (read-only server).")

    def handle_request(self, request: Dict[str, Any]) -> Dict[str, Any]:
        req_id = request.get("id")
        method = request.get("method", "")
        params = request.get("params") or {}

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {"name": "kubeops-readonly-mcp", "version": "1.0.0"},
                    "capabilities": {"tools": {}},
                },
            }
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": MCP_TOOL_DEFINITIONS},
            }
        if method == "tools/call":
            tool_name = str(params.get("name", ""))
            tool_args = params.get("arguments") or {}
            try:
                data = self.call_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(data, default=str)}],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": str(exc)}],
                        "isError": True,
                    },
                }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self) -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                resp = self.handle_request(req)
            except Exception as exc:
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    ReadOnlyMCPServer().serve_stdio()
