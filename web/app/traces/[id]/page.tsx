import type { Metadata } from "next";
import { headers } from "next/headers";
import Link from "next/link";
import { redirect } from "next/navigation";

import { forwardedFor, TRACE_ID, traceFromAgent } from "@/lib/agent";
import { pageSession } from "@/lib/page-session";
import { usd } from "@/lib/results";
import { duration, summarizeTrace } from "@/lib/trace-summary";

import { TimelineLegend, TraceTimeline } from "../../components/TraceTimeline";
import { TraceView } from "../../components/TraceView";
import styles from "./trace.module.css";

export const metadata: Metadata = { title: "Trace" };

// One question's trace, from the agent's GET /v1/traces/{id}: only the user who asked can
// read it. The spans hold no rows and no answer text (docs/plans/phase-7.md, section 1.3).
// The timeline shows where the time went; the list below it, every span's attributes.
export default async function TracePage({ params }: PageProps<"/traces/[id]">) {
  const { id } = await params;
  const { config, session } = await pageSession();
  if (session === null) {
    redirect("/login");
  }
  const result = await traceFromAgent(config, session, id, forwardedFor(await headers(), config));
  if (!result.ok && result.status === 401) {
    redirect("/login?error=expired");
  }
  const langfuse = config.langfuseTraceUrl !== null && TRACE_ID.test(id) ? `${config.langfuseTraceUrl}${id}` : null;
  const summary = result.ok && result.body.spans.length > 0 ? summarizeTrace(result.body.spans) : null;
  return (
    <>
      <div className={styles.head}>
        <div>
          <p className="eyebrow">
            Trace <span className={styles.id}>{TRACE_ID.test(id) ? id : "?"}</span> · asked as {session.role}
          </p>
          <h1 className={styles.title}>Trace</h1>
          <p className={styles.links}>
            <Link href="/ask">Ask another question</Link>
            {langfuse !== null && (
              <a href={langfuse} rel="noreferrer" target="_blank" title="Opens in a new tab">
                Open in Langfuse<span aria-hidden="true"> ↗</span>
              </a>
            )}
          </p>
        </div>
        {summary !== null && (
          <dl className={styles.meta}>
            <dt>Total</dt>
            <dd>{duration(summary.totalMs)}</dd>
            <dt>Model calls</dt>
            <dd>
              {summary.modelCalls}
              {summary.inputTokens + summary.outputTokens > 0 &&
                `: ${summary.inputTokens.toLocaleString("en-US")} tokens in, ${summary.outputTokens.toLocaleString("en-US")} out`}
            </dd>
            <dt>Cost</dt>
            <dd>{summary.costUsd !== null ? usd(summary.costUsd) : "–"}</dd>
            <dt>Model</dt>
            <dd className="mono">{summary.models.length > 0 ? summary.models.join(", ") : "–"}</dd>
          </dl>
        )}
      </div>
      {result.ok ? (
        <>
          {summary !== null && (
            <article className="card">
              <h2>Where the {duration(summary.totalMs)} went</h2>
              <p className="sub">
                {result.body.spans.length} spans: the agent&apos;s steps, {summary.modelCalls} model{" "}
                {summary.modelCalls === 1 ? "call" : "calls"} and {summary.toolCalls}{" "}
                {summary.toolCalls === 1 ? "call" : "calls"} to the policy server. Spans hold no rows and no answer text.
              </p>
              <TraceTimeline rows={summary.rows} totalMs={summary.totalMs} label="Where the question's time went" />
              <TimelineLegend />
            </article>
          )}
          <article className="card">
            <h2>Every span</h2>
            <p className="sub">Each span&apos;s attributes, as the agent recorded them.</p>
            <TraceView trace={result.body} />
          </article>
        </>
      ) : (
        <p role="alert" data-testid="trace-error">
          {result.message}
        </p>
      )}
    </>
  );
}
