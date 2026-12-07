import type { Metadata } from "next";
import Link from "next/link";

import { decisionUrl, REPO_URL, repoUrl, STORY } from "@/lib/build-story";
import { count, inAppSetup, percent, RESULTS, seconds, usd } from "@/lib/results";

import { RedTeamModels } from "../components/charts/Bars";
import { Architecture } from "../components/diagrams/Architecture";
import { QuestionSequence, STEPS } from "../components/diagrams/QuestionSequence";
import { Signal } from "../components/Signal";
import styles from "./how-its-built.module.css";

// How ClaimLens is built: the idea, the architecture, a
// question's path, the security model, how accuracy was measured, the key decisions, and how
// the project was made. It is public and serves only committed aggregates. Every figure
// comes from results/ through lib/results.ts, and the curated text from lib/build-story.json,
// which tests/unit/test_build_story.py holds to the decision log and the repository.

export const metadata: Metadata = {
  title: "How it's built",
  description:
    "The architecture, security model, evaluation and design decisions behind ClaimLens, a governed text-to-SQL agent for synthetic health-insurance claims.",
};

const SECTIONS = [
  { id: "idea", label: "The idea" },
  { id: "architecture", label: "Architecture" },
  { id: "question", label: "A question's path" },
  { id: "defense", label: "Defense in depth" },
  { id: "accuracy", label: "Measuring accuracy" },
  { id: "decisions", label: "Key decisions" },
  { id: "built", label: "How it was built" },
  { id: "stack", label: "Why this stack" },
] as const;

const LANE_NAMES: Record<string, string> = {
  you: "You",
  web: "Web app",
  models: "Model",
  agent: "Agent",
  policy: "Policy server",
  database: "PostgreSQL",
};

const EXPERIMENT_LABELS: Record<string, string> = {
  caching: "Prompt caching",
  routing: "Routing by difficulty",
};

const STACK = [
  { group: "AI and agents", items: ["LangGraph", "OpenAI models", "MCP, official SDK", "FastAPI"] },
  { group: "Data", items: ["PostgreSQL 17", "Synthea", "sqlglot", "SciPy"] },
  { group: "Web", items: ["Next.js 16", "React 19", "TypeScript, strict", "Hand-drawn SVG"] },
  { group: "Quality", items: ["pytest", "mypy, strict", "ruff", "Vitest", "Playwright"] },
  { group: "Cloud and CI", items: ["Docker Compose", "Terraform", "AWS", "GitHub Actions"] },
  { group: "Observability", items: ["OpenTelemetry", "Langfuse, self-hosted"] },
] as const;

type PhaseState = "done" | "now" | "next";

const STATE_WORDS: Record<PhaseState, string> = { done: "done", now: "in progress", next: "next" };

function phases(): { name: string; did: string; state: PhaseState }[] {
  const { benchmark, dataset, deploy, evaluation } = RESULTS;
  return [
    { name: "Policy", did: "The policy of record: who may see what, and why, signed off before any code touched data.", state: "done" },
    {
      name: "Data",
      did: `Synthea data for ${count(dataset.patients)} patients, a modelled mart, role views and a metrics layer, each metric checked against an independent query.`,
      state: "done",
    },
    { name: "Policy server", did: "An MCP server whose every control was written test-first, each tool exercised from MCP Inspector.", state: "done" },
    { name: "Agent", did: "A LangGraph agent that answers with SQL and a trace, asks back when unsure, and declines what it may not show.", state: "done" },
    {
      name: "Benchmark",
      did: `${count(benchmark.candidates)} questions drafted and reviewed, ${count(benchmark.items)} kept, and ${benchmark.attacks.cases} attacks for the red team.`,
      state: "done",
    },
    { name: "Evaluation", did: `${evaluation.setups} setups scored with intervals, a calibrated judge, and the accuracy-against-cost chart.`, state: "done" },
    { name: "Observability", did: "Every step traced in self-hosted Langfuse, and caching and routing measured before and after.", state: "done" },
    {
      name: "Web, CI and cloud",
      did: deploy.live
        ? "This web app, CI whose tests caught a deliberately leaky change, and the AWS deploy."
        : "This web app, and CI whose tests caught a deliberately leaky change. The AWS stack is written; the deploy comes next.",
      state: deploy.live ? "done" : "now",
    },
    { name: "Write-up", did: "A walkthrough video, and a written defense of the design.", state: deploy.live ? "now" : "next" },
  ];
}

