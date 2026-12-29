"""Secret redaction and sanitization utilities.

Ensures Kubernetes Secrets, passwords, API keys, and bearer tokens are never
sent to the LLM, written to audit logs, or stored in diagnostic history.
"""

import re
from typing import Any, Dict, List

SENSITIVE_KEY_MARKERS = (
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "access_key",
    "private_key",
    "credential",
    "auth",
    "connection_string",
    "database_url",
)

SECRET_TEXT_PATTERNS = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED_AWS_KEY]"),
    (
        re.compile(r"(-----BEGIN [A-Z ]+PRIVATE KEY-----)[\s\S]*?(-----END [A-Z ]+PRIVATE KEY-----)"),
        r"\1\n[REDACTED]\n\2",
    ),
    # Embedded credentials in URIs (postgres://user:pass@host, postgresql+psycopg://..., mysql://..., redis://...)
    (re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://[^:/\s]+:)([^@\s]+)(@)"), r"\1[REDACTED]\3"),
    # Quoted JSON or key-value secrets: "password": "...", api_key="...", secret: '...'
    (
        re.compile(
            r'(["\']?\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|secret[_-]?key|client[_-]?secret|authorization)\b["\']?\s*[:=]\s*["\'])([^"\']+)(["\'])',
            re.IGNORECASE,
        ),
        r"\1[REDACTED]\3",
    ),
    # Unquoted key-value secrets: password=foo, api_key=bar, token=abc.def
    (
        re.compile(
            r'(\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|secret[_-]?key|client[_-]?secret)\b\s*[:=]\s*)([^\s,;}"\']+)',
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
]


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in SENSITIVE_KEY_MARKERS)


def redact_text(text: str) -> str:
    """Redact common credential patterns from free-form text (logs, events)."""
    if not text:
        return text
    cleaned = text
    for pattern, replacement in SECRET_TEXT_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def sanitize_value(value: Any, key_hint: str = "") -> Any:
    """Recursively sanitize dicts/lists/strings so secrets are never persisted."""
    if key_hint and is_sensitive_key(key_hint):
        if isinstance(value, str):
            return "[REDACTED]" if value else ""
        if isinstance(value, (dict, list)):
            return "[REDACTED]"
    if isinstance(value, dict):
        return {k: sanitize_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def sanitize_container_env(env_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Mask secret env var values inside Kubernetes container specs."""
    sanitized: List[Dict[str, Any]] = []
    for entry in env_list or []:
        name = str(entry.get("name", ""))
        item = dict(entry)
        if "value" in item and is_sensitive_key(name):
            item["value"] = "[REDACTED]"
        elif "value" in item and isinstance(item["value"], str):
            item["value"] = redact_text(item["value"])
        sanitized.append(item)
    return sanitized


def sanitize_manifest_dict(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Deep-sanitize env values inside a Kubernetes manifest dict."""
    if not isinstance(manifest, dict):
        return manifest
    copy = dict(manifest)
    if copy.get("kind") == "Secret":
        copy["data"] = {k: "[REDACTED]" for k in (copy.get("data") or {}).keys()}
        copy["stringData"] = {k: "[REDACTED]" for k in (copy.get("stringData") or {}).keys()}
        return copy

    spec = copy.get("spec")
    if isinstance(spec, dict):
        spec_copy = dict(spec)
        template = spec_copy.get("template")
        if isinstance(template, dict):
            tmpl_copy = dict(template)
            pod_spec = tmpl_copy.get("spec")
            if isinstance(pod_spec, dict):
                ps_copy = dict(pod_spec)
                for group in ("containers", "initContainers"):
                    if isinstance(ps_copy.get(group), list):
                        new_containers = []
                        for c in ps_copy[group]:
                            cc = dict(c)
                            if "env" in cc:
                                cc["env"] = sanitize_container_env(cc["env"])
                            new_containers.append(cc)
                        ps_copy[group] = new_containers
                tmpl_copy["spec"] = ps_copy
            spec_copy["template"] = tmpl_copy
        copy["spec"] = spec_copy
    return copy
