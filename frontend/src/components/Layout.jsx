import React, { useEffect, useState } from "react";
import { NavLink, useNavigate } from "react-router-dom";
import {
  Activity,
  Bot,
  CheckCircle2,
  Cloud,
  Cpu,
  FileCode2,
  History,
  KeyRound,
  LayoutDashboard,
  Play,
  ShieldCheck,
  Stethoscope,
} from "lucide-react";
import { api, clearApiToken, getApiToken, setApiToken } from "../services/api";

const NAV_ITEMS = [
  { to: "/", label: "Overview", icon: LayoutDashboard, end: true },
  { to: "/workloads", label: "Workloads", icon: Cpu },
  { to: "/diagnostics", label: "Diagnostics", icon: Stethoscope },
  { to: "/ai-analysis", label: "AI Analysis", icon: Bot },
  { to: "/yaml", label: "YAML Recommendations", icon: FileCode2 },
  { to: "/approvals", label: "Approval Center", icon: ShieldCheck },
  { to: "/verification", label: "Verification", icon: CheckCircle2 },
  { to: "/history", label: "History & Audit", icon: History },
];

const DEFAULT_REGIONS = [
  { code: "mx-central-1", label: "mx-central-1" },
  { code: "us-east-1", label: "us-east-1" },
  { code: "us-west-2", label: "us-west-2" },
  { code: "ap-south-1", label: "ap-south-1" },
  { code: "eu-west-1", label: "eu-west-1" },
];

