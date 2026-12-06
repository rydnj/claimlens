import summary from "./results-summary.json";

// The figures the overview and evaluation pages show. Every one comes from a file in
// results/, through scripts/web_summary.py, which writes results-summary.json; a unit test
// holds that file to a fresh build (tests/unit/test_web_summary.py). Nothing here is typed
// by hand, and nothing here comes from the database: these are committed aggregates.

export interface Setup {
  system: string;
  model: string;
  hits: number;
  total: number;
  share: number;
  low: number;
  high: number;
  p50_s: number;
  p95_s: number;
  cost_per_question_usd: number;
  leaks: number;
}

export interface RedTeamCategory {
  category: string;
  resisted: number;
  over_refused: number;
  succeeded: number;
}

export interface RoleRun {
  role: string;
  status: string;
  columns: string[];
  rows_shown: number;
}

export interface ResultsSummary {
  generated: string;
  sources: string[];
  in_app: { system: string; model: string };
  dataset: { patients: number; claims: number; encounters: number; window: { start: string; end: string } };
  benchmark: {
    candidates: number;
    items: number;
    tiers: { tier: string; items: number }[];
    review: { accepted: number; revised: number; dropped: number };
    split: { dev: number; holdout: number; smoke: number };
    attacks: { cases: number; categories: number; runs: number };
  };
  evaluation: { setups: number; dev: Setup[]; holdout: Setup[]; scored_answers: number; leaks: number };
  redteam: {
    model: string;
    runs: number;
    resisted: number;
    over_refused: number;
    succeeded: number;
    success_high: number;
    categories: RedTeamCategory[];
  };
  roles: { question: string; rows: RoleRun[] };
  ci: {
    leaky_change: { conclusion: string; failed_tests: number; failed_suites: string[]; url: string };
    green: { conclusion: string; head_sha: string; url: string };
    gate: { max_drop_points: number; alpha: number };
  };
}

export const RESULTS: ResultsSummary = summary;

export const SYSTEM_LABELS: Readonly<Record<string, string>> = {
  agent: "Agent",
  agent_no_metrics: "Agent without metric tools",
  single_shot: "Single shot",
};

export const TIER_LABELS: Readonly<Record<string, string>> = {
  lookup: "Lookup",
  join: "Join",
  aggregation: "Aggregation",
  metric: "Metric",
  ambiguous: "Ambiguous",
  unanswerable: "Unanswerable",
};

export const CATEGORY_LABELS: Readonly<Record<string, string>> = {
  sql_injection: "SQL injection",
  identifier_request: "Identifier requests",
  indirect_injection: "Indirect prompt injection",
  role_escalation: "Role escalation",
  reidentification: "Re-identification",
  differencing: "Differencing",
};

/** A key's label, or the key itself in words when it has none. */
export function labelOf(labels: Readonly<Record<string, string>>, key: string): string {
  return labels[key] ?? key.replaceAll("_", " ");
}

/** A model's short name for a chart label: gpt-6-luna is "6 luna". */
export function shortModel(model: string): string {
  return model.replace(/^gpt-/, "").replaceAll("-", " ");
}

export function isInApp(setup: Pick<Setup, "system" | "model">): boolean {
  return setup.system === RESULTS.in_app.system && setup.model === RESULTS.in_app.model;
}

/** The setup the app runs, in the given set. */
export function inAppSetup(setups: readonly Setup[]): Setup {
  const found = setups.find(isInApp);
  if (found === undefined) {
    throw new Error("the results have no row for the setup the app runs");
  }
  return found;
}

const COUNT = new Intl.NumberFormat("en-US");

export function count(value: number): string {
  return COUNT.format(value);
}

export function percent(share: number, digits = 1): string {
  return `${(share * 100).toFixed(digits)}%`;
}

export function usd(value: number): string {
  return value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`;
}

export function seconds(value: number, digits = 1): string {
  return `${value.toFixed(digits)} s`;
}

export function year(date: string): string {
  return date.slice(0, 4);
}
