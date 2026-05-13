import React, { useMemo, useState } from "react";

const pipelineSteps = ["Query", "Retrieval", "SQL", "Validation", "Repair", "Execution"];

export default function App() {
  const [query, setQuery] = useState("show active users and their email");
  const [result, setResult] = useState(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState("");

  const columns = useMemo(() => {
    if (!result || !result.rows || result.rows.length === 0) return [];
    return Object.keys(result.rows[0]);
  }, [result]);

  const handleSubmit = async (event) => {
    event.preventDefault();
    setIsLoading(true);
    setError("");
    setResult(null);

    try {
      const base = (import.meta.env.VITE_API_BASE || "").replace(/\/$/, "");
      const response = await fetch(`${base}/api/v1/query`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query })
      });

      const data = await response.json();
      const normalized = {
        sql: data.sql || "",
        retrievedTables: Array.isArray(data.retrieved_tables) ? data.retrieved_tables : [],
        rows: Array.isArray(data.rows) ? data.rows : [],
        metrics: {
          latencyMs: Number(data.latency_ms || 0),
          repairAttempts: Number(data.repair_attempts || 0),
          success: Boolean(data.success ?? !data.error)
        },
        error: data.error || null
      };

      if (!response.ok || normalized.error) {
        setError(normalized.error || "Backend returned an error.");
      }

      setResult(normalized);
    } catch (err) {
      setError("Request failed. Check the API server or base URL.");
    } finally {
      setIsLoading(false);
    }
  };

  const metrics = result?.metrics || { latencyMs: 0, repairAttempts: 0, success: false };
  const latencySeconds = metrics.latencyMs ? metrics.latencyMs / 1000 : 0;
  const hasResult = Boolean(result);
  const repairUsed = metrics.repairAttempts > 0;

  return (
    <div className="app">
      <header className="header">
        <div>
          <p className="eyebrow">NLP to SQL</p>
          <h1>Query Console</h1>
          <p className="subtitle">Explainable pipeline output for each natural language request.</p>
        </div>
        <div className="pill">RAG + Validator + Execution</div>
      </header>

      <section className="panel">
        <div className="panel-header">
          <h2>Natural Language Query</h2>
          <span className="status">{isLoading ? "Running" : "Idle"}</span>
        </div>
        <div className="pipeline">
          {pipelineSteps.map((step, index) => (
            <div className="pipeline-item" key={step}>
              <span
                className={
                  "pipeline-step" +
                  (isLoading ? " active" : "") +
                  (hasResult ? " done" : "") +
                  (step === "Repair" && repairUsed ? " warn" : "")
                }
              >
                {step}
              </span>
              {index < pipelineSteps.length - 1 ? <span className="pipeline-arrow">→</span> : null}
            </div>
          ))}
        </div>
        <form onSubmit={handleSubmit} className="query-form">
          <textarea
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            rows={3}
            spellCheck={false}
            placeholder="Describe the data you need..."
          />
          <div className="form-actions">
            <button type="submit" disabled={isLoading || !query.trim()}>
              {isLoading ? "Running pipeline..." : "Run Query"}
            </button>
            {error ? <span className="error">{error}</span> : null}
          </div>
        </form>
        {!error && !isLoading && !hasResult ? (
          <p className="muted">Submit a query to view SQL, tables, and results.</p>
        ) : null}
      </section>

      <div className="grid">
        <section className="panel">
          <div className="panel-header">
            <h2>Generated SQL</h2>
          </div>
          <pre className="sql-block">
            {result?.sql || (isLoading ? "-- generating SQL..." : "-- waiting for a query")}
          </pre>
          {result?.error ? <p className="error-block">Backend error: {result.error}</p> : null}
        </section>

        <section className="panel">
          <div className="panel-header">
            <h2>Retrieved Tables</h2>
          </div>
          <div className="table-list">
            {(result?.retrievedTables || []).length ? (
              result.retrievedTables.map((table) => (
                <span className="tag" key={table}>
                  {table}
                </span>
              ))
            ) : (
              <p className="muted">
                {isLoading ? "Retrieving schema context..." : "No tables retrieved yet."}
              </p>
            )}
          </div>
        </section>
      </div>

      <section className="panel">
        <div className="panel-header">
          <h2>Query Results</h2>
          <span className={`status ${metrics.success ? "ok" : "fail"}`}>
            {metrics.success ? "Success" : isLoading ? "Running" : "Not Executed"}
          </span>
        </div>
        {columns.length ? (
          <div className="table-wrapper">
            <table>
              <thead>
                <tr>
                  {columns.map((col) => (
                    <th key={col}>{col}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {result.rows.map((row, idx) => (
                  <tr key={idx}>
                    {columns.map((col) => (
                      <td key={col}>{row[col]}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="muted">
            {isLoading
              ? "Waiting for execution results..."
              : hasResult
              ? "No rows returned for this query."
              : "Run a query to see tabular results."}
          </p>
        )}
      </section>

      <section className="panel">
        <div className="panel-header">
          <h2>Metrics</h2>
          <span className="status">Telemetry</span>
        </div>
        <div className="metrics">
          <div className="metric">
            <p className="metric-label">Latency</p>
            <p className="metric-value">
              {latencySeconds ? `${latencySeconds.toFixed(2)} s` : "--"}
            </p>
          </div>
          <div className="metric">
            <p className="metric-label">Repair Attempts</p>
            <p className="metric-value">{metrics.repairAttempts}</p>
          </div>
          <div className="metric">
            <p className="metric-label">Status</p>
            <p className={`metric-value ${metrics.success ? "ok" : "fail"}`}>
              {metrics.success ? "Success" : isLoading ? "Running" : "Pending"}
            </p>
          </div>
        </div>
      </section>
      <footer className="footer">Local LLM • FAISS • SQLite • Redis</footer>
    </div>
  );
}
