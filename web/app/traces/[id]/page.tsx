import type { Metadata } from "next";
import { headers } from "next/headers";
import Link from "next/link";
import { redirect } from "next/navigation";

import { forwardedFor, TRACE_ID, traceFromAgent } from "@/lib/agent";
import { pageSession } from "@/lib/page-session";

import { TraceView } from "../../components/TraceView";

export const metadata: Metadata = { title: "Trace" };

// One question's trace, from the agent's GET /v1/traces/{id}: only the user who asked can
// read it. The spans hold no rows and no answer text (docs/plans/phase-7.md, section 1.3).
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
  return (
    <>
      <h1>Trace</h1>
      <p>
        <Link href="/">Back to the question</Link>
        {langfuse !== null && (
          <>
            {" · "}
            <a href={langfuse} rel="noreferrer" target="_blank">
              Open in Langfuse
            </a>
          </>
        )}
      </p>
      {result.ok ? (
        <TraceView trace={result.body} />
      ) : (
        <p role="alert" data-testid="trace-error">
          {result.message}
        </p>
      )}
    </>
  );
}
