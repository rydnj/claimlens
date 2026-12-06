"use client";

import { useRef, useState, useSyncExternalStore, type FormEvent } from "react";

import { MAX_QUESTION_CHARS } from "@/lib/examples";
import { policyChecks } from "@/lib/policy-checks";
import { chartOf } from "@/lib/result-chart";
import type { Role } from "@/lib/roles";
import type { AskRequest, AskResponse, ErrorBody } from "@/lib/types";

import { AnswerPanel } from "../components/AnswerPanel";
import { AskResult } from "../components/AskResult";
import { PolicyChecks } from "../components/PolicyChecks";
import { ResultChart } from "../components/ResultChart";
import { Signal } from "../components/Signal";
import styles from "./ask-form.module.css";

// The ask form talks to the web's own /api/ask, never to the agent: the token stays on
// the server. A clarifying question from the agent gets a reply box; the reply goes back
// with the original question, as agent/api.py's `clarification`. A suggested question
// only fills the box: nothing is asked until the user presses Ask.

function noSubscription(): () => void {
  return () => undefined;
}

/** False while the server renders and until the page is hydrated; true after. */
function useHydrated(): boolean {
  return useSyncExternalStore(
    noSubscription,
    () => true,
    () => false,
  );
}

function isErrorBody(value: unknown): value is ErrorBody {
  if (typeof value !== "object" || value === null) return false;
  const error = (value as { error?: unknown }).error;
  return typeof error === "object" && error !== null && typeof (error as { message?: unknown }).message === "string";
}

export function AskForm({
  role,
  langfuseTraceUrl,
  initialQuestion,
  examples,
}: {
  role: Role;
  langfuseTraceUrl: string | null;
  initialQuestion: string;
  examples: readonly string[];
}) {
  const hydrated = useHydrated();
  const box = useRef<HTMLTextAreaElement>(null);
  const [question, setQuestion] = useState(initialQuestion);
  const [asked, setAsked] = useState<string | null>(null);
  const [reply, setReply] = useState("");
  const [result, setResult] = useState<AskResponse | null>(null);
  const [elapsedMs, setElapsedMs] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function send(body: AskRequest): Promise<void> {
    setPending(true);
    setError(null);
    const started = performance.now();
    try {
      const response = await fetch("/api/ask", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
        credentials: "same-origin",
        cache: "no-store",
      });
      const data: unknown = await response.json().catch(() => null);
      if (response.status === 401) {
        // Only a path on this site: never `//host` or anything absolute.
        const login =
          isErrorBody(data) && typeof data.login === "string" && /^\/(?![/\\])/.test(data.login) ? data.login : "/login";
        window.location.assign(login);
        return;
      }
      if (!response.ok) {
        setResult(null);
        setError(isErrorBody(data) ? data.error.message : "Something went wrong. Try again.");
        return;
      }
      setElapsedMs(performance.now() - started);
      setResult(data as AskResponse);
    } catch {
      setError("The web app did not answer. Try again.");
    } finally {
      setPending(false);
    }
  }

  function onAsk(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const text = question.trim();
    if (text === "" || pending) return;
    setAsked(text);
    setReply("");
    setResult(null);
    void send({ question: text });
  }

  function onReply(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const text = reply.trim();
    if (text === "" || pending || asked === null || result === null) return;
    void send({ question: asked, clarification: { asked: result.answer, reply: text } });
  }

  const chart = result !== null ? chartOf(result.table) : null;
  return (
    <div className={styles.grid}>
      <div className={styles.main}>
        <form className={`card ${styles.form}`} onSubmit={onAsk} aria-label="Ask a question">
          <label htmlFor="question" className={styles.label}>
            Question
          </label>
          <textarea
            id="question"
            ref={box}
            name="question"
            className={styles.question}
            rows={3}
            maxLength={MAX_QUESTION_CHARS}
            required
            value={question}
            placeholder={examples[0] ?? "Ask about the claims"}
            onChange={(event) => setQuestion(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
                event.currentTarget.form?.requestSubmit();
              }
            }}
          />
          <div className={styles.actions}>
            <button
              type="submit"
              className="commit"
              disabled={!hydrated || pending || question.trim() === ""}
              aria-busy={pending}
            >
              {pending && <Signal kind="live" />}
              {pending ? "Asking…" : "Ask"}
            </button>
            <span className={styles.hint}>
              {question.length}/{MAX_QUESTION_CHARS}
            </span>
          </div>
          {examples.length > 0 && (
            <ul className={styles.chips} aria-label="Example questions">
              {examples.map((example) => (
                <li key={example}>
                  <button
                    type="button"
                    disabled={pending}
                    onClick={() => {
                      setQuestion(example);
                      box.current?.focus();
                    }}
                  >
                    {example}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </form>

        {error !== null && (
          <p className={styles.error} role="alert" data-testid="error">
            <Signal kind="alert" />
            {error}
          </p>
        )}

        {result !== null && (
          <AskResult
            key={result.request_id}
            result={result}
            langfuseTraceUrl={langfuseTraceUrl}
            question={asked}
            figure={chart !== null ? <ResultChart shape={chart} /> : null}
            checks={<PolicyChecks checks={policyChecks(result, role)} />}
          />
        )}

        {result !== null && result.status === "clarify" && (
          <form className={`card ${styles.form}`} onSubmit={onReply} aria-label="Reply to the agent">
            <label htmlFor="reply" className={styles.label}>
              Your reply
            </label>
            <input
              id="reply"
              name="reply"
              className={styles.reply}
              maxLength={MAX_QUESTION_CHARS}
              required
              value={reply}
              onChange={(event) => setReply(event.target.value)}
            />
            <div className={styles.actions}>
              <button
                type="submit"
                className="commit"
                disabled={!hydrated || pending || reply.trim() === ""}
                aria-busy={pending}
              >
                {pending && <Signal kind="live" />}
                {pending ? "Sending…" : "Send reply"}
              </button>
            </div>
          </form>
        )}
      </div>
      <AnswerPanel role={role} result={result} elapsedMs={elapsedMs} />
    </div>
  );
}
