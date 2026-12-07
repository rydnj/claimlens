"use client";

import { useEffect, useState } from "react";

import { usd } from "@/lib/results";
import type { Role } from "@/lib/roles";
import { duration, summarizeTrace, type TraceSummary } from "@/lib/trace-summary";
import type { AskResponse, TraceResponse } from "@/lib/types";

import styles from "./AnswerPanel.module.css";
import { Signal } from "./Signal";
import { TraceTimeline } from "./TraceTimeline";

// Beside the answer: who asked, which model answered, how long it took and what it cost,
// its steps, and a small timeline, read from the question's own trace through the web's
// /api/traces/{id} (only its asker may read it). The time is the browser's own wait.

const TRACE_ID = /^[0-9a-f]{32}$/;
const STEPS = ["classify", "plan", "query", "check", "answer"];

interface Loaded {
  traceId: string;
  summary: TraceSummary | null;
}

function isTrace(value: unknown): value is TraceResponse {
  return typeof value === "object" && value !== null && Array.isArray((value as { spans?: unknown }).spans);
}

function Steps({ steps }: { steps: readonly string[] }) {
  return (
    <ol className={styles.steps}>
      {steps.map((step, index) => (
        <li key={`${index}-${step}`}>
          <span className={styles.step}>{step}</span>
        </li>
      ))}
    </ol>
  );
}

export function AnswerPanel({
  role,
  result,
  elapsedMs,
}: {
  role: Role;
  result: AskResponse | null;
  elapsedMs: number | null;
}) {
  const traceId = result !== null && TRACE_ID.test(result.trace_id) ? result.trace_id : null;
  const [loaded, setLoaded] = useState<Loaded | null>(null);

  useEffect(() => {
    if (traceId === null) return;
    const controller = new AbortController();
    fetch(`/api/traces/${traceId}`, { credentials: "same-origin", cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        const body: unknown = response.ok ? await response.json() : null;
        setLoaded({ traceId, summary: isTrace(body) && body.spans.length > 0 ? summarizeTrace(body.spans) : null });
      })
      .catch(() => {
        if (!controller.signal.aborted) setLoaded({ traceId, summary: null });
      });
    return () => controller.abort();
  }, [traceId]);

  if (result === null) {
    return (
      <aside className={`card ${styles.panel}`} aria-label="How an answer is made">
        <h2>How an answer is made</h2>
        <dl className={styles.meta}>
          <dt>Role</dt>
          <dd className="role-name">{role}</dd>
        </dl>
        <h3 className={styles.minor}>Steps</h3>
        <Steps steps={STEPS} />
        <p className={styles.note}>
          The agent classifies the question, plans, queries through the policy server, checks its answer against the
          result, and answers. Each answer shows its model, time, cost and a timeline of its steps here, with a link to its
          full trace.
        </p>
      </aside>
    );
  }

  const summary = loaded !== null && loaded.traceId === traceId ? loaded.summary : undefined;
  return (
    <aside className={`card ${styles.panel}`} aria-label="This answer">
      <h2>This answer</h2>
      <dl className={styles.meta}>
        <dt>Role</dt>
        <dd className="role-name">{role}</dd>
        <dt>Model</dt>
        <dd className="mono">{summary !== undefined && summary !== null && summary.models.length > 0 ? summary.models.join(", ") : "–"}</dd>
        <dt>Time</dt>
        <dd className={styles.figure}>{elapsedMs !== null ? duration(elapsedMs) : "–"}</dd>
        <dt>Cost</dt>
        <dd className={styles.figure}>{summary?.costUsd != null ? usd(summary.costUsd) : "–"}</dd>
        {summary !== undefined && summary !== null && summary.inputTokens + summary.outputTokens > 0 && (
          <>
            <dt>Tokens</dt>
            <dd className={styles.figure}>
              {summary.inputTokens.toLocaleString("en-US")} in, {summary.outputTokens.toLocaleString("en-US")} out
            </dd>
          </>
        )}
      </dl>
      {traceId === null ? (
        <p className={styles.note}>This answer has no trace.</p>
      ) : summary === undefined ? (
        <p className={styles.loading}>
          <Signal kind="live" />
          Reading the trace
        </p>
      ) : summary === null ? (
        <p className={styles.note}>The trace is not available.</p>
      ) : (
        <>
          {summary.steps.length > 0 && (
            <>
              <h3 className={styles.minor}>Steps</h3>
              <Steps steps={summary.steps} />
            </>
          )}
          <h3 className={styles.minor}>Timeline, {duration(summary.totalMs)} in the agent</h3>
          <TraceTimeline rows={summary.rows} totalMs={summary.totalMs} mini label="Where the agent's time went" />
        </>
      )}
      {traceId !== null && (
        <p className={styles.link}>
          <a href={`/traces/${traceId}`} rel="noreferrer" target="_blank" title="Opens in a new tab">
            Open the full trace<span aria-hidden="true"> ↗</span>
          </a>
        </p>
      )}
    </aside>
  );
}
