import React, { useEffect, useState } from "react";
import { Play } from "lucide-react";
import { api } from "../services/api";
import StatusBadge from "../components/StatusBadge";
import LoadingState from "../components/LoadingState";
import ErrorState from "../components/ErrorState";
import EmptyState from "../components/EmptyState";
import WorkflowStepper from "../components/WorkflowStepper";

export default function Diagnostics() {
  const [reports, setReports] = useState([]);
  const [namespaces, setNamespaces] = useState([]);
  const [selectedReport, setSelectedReport] = useState(null);
  const [severityFilter, setSeverityFilter] = useState("all");
  const [namespace, setNamespace] = useState("dev-team");
  const [running, setRunning] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [imageOverrides, setImageOverrides] = useState({});
  const [overrideBusyId, setOverrideBusyId] = useState(null);
  const [overrideFeedback, setOverrideFeedback] = useState(null);

  const loadNamespaces = () => {
    api
      .getNamespaces()
      .then((res) => {
        const list = res.namespaces || [];
        setNamespaces(list);
        if (list.length > 0 && !list.some((n) => n.name === namespace)) {
          const writable = list.find((n) => n.can_remediate);
          setNamespace(writable ? writable.name : list[0].name);
        }
      })
      .catch(() => {});
  };

  useEffect(() => {
    loadNamespaces();
    const onClusterChanged = () => {
      loadNamespaces();
      loadReports();
    };
    window.addEventListener("k8sops:cluster-changed", onClusterChanged);
    return () => window.removeEventListener("k8sops:cluster-changed", onClusterChanged);
  }, []);

  const loadReports = async (pickId = null) => {
    setLoading(true);
    setError("");
    try {
      const list = await api.listWorkflows();
      setReports(list);
      const targetId = pickId || list[0]?.id;
      if (targetId) {
        const detail = await api.getWorkflowDetail(targetId);
        setSelectedReport(detail);
      } else {
        setSelectedReport(null);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadReports();
    const onDiagnosisCreated = (event) => {
      loadReports(event?.detail?.reportId || null);
    };
    window.addEventListener("k8sops:diagnosis-created", onDiagnosisCreated);
    return () => window.removeEventListener("k8sops:diagnosis-created", onDiagnosisCreated);
  }, []);

  const handleRun = async () => {
    setRunning(true);
    setError("");
    try {
      const created = await api.runDiagnosis(namespace);
      await loadReports(created.id);
    } catch (err) {
      setError(err.message);
    } finally {
      setRunning(false);
    }
  };

  const handleProposeImage = async (inc) => {
    const newImage = (imageOverrides[inc.id] || "").trim();
    if (!newImage) {
      setOverrideFeedback({
        type: "danger",
        incidentId: inc.id,
        text: "Enter a valid container image reference (for example: nginxinc/nginx-unprivileged:1.27-alpine).",
      });
      return;
    }
    setOverrideBusyId(inc.id);
    setOverrideFeedback(null);
    try {
      const res = await api.proposeImageOverride(selectedReport.id, inc.id, newImage);
      if (res.policy_passed) {
        setOverrideFeedback({
          type: "success",
          incidentId: inc.id,
          text: `Approval request #${res.recommendation_id} created (${res.old_image} → ${res.new_image}). Open Approval Center to approve & apply.`,
        });
      } else {
        const reasons = (res.policy_violations || []).map((v) => v.message).join("; ");
        setOverrideFeedback({
          type: "danger",
          incidentId: inc.id,
          text: `Blocked by security/RBAC policy: ${reasons || "Check policy rules."}`,
        });
      }
      await loadReports(selectedReport.id);
    } catch (err) {
      setOverrideFeedback({
        type: "danger",
        incidentId: inc.id,
        text: err.message,
      });
    } finally {
      setOverrideBusyId(null);
    }
  };

  const incidents = (selectedReport?.incidents || []).filter(
    (inc) => severityFilter === "all" || inc.severity === severityFilter
  );
  const pendingRecByDeployment = new Set(
    (selectedReport?.recommendations || [])
      .filter((r) => r.approval_status === "pending")
      .map((r) => r.resource_name)
  );

  return (
    <div>
      <div className="page-header">
        <div>
          <h2>Diagnostics</h2>
          <p>Detected Kubernetes failures, severity levels, root causes, and supporting evidence.</p>
        </div>
        <div className="row-actions">
          <select value={namespace} onChange={(e) => setNamespace(e.target.value)}>
            {namespaces.length > 0 ? (
              namespaces.map((ns) => (
                <option key={ns.name} value={ns.name}>
                  {ns.name} {ns.can_remediate ? "(read/write)" : "(read-only)"}
                </option>
              ))
            ) : (
              <option value={namespace}>{namespace}</option>
            )}
          </select>
          <button className="btn btn-primary" onClick={handleRun} disabled={running}>
            <Play size={14} /> {running ? "Diagnosing..." : "Run Diagnosis"}
          </button>
        </div>
      </div>

      {error && <ErrorState message={error} onRetry={loadReports} />}
      {loading ? (
        <LoadingState />
      ) : !selectedReport ? (
        <EmptyState
          title="No diagnostic reports yet"
          description="Select a namespace and click 'Run Diagnosis' to analyze real Kubernetes evidence."
        />
      ) : (
        <>
          <div className="card">
            <div className="card-title">
              <span>Report #{selectedReport.id} — Namespace: <code>{selectedReport.namespace}</code></span>
              <div className="row-actions">
                <select
                  value={selectedReport.id}
                  onChange={(e) => loadReports(Number(e.target.value))}
                >
                  {reports.map((r) => (
                    <option key={r.id} value={r.id}>
                      Report #{r.id} ({r.namespace} - {r.status})
                    </option>
                  ))}
                </select>
                <StatusBadge value={selectedReport.status} />
              </div>
            </div>
            <WorkflowStepper status={selectedReport.status} />
            <p style={{ fontSize: 13.5, color: "var(--text-secondary)" }}>{selectedReport.summary}</p>
          </div>

          <div className="card">
            <div className="card-title">
              <span>Detected Failures ({incidents.length})</span>
              <select value={severityFilter} onChange={(e) => setSeverityFilter(e.target.value)}>
                <option value="all">All Severities</option>
                <option value="critical">Critical</option>
                <option value="high">High</option>
                <option value="medium">Medium</option>
                <option value="low">Low</option>
              </select>
            </div>
            {incidents.length === 0 ? (
              <EmptyState title="No failures match this filter" />
            ) : (
              incidents.map((inc) => (
                <div
                  key={inc.id}
                  style={{
                    border: "1px solid var(--border)",
                    borderRadius: 10,
                    padding: 14,
                    marginBottom: 12,
                    background: "rgba(255,255,255,0.015)",
                  }}
                >
                  <div className="row-actions" style={{ justifyContent: "space-between", marginBottom: 8 }}>
                    <div className="row-actions">
                      <StatusBadge value={inc.failure_type} />
                      <StatusBadge value={inc.severity} />
                      <strong>{inc.deployment_name}</strong>
                      <code style={{ fontSize: 11.5, color: "var(--text-secondary)" }}>{inc.pod_name}</code>
                    </div>
                    <StatusBadge value={inc.status} />
                  </div>
                  <p style={{ fontSize: 13.5, marginBottom: 10 }}>
                    <strong>Root Cause:</strong> {inc.root_cause}
                  </p>
                  <div style={{ fontSize: 12.5, color: "var(--text-secondary)" }}>
                    <strong>Supporting Kubernetes Evidence:</strong>
                    <ul style={{ marginLeft: 18, marginTop: 4 }}>
                      {(inc.evidence || []).map((ev, i) => (
                        <li key={i} style={{ marginBottom: 3 }}>
                          <code>{ev.source}</code>: {ev.detail}
                        </li>
                      ))}
                    </ul>
                  </div>
                  {["ImagePullBackOff", "ErrImagePull", "InvalidImageName"].includes(inc.failure_type) && (
                    <div
                      style={{
                        marginTop: 12,
                        paddingTop: 10,
                        borderTop: "1px dashed var(--border)",
                      }}
                    >
                      <div style={{ fontSize: 12.5, marginBottom: 6, color: "var(--text-secondary)" }}>
                        <strong>Resolve Image Inside KubeOps:</strong> AI never guesses replacement images on live
                        clusters. Enter the verified image tag below to run Policy validation and send it to Approval Center.
                        {pendingRecByDeployment.has(inc.deployment_name) && (
                          <span style={{ color: "#86efac", marginLeft: 8 }}>
                            (Pending approval already exists — open Approval Center.)
                          </span>
                        )}
                      </div>
                      <div className="row-actions">
                        <input
                          value={imageOverrides[inc.id] || ""}
                          onChange={(e) =>
                            setImageOverrides((prev) => ({ ...prev, [inc.id]: e.target.value }))
                          }
                          placeholder="e.g. nginxinc/nginx-unprivileged:1.27-alpine"
                          style={{ flex: 1, minWidth: 260 }}
                        />
                        <button
                          className="btn btn-primary"
                          disabled={overrideBusyId === inc.id}
                          onClick={() => handleProposeImage(inc)}
                        >
                          {overrideBusyId === inc.id ? "Validating..." : "Validate & Send to Approval"}
                        </button>
                      </div>
                      {overrideFeedback && overrideFeedback.incidentId === inc.id && (
                        <div
                          className={`banner ${
                            overrideFeedback.type === "success" ? "banner-success" : "banner-danger"
                          }`}
                          style={{ marginTop: 8, marginBottom: 0 }}
                        >
                          {overrideFeedback.text}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
        </>
      )}
    </div>
  );
}
