import type { ReactNode } from "react";

import { columnClass, formatCell } from "@/lib/columns";
import type { AskResponse, Query } from "@/lib/types";

import styles from "./AskResult.module.css";
import { Signal, type SignalKind } from "./Signal";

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

// Light marks state only: each status shows its signal beside its word (docs/DESIGN.md).
const STATUS_SIGNALS: Record<AskResponse["status"], SignalKind> = {
  answered: "done",
  clarify: "caution",
  declined: "caution",
  blocked: "alert",
  failed: "alert",
};

/** Cinzel sets a title of up to 32 characters, in the scripts it has. */
export const INSCRIPTION_LIMIT = 32;
const INSCRIPTION_SCRIPTS = /^[\p{Script=Latin}\p{Script=Common}\p{Script=Inherited}]*$/u;
const SHORT_TITLE = "Your question";

export function fitsInscription(title: string): boolean {
  return [...title].length <= INSCRIPTION_LIMIT && INSCRIPTION_SCRIPTS.test(title);
}

export { columnClass, formatCell };

function sqlOf(query: Query): string {
  return query.executed_sql ?? query.submitted;
}

/**
 * The record in focus is titled by its question: in Cinzel when it fits, otherwise under a
 * short title in Cinzel, with the question itself in the civic face.
 */
function Inscription({ question }: { question: string | null }) {
  if (question !== null && fitsInscription(question)) {
    return <h2 className={styles.inscription}>{question}</h2>;
  }
  return (
    <>
      <h2 className={styles.inscription}>{SHORT_TITLE}</h2>
      {question !== null && <p className={styles.question}>{question}</p>}
    </>
  );
}

export function AskResult({
  result,
  langfuseTraceUrl,
  question = null,
  figure = null,
  checks = null,
}: {
  result: AskResponse;
  langfuseTraceUrl: string | null;
  question?: string | null;
  /** The table as a chart, set beside it (components/ResultChart.tsx). */
  figure?: ReactNode;
  /** What the policy checked (components/PolicyChecks.tsx). */
  checks?: ReactNode;
}) {
  const answered = result.status === "answered";
  const traceId = TRACE_ID.test(result.trace_id) ? result.trace_id : null;
  const table = result.table;
  const classes = table?.columns.map((column) => {
    const kind = columnClass(column);
    return kind === null ? undefined : styles[kind];
  }) ?? [];
  return (
    <section className={styles.result} aria-label="Answer" data-status={result.status}>
      <div className={styles.honour}>
        <div className={styles.head}>
          <Inscription question={question} />
          <p className={styles.status} data-testid="status">
            <Signal kind={STATUS_SIGNALS[result.status]} />
            {STATUS_LABELS[result.status]}
          </p>
        </div>
        {/* The seal, in gold leaf: drawn by CSS masks, so the record holds no SVG of its own. */}
        {answered && <span className={styles.seal} aria-hidden="true" />}
      </div>
      {/* Gold marks the record in focus: an answer. A refusal or a question back is no record. */}
      <div className={answered ? styles.gilt : styles.seam} aria-hidden="true" />
      <p className={styles.answer} data-testid="answer">
        {result.answer}
      </p>

      {table !== null && (
        <div className={figure !== null ? styles.split : styles.single}>
          {figure}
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
                    <th key={index} scope="col" title={column.type} className={classes[index]}>
                      {column.name}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {table.rows.map((row, rowIndex) => (
                  <tr key={rowIndex}>
                    {row.map((cell, cellIndex) => (
                      <td
                        key={cellIndex}
                        className={[classes[cellIndex], cell === null ? styles.nullCell : undefined]
                          .filter(Boolean)
                          .join(" ") || undefined}
                      >
                        {formatCell(cell)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {result.metric !== null && (
        <dl className={styles.metric} data-testid="metric">
          <dt>Metric</dt>
          <dd>
            {result.metric.label} (<span className={styles.identifier}>{result.metric.name}</span>)
          </dd>
          <dt>Definition</dt>
          <dd>{result.metric.definition}</dd>
          <dt>Unit</dt>
          <dd>{result.metric.unit}</dd>
        </dl>
      )}

      {checks}

      {result.queries.length > 0 && (
        <details className={styles.queries} open={answered}>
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
          <a href={`/traces/${traceId}`} rel="noreferrer" target="_blank" title="Opens in a new tab">
            Trace<span aria-hidden="true"> ↗</span>
          </a>
          {langfuseTraceUrl !== null && (
            <a href={`${langfuseTraceUrl}${traceId}`} rel="noreferrer" target="_blank" title="Opens in a new tab">
              Open in Langfuse<span aria-hidden="true"> ↗</span>
            </a>
          )}
          <span className={styles.requestId}>request {result.request_id}</span>
        </p>
      )}
    </section>
  );
}
