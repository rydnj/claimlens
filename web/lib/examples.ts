import type { Role } from "./roles";

// Questions to start from, per role, each about what that role's views hold
// (db/sql/40_v_supervisor.sql, 41_v_analyst.sql, 42_v_sales.sql): sales sees summary tables
// by payer, plan type, county and period, never a patient row. A suggestion only fills the
// question box; nothing is asked until the user presses Ask.

export const EXAMPLES: Readonly<Record<Role, readonly string[]>> = {
  sales: ["Total charges by payer in 2025", "Average monthly members by county", "Outstanding balance by plan type"],
  supervisor: [
    "Who are the top five patients by charges?",
    "Which claims have the largest outstanding balance?",
    "How many encounters were there each year?",
  ],
  analyst: [
    "Who are the top five patients by charges?",
    "Total charges by payer and year",
    "How many claims were filed each year?",
  ],
};

/** The most a question may be, as the agent API takes it. */
export const MAX_QUESTION_CHARS = 1_000;

/** A question passed in the address (?q=), as the box's starting text: trimmed and cut to length. */
export function startingQuestion(value: string | string[] | undefined): string {
  const first = Array.isArray(value) ? value[0] : value;
  return typeof first === "string" ? first.trim().slice(0, MAX_QUESTION_CHARS) : "";
}
