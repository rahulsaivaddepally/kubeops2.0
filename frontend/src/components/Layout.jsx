import React, { useEffect, useState } from "react";
import { NavLink, useNavigate } from "react-router-dom";
import {
  Activity,
  Bot,
  CheckCircle2,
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

export default function Layout({ children }) {
  const [sysInfo, setSysInfo] = useState(null);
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
  };

  useEffect(() => {
    loadSystemInfo();
  }, []);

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
      const targetNs = sysInfo?.allowed_namespaces?.[0] || "dev-team";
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
          <div>Allowed write ns: {sysInfo?.allowed_namespaces?.join(", ") || "dev-team"}</div>
          <div>Read-only ns: {sysInfo?.readonly_namespaces?.join(", ") || "—"}</div>
        </div>
      </aside>

      <div className="main-area">
        <header className="topbar">
          <div className="status-pills">
            <span className={`pill ${sysInfo?.is_mock ? "mock" : "live"}`}>
              K8s: {sysInfo ? (sysInfo.is_mock ? "Mock Demo Mode" : "Live Cluster") : "Connecting..."}
            </span>
            <span className="pill">AI: {sysInfo?.ai_provider || "—"}</span>
            <span className="pill">
              Prometheus: {sysInfo?.prometheus?.available ? "Connected" : "Optional (Offline)"}
            </span>
          </div>
          <div className="row-actions">
            <div className="row-actions" style={{ gap: 6 }}>
              <KeyRound size={14} style={{ color: tokenSaved ? "var(--success)" : "var(--text-muted)" }} />
              <input
                type="password"
                value={tokenInput}
                onChange={(e) => setTokenInput(e.target.value)}
                placeholder="API Token (optional)"
                aria-label="API Token"
                style={{ width: 165, padding: "5px 9px", fontSize: 12 }}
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
                ? "Running 6 Agents..."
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
