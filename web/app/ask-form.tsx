"use client";

import { useState, useSyncExternalStore, type FormEvent } from "react";

import type { AskRequest, AskResponse, ErrorBody } from "@/lib/types";

import { AskResult } from "./components/AskResult";
import { Signal } from "./components/Signal";
import styles from "./ask-form.module.css";

// The ask form talks to the web's own /api/ask, never to the agent: the token stays on
// the server. A clarifying question from the agent gets a reply box; the reply goes back
// with the original question, as agent/api.py's `clarification`.

const MAX_CHARS = 1_000;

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

export function AskForm({ langfuseTraceUrl }: { langfuseTraceUrl: string | null }) {
  const hydrated = useHydrated();
  const [question, setQuestion] = useState("");
  const [asked, setAsked] = useState<string | null>(null);
  const [reply, setReply] = useState("");
  const [result, setResult] = useState<AskResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function send(body: AskRequest): Promise<void> {
    setPending(true);
    setError(null);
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

  return (
    <div className={styles.ask}>
      <form className={styles.form} onSubmit={onAsk} aria-label="Ask a question">
        <label htmlFor="question" className={styles.label}>
          Question
        </label>
        <textarea
          id="question"
          name="question"
          className={styles.question}
          rows={3}
          maxLength={MAX_CHARS}
          required
          value={question}
          placeholder="Who are the top five patients by charges?"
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
            {question.length}/{MAX_CHARS}
          </span>
        </div>
      </form>

      {error !== null && (
        <p className={styles.error} role="alert" data-testid="error">
          <Signal kind="alert" />
          {error}
        </p>
      )}

      {result !== null && (
        <AskResult key={result.request_id} result={result} langfuseTraceUrl={langfuseTraceUrl} question={asked} />
      )}

      {result !== null && result.status === "clarify" && (
        <form className={styles.form} onSubmit={onReply} aria-label="Reply to the agent">
          <label htmlFor="reply" className={styles.label}>
            Your reply
          </label>
          <input
            id="reply"
            name="reply"
            className={styles.reply}
            maxLength={MAX_CHARS}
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
  );
}
