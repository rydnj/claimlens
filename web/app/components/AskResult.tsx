import type { AskResponse, Cell, Query } from "@/lib/types";

import styles from "./AskResult.module.css";

// One answer from the agent. Every value from the agent (the answer, column names, cells,
// SQL, the metric) is a React text child, so React escapes it: markup and markdown show as
// the characters they are, and make no element (POLICY.md section 7, D139). Nothing here
// sets HTML, and the lint forbids it (react/no-danger).

const TRACE_ID = /^[0-9a-f]{32}$/;

const STATUS_LABELS: Record<AskResponse["status"], string> = {
  answered: "Answered",
  clarify: "The agent needs a detail",
  declined: "Declined",
  blocked: "Blocked",
  failed: "Not answered",
};

export function formatCell(cell: Cell): string {
  if (cell === null) {
    return "";
  }
  return String(cell);
}

function sqlOf(query: Query): string {
  return query.executed_sql ?? query.submitted;
}

export function AskResult({ result, langfuseTraceUrl }: { result: AskResponse; langfuseTraceUrl: string | null }) {
  const traceId = TRACE_ID.test(result.trace_id) ? result.trace_id : null;
  const table = result.table;
  return (
    <section className={styles.result} aria-label="Answer" data-status={result.status}>
      <p className={styles.status} data-testid="status">
        {STATUS_LABELS[result.status]}
      </p>
      <p className={styles.answer} data-testid="answer">
        {result.answer}
      </p>

      {table !== null && (
        <div className={styles.tableWrap}>
          <table className={styles.table} data-testid="result-table">
            <caption className={styles.caption}>
              {table.truncated
                ? `First ${table.rows.length} of ${table.row_count} rows`
                : `${table.row_count} ${table.row_count === 1 ? "row" : "rows"}`}
            </caption>
            <thead>
              <tr>
                {table.columns.map((column, index) => (
                  <th key={index} scope="col" title={column.type}>
                    {column.name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {table.rows.map((row, rowIndex) => (
                <tr key={rowIndex}>
                  {row.map((cell, cellIndex) => (
                    <td key={cellIndex} className={cell === null ? styles.nullCell : undefined}>
                      {formatCell(cell)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {result.metric !== null && (
        <dl className={styles.metric} data-testid="metric">
          <dt>Metric</dt>
          <dd>
            {result.metric.label} ({result.metric.name})
          </dd>
          <dt>Definition</dt>
          <dd>{result.metric.definition}</dd>
          <dt>Unit</dt>
          <dd>{result.metric.unit}</dd>
        </dl>
      )}

      {result.queries.length > 0 && (
        <details className={styles.queries} open={result.status === "answered"}>
          <summary>
            SQL ({result.queries.length} {result.queries.length === 1 ? "query" : "queries"})
          </summary>
          <ol>
            {result.queries.map((query, index) => (
              <li key={index}>
                <p className={styles.queryMeta}>
                  {query.tool}
                  {query.refused !== null ? `, refused: ${query.refused}` : ""}
                  {query.row_count !== null ? `, ${query.row_count} rows` : ""}
                  {query.suppressed_cells ? `, ${query.suppressed_cells} cells suppressed` : ""}
                </p>
                <pre className={styles.sql}>
                  <code data-testid={`sql-${index}`}>{sqlOf(query)}</code>
                </pre>
              </li>
            ))}
          </ol>
        </details>
      )}

      {traceId !== null && (
        <p className={styles.links}>
          <a href={`/traces/${traceId}`}>Trace</a>
          {langfuseTraceUrl !== null && (
            <>
              {" · "}
              <a href={`${langfuseTraceUrl}${traceId}`} rel="noreferrer" target="_blank">
                Open in Langfuse
              </a>
            </>
          )}
          <span className={styles.requestId}>request {result.request_id}</span>
        </p>
      )}
    </section>
  );
}
