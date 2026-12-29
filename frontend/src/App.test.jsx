import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import App from "./App";

global.fetch = vi.fn((url) => {
  if (String(url).includes("/api/system/info")) {
    return Promise.resolve({
      ok: true,
      json: () =>
        Promise.resolve({
          app_name: "Intelligent Kubernetes Operations Platform",
          is_mock: true,
          ai_provider: "mock",
          allowed_namespaces: ["dev-team"],
          readonly_namespaces: ["dev-team", "test-team"],
          prometheus: { available: false },
        }),
    });
  }
  if (String(url).includes("/api/cluster/overview")) {
    return Promise.resolve({
      ok: true,
      json: () =>
        Promise.resolve({
          cluster_health: "degraded",
          data_source: "mock",
          is_mock: true,
          totals: {
            namespaces: 2,
            deployments: 5,
            pods: 6,
            running_pods: 2,
            failed_pods: 4,
            pending_approvals: 0,
            diagnostic_reports: 0,
          },
          namespaces: [
            { namespace: "dev-team", deployments: 4, pods: 4, running_pods: 0, failed_pods: 4, can_remediate: true },
            { namespace: "test-team", deployments: 1, pods: 2, running_pods: 2, failed_pods: 0, can_remediate: false },
          ],
          recent_incidents: [],
          prometheus: { available: false },
        }),
    });
  }
  return Promise.resolve({ ok: true, json: () => Promise.resolve([]) });
});

describe("Dashboard App", () => {
  it("renders sidebar navigation and overview title", async () => {
    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>
    );
    expect(screen.getByText("K8s AI Ops Platform")).toBeInTheDocument();
    expect(screen.getByText("Approval Center")).toBeInTheDocument();
    expect(screen.getByText("YAML Recommendations")).toBeInTheDocument();
    expect(await screen.findByText("Cluster Overview")).toBeInTheDocument();
  });
});