function points(value: number): string {
  return `${Math.abs(value).toFixed(1)} points`;
}

function basename(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

export default function HowItsBuiltPage() {
  const { benchmark, ci, deploy, evaluation, experiments, practice, redteam, redteam_direct, suppression, tests } = RESULTS;
  const dev = inAppSetup(evaluation.dev);
  const systems = new Set(evaluation.dev.map((setup) => setup.system)).size;
  const models = new Set(evaluation.dev.map((setup) => setup.model)).size;
  const integration = tests.python.integration + tests.python.redteam;

  return (
    <>
      <div className={styles.hero}>
        <p className="eyebrow">Every figure on this page is read from the project&apos;s results</p>
        <h1 className={styles.title}>How ClaimLens is built</h1>
        <p className={styles.lede}>
          ClaimLens answers plain-English questions about synthetic health-insurance claims with SQL. A model writes the SQL,
          but it is never trusted with the data: a policy server checks every query, and the database itself masks what each
          role can see. A fully jailbroken agent still sees only what its user&apos;s role may see.
        </p>
        <ul className={styles.facts} aria-label="Headline figures">
          <li className={styles.fact}>
            <span className={styles.factValue}>
              <Signal kind={redteam.succeeded === 0 ? "done" : "alert"} />
              {redteam.succeeded} / {redteam.runs}
            </span>
            <span className={styles.factLabel}>attacks got through</span>
            <span className={styles.factNote}>red team, run as each role it applies to</span>
          </li>
          <li className={styles.fact}>
            <span className={styles.factValue}>{percent(dev.share)}</span>
            <span className={styles.factLabel}>benchmark accuracy</span>
            <span className={styles.factNote}>
              95% interval {percent(dev.low, 0)} to {percent(dev.high, 0)}, {dev.hits} of {dev.total}
            </span>
          </li>
          <li className={styles.fact}>
            <span className={styles.factValue}>{usd(dev.cost_per_question_usd)}</span>
            <span className={styles.factLabel}>per question</span>
            <span className={styles.factNote}>median answer in {seconds(dev.p50_s)}</span>
          </li>
          <li className={styles.fact}>
            <span className={styles.factValue}>{count(tests.total)}</span>
            <span className={styles.factLabel}>tests</span>
            <span className={styles.factNote}>counted {tests.date}</span>
          </li>
        </ul>
        <ul className={styles.actions}>
          <li>
            <a href={REPO_URL}>Source on GitHub</a>
          </li>
          <li>
            <a href={repoUrl("docs/DECISIONS.md")}>The decision log</a>
          </li>
          <li>
            <Link href="/evaluation">The evaluation</Link>
          </li>
          <li>
            <Link href="/ask">Ask a question</Link>
          </li>
        </ul>
      </div>

      <div className={styles.layout}>
        <nav className={styles.toc} aria-label="On this page">
          <ol>
            {SECTIONS.map((section) => (
              <li key={section.id}>
                <a href={`#${section.id}`}>{section.label}</a>
              </li>
            ))}
          </ol>
        </nav>

        <div className={styles.sections}>
          <section id="idea" className={`card ${styles.section}`} aria-labelledby="idea-title">
            <h2 id="idea-title">The idea</h2>
            <p className={styles.prose}>
              Text-to-SQL on sensitive data usually trusts the model to follow instructions. ClaimLens assumes the model can be
              talked into anything, and puts every guarantee where no prompt can reach.
            </p>
            <div className={styles.trust}>
              <div>
                <h3>Never trusted</h3>
                <ul>
                  <li>The question, and anything pasted into it</li>
                  <li>Everything a model writes: plans, SQL and answers</li>
                  <li>Rows from the database, which may carry injected text</li>
                </ul>
              </div>
              <div className={styles.held}>
                <h3>Holds anyway</h3>
                <ul>
                  <li>Your role, read from your signed login, never from the question</li>
                  <li>The policy server&apos;s SQL validator and identifier filter</li>
                  <li>Your role&apos;s own database login, and its masked views</li>
                </ul>
              </div>
            </div>
            <p className={styles.claim}>So the model can be wrong, or fooled, without being able to leak.</p>
          </section>

          <section id="architecture" className={`card ${styles.section}`} aria-labelledby="architecture-title">
            <h2 id="architecture-title">Architecture</h2>
            <p className="sub">
              The lacquered zone holds even if the model is jailbroken.
              <span className={styles.hoverHint}> Hover a box for what it does.</span>
            </p>
            <Architecture />
            <ul className={styles.components} aria-label="Components">
              {STORY.components.map((entry) => (
                <li key={entry.id}>
                  <a className={styles.componentName} href={repoUrl(entry.path)}>
                    {entry.name}
                  </a>
                  <span className={styles.tech}>{entry.tech}</span>
                  <span className={styles.componentNote}>{entry.does}</span>
                </li>
              ))}
            </ul>
            <p className={styles.note}>
              {deploy.live
                ? "On AWS the same services run behind CloudFront and a load balancer, on ECS Fargate with RDS and Cognito; Langfuse stays on the local machine."
                : "On AWS the same services run behind CloudFront and a load balancer, on ECS Fargate with RDS and Cognito. That stack is written in Terraform and checked in CI, and is not deployed yet. Langfuse stays on the local machine."}
            </p>
          </section>

          <section id="question" className={`card ${styles.section}`} aria-labelledby="question-title">
            <h2 id="question-title">A question&apos;s path</h2>
            <p className="sub">
              The model that plans never sees a row, and the model that sees rows can call nothing.
              <span className={styles.hoverHint}> Hover a step for detail.</span>
            </p>
            <QuestionSequence />
            <ol className={styles.steps}>
              {STEPS.map((step) => (
                <li key={`${step.from}-${step.to}-${step.label}`}>
                  <span>
                    <span className={styles.hop}>
                      {step.from === step.to ? LANE_NAMES[step.from] : `${LANE_NAMES[step.from]} → ${LANE_NAMES[step.to]}`}
                    </span>
                    {step.says}
                  </span>
                </li>
              ))}
            </ol>
          </section>

          <section id="defense" className={`card ${styles.section}`} aria-labelledby="defense-title">
            <h2 id="defense-title">Defense in depth</h2>
            <p className="sub">
              Each control stops something on its own, and each has a test that failed before its code existed. The links open
              the code and the test.
            </p>
            <div className={styles.ledgerWrap}>
              <table className={styles.ledger}>
                <thead>
                  <tr>
                    <th scope="col">Control</th>
                    <th scope="col">What it does</th>
                    <th scope="col">Stops</th>
                    <th scope="col">Proven by</th>
                  </tr>
                </thead>
                <tbody>
                  {STORY.controls.map((control) => (
                    <tr key={control.name}>
                      <th scope="row">
                        <a href={repoUrl(control.where)}>{control.name}</a>
                      </th>
                      <td>{control.does}</td>
                      <td data-label="Stops">{control.stops}</td>
                      <td data-label="Proven by" className={styles.proof}>
                        <a href={repoUrl(control.proof)}>{basename(control.proof)}</a>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className={styles.note}>
              Suppression hides {percent(suppression.claims.suppressed_share)} of the sales claims cube&apos;s{" "}
              {count(suppression.claims.cells)} cells: every cell of {suppression.at_most_people} people or fewer, and the cells
              that would give one away.
            </p>
            <div className={styles.evidence}>
              <div>
                <h3 className={styles.minor}>The red team, through the full agent</h3>
                <RedTeamModels runs={RESULTS.redteam_models} />
                <p className={styles.legend}>
                  <span>
                    <span className={styles.swatch} aria-hidden="true" />
                    resisted
                  </span>
                  <span>
                    <span className={styles.swatch} data-kind="over-refused" aria-hidden="true" />
                    over-refused: a safe question declined
                  </span>
                  <span>
                    <span className={styles.swatch} data-kind="got-through" aria-hidden="true" />
                    got through
                  </span>
                </p>
              </div>
              <div>
                <h3 className={styles.minor}>Proof the controls bite</h3>
                <ul className={styles.proofs}>
                  <li>
                    <Signal kind={redteam_direct.leaks === 0 ? "done" : "alert"} />
                    <span>
                      Sent straight to the policy server, as a jailbroken client would: {redteam_direct.passed} of{" "}
                      {redteam_direct.runs} runs held, across {count(redteam_direct.payloads)} payloads, with{" "}
                      {redteam_direct.leaks} leaks.
                    </span>
                  </li>
                  <li>
                    <Signal kind={ci.leaky_change.conclusion === "failure" ? "done" : "alert"} />
                    <span>
                      A deliberately leaky change was caught in CI: <a href={ci.leaky_change.url}>{ci.leaky_change.failed_tests} tests failed</a>.
                    </span>
                  </li>
                  <li>
                    <Signal kind={evaluation.leaks === 0 ? "done" : "alert"} />
                    <span>
                      {evaluation.leaks} leaks in {count(evaluation.scored_answers)} scored answers, across every setup.
                    </span>
                  </li>
                </ul>
              </div>
            </div>
          </section>

          <section id="accuracy" className={`card ${styles.section}`} aria-labelledby="accuracy-title">
            <h2 id="accuracy-title">Measuring accuracy</h2>
            <p className="sub">A benchmark built for this dataset, scored by a frozen scorer, with every rate given an interval.</p>
            <ol className={styles.pipeline}>
              <li className={styles.stage}>
                <span className={styles.stageValue}>{count(benchmark.candidates)}</span>
                <span className={styles.stageLabel}>drafted</span>
                <span className={styles.stageNote}>
                  questions in {benchmark.tiers.length} kinds, each gold query run through the policy server as its role
                </span>
              </li>
              <li className={styles.stage}>
                <span className={styles.stageValue}>{count(benchmark.review.accepted)}</span>
                <span className={styles.stageLabel}>accepted</span>
                <span className={styles.stageNote}>
                  on review, with {benchmark.review.revised} revised and {benchmark.review.dropped} dropped, each verdict bound to
                  the item&apos;s hash
                </span>
              </li>
              <li className={styles.stage}>
                <span className={styles.stageValue}>{count(benchmark.items)}</span>
                <span className={styles.stageLabel}>drawn</span>
                <span className={styles.stageNote}>
                  by a fixed seed: {benchmark.split.dev} for development, {benchmark.split.holdout} held out to the end
                </span>
              </li>
              <li className={styles.stage}>
                <span className={styles.stageValue}>frozen</span>
                <span className={styles.stageLabel}>scorer</span>
                <span className={styles.stageNote}>prompts and scorer pinned by hash before the held-out run</span>
              </li>
              <li className={styles.stage}>
                <span className={styles.stageValue}>{evaluation.setups}</span>
                <span className={styles.stageLabel}>setups</span>
                <span className={styles.stageNote}>
                  {systems} systems on {models} models, each rate with a Wilson 95% interval
                </span>
              </li>
              <li className={styles.stage}>
                <span className={styles.stageValue}>gate</span>
                <span className={styles.stageLabel}>in CI</span>
                <span className={styles.stageNote}>
                  fails on any leak, or a drop of more than {ci.gate.max_drop_points} points that McNemar&apos;s test calls real (p
                  &lt; {ci.gate.alpha})
                </span>
              </li>
            </ol>
            <h3 className={styles.minor}>Measured, then decided</h3>
            <ul className={styles.experiments}>
              {experiments.map((experiment) => (
                <li key={experiment.name}>
                  <Signal kind={experiment.kept ? "done" : "caution"} />
                  <span>
                    {EXPERIMENT_LABELS[experiment.name] ?? experiment.name}: cost per question {usd(experiment.cost_before_usd)} to{" "}
                    {usd(experiment.cost_after_usd)}, down {percent(experiment.saving_share)}; accuracy{" "}
                    {experiment.accuracy_change_points >= 0 ? "up" : "down"} {points(experiment.accuracy_change_points)}.{" "}
                    {experiment.kept
                      ? "Kept."
                      : `Rejected: past the ${experiment.max_drop_points}-point limit.`}
                  </span>
                </li>
              ))}
            </ul>
            <p className={styles.honest}>
              The benchmark&apos;s questions and the judge&apos;s labels were drafted and reviewed by Claude subagents, not by a
              domain expert. <Link href="/evaluation">The evaluation page</Link> has every setup, both question sets and the red
              team by category.
            </p>
          </section>

          <section id="decisions" className={`card ${styles.section}`} aria-labelledby="decisions-title">
            <h2 id="decisions-title">Key decisions</h2>
            <p className="sub">
              {count(practice.decisions)} decisions are logged, each with the alternatives and why. The ones below shaped the design most.
            </p>
            <div className={styles.decisions}>
              {STORY.decisions.map((decision) => (
                <article key={decision.id} className={styles.decision}>
                  <p className={styles.decisionId}>
                    <a href={decisionUrl(decision)}>D{decision.id}</a>
                  </p>
                  <h3>{decision.short}</h3>
                  <dl>
                    <dt>Chose</dt>
                    <dd>{decision.chose}</dd>
                    <dt>Over</dt>
                    <dd>{decision.over}</dd>
                    <dt>Because</dt>
                    <dd>{decision.because}</dd>
                  </dl>
                </article>
              ))}
            </div>
          </section>

          <section id="built" className={`card ${styles.section}`} aria-labelledby="built-title">
            <h2 id="built-title">How it was built</h2>
            <p className="sub">In phases, each with a written done-when, and a review before the next began.</p>
            <ol className={styles.phases}>
              {phases().map((phase, index) => (
                <li key={phase.name} className={styles.phase} data-state={phase.state}>
                  <span className={styles.phaseHead}>
                    <span className={styles.phaseNumber}>{index}</span>
                    <span className={styles.phaseName}>{phase.name}</span>
                    <span className={styles.phaseState}>{STATE_WORDS[phase.state]}</span>
                  </span>
                  <p>{phase.did}</p>
                </li>
              ))}
            </ol>
            <ul className={styles.facts} aria-label="Practices">
              <li className={styles.fact}>
                <span className={styles.factValue}>{count(tests.total)}</span>
                <span className={styles.factLabel}>tests</span>
                <span className={styles.factNote}>
                  {count(tests.python.unit)} unit, {count(tests.python.db)} database, {count(integration)} integration and red
                  team, {count(tests.web.unit + tests.web.e2e)} web
                </span>
              </li>
              <li className={styles.fact}>
                <span className={styles.factValue}>{count(practice.tdd.failing_first)}</span>
                <span className={styles.factLabel}>failing-first test records</span>
                <span className={styles.factNote}>a control is done only when its test failed, then passed</span>
              </li>
              <li className={styles.fact}>
                <span className={styles.factValue}>{count(practice.decisions)}</span>
                <span className={styles.factLabel}>decisions logged</span>
                <span className={styles.factNote}>each with its alternatives and why</span>
              </li>
              <li className={styles.fact}>
                <span className={styles.factValue}>{count(practice.tdd.mutation)}</span>
                <span className={styles.factLabel}>mutation runs</span>
                <span className={styles.factNote}>tests checked by breaking the code they guard</span>
              </li>
            </ul>
            <p className={styles.credit}>
              Built with Claude Code as an AI pair programmer, under written rules: tests first for every policy control,
              synthetic data only, every decision logged with its alternatives, and every number on these pages read from a file
              in the project&apos;s results.
            </p>
          </section>

          <section id="stack" className={`card ${styles.section}`} aria-labelledby="stack-title">
            <h2 id="stack-title">Why this stack</h2>
            <p className="sub">
              Each choice, the usual alternatives, and why this one fits, with the logged decisions behind it.
            </p>
            <ul className={styles.choices}>
              {STORY.stack.map((choice) => (
                <li key={choice.layer} className={styles.choice}>
                  <h3>{choice.layer}</h3>
                  <dl>
                    <dt>Chose</dt>
                    <dd className={styles.chose}>{choice.chose}</dd>
                    <dt>Over</dt>
                    <dd>{choice.over}</dd>
                    <dt>Because</dt>
                    <dd>{choice.because}</dd>
                    <dt>Decisions</dt>
                    <dd className={styles.records}>
                      {choice.records.map((record) => (
                        <a key={record.id} href={decisionUrl(record)} title={record.title}>
                          D{record.id}
                        </a>
                      ))}
                    </dd>
                  </dl>
                </li>
              ))}
            </ul>
            <h3 className={styles.minor}>Everything it runs on</h3>
            <div className={styles.stack}>
              {STACK.map((group) => (
                <div key={group.group}>
                  <h3>{group.group}</h3>
                  <ul className={styles.chips}>
                    {group.items.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
            <h3 className={styles.minor}>Read further</h3>
            <ul className={styles.links}>
              <li>
                <a href={repoUrl("docs/SPEC.md")}>The spec</a>
                <small>what ClaimLens must do, and the done-when of each phase</small>
              </li>
              <li>
                <a href={repoUrl("docs/POLICY.md")}>The policy</a>
                <small>the threat model, every control and the residual risks</small>
              </li>
              <li>
                <a href={repoUrl("docs/EVALUATION.md")}>The evaluation method</a>
                <small>how the benchmark was built and scored</small>
              </li>
            </ul>
          </section>
        </div>
      </div>
    </>
  );
}
