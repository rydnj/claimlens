import type { Cell, Column } from "./types";

// How a result column is set: identifiers in the mono face, even when numbered; other
// numbers as figures, on the right. The same reading picks a chart's label and value.

const NUMERIC_TYPES = new Set(["smallint", "integer", "bigint", "numeric", "real", "double precision"]);
const IDENTIFIER_NAME = /(^|_)(id|key)$/i;

/** Identifiers are set in the mono face, even when numbered; other numbers are figures, on the right. */
export function columnClass(column: Column): "identifier" | "figure" | null {
  if (IDENTIFIER_NAME.test(column.name)) return "identifier";
  if (NUMERIC_TYPES.has(column.type)) return "figure";
  return null;
}

export function formatCell(cell: Cell): string {
  if (cell === null) {
    return "";
  }
  return String(cell);
}
