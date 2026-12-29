import React, { useEffect, useState } from "react";
import { Bar, BarChart, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../services/api";
import StatusBadge from "../components/StatusBadge";
import LoadingState from "../components/LoadingState";
import ErrorState from "../components/ErrorState";
import EmptyState from "../components/EmptyState";

export default function AIAnalysis() {
  const [reports, setReports] = useState([]);
  const [selectedReportId, setSelectedReportId] = useState(null);
  const [report, setReport] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = async (pickId = null) => {
    setLoading(true);
    setError("");
    try {
      const list = await api.listWorkflows();
      setReports(list);
      const targetId = pickId || list[0]?.id;
      if (targetId) {
        setSelectedReportId(targetId);
        const detail = await api.getWorkflowDetail(targetId);
        setReport(detail);
      } else {
        setSelectedReportId(null);
        setReport(null);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  if (loading) return <LoadingState />;
  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!report) {
    return (
      <EmptyState
        title="No AI analysis yet"
        description="Run a diagnosis to generate evidence-grounded AI explanations and capacity analysis."
      />
    );
  }

  const capacityItems = report.state_snapshot?.capacity?.pod_analyses || [];
  const chartData = capacityItems.map((c) => ({
    name: c.deployment,
    CurrentMemLimit: c.current?.memory_limit_mi || 0,
    RecommendedMemLimit: c.recommended?.memory_limit_mi || 0,
  }));

  return (
    <div>
      <div className="page-header">
        <div>
          <h2>AI Analysis &amp; Capacity</h2>
          <p>
            Evidence-grounded explanations from the Diagnostics Agent and resource right-sizing from the Capacity Agent.
          </p>
        </div>
        <div className="row-actions">
          {reports.length > 0 && (
            <select
              value={selectedReportId || ""}
              onChange={(e) => load(Number(e.target.value))}
            >
              {reports.map((r) => (
                <option key={r.id} value={r.id}>
                  Report #{r.id} ({r.namespace} - {r.status})
                </option>
              ))}
            </select>
          )}
          <span className="pill">Provider: {report.ai_provider}</span>
          <span className="pill">
            Prometheus: {report.prometheus_available ? "Live Metrics" : "Offline (Estimates Labeled)"}
          </span>
        </div>
      </div>

      <div className="card">
        <div className="card-title">Memory Limit Comparison: Current vs Recommended (MiB)</div>
        {chartData.length === 0 ? (
          <EmptyState title="No capacity data available" />
        ) : (
          <div style={{ height: 260 }}>
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData}>
                <XAxis dataKey="name" stroke="#94a3b8" fontSize={12} />
                <YAxis stroke="#94a3b8" fontSize={12} />
                <Tooltip contentStyle={{ background: "#1e293b", border: "1px solid #334155", color: "#f1f5f9" }} />
                <Legend />
                <Bar dataKey="CurrentMemLimit" name="Current Limit (MiB)" fill="#64748b" radius={[4, 4, 0, 0]} />
                <Bar dataKey="RecommendedMemLimit" name="Recommended Limit (MiB)" fill="#38bdf8" radius={[4, 4, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        )}
      </div>

      <div className="card">
        <div className="card-title">AI Diagnostic Explanations</div>
        {(report.incidents || []).length === 0 ? (
          <EmptyState title="No incidents in latest report" />
        ) : (
          report.incidents.map((inc) => (
            <div
              key={inc.id}
              style={{ borderBottom: "1px solid var(--border)", paddingBottom: 14, marginBottom: 14 }}
            >
              <div className="row-actions" style={{ marginBottom: 6 }}>
                <strong>{inc.deployment_name}</strong>
                <StatusBadge value={inc.failure_type} />
                <StatusBadge value={inc.severity} />
              </div>
              <p style={{ fontSize: 13.5, color: "var(--text-primary)" }}>{inc.ai_explanation}</p>
            </div>
          ))
        )}
      </div>

      <div className="card">
        <div className="card-title">Resource Analysis (Actual vs Estimate Clearly Tagged)</div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Deployment</th>
                <th>Data Basis</th>
                <th>Current Req / Limit</th>
                <th>Recommended Req / Limit</th>
                <th>Notes</th>
              </tr>
            </thead>
            <tbody>
              {capacityItems.map((item) => (
                <tr key={item.pod}>
                  <td><strong>{item.deployment}</strong></td>
                  <td><StatusBadge value={item.data_type} /></td>
                  <td style={{ fontSize: 12 }}>
                    CPU: {item.current?.cpu_request_m ?? "—"}m / {item.current?.cpu_limit_m ?? "—"}m
                    <br />
                    Mem: {item.current?.memory_request_mi ?? "—"}Mi / {item.current?.memory_limit_mi ?? "—"}Mi
                  </td>
                  <td style={{ fontSize: 12 }}>
                    CPU: {item.recommended?.cpu_request} / {item.recommended?.cpu_limit}
                    <br />
                    Mem: {item.recommended?.memory_request} / {item.recommended?.memory_limit}
                  </td>
                  <td style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                    {item.basis}
                    {item.constraints?.length > 0 && (
                      <ul style={{ marginLeft: 16, marginTop: 4 }}>
                        {item.constraints.map((c, idx) => (
                          <li key={idx}>{c}</li>
                        ))}
                      </ul>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
