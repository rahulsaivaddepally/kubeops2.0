import React, { useMemo } from "react";

/**
 * Computes a positional line-by-line diff using Longest Common Subsequence (LCS)
 * so repeated lines (e.g. blank lines, `name: app`, `cpu: 100m`) are highlighted
 * accurately at their actual changed positions.
 */
function computeLcsDiff(oldLines, newLines) {
  const m = oldLines.length;
  const n = newLines.length;
  const dp = Array.from({ length: m + 1 }, () => new Uint16Array(n + 1));

  for (let i = m - 1; i >= 0; i -= 1) {
    for (let j = n - 1; j >= 0; j -= 1) {
      if (oldLines[i] === newLines[j]) {
        dp[i][j] = dp[i + 1][j + 1] + 1;
      } else {
        dp[i][j] = Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
  }

  const left = [];
  const right = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (oldLines[i] === newLines[j]) {
      left.push({ ln: i + 1, text: oldLines[i], type: "same" });
      right.push({ ln: j + 1, text: newLines[j], type: "same" });
      i += 1;
      j += 1;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      left.push({ ln: i + 1, text: oldLines[i], type: "removed" });
      right.push({ ln: "", text: "", type: "empty" });
      i += 1;
    } else {
      left.push({ ln: "", text: "", type: "empty" });
      right.push({ ln: j + 1, text: newLines[j], type: "added" });
      j += 1;
    }
  }
  while (i < m) {
    left.push({ ln: i + 1, text: oldLines[i], type: "removed" });
    right.push({ ln: "", text: "", type: "empty" });
    i += 1;
  }
  while (j < n) {
    left.push({ ln: "", text: "", type: "empty" });
    right.push({ ln: j + 1, text: newLines[j], type: "added" });
    j += 1;
  }
  return { left, right };
}

export default function YamlDiffViewer({ oldYaml = "", proposedYaml = "", diffText = "" }) {
  const { left, right } = useMemo(() => {
    const a = oldYaml.split("\n");
    const b = proposedYaml.split("\n");
    return computeLcsDiff(a, b);
  }, [oldYaml, proposedYaml]);

  return (
    <div>
      <div className="yaml-grid">
        <div className="yaml-pane">
          <div className="yaml-pane-header">Existing YAML (Current)</div>
          <div className="yaml-code">
            {left.map((line, idx) => (
              <div
                key={`old-${idx}`}
                className={`yaml-line ${line.type === "removed" ? "removed" : ""}`}
                style={line.type === "empty" ? { opacity: 0.3 } : undefined}
              >
                <span className="yaml-ln">{line.ln}</span>
                <span>{line.text || " "}</span>
              </div>
            ))}
          </div>
        </div>
        <div className="yaml-pane">
          <div className="yaml-pane-header">Proposed YAML (Recommended)</div>
          <div className="yaml-code">
            {right.map((line, idx) => (
              <div
                key={`new-${idx}`}
                className={`yaml-line ${line.type === "added" ? "added" : ""}`}
                style={line.type === "empty" ? { opacity: 0.3 } : undefined}
              >
                <span className="yaml-ln">{line.ln}</span>
                <span>{line.text || " "}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      {diffText && (
        <div style={{ marginTop: 12 }}>
          <div style={{ fontSize: 12, color: "var(--text-secondary)", marginBottom: 6 }}>
            Unified Patch Diff (from backend)
          </div>
          <pre className="log-box">{diffText}</pre>
        </div>
      )}
    </div>
  );
}
