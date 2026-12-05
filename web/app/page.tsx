import { redirect } from "next/navigation";

import { pageSession } from "@/lib/page-session";

import { AskForm } from "./ask-form";

export default async function AskPage() {
  const { config, session } = await pageSession();
  if (session === null) {
    redirect("/login");
  }
  return (
    <>
      <h1>Ask a question</h1>
      <p className="lead">
        Ask about the claims in plain words. The agent writes SQL, the server runs it as the{" "}
        <span className="role-name">{session.role}</span> role, and you see the answer, the result, the SQL and the
        trace.
      </p>
      <AskForm langfuseTraceUrl={config.langfuseTraceUrl} />
    </>
  );
}
