"""Resilient continuous background pod monitor.

Design guarantees:
- NEVER crashes or stops the FastAPI application: every per-namespace poll,
  diagnosis, and optional webhook error is caught, redacted, logged, and retried
  on the next interval.
- Runs in a worker thread via `asyncio.to_thread` so slow Kubernetes API calls
  never block HTTP requests.
- Strictly read-only / propose-only: detects NEW failures, triggers Agents 1-5
  (paused safely at human approval), and NEVER auto-patches the cluster.
- Deduplicates active failure signatures so repeated scans do not spam
  duplicate reports or pending approvals; clears signatures once pods recover
  so future regressions are detected fresh.
"""

import asyncio
from datetime import datetime, timezone
import logging
import threading
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import httpx
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database.session import SessionLocal
from app.orchestrator.workflow import OperationsWorkflowOrchestrator
from app.security.sanitizer import redact_text

logger = logging.getLogger(__name__)

Signature = Tuple[str, str, str, str]  # (namespace, deployment, container, failure_type)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AutoMonitorService:
    """Continuously watches namespaces for pod state and new failures."""

    def __init__(
        self,
        orchestrator: OperationsWorkflowOrchestrator,
        settings: Settings | None = None,
        session_factory: Callable[[], Session] = SessionLocal,
        close_session: bool = True,
    ):
        self.orchestrator = orchestrator
        self.settings = settings or get_settings()
        self.session_factory = session_factory
        self.close_session = close_session

        self._lock = threading.Lock()
        self._running = True
        self._paused = False
        self._scan_count = 0
        self._error_count = 0
        self._consecutive_errors = 0
        self._last_scan_at: Optional[str] = None
        self._last_error: str = ""
        self._cluster_health: str = "unknown"
        self._api_available: bool = True
        self._active_signatures: Set[Signature] = set()
        self._latest_namespaces: Dict[str, Dict[str, Any]] = {}
        self._task: Optional[asyncio.Task] = None

    @property
    def interval_seconds(self) -> int:
        return max(10, int(getattr(self.settings, "auto_monitor_interval_seconds", 30)))

    def pause(self) -> None:
        with self._lock:
            self._paused = True
        logger.info("Continuous pod monitor paused.")

    def resume(self) -> None:
        with self._lock:
            self._paused = False
        logger.info("Continuous pod monitor resumed.")

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": bool(getattr(self.settings, "auto_monitor_enabled", True)),
                "running": self._running,
                "paused": self._paused,
                "interval_seconds": self.interval_seconds,
                "scan_count": self._scan_count,
                "error_count": self._error_count,
                "consecutive_errors": self._consecutive_errors,
                "last_scan_at": self._last_scan_at,
                "last_error": self._last_error,
                "cluster_health": self._cluster_health,
                "api_available": self._api_available,
                "active_signatures": [
                    {
                        "namespace": ns,
                        "deployment": dep,
                        "container": cname,
                        "failure_type": ftype,
                    }
                    for ns, dep, cname, ftype in sorted(self._active_signatures)
                ],
                "latest_namespaces": dict(self._latest_namespaces),
            }

    def scan_once(self, force: bool = False) -> Dict[str, Any]:
        """Execute one fault-tolerant scan across all configured read-only namespaces."""
        with self._lock:
            if self._paused and not force:
                return {"skipped": True, "errors": 0, "new_reports": 0, "namespaces_scanned": 0}

        namespaces = list(self.orchestrator.rbac.readonly_namespaces)
        errors: List[str] = []
        new_reports = 0
        scanned = 0
        seen_signatures_this_scan: Set[Signature] = set()
        ns_snapshots: Dict[str, Dict[str, Any]] = {}

        for ns in namespaces:
            try:
                pods = self.orchestrator.cluster_client.list_pods(ns)
                scanned += 1
                running_pods = sum(1 for p in pods if p.get("ready") and p.get("phase") == "Running")
                failed_pods = len(pods) - running_pods
                ns_snapshots[ns] = {
                    "namespace": ns,
                    "total_pods": len(pods),
                    "running_pods": running_pods,
                    "failed_pods": failed_pods,
                    "updated_at": _utc_iso(),
                    "error": "",
                }

                # Lightweight diagnostics pass to detect current failures without creating reports yet
                discovery = self.orchestrator.discovery_agent.run(namespace=ns)
                diag = self.orchestrator.diagnostics_agent.run(discovery)
                incidents = diag.get("incidents", [])

                current_sigs: Set[Signature] = {
                    (
                        ns,
                        inc.get("deployment_name", ""),
                        inc.get("container_name", ""),
                        inc.get("failure_type", ""),
                    )
                    for inc in incidents
                }
                seen_signatures_this_scan.update(current_sigs)

                with self._lock:
                    new_sigs = current_sigs - self._active_signatures

                if new_sigs:
                    created_id = self._trigger_diagnosis_report(ns)
                    if created_id is not None:
                        new_reports += 1
                        self._send_webhook_alert(ns, created_id, sorted(new_sigs))

                # Update signatures for this namespace cleanly (clears recovered incidents!)
                with self._lock:
                    self._active_signatures = {
                        s for s in self._active_signatures if s[0] != ns
                    } | current_sigs

            except Exception as exc:
                safe_err = redact_text(f"{ns}: {exc}")
                errors.append(safe_err)
                logger.warning("Continuous monitor error scanning namespace '%s': %s", ns, safe_err)
                ns_snapshots[ns] = {
                    "namespace": ns,
                    "total_pods": 0,
                    "running_pods": 0,
                    "failed_pods": 0,
                    "updated_at": _utc_iso(),
                    "error": safe_err,
                }

        with self._lock:
            self._scan_count += 1
            self._last_scan_at = _utc_iso()
            self._latest_namespaces.update(ns_snapshots)
            if errors:
                self._error_count += len(errors)
                self._consecutive_errors += 1
                self._last_error = " | ".join(errors)[:500]
                self._api_available = False
                self._cluster_health = "unknown" if scanned == 0 else "degraded"
            else:
                self._consecutive_errors = 0
                self._last_error = ""
                self._api_available = True
                self._cluster_health = "healthy" if len(seen_signatures_this_scan) == 0 else "degraded"

        return {
            "skipped": False,
            "namespaces_scanned": scanned,
            "new_reports": new_reports,
            "errors": len(errors),
            "error_details": errors,
            "cluster_health": self._cluster_health,
            "api_available": self._api_available,
            "active_incident_count": len(seen_signatures_this_scan),
        }

    def _trigger_diagnosis_report(self, namespace: str) -> Optional[int]:
        db = self.session_factory()
        try:
            report = self.orchestrator.run_diagnosis(
                db=db,
                namespace=namespace,
                target_deployment=None,
                requested_by="auto-monitor",
            )
            logger.info(
                "Continuous monitor created report #%s for namespace '%s' (status=%s).",
                report.id,
                namespace,
                report.status,
            )
            return report.id
        except Exception as exc:
            logger.warning("Auto-monitor failed to persist diagnosis for '%s': %s", namespace, redact_text(str(exc)))
            try:
                db.rollback()
            except Exception:
                pass
            return None
        finally:
            if self.close_session:
                db.close()

    def _send_webhook_alert(self, namespace: str, report_id: int, new_sigs: List[Signature]) -> None:
        url = (getattr(self.settings, "alert_webhook_url", "") or "").strip()
        if not url:
            return
        payload = {
            "text": (
                f"[KubeOps Alert] {len(new_sigs)} new issue(s) detected in namespace '{namespace}' "
                f"(Report #{report_id}, awaiting human approval): "
                + ", ".join(f"{dep}:{ftype}" for _ns, dep, _c, ftype in new_sigs)
            ),
            "namespace": namespace,
            "report_id": report_id,
            "issues": [
                {"deployment": dep, "container": cname, "failure_type": ftype}
                for _ns, dep, cname, ftype in new_sigs
            ],
        }
        try:
            with httpx.Client(timeout=5.0) as client:
                client.post(url, json=payload)
        except Exception as exc:
            logger.warning("Auto-monitor webhook notification failed: %s", redact_text(str(exc)))

    async def start_background_loop(self) -> None:
        """Start the resilient asyncio background loop (safe against every error)."""
        if self._task and not self._task.done():
            return
        if not getattr(self.settings, "auto_monitor_enabled", True):
            logger.info("Continuous pod monitor disabled (AUTO_MONITOR_ENABLED=false).")
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="kubeops-auto-monitor")
        logger.info("Started continuous pod monitor (interval=%ss).", self.interval_seconds)

    async def stop_background_loop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def _loop(self) -> None:
        while self._running:
            try:
                await asyncio.to_thread(self.scan_once, False)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Final safety net: the monitor loop MUST NEVER terminate
                logger.exception("Unexpected auto-monitor loop error (retrying): %s", redact_text(str(exc)))
            await asyncio.sleep(self.interval_seconds)
