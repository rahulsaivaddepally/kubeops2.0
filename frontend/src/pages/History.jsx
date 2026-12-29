import React, { useEffect, useState } from "react";
import { api } from "../services/api";
import StatusBadge from "../components/StatusBadge";
import LoadingState from "../components/LoadingState";
import ErrorState from "../components/ErrorState";
import EmptyState from "../components/EmptyState";

export default function History() {
  const [tab, setTab] = useState("reports");
  const [reports, setReports] = useState([]);
  const [incidents, setIncidents] = useState([]);
  const [remediations, setRemediations] = useState([]);
  const [verifications, setVerifications] = useState([]);
  const [auditLogs, setAuditLogs] = useState([]);
  const [namespaceFilter, setNamespaceFilter] = useState("");
  const [severityFilter, setSeverityFilter] = useState("");
  const [outcomeFilter, setOutcomeFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = async (ns = namespaceFilter, sev = severityFilter, out = outcomeFilter) => {
    setLoading(true);
    setError("");
    try {
      const [rep, inc, rem, ver, aud] = await Promise.all([
        api.getHistoryReports(),
        api.getHistoryIncidents(sev, ns),
        api.getHistoryRemediations(),
        api.getHistoryVerifications(),
        api.getAuditLogs(ns, out),
      ]);
      setReports(rep);
      setIncidents(inc);
      setRemediations(rem);
      setVerifications(ver);
      setAuditLogs(aud);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, [namespaceFilter, severityFilter, outcomeFilter]);

  const knownNamespaces = Array.from(
    new Set([
      ...reports.map((r) => r.namespace),
      ...incidents.map((i) => i.namespace),
      ...remediations.map((r) => r.target_namespace),
      ...auditLogs.map((a) => a.namespace),
    ].filter(Boolean))
  ).sort();

  const filteredReports = reports.filter((r) => !namespaceFilter || r.namespace === namespaceFilter);
  const filteredRemediations = remediations.filter(
    (r) => !namespaceFilter || r.target_namespace === namespaceFilter
  );
  const filteredVerifications = verifications.filter(
    (v) => !namespaceFilter || v.namespace === namespaceFilter
  );

  if (loading) return <LoadingState />;
  if (error) return <ErrorState message={error} onRetry={() => load()} />;

  return (
    <div>
      <div className="page-header">
        <div>
          <h2>History &amp; Audit Logs</h2>
          <p>Sanitized diagnostic history, incidents, remediations, verifications, and security audit trail.</p>
        </div>
        <div className="row-actions">
          <select value={namespaceFilter} onChange={(e) => setNamespaceFilter(e.target.value)} aria-label="Namespace filter">
            <option value="">All Namespaces</option>
            {knownNamespaces.map((ns) => (
              <option key={ns} value={ns}>
                {ns}
              </option>
            ))}
          </select>
          {tab === "incidents" && (
            <select value={severityFilter} onChange={(e) => setSeverityFilter(e.target.value)} aria-label="Severity filter">
              <option value="">All Severities</option>
              <option value="critical">Critical</option>
              <option value="high">High</option>
              <option value="medium">Medium</option>
              <option value="low">Low</option>
            </select>
          )}
          {tab === "audit" && (
            <select value={outcomeFilter} onChange={(e) => setOutcomeFilter(e.target.value)} aria-label="Outcome filter">
              <option value="">All Outcomes</option>
              <option value="allowed">Allowed</option>
              <option value="denied">Denied</option>
              <option value="success">Success</option>
              <option value="error">Error</option>
            </select>
          )}
        </div>
      </div>

      <div className="tabs">
        <button className={`tab-btn ${tab === "reports" ? "active" : ""}`} onClick={() => setTab("reports")}>
          Diagnostic Reports ({filteredReports.length})
        </button>
        <button className={`tab-btn ${tab === "incidents" ? "active" : ""}`} onClick={() => setTab("incidents")}>
          Incidents ({incidents.length})
        </button>
        <button className={`tab-btn ${tab === "remediations" ? "active" : ""}`} onClick={() => setTab("remediations")}>
          Remediation History ({filteredRemediations.length})
        </button>
        <button className={`tab-btn ${tab === "verifications" ? "active" : ""}`} onClick={() => setTab("verifications")}>
          Verifications ({filteredVerifications.length})
        </button>
        <button className={`tab-btn ${tab === "audit" ? "active" : ""}`} onClick={() => setTab("audit")}>
          Audit Logs ({auditLogs.length})
        </button>
      </div>

      {tab === "reports" && (
        <div className="card">
          {filteredReports.length === 0 ? (
            <EmptyState title="No diagnostic reports match this filter" />
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Time</th>
                    <th>Namespace</th>
                    <th>Source</th>
                    <th>Status</th>
                    <th>Summary</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredReports.map((r) => (
                    <tr key={r.id}>
                      <td>#{r.id}</td>
                      <td style={{ fontSize: 12 }}>{new Date(r.created_at).toLocaleString()}</td>
                      <td><code>{r.namespace}</code></td>
                      <td>{r.data_source}</td>
                      <td><StatusBadge value={r.status} /></td>
                      <td style={{ fontSize: 12.5 }}>{r.summary}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {tab === "incidents" && (
        <div className="card">
          {incidents.length === 0 ? (
            <EmptyState title="No incidents match this filter" />
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Namespace</th>
                    <th>Deployment</th>
                    <th>Failure</th>
                    <th>Severity</th>
                    <th>Status</th>
                    <th>Root Cause</th>
                  </tr>
                </thead>
                <tbody>
                  {incidents.map((inc) => (
                    <tr key={inc.id}>
                      <td style={{ fontSize: 12 }}>{new Date(inc.detected_at).toLocaleString()}</td>
                      <td><code>{inc.namespace}</code></td>
                      <td>{inc.deployment_name}</td>
                      <td><StatusBadge value={inc.failure_type} /></td>
                      <td><StatusBadge value={inc.severity} /></td>
                      <td><StatusBadge value={inc.status} /></td>
                      <td style={{ fontSize: 12.5 }}>{inc.root_cause}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {tab === "remediations" && (
        <div className="card">
          {filteredRemediations.length === 0 ? (
            <EmptyState title="No remediation actions match this filter" />
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Target</th>
                    <th>Action</th>
                    <th>Status</th>
                    <th>Executed By</th>
                    <th>Details</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredRemediations.map((r) => (
                    <tr key={r.id}>
                      <td style={{ fontSize: 12 }}>{new Date(r.executed_at).toLocaleString()}</td>
                      <td><code>{r.target_namespace}/{r.target_name}</code></td>
                      <td>{r.action}</td>
                      <td><StatusBadge value={r.status} /></td>
                      <td>{r.executed_by}</td>
                      <td style={{ fontSize: 12.5 }}>{r.response_summary || r.error_message || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {tab === "verifications" && (
        <div className="card">
          {filteredVerifications.length === 0 ? (
            <EmptyState title="No verifications match this filter" />
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Deployment</th>
                    <th>Namespace</th>
                    <th>Ready / Desired</th>
                    <th>Health</th>
                    <th>Resolved</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredVerifications.map((v) => (
                    <tr key={v.id}>
                      <td style={{ fontSize: 12 }}>{new Date(v.verified_at).toLocaleString()}</td>
                      <td>{v.deployment_name}</td>
                      <td><code>{v.namespace}</code></td>
                      <td>{v.ready_replicas} / {v.desired_replicas}</td>
                      <td style={{ fontSize: 12 }}>{v.health_check_status}</td>
                      <td><StatusBadge value={v.resolved ? "resolved" : "failed"} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {tab === "audit" && (
        <div className="card">
          {auditLogs.length === 0 ? (
            <EmptyState title="No audit logs match this filter" />
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Actor</th>
                    <th>Action</th>
                    <th>Resource</th>
                    <th>Namespace</th>
                    <th>Outcome</th>
                  </tr>
                </thead>
                <tbody>
                  {auditLogs.map((a) => (
                    <tr key={a.id}>
                      <td style={{ fontSize: 12 }}>{new Date(a.created_at).toLocaleString()}</td>
                      <td>{a.actor}</td>
                      <td><code>{a.action}</code></td>
                      <td>{a.resource_type}/{a.resource_name}</td>
                      <td><code>{a.namespace || "—"}</code></td>
                      <td><StatusBadge value={a.outcome} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
