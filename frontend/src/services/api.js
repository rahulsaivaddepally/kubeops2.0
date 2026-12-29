/**
 * Centralized REST API client for communicating with the FastAPI backend.
 * No Kubernetes credentials or backend API tokens are ever baked into the build.
 * An optional operator API token is stored strictly in memory / sessionStorage.
 */

const BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");
const TOKEN_STORAGE_KEY = "k8s_ops_api_token";
let inMemoryToken = "";

export function getApiToken() {
  if (inMemoryToken) return inMemoryToken;
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

export function setApiToken(token) {
  const cleaned = (token || "").trim();
  inMemoryToken = cleaned;
  try {
    if (cleaned) {
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, cleaned);
    } else {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Ignore storage unavailability; in-memory token still works for this tab.
  }
}

export function clearApiToken() {
  setApiToken("");
}

async function request(path, options = {}) {
  const url = `${BASE_URL}${path}`;
  const token = getApiToken();
  const headers = {
    "Content-Type": "application/json",
    ...(token ? { "X-API-Token": token } : {}),
    ...(options.headers || {}),
  };
  const response = await fetch(url, {
    ...options,
    headers,
  });

  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const errBody = await response.json();
      if (errBody?.detail) {
        message = typeof errBody.detail === "string" ? errBody.detail : JSON.stringify(errBody.detail);
      }
    } catch {
      // Keep default status message
    }
    throw new Error(message);
  }
  return response.json();
}

export const api = {
  getSystemInfo: () => request("/api/system/info"),
  getClusterOverview: () => request("/api/cluster/overview"),
  getNamespaces: () => request("/api/cluster/namespaces"),
  getDeployments: (namespace) => request(`/api/cluster/deployments?namespace=${encodeURIComponent(namespace)}`),
  getPods: (namespace) => request(`/api/cluster/pods?namespace=${encodeURIComponent(namespace)}`),
  getEvents: (namespace) => request(`/api/cluster/events?namespace=${encodeURIComponent(namespace)}`),
  getPodLogs: (namespace, podName) =>
    request(`/api/cluster/pods/${encodeURIComponent(namespace)}/${encodeURIComponent(podName)}/logs`),
  runRbacCheck: (payload) =>
    request("/api/cluster/rbac-check", { method: "POST", body: JSON.stringify(payload) }),
  resetMockCluster: () => request("/api/cluster/mock/reset", { method: "POST" }),

  runDiagnosis: (namespace, targetDeployment = null, requestedBy = "platform-operator") =>
    request("/api/workflows/diagnose", {
      method: "POST",
      body: JSON.stringify({
        namespace,
        target_deployment: targetDeployment || null,
        requested_by: requestedBy,
      }),
    }),
  listWorkflows: () => request("/api/workflows"),
  getWorkflowDetail: (reportId) => request(`/api/workflows/${reportId}`),
  getWorkflowYaml: (reportId) => request(`/api/workflows/${reportId}/yaml`),
  getWorkflowVerification: (reportId) => request(`/api/workflows/${reportId}/verification`),

  getApprovals: () => request("/api/approvals"),
  approveRecommendation: (id, operatorName, comment = "", asyncVerify = false) =>
    request(`/api/approvals/${id}/approve${asyncVerify ? "?async_verify=true" : ""}`, {
      method: "POST",
      body: JSON.stringify({ operator_name: operatorName, comment }),
    }),
  rejectRecommendation: (id, operatorName, comment = "") =>
    request(`/api/approvals/${id}/reject`, {
      method: "POST",
      body: JSON.stringify({ operator_name: operatorName, comment }),
    }),
  proposeImageOverride: (reportId, incidentId, newImage, requestedBy = "platform-operator") =>
    request("/api/approvals/image-override", {
      method: "POST",
      body: JSON.stringify({
        report_id: reportId,
        incident_id: incidentId,
        new_image: newImage,
        requested_by: requestedBy,
      }),
    }),

  getHistoryReports: () => request("/api/history/reports"),
  getHistoryIncidents: (severity = "", namespace = "") => {
    const params = new URLSearchParams();
    if (severity) params.set("severity", severity);
    if (namespace) params.set("namespace", namespace);
    const qs = params.toString();
    return request(`/api/history/incidents${qs ? `?${qs}` : ""}`);
  },
  getHistoryRemediations: () => request("/api/history/remediations"),
  getHistoryVerifications: () => request("/api/history/verifications"),
  getAuditLogs: (namespace = "", outcome = "") => {
    const params = new URLSearchParams();
    if (namespace) params.set("namespace", namespace);
    if (outcome) params.set("outcome", outcome);
    const qs = params.toString();
    return request(`/api/history/audit-logs${qs ? `?${qs}` : ""}`);
  },

  // Continuous pod monitoring
  getMonitorStatus: () => request("/api/monitor/status"),
  triggerMonitorScan: () => request("/api/monitor/scan-now", { method: "POST" }),
  pauseMonitor: () => request("/api/monitor/pause", { method: "POST" }),
  resumeMonitor: () => request("/api/monitor/resume", { method: "POST" }),

  // AWS Region + EKS cluster selection
  getAwsRegions: () => request("/api/clusters/regions"),
  listEksClusters: (region) => request(`/api/clusters/eks?region=${encodeURIComponent(region)}`),
  getActiveCluster: () => request("/api/clusters/active"),
  connectEksCluster: (region, clusterName, readonlyNamespaces = null) =>
    request("/api/clusters/connect", {
      method: "POST",
      body: JSON.stringify({
        region,
        cluster_name: clusterName,
        readonly_namespaces: readonlyNamespaces && readonlyNamespaces.length > 0 ? readonlyNamespaces : null,
      }),
    }),
  disconnectCluster: () => request("/api/clusters/disconnect", { method: "POST" }),
};
