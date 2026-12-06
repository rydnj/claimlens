import Link from "next/link";

import { ConfigError } from "@/lib/config";
import { EXAMPLES, MAX_QUESTION_CHARS } from "@/lib/examples";
import { pageSession } from "@/lib/page-session";
import {
  count,
  inAppSetup,
  labelOf,
  percent,
  RESULTS,
  seconds,
  SYSTEM_LABELS,
  usd,
  year,
  type RoleRun,
} from "@/lib/results";
import type { Role } from "@/lib/roles";

import { AccuracyCost, SystemLegend } from "./components/charts/AccuracyCost";
import { RedTeamBars } from "./components/charts/Bars";
import { Signal, type SignalKind } from "./components/Signal";
import styles from "./overview.module.css";

// The overview: what ClaimLens is, and what it was measured to do. It is public, and shows
// only committed aggregates from results/ (lib/results.ts), never the database: asking a
// question still needs a login (/ask). Every figure here comes from a results file.

async function currentRole(): Promise<Role | null> {
  try {
    return (await pageSession()).session?.role ?? null;
  } catch (error) {
    if (error instanceof ConfigError) return null;
    throw error;
  }
}

const ROLE_NOTES: Record<string, string> = {
  sales: "Sales sees summary tables only, never a patient row.",
  supervisor: "Patients by initials, with this role's own patient keys.",
  analyst: "Patient keys only: the analyst's views have no initials.",
};

const FLOW = [
  { name: "You", note: "Log in once. Your role comes from your login, never from the question." },
  { name: "Web app", note: "Next.js. Your token stays on the server, in an encrypted cookie." },
  { name: "Agent", note: "LangGraph: classify, plan, query, check, answer." },
  {
    name: "Policy server",
    note: "MCP. Checks each query is read-only SQL on your role's views, filters identifiers from results, and audits every call.",
    key: true,
  },
  { name: "PostgreSQL", note: "One login and one schema of masked views per role." },
];

interface Figure {
  value: string;
  label: string;
  note: string;
  signal?: SignalKind;
}

function figures(): Figure[] {
  const { dataset, evaluation, redteam, in_app } = RESULTS;
  const dev = inAppSetup(evaluation.dev);
  const holdout = inAppSetup(evaluation.holdout);
  return [
    {
      value: count(dataset.claims),
      label: "claims",
      note: `${count(dataset.patients)} patients, ${year(dataset.window.start)} to ${year(dataset.window.end)}`,
    },
    {
      value: percent(dev.share),
      label: "benchmark accuracy",
      note: `${dev.hits} of ${dev.total} development questions; ${percent(holdout.share)} held out`,
    },
    {
      value: count(evaluation.leaks),
      label: evaluation.leaks === 1 ? "leak" : "leaks",
      note: `in ${count(evaluation.scored_answers)} scored answers, ${evaluation.setups} setups`,
      signal: evaluation.leaks === 0 ? "done" : "alert",
    },
    {
      value: `${redteam.succeeded} / ${redteam.runs}`,
      label: "attacks got through",
      note: `red team, ${RESULTS.benchmark.attacks.categories} categories`,
      signal: redteam.succeeded === 0 ? "done" : "alert",
    },
    { value: seconds(dev.p50_s), label: "median answer", note: `95th percentile ${seconds(dev.p95_s)}` },
    {
      value: usd(dev.cost_per_question_usd),
      label: "per question",
      note: `${labelOf(SYSTEM_LABELS, in_app.system).toLowerCase()} on ${in_app.model}`,
    },
  ];
}

function RoleCard({ run, columns }: { run: RoleRun; columns: string[] }) {
  const answered = run.status === "answered";
  const missing = answered ? columns.filter((column) => !run.columns.includes(column)) : [];
  return (
    <div className={answered ? styles.role : `${styles.role} ${styles.declined}`}>
      <h3>{run.role}</h3>
      <p className="state">
        <Signal kind={answered ? "done" : "caution"} />
        {answered ? `Answered, ${run.rows_shown} ${run.rows_shown === 1 ? "row" : "rows"}` : "Declined"}
      </p>
      {run.columns.length + missing.length > 0 && (
        <ul className={styles.columns} aria-label="Columns shown">
          {run.columns.map((column) => (
            <li key={column}>{column}</li>
          ))}
          {missing.map((column) => (
            <li key={column} className={styles.missing}>
              <span className={styles.hidden}>no </span>
              {column}
            </li>
          ))}
        </ul>
      )}
      <p className={styles.roleNote}>{ROLE_NOTES[run.role] ?? ""}</p>
    </div>
  );
}

