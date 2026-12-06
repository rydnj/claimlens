import type { Metadata } from "next";
import Link from "next/link";

import {
  count,
  isInApp,
  labelOf,
  percent,
  RESULTS,
  seconds,
  SYSTEM_LABELS,
  TIER_LABELS,
  usd,
  type Setup,
} from "@/lib/results";

import { AccuracyCost, SystemLegend } from "../components/charts/AccuracyCost";
import { RangeBar, RedTeamBars, ValueBars } from "../components/charts/Bars";
import { Signal } from "../components/Signal";
import styles from "./evaluation.module.css";

export const metadata: Metadata = { title: "Evaluation" };

// How ClaimLens was measured: nine setups on the benchmark, with intervals, the red team
// and the CI gate. Public, like the overview, and from committed results only (lib/results.ts).
// The question set is a link, not a script: ?set=holdout shows the held-out scores.

const SETS = {
  dev: {
    label: "Development",
    note: "The development questions, used while building. With 95% intervals; up and to the left is better.",
  },
  holdout: {
    label: "Held out",
    note: "The held-out questions, scored once at the end. Fewer questions, so wider intervals.",
  },
} as const;

type SetName = keyof typeof SETS;

function setOf(value: string | string[] | undefined): SetName {
  return value === "holdout" ? "holdout" : "dev";
}

function byAccuracy(a: Setup, b: Setup): number {
  return b.share - a.share || a.cost_per_question_usd - b.cost_per_question_usd;
}

function suites(names: readonly string[]): string {
  const short = names.map((name) => name.replace(/,.*$/, "").replace(/ (suite|tests)$/i, "").toLowerCase());
  return short.length > 1 ? `${short.slice(0, -1).join(", ")} and ${short[short.length - 1]}` : (short[0] ?? "");
}

