import React, { useEffect, useState } from "react";
import { Terminal, X } from "lucide-react";
import { api } from "../services/api";
import StatusBadge from "../components/StatusBadge";
import LoadingState from "../components/LoadingState";
import ErrorState from "../components/ErrorState";
import EmptyState from "../components/EmptyState";

export default function Workloads() {
  const [namespaces, setNamespaces] = useState([]);
  const [selectedNs, setSelectedNs] = useState("dev-team");
  const [deployments, setDeployments] = useState([]);
  const [pods, setPods] = useState([]);
  const [loading, setLoading] = useState(true);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [error, setError] = useState("");
  const [logModal, setLogModal] = useState(null);

  const loadNamespaces = () => {
    api
      .getNamespaces()
      .then((res) => {
        const list = res.namespaces || [];
        setNamespaces(list);
        if (list.length > 0 && !list.some((n) => n.name === selectedNs)) {
          setSelectedNs(list[0].name);
        }
      })
      .catch((err) => setError(err.message));
  };

  useEffect(() => {
    loadNamespaces();
    const onClusterChanged = () => loadNamespaces();
    window.addEventListener("k8sops:cluster-changed", onClusterChanged);
    return () => window.removeEventListener("k8sops:cluster-changed", onClusterChanged);
  }, []);

  const loadWorkloads = async (ns, silent = false) => {
    if (!silent) setLoading(true);
    setError("");
    try {
      const [depRes, podRes] = await Promise.all([api.getDeployments(ns), api.getPods(ns)]);
      setDeployments(depRes.deployments || []);
      setPods(podRes.pods || []);
    } catch (err) {
      setError(err.message);
    } finally {
      if (!silent) setLoading(false);
    }
  };

  useEffect(() => {
    if (selectedNs) loadWorkloads(selectedNs, false);
  }, [selectedNs]);

  useEffect(() => {
    if (!autoRefresh || !selectedNs) return undefined;
    const timer = setInterval(() => loadWorkloads(selectedNs, true), 15000);
    return () => clearInterval(timer);
  }, [autoRefresh, selectedNs]);

  const openLogs = async (podName) => {
    setLogModal({ podName, loading: true, text: "" });
    try {
      const res = await api.getPodLogs(selectedNs, podName);
      setLogModal({ podName, loading: false, text: res.logs });
    } catch (err) {
      setLogModal({ podName, loading: false, text: `Error fetching logs: ${err.message}` });
    }
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h2>Workloads</h2>
          <p>Inspect namespaces, deployments, pod health, container statuses, and live logs.</p>
        </div>
        <div className="row-actions">
          <button className="btn" onClick={() => setAutoRefresh((v) => !v)}>
            Auto-Refresh: {autoRefresh ? "ON (15s)" : "OFF"}
          </button>
          <label htmlFor="ns-select" style={{ fontSize: 13, color: "var(--text-secondary)" }}>
            Namespace:
          </label>
          <select id="ns-select" value={selectedNs} onChange={(e) => setSelectedNs(e.target.value)}>
            {namespaces.map((ns) => (
              <option key={ns.name} value={ns.name}>
                {ns.name} {ns.can_remediate ? "(read/write)" : "(read-only)"}
              </option>
            ))}
          </select>
        </div>
      </div>

      {error && <ErrorState message={error} onRetry={() => loadWorkloads(selectedNs)} />}
      {loading ? (
        <LoadingState />
      ) : (
        <>
          <div className="card">
            <div className="card-title">Deployments ({deployments.length})</div>
            {deployments.length === 0 ? (
              <EmptyState title="No deployments in this namespace" />
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>Ready / Desired</th>
                      <th>Image</th>
                      <th>Requests</th>
                      <th>Limits</th>
                    </tr>
                  </thead>
                  <tbody>
                    {deployments.map((d) => (
                      <tr key={d.name}>
                        <td><strong>{d.name}</strong></td>
                        <td>
                          {d.ready_replicas} / {d.replicas}
                        </td>
                        <td><code style={{ fontSize: 12 }}>{d.image}</code></td>
                        <td style={{ fontSize: 12 }}>
                          CPU: {d.resources?.requests?.cpu || "—"} | Mem: {d.resources?.requests?.memory || "—"}
                        </td>
                        <td style={{ fontSize: 12 }}>
                          CPU: {d.resources?.limits?.cpu || "—"} | Mem: {d.resources?.limits?.memory || "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="card">
            <div className="card-title">Pods &amp; Container Status ({pods.length})</div>
            {pods.length === 0 ? (
              <EmptyState title="No pods in this namespace" />
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Pod</th>
                      <th>Phase</th>
                      <th>Container Reason</th>
                      <th>Restarts</th>
                      <th>Node</th>
                      <th>Logs</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pods.map((p) => {
                      const c = p.containers?.[0];
                      return (
                        <tr key={p.name}>
                          <td><code style={{ fontSize: 12 }}>{p.name}</code></td>
                          <td><StatusBadge value={p.phase} /></td>
                          <td>
                            <StatusBadge value={c?.last_terminated?.reason === "OOMKilled" ? "OOMKilled" : c?.reason || p.phase} />
                            {c?.last_terminated?.exit_code !== undefined && c?.last_terminated?.exit_code !== null && (
                              <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                                exit code: {c.last_terminated.exit_code}
                              </div>
                            )}
                          </td>
                          <td>{p.restarts}</td>
                          <td style={{ fontSize: 12 }}>{p.node || "unscheduled"}</td>
                          <td>
                            <button className="btn" onClick={() => openLogs(p.name)}>
                              <Terminal size={13} /> Logs
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}

      {logModal && (
        <div className="modal-overlay" onClick={() => setLogModal(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="card-title">
              <span>Logs: {selectedNs}/{logModal.podName}</span>
              <button className="btn" onClick={() => setLogModal(null)}>
                <X size={14} />
              </button>
            </div>
            {logModal.loading ? (
              <LoadingState message="Collecting pod logs..." />
            ) : (
              <pre className="log-box">{logModal.text}</pre>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
