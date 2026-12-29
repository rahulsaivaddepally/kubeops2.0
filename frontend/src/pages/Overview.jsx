import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  Bar,
  BarChart,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { RefreshCw, RotateCcw } from "lucide-react";
import { api } from "../services/api";
import StatusBadge from "../components/StatusBadge";
import LoadingState from "../components/LoadingState";
import ErrorState from "../components/ErrorState";
import EmptyState from "../components/EmptyState";

const PIE_COLORS = ["#22c55e", "#ef4444"];

export default function Overview() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [error, setError] = useState("");
  const [resetMsg, setResetMsg] = useState("");

  const load = async (silent = false) => {
    if (!silent) setLoading(true);
    setError("");
    try {
      const overview = await api.getClusterOverview();
      setData(overview);
    } catch (err) {
      setError(err.message);
    } finally {
      if (!silent) setLoading(false);
    }
  };

  useEffect(() => {
    load(false);
    const onClusterChanged = () => load(false);
    window.addEventListener("k8sops:cluster-changed", onClusterChanged);
    return () => window.removeEventListener("k8sops:cluster-changed", onClusterChanged);
  }, []);

  useEffect(() => {
    if (!autoRefresh) return undefined;
    const timer = setInterval(() => load(true), 15000);
    return () => clearInterval(timer);
  }, [autoRefresh]);

  const handleResetDemo = async () => {
    try {
      await api.resetMockCluster();
      setResetMsg("Mock cluster reset to all 4 failure scenarios in dev-team.");
      await load();
    } catch (err) {
      setError(err.message);
    }
  };

  if (loading) return <LoadingState />;
  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!data) return <EmptyState title="No cluster data returned" />;

  const { totals } = data;
  const podPie = [
    { name: "Running", value: totals.running_pods },
    { name: "Failed / Pending", value: totals.failed_pods },
  ];

  const nsChart = (data.namespaces || []).map((ns) => ({
    name: ns.namespace,
    Running: ns.running_pods,
    Failed: ns.failed_pods,
  }));

  return (
    <div>
      <div className="page-header">
        <div>
          <h2>Cluster Overview</h2>
          <p>Live summary of namespaces, workloads, pod health, and recent AI diagnostics.</p>
        </div>
        <div className="row-actions">
          <button className="btn" onClick={() => setAutoRefresh((v) => !v)}>
            Auto-Refresh: {autoRefresh ? "ON (15s)" : "OFF"}
          </button>
          {data.is_mock && (
            <button className="btn" onClick={handleResetDemo}>
              <RotateCcw size={14} /> Reset Demo Failures
            </button>
          )}
          <button className="btn" onClick={() => load(false)}>
            <RefreshCw size={14} /> Refresh
          </button>
        </div>
      </div>

      {data.is_mock && (
        <div className="banner banner-warning">
          <span>
            <strong>Mock Demo Mode:</strong> Data shown below comes from the simulated local cluster containing the 4
            sample failure scenarios in <code>dev-team</code> and a protected app in <code>test-team</code>. Switch{" "}
            <code>K8S_MODE=kubeconfig</code> or <code>incluster</code> to connect to AWS EKS.
          </span>
        </div>
      )}

      {resetMsg && <div className="banner banner-success">{resetMsg}</div>}

      <div className="grid-4">
        <div className="stat-card">
          <span className="stat-label">Cluster Health</span>
          <div style={{ marginTop: 4 }}>
            <StatusBadge value={data.cluster_health} />
          </div>
          <span className="stat-sub">Source: {data.data_source}</span>
        </div>
        <div className="stat-card">
          <span className="stat-label">Total Namespaces</span>
          <span className="stat-value">{totals.namespaces}</span>
          <span className="stat-sub">{totals.deployments} deployments</span>
        </div>
        <div className="stat-card">
          <span className="stat-label">Running Pods</span>
          <span className="stat-value" style={{ color: "var(--success)" }}>
            {totals.running_pods}
          </span>
          <span className="stat-sub">of {totals.pods} total pods</span>
        </div>
        <div className="stat-card">
          <span className="stat-label">Failed / Pending Pods</span>
          <span className="stat-value" style={{ color: totals.failed_pods > 0 ? "var(--danger)" : "var(--success)" }}>
            {totals.failed_pods}
          </span>
          <span className="stat-sub">{totals.pending_approvals} awaiting approval</span>
        </div>
      </div>

      <div className="grid-2">
        <div className="card">
          <div className="card-title">Pod Health Distribution</div>
          <div style={{ height: 230 }}>
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie data={podPie} dataKey="value" nameKey="name" cx="50%" cy="50%" innerRadius={55} outerRadius={85}>
                  {podPie.map((entry, index) => (
                    <Cell key={entry.name} fill={PIE_COLORS[index % PIE_COLORS.length]} />
                  ))}
                </Pie>
                <Tooltip contentStyle={{ background: "#1e293b", border: "1px solid #334155", color: "#f1f5f9" }} />
              </PieChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="card">
          <div className="card-title">Pods by Namespace</div>
          <div style={{ height: 230 }}>
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={nsChart}>
                <XAxis dataKey="name" stroke="#94a3b8" fontSize={12} />
                <YAxis stroke="#94a3b8" fontSize={12} allowDecimals={false} />
                <Tooltip contentStyle={{ background: "#1e293b", border: "1px solid #334155", color: "#f1f5f9" }} />
                <Bar dataKey="Running" fill="#22c55e" radius={[4, 4, 0, 0]} />
                <Bar dataKey="Failed" fill="#ef4444" radius={[4, 4, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-title">
          <span>Namespace Permissions Summary</span>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Namespace</th>
                <th>Deployments</th>
                <th>Running Pods</th>
                <th>Failed Pods</th>
                <th>Remediation RBAC</th>
              </tr>
            </thead>
            <tbody>
              {data.namespaces.map((ns) => (
                <tr key={ns.namespace}>
                  <td><code>{ns.namespace}</code></td>
                  <td>{ns.deployments}</td>
                  <td>{ns.running_pods}</td>
                  <td>{ns.failed_pods}</td>
                  <td>
                    <StatusBadge value={ns.can_remediate ? "allowed" : "denied"} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="card">
        <div className="card-title">
          <span>Recent Incidents</span>
          <Link to="/diagnostics" style={{ fontSize: 12.5 }}>
            View all →
          </Link>
        </div>
        {data.recent_incidents.length === 0 ? (
          <EmptyState
            title="No diagnostic runs yet"
            description="Click 'Run Diagnosis (dev-team)' in the top bar to launch all 6 AI agents."
          />
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Failure</th>
                  <th>Severity</th>
                  <th>Namespace</th>
                  <th>Deployment</th>
                  <th>Pod</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {data.recent_incidents.map((inc) => (
                  <tr key={inc.id}>
                    <td><StatusBadge value={inc.failure_type} /></td>
                    <td><StatusBadge value={inc.severity} /></td>
                    <td><code>{inc.namespace}</code></td>
                    <td>{inc.deployment_name}</td>
                    <td><code style={{ fontSize: 11.5 }}>{inc.pod_name}</code></td>
                    <td><StatusBadge value={inc.status} /></td>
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