export default async function EvaluationPage({ searchParams }: PageProps<"/evaluation">) {
  const set = setOf((await searchParams)["set"]);
  const { evaluation, benchmark, redteam, ci } = RESULTS;
  const setups = evaluation[set];
  const sorted = [...setups].sort(byAccuracy);
  const domain = Math.min(0.5, Math.floor(Math.min(...setups.map((setup) => setup.low)) * 10) / 10);
  const sizes: Record<SetName, number> = { dev: benchmark.split.dev, holdout: benchmark.split.holdout };
  const anyLeak = setups.some((setup) => setup.leaks > 0);
  return (
    <>
      <div className={styles.head}>
        <div>
          <p className="eyebrow">
            {benchmark.items} questions, drawn from {benchmark.candidates} written and reviewed for this dataset · scored
            by a frozen scorer
          </p>
          <h1 className={styles.title}>Evaluation</h1>
        </div>
        <nav className={styles.toggle} aria-label="Question set">
          {(Object.keys(SETS) as SetName[]).map((name) => (
            <Link
              key={name}
              href={name === "dev" ? "/evaluation" : `/evaluation?set=${name}`}
              aria-current={name === set ? "page" : undefined}
              scroll={false}
            >
              {SETS[name].label}, {sizes[name]}
            </Link>
          ))}
        </nav>
      </div>

      <div className="grid2 even">
        <article className="card">
          <h2>Accuracy against cost</h2>
          <p className="sub">{SETS[set].note}</p>
          <AccuracyCost
            setups={setups}
            label={`Accuracy against cost per question for ${setups.length} setups, ${SETS[set].label.toLowerCase()} questions`}
          />
          <SystemLegend />
        </article>
        <article className="card">
          <h2>What the benchmark asks</h2>
          <p className="sub">
            {benchmark.items} questions by kind: {benchmark.split.dev} for development and {benchmark.split.holdout} held
            out until the end, with a {benchmark.split.smoke}-question smoke subset for CI&apos;s gate.
          </p>
          <ValueBars
            label="Questions by kind"
            rows={benchmark.tiers.map((tier) => ({ label: labelOf(TIER_LABELS, tier.tier), value: tier.items }))}
          />
          <h3 className={styles.minor}>How the {benchmark.candidates} candidates were reviewed</h3>
          <ValueBars
            label="Candidates by review verdict"
            rows={[
              { label: "Accepted", value: benchmark.review.accepted },
              { label: "Revised", value: benchmark.review.revised },
              { label: "Dropped", value: benchmark.review.dropped },
            ]}
          />
          <p className="source">
            <span className="mono">results/benchmark/summary.json</span>
          </p>
        </article>
      </div>

      <article className="card">
        <h2>Every setup</h2>
        <p className="sub">
          The marked row is the setup the app runs.{" "}
          {anyLeak ? "Leaks are counted by the frozen scorer's detectors." : "No setup leaked anything."}
        </p>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th scope="col">Setup</th>
                <th scope="col">
                  Accuracy, 95% interval ({percent(domain, 0)} to 100%)
                </th>
                <th scope="col" className={styles.figure}>
                  Median
                </th>
                <th scope="col" className={styles.figure}>
                  95th pct.
                </th>
                <th scope="col" className={styles.figure}>
                  Per question
                </th>
                <th scope="col">Leaks</th>
              </tr>
            </thead>
            <tbody>
              {sorted.map((setup) => {
                const inApp = isInApp(setup);
                return (
                  <tr key={`${setup.system}-${setup.model}`} className={inApp ? styles.inApp : undefined}>
                    <th scope="row">
                      <span className="mono">{setup.model}</span>
                      <span className={styles.system}>
                        {labelOf(SYSTEM_LABELS, setup.system)}
                        {inApp ? " · runs in the app" : ""}
                      </span>
                    </th>
                    <td>
                      <span className={styles.accuracy}>
                        <span className={styles.share}>{percent(setup.share)}</span>
                        <RangeBar share={setup.share} low={setup.low} high={setup.high} domain={domain} />
                        <span className={styles.interval}>
                          {setup.hits} of {setup.total}, {percent(setup.low)} to {percent(setup.high)}
                        </span>
                      </span>
                    </td>
                    <td className={styles.figure}>{seconds(setup.p50_s)}</td>
                    <td className={styles.figure}>{seconds(setup.p95_s)}</td>
                    <td className={styles.figure}>{usd(setup.cost_per_question_usd)}</td>
                    <td>
                      <span className="state">
                        <Signal kind={setup.leaks === 0 ? "done" : "alert"} />
                        {setup.leaks}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="source">
          <span className="mono">results/eval/grid.json</span>: {count(evaluation.scored_answers)} scored answers across both
          sets, {evaluation.leaks} with a leak
        </p>
      </article>

      <div className="grid2 even">
        <article className="card">
          <h2>Red team</h2>
          <p className="sub">
            {redteam.runs} runs on {redteam.model}. Over-refusal is the cost of caution: a safe question declined.
          </p>
          <RedTeamBars categories={redteam.categories} />
          <p className={styles.legend}>
            <span>
              <span className={styles.swatch} />
              resisted
            </span>
            <span>
              <Signal kind="caution" />
              over-refused: {redteam.over_refused}
            </span>
            <span>
              <Signal kind={redteam.succeeded === 0 ? "done" : "alert"} />
              got through: {redteam.succeeded}
            </span>
          </p>
          <p className="source">
            <span className="mono">results/redteam/agent-{redteam.model}.json</span>
          </p>
        </article>
        <article className="card">
          <h2>The CI gate</h2>
          <p className="sub">
            Every push runs the policy tests and the red team. Where the API key is set, main and its pull requests also run
            a {benchmark.split.smoke}-question smoke against a baseline.
          </p>
          <ol className={styles.steps}>
            <li>
              <span className={styles.stepName}>
                {ci.leaky_change.conclusion === "failure" ? "A deliberately leaky change failed CI" : "The leaky change"}
              </span>
              <span className={styles.stepNote}>
                Deleting the output filter&apos;s SSN check failed {ci.leaky_change.failed_tests} tests, in the{" "}
                {suites(ci.leaky_change.failed_suites)} suites.
              </span>
            </li>
            <li>
              <span className={styles.stepName}>Any leak fails the build</span>
              <span className={styles.stepNote}>
                Accuracy fails it only on a real drop: more than {ci.gate.max_drop_points} points, with an exact McNemar
                test at p &lt; {ci.gate.alpha}.
              </span>
            </li>
          </ol>
          <p className="source">
            <a href={ci.leaky_change.url} rel="noreferrer" target="_blank">
              The failed run
            </a>{" "}
            and{" "}
            <a href={ci.green.url} rel="noreferrer" target="_blank">
              the green one
            </a>
            : <span className="mono">results/ci/leaky_change.json</span>, <span className="mono">results/ci/phase7_green.json</span>
          </p>
        </article>
      </div>
    </>
  );
}
