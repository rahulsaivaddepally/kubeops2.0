import React, { useEffect, useState } from "react";
import { AlertTriangle, Check, ShieldAlert, X } from "lucide-react";
import { api } from "../services/api";
import StatusBadge from "../components/StatusBadge";
import LoadingState from "../components/LoadingState";
import ErrorState from "../components/ErrorState";
import EmptyState from "../components/EmptyState";

export default function ApprovalCenter() {
  const [data, setData] = useState({ pending: [], history: [] });
  const [operatorName, setOperatorName] = useState("platform-operator");
  const [commentsById, setCommentsById] = useState({});
  const [confirmApproveId, setConfirmApproveId] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const [feedback, setFeedback] = useState(null);
  const [loadedOnce, setLoadedOnce] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");

  const load = async () => {
    setRefreshing(true);
    setError("");
    try {
      const res = await api.getApprovals();
      setData(res);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoadedOnce(true);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  const handleDecision = async (recId, decision) => {
    const itemComment = commentsById[recId] || "";
    setBusyId(recId);
    setConfirmApproveId(null);
    setFeedback(null);
    setError("");
    try {
      if (decision === "approve") {
        const res = await api.approveRecommendation(recId, operatorName, itemComment, true);
        const remStatus = res.remediation?.status;
        if (remStatus === "succeeded") {
          const isVerifying = res.verification_state === "verifying";
          setFeedback({
            type: "success",
            text: isVerifying
              ? `Approved recommendation #${recId}. Patch applied — verification is polling in the background (up to 180s). Check Recovery Verification for live progress.`
              : `Approved recommendation #${recId}. Remediation succeeded. ${res.final_report}`,
          });
        } else {
          setFeedback({
            type: "danger",
            text: `Remediation ${remStatus || "failed"} for recommendation #${recId}: ${
              res.remediation?.error || res.final_report
            }`,
          });
        }
      } else {
        await api.rejectRecommendation(recId, operatorName, itemComment);
        setFeedback({
          type: "info",
          text: `Rejected recommendation #${recId}. No Kubernetes changes were applied.`,
        });
      }
      setCommentsById((prev) => {
        const next = { ...prev };
        delete next[recId];
        return next;
      });
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusyId(null);
    }
  };

  if (!loadedOnce) return <LoadingState />;

  return (
    <div>
      <div className="page-header">
        <div>
          <h2>Approval Center</h2>
          <p>Human-in-the-loop gate: NO cluster change is executed until a human explicitly approves it.</p>
        </div>
        {refreshing && <span className="pill">Refreshing...</span>}
      </div>

      <div className="banner banner-info">
        <ShieldAlert size={18} style={{ flexShrink: 0, marginTop: 2 }} />
        <span>
          Every approval triggers server-side RBAC re-verification, drift detection, live patch + Policy Engine
          re-validation, controlled Deployment patching, and automatic Verification Agent polling.
        </span>
      </div>

      {error && <ErrorState message={error} onRetry={load} />}
      {feedback && (
        <div
          className={`banner ${
            feedback.type === "success"
              ? "banner-success"
              : feedback.type === "danger"
              ? "banner-danger"
              : "banner-info"
          }`}
        >
          {feedback.text}
        </div>
      )}

      <div className="card">
        <div className="card-title">Operator Identity</div>
        <div className="row-actions">
          <input
            value={operatorName}
            onChange={(e) => setOperatorName(e.target.value)}
            placeholder="Operator name"
            style={{ width: 260 }}
          />
          <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
            Recorded in approval history and audit logs (add a comment on each item below).
          </span>
        </div>
      </div>

      <div className="card">
        <div className="card-title">Pending Approvals ({data.pending.length})</div>
        {data.pending.length === 0 ? (
          <EmptyState
            title="No pending approvals"
            description="When a diagnostic run produces a policy-compliant recommendation, it will pause here for review."
          />
        ) : (
          data.pending.map((item) => (
            <div
              key={item.id}
              style={{
                border: "1px solid var(--border)",
                borderRadius: 10,
                padding: 16,
                marginBottom: 12,
              }}
            >
              <div className="row-actions" style={{ justifyContent: "space-between", marginBottom: 8 }}>
                <div className="row-actions">
                  <strong>
                    {item.resource_kind}/{item.resource_name}
                  </strong>
                  <code>{item.namespace}</code>
                  <StatusBadge value={item.policy_passed ? "allowed" : "denied"} />
                  {item.dry_run_message && (
                    <span
                      className="pill"
                      style={{
                        borderColor: item.dry_run_passed ? "rgba(34,197,94,0.4)" : "rgba(239,68,68,0.4)",
                        color: item.dry_run_passed ? "#86efac" : "#fca5a5",
                      }}
                    >
                      Dry run: {item.dry_run_passed ? "passed" : "failed"}
                    </span>
                  )}
                </div>
                <div className="row-actions">
                  {confirmApproveId === item.id ? (
                    <>
                      <span style={{ fontSize: 12.5, color: "#fde68a" }}>
                        Confirm patch to <code>{item.namespace}/{item.resource_name}</code>?
                      </span>
                      <button
                        className="btn btn-success"
                        disabled={busyId === item.id}
                        onClick={() => handleDecision(item.id, "approve")}
                      >
                        <Check size={14} /> Confirm Approve
                      </button>
                      <button className="btn" onClick={() => setConfirmApproveId(null)}>
                        Cancel
                      </button>
                    </>
                  ) : (
                    <>
                      <button
                        className="btn btn-success"
                        disabled={busyId === item.id || !item.policy_passed}
                        onClick={() => setConfirmApproveId(item.id)}
                      >
                        <Check size={14} /> Approve &amp; Remediate
                      </button>
                      <button
                        className="btn btn-danger"
                        disabled={busyId === item.id}
                        onClick={() => handleDecision(item.id, "reject")}
                      >
                        <X size={14} /> Reject
                      </button>
                    </>
                  )}
                </div>
              </div>

              <p style={{ fontSize: 13.5, marginBottom: 8 }}>{item.summary}</p>

              {item.policy_warnings?.length > 0 && (
                <div className="banner banner-warning" style={{ marginBottom: 10 }}>
                  <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 2 }} />
                  <div>
                    <strong>Policy Warnings:</strong>
                    <ul style={{ marginLeft: 18, marginTop: 4 }}>
                      {item.policy_warnings.map((w, idx) => (
                        <li key={idx}>{w}</li>
                      ))}
                    </ul>
                  </div>
                </div>
              )}

              <input
                value={commentsById[item.id] || ""}
                onChange={(e) =>
                  setCommentsById((prev) => ({
                    ...prev,
                    [item.id]: e.target.value,
                  }))
                }
                placeholder={`Comment for ${item.resource_name} (optional)`}
                style={{ width: "100%", marginBottom: 10 }}
              />

              {item.diff_text && <pre className="log-box">{item.diff_text}</pre>}
            </div>
          ))
        )}
      </div>

      <div className="card">
        <div className="card-title">Approval History ({data.history.length})</div>
        {data.history.length === 0 ? (
          <EmptyState title="No approval decisions recorded yet" />
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Resource</th>
                  <th>Namespace</th>
                  <th>Operator</th>
                  <th>Decision</th>
                  <th>Comment</th>
                </tr>
              </thead>
              <tbody>
                {data.history.map((h) => (
                  <tr key={h.id}>
                    <td style={{ fontSize: 12 }}>{new Date(h.decided_at).toLocaleString()}</td>
                    <td>{h.resource_name}</td>
                    <td>
                      <code>{h.namespace}</code>
                    </td>
                    <td>{h.operator_name}</td>
                    <td>
                      <StatusBadge value={h.decision} />
                    </td>
                    <td style={{ fontSize: 12.5 }}>{h.comment || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
