import type { Metadata } from "next";
import { redirect } from "next/navigation";

import { EXAMPLES, startingQuestion } from "@/lib/examples";
import { pageSession } from "@/lib/page-session";

import { AskForm } from "./ask-form";

export const metadata: Metadata = { title: "Ask" };

// Asking needs a login: the role comes from it, never from the question. A question in the
// address (?q=, from the overview) only fills the box; nothing is asked until the user
// presses Ask, so a link can never spend or ask on anyone's behalf.
export default async function AskPage({ searchParams }: PageProps<"/ask">) {
  const { config, session } = await pageSession();
  if (session === null) {
    redirect("/login");
  }
  const initialQuestion = startingQuestion((await searchParams)["q"]);
  return (
    <>
      <p className="eyebrow">Asked as {session.role}, through the policy server</p>
      <h1>Ask a question</h1>
      <p className="lead">
        Ask about the claims in plain words. The agent writes SQL, the server runs it as the{" "}
        <span className="role-name">{session.role}</span> role, and you see the answer, the result, the SQL and the
        trace.
      </p>
      <AskForm
        role={session.role}
        langfuseTraceUrl={config.langfuseTraceUrl}
        initialQuestion={initialQuestion}
        examples={EXAMPLES[session.role]}
      />
    </>
  );
}