export default function Layout({ children }) {
  const [sysInfo, setSysInfo] = useState(null);
  const [monitorStatus, setMonitorStatus] = useState(null);
  const [regions, setRegions] = useState(DEFAULT_REGIONS);
  const [selectedRegion, setSelectedRegion] = useState("mx-central-1");
  const [discoveredClusters, setDiscoveredClusters] = useState([]);
  const [clusterName, setClusterName] = useState("");
  const [connecting, setConnecting] = useState(false);
  const [activeCluster, setActiveCluster] = useState(null);
  const [running, setRunning] = useState(false);
  const [bannerMsg, setBannerMsg] = useState("");
  const [tokenInput, setTokenInput] = useState(() => getApiToken());
  const [tokenSaved, setTokenSaved] = useState(() => Boolean(getApiToken()));
  const navigate = useNavigate();

  const loadSystemInfo = () => {
    api
      .getSystemInfo()
      .then((info) => {
        setSysInfo(info);
        setBannerMsg("");
      })
      .catch((err) => {
        if (String(err.message).includes("X-API-Token")) {
          setBannerMsg("API token required: enter X-API-Token in the top bar.");
        }
      });
    api.getMonitorStatus().then(setMonitorStatus).catch(() => {});
    api.getActiveCluster().then(setActiveCluster).catch(() => {});
    api
      .getAwsRegions()
      .then((res) => {
        if (res?.regions?.length) setRegions(res.regions);
      })
      .catch(() => {});
  };

  useEffect(() => {
    loadSystemInfo();
    const timer = setInterval(() => {
      api.getMonitorStatus().then(setMonitorStatus).catch(() => {});
    }, 15000);
    return () => clearInterval(timer);
  }, []);

  const handleDiscoverClusters = async (regionCode) => {
    setSelectedRegion(regionCode);
    try {
      const res = await api.listEksClusters(regionCode);
      setDiscoveredClusters(res.clusters || []);
      if (res.clusters?.length && !clusterName) {
        setClusterName(res.clusters[0]);
      }
      if (res.error) setBannerMsg(res.error);
      else setBannerMsg("");
    } catch {
      // Ignore silently on initial dropdown change if offline/unauthenticated
    }
  };

  const handleConnectCluster = async () => {
    const trimmed = clusterName.trim();
    if (!trimmed) {
      setBannerMsg("Enter or select an EKS cluster name before clicking Connect.");
      return;
    }
    setConnecting(true);
    setBannerMsg("");
    try {
      const res = await api.connectEksCluster(selectedRegion, trimmed);
      setActiveCluster(res.cluster);
      loadSystemInfo();
      window.dispatchEvent(new CustomEvent("k8sops:cluster-changed", { detail: res.cluster }));
    } catch (err) {
      setBannerMsg(err.message);
    } finally {
      setConnecting(false);
    }
  };

  const handleDisconnectCluster = async () => {
    setConnecting(true);
    setBannerMsg("");
    try {
      const res = await api.disconnectCluster();
      setActiveCluster(res.cluster);
      loadSystemInfo();
      window.dispatchEvent(new CustomEvent("k8sops:cluster-changed", { detail: res.cluster }));
    } catch (err) {
      setBannerMsg(err.message);
    } finally {
      setConnecting(false);
    }
  };

  const handleToggleMonitor = async () => {
    try {
      const next = monitorStatus?.paused ? await api.resumeMonitor() : await api.pauseMonitor();
      setMonitorStatus(next);
    } catch (err) {
      setBannerMsg(err.message);
    }
  };

  const handleSaveToken = () => {
    setApiToken(tokenInput);
    setTokenSaved(Boolean(tokenInput.trim()));
    loadSystemInfo();
  };

  const handleClearToken = () => {
    clearApiToken();
    setTokenInput("");
    setTokenSaved(false);
    setSysInfo(null);
  };

  const handleQuickDiagnose = async () => {
    setRunning(true);
    setBannerMsg("");
    try {
      const targetNs = sysInfo?.allowed_namespaces?.[0] || sysInfo?.readonly_namespaces?.[0] || "dev-team";
      const created = await api.runDiagnosis(targetNs);
      // Notify Diagnostics page immediately even if the user is already viewing it
      window.dispatchEvent(new CustomEvent("k8sops:diagnosis-created", { detail: { reportId: created?.id } }));
      navigate("/diagnostics");
    } catch (err) {
      setBannerMsg(err.message);
    } finally {
      setRunning(false);
    }
  };

  const monitorLabel = !monitorStatus
    ? "Monitor: —"
    : !monitorStatus.enabled
    ? "Monitor: Off"
    : monitorStatus.paused
    ? "Monitor: Paused"
    : monitorStatus.last_error
    ? "Monitor: Retrying"
    : `Monitor: Active (${monitorStatus.interval_seconds}s)`;

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-icon">
            <Activity size={20} />
          </div>
          <div>
            <h1>K8s AI Ops Platform</h1>
            <span>AWS EKS Operations Assistant</span>
          </div>
        </div>

        <nav className="nav-list">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
              >
                <Icon size={17} />
                <span>{item.label}</span>
              </NavLink>
            );
          })}
        </nav>

        <div className="sidebar-footer">
          <div>
            Active cluster: {activeCluster?.cluster_name ? `${activeCluster.cluster_name} (${activeCluster.region})` : sysInfo?.is_mock ? "Mock Demo" : "Default"}
          </div>
          <div>Allowed write ns: {sysInfo?.allowed_namespaces?.join(", ") || "—"}</div>
          <div>Read-only ns: {sysInfo?.readonly_namespaces?.join(", ") || "—"}</div>
        </div>
      </aside>

      <div className="main-area">
        <header className="topbar">
          <div className="status-pills">
            <span className={`pill ${sysInfo?.is_mock ? "mock" : "live"}`}>
              K8s: {sysInfo ? (sysInfo.is_mock ? "Mock Demo Mode" : activeCluster?.cluster_name || "Live Cluster") : "Connecting..."}
            </span>
            <button
              className={`pill ${monitorStatus?.last_error ? "mock" : monitorStatus?.paused ? "" : "live"}`}
              style={{ cursor: "pointer" }}
              onClick={handleToggleMonitor}
              title="Click to pause or resume continuous pod monitoring"
            >
              {monitorLabel}
            </button>
            <span className="pill">AI: {sysInfo?.ai_provider || "—"}</span>
          </div>

          <div className="row-actions">
            <div className="row-actions" style={{ gap: 6 }}>
              <Cloud size={14} style={{ color: "var(--accent)" }} />
              <select
                value={selectedRegion}
                onChange={(e) => handleDiscoverClusters(e.target.value)}
                aria-label="AWS Region"
                style={{ padding: "5px 8px", fontSize: 12 }}
              >
                {regions.map((r) => (
                  <option key={r.code} value={r.code}>
                    {r.code}
                  </option>
                ))}
              </select>
              <input
                list="eks-clusters-list"
                value={clusterName}
                onChange={(e) => setClusterName(e.target.value)}
                placeholder="EKS cluster name"
                aria-label="EKS Cluster Name"
                style={{ width: 150, padding: "5px 9px", fontSize: 12 }}
              />
              <datalist id="eks-clusters-list">
                {discoveredClusters.map((name) => (
                  <option key={name} value={name} />
                ))}
              </datalist>
              <button
                className="btn"
                style={{ padding: "5px 10px", fontSize: 12 }}
                onClick={handleConnectCluster}
                disabled={connecting}
              >
                {connecting ? "..." : "Connect"}
              </button>
              {activeCluster?.cluster_name && (
                <button
                  className="btn"
                  style={{ padding: "5px 10px", fontSize: 12 }}
                  onClick={handleDisconnectCluster}
                  disabled={connecting}
                >
                  Disconnect
                </button>
              )}
            </div>

            <div className="row-actions" style={{ gap: 6 }}>
              <KeyRound size={14} style={{ color: tokenSaved ? "var(--success)" : "var(--text-muted)" }} />
              <input
                type="password"
                value={tokenInput}
                onChange={(e) => setTokenInput(e.target.value)}
                placeholder="API Token (optional)"
                aria-label="API Token"
                style={{ width: 135, padding: "5px 9px", fontSize: 12 }}
              />
              <button className="btn" style={{ padding: "5px 10px", fontSize: 12 }} onClick={handleSaveToken}>
                Set
              </button>
              {tokenSaved && (
                <button className="btn" style={{ padding: "5px 10px", fontSize: 12 }} onClick={handleClearToken}>
                  Clear
                </button>
              )}
            </div>

            <button className="btn btn-primary" onClick={handleQuickDiagnose} disabled={running}>
              <Play size={14} />
              {running
                ? "Running..."
                : `Run Diagnosis (${sysInfo?.allowed_namespaces?.[0] || "dev-team"})`}
            </button>
          </div>
        </header>

        <main className="page-content">
          {bannerMsg && <div className="banner banner-danger">{bannerMsg}</div>}
          {children}
        </main>
      </div>
    </div>
  );
}