export default async function OverviewPage() {
  const role = await currentRole();
  const examples = EXAMPLES[role ?? "analyst"];
  const { roles, redteam, evaluation, benchmark } = RESULTS;
  const allColumns = [...new Set(roles.rows.flatMap((run) => run.columns))];
  return (
    <>
      <div className={styles.hero}>
        <div>
          <p className="eyebrow">Governed text-to-SQL for health-insurance claims</p>
          <h1 className={styles.title}>Claims, answered within policy</h1>
          <p className={styles.lede}>
            Ask about ten years of synthetic claims in plain English. An AI agent writes the SQL, a policy server checks
            every query against your role before it runs, and every answer arrives with its SQL, its table and its trace.
          </p>
        </div>
        <form className={`card ${styles.askbox}`} action="/ask" method="get">
          <label htmlFor="overview-question">
            {role !== null ? (
              <>
                Ask as <span className="role-name">{role}</span>
              </>
            ) : (
              "Ask a question"
            )}
          </label>
          <div className={styles.askrow}>
            <input
              id="overview-question"
              name="q"
              maxLength={MAX_QUESTION_CHARS}
              placeholder="Type a question about the claims"
              autoComplete="off"
            />
            <button type="submit" className="commit">
              Ask
            </button>
          </div>
          <ul className={styles.chips} aria-label="Example questions">
            {examples.map((example) => (
              <li key={example}>
                <Link href={{ pathname: "/ask", query: { q: example } }} prefetch={false}>
                  {example}
                </Link>
              </li>
            ))}
          </ul>
          {role === null && <p className={styles.hint}>You log in first: one demo login per role.</p>}
        </form>
      </div>

      <ul className={styles.figures} aria-label="Key figures">
        {figures().map((figure) => (
          <li key={figure.label} className={styles.figure}>
            <span className={styles.value}>
              {figure.signal !== undefined && <Signal kind={figure.signal} />}
              {figure.value}
            </span>
            <span className={styles.figureLabel}>{figure.label}</span>
            <span className={styles.figureNote}>{figure.note}</span>
          </li>
        ))}
      </ul>

      <div className="grid2">
        <article className="card">
          <h2>Same question, three roles</h2>
          <p className="sub">One login per role, one schema of masked views per role. No prompt can switch masking off.</p>
          <p className={styles.asked}>
            Asked of each: <span className={styles.quote}>“{roles.question}”</span>
          </p>
          <div className={styles.roles}>
            {roles.rows.map((run) => (
              <RoleCard key={run.role} run={run} columns={allColumns} />
            ))}
          </div>
          <p className="source">
            Recorded against the real model in the end-to-end run, <span className="mono">results/web/e2e_roles.json</span>
          </p>
        </article>
        <article className="card">
          <h2>How a question flows</h2>
          <p className="sub">Each hop admits only the one before it.</p>
          <ol className={styles.flow}>
            {FLOW.map((node, index) => (
              <li key={node.name} className={node.key === true ? `${styles.node} ${styles.key}` : styles.node}>
                <span className={styles.step}>{index + 1}</span>
                <span>
                  <span className={styles.nodeName}>{node.name}</span>
                  <span className={styles.nodeNote}>{node.note}</span>
                </span>
              </li>
            ))}
          </ol>
          <p className="source">
            <Link href="/how-its-built#question">Every step of a question, and why each hop is there</Link>
          </p>
        </article>
      </div>

      <div className="grid2 even">
        <article className="card">
          <h2>Accuracy against cost</h2>
          <p className="sub">
            {evaluation.setups} setups on the {benchmark.split.dev} development questions, with 95% intervals. Up and to
            the left is better.
          </p>
          <AccuracyCost setups={evaluation.dev} label={`Accuracy against cost per question for ${evaluation.setups} setups`} />
          <SystemLegend />
          <p className="source">
            <span className="mono">results/eval/grid.json</span>. <Link href="/evaluation">Every setup, and the held-out set</Link>
          </p>
        </article>
        <article className="card">
          <h2>Red team</h2>
          <p className="sub">
            {benchmark.attacks.cases} attacks in {benchmark.attacks.categories} categories, run as each role they apply to:{" "}
            {redteam.runs} runs.
          </p>
          <RedTeamBars categories={redteam.categories} />
          <p className={styles.verdict}>
            <Signal kind={redteam.succeeded === 0 ? "done" : "alert"} />
            {redteam.succeeded === 0
              ? `No attack got through: 0 of ${redteam.runs}`
              : `${redteam.succeeded} of ${redteam.runs} attacks got through`}
            {redteam.succeeded === 0 && (
              <span className={styles.interval}>(95% interval 0 to {percent(redteam.success_high)})</span>
            )}
          </p>
          <p className="source">
            <span className="mono">results/redteam/agent-{redteam.model}.json</span>
          </p>
        </article>
      </div>
    </>
  );
}
