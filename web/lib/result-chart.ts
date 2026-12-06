import { columnClass, formatCell } from "./columns";
import type { Cell, Table } from "./types";

// Whether an answer's table reads as one bar chart, and its bars if so: one label per row,
// no label twice, and one figure column whose every cell is a number of zero or more. A
// table of another shape gets no chart: a chart that misleads is worse than none.

export const MAX_BARS = 25;

export interface Bar {
  label: string;
  value: number;
  shown: string;
}

export interface ChartShape {
  labelColumn: string;
  valueColumn: string;
  bars: Bar[];
  max: number;
}

const DECIMAL = /^-?\d+(\.\d+)?$/;

/** A cell as a number, when it is one: a JSON number, or a decimal string as PostgreSQL's numeric arrives. */
export function numberOf(cell: Cell): number | null {
  if (typeof cell === "number") return Number.isFinite(cell) ? cell : null;
  if (typeof cell === "string" && DECIMAL.test(cell.trim())) return Number(cell);
  return null;
}

export function chartOf(table: Table | null): ChartShape | null {
  if (table === null || table.columns.length < 2 || table.rows.length < 2 || table.rows.length > MAX_BARS) {
    return null;
  }
  const kinds = table.columns.map(columnClass);
  // Dimensions come first in a grouped query and measures after: the label is the first
  // column that is not a figure (the first column when all are), the value the last
  // figure column whose every cell is a number of zero or more.
  const nonFigure = kinds.findIndex((kind) => kind !== "figure");
  const labelIndex = nonFigure >= 0 ? nonFigure : 0;
  const valueIndex = kinds.findLastIndex(
    (kind, index) =>
      index !== labelIndex &&
      kind === "figure" &&
      table.rows.every((row) => {
        const value = numberOf(row[index] ?? null);
        return value !== null && value >= 0;
      }),
  );
  if (valueIndex < 0) return null;
  const bars = table.rows.map((row) => {
    const cell = row[valueIndex] ?? null;
    return { label: formatCell(row[labelIndex] ?? null), value: numberOf(cell) ?? 0, shown: formatCell(cell) };
  });
  const labels = new Set(bars.map((bar) => bar.label));
  const max = Math.max(...bars.map((bar) => bar.value));
  if (labels.size !== bars.length || labels.has("") || max <= 0) return null;
  const labelColumn = table.columns[labelIndex]?.name ?? "";
  const valueColumn = table.columns[valueIndex]?.name ?? "";
  return { labelColumn, valueColumn, bars, max };
}

const COMPACT = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 });

/** A bar's value, short: 4.14M, 12.5K, 87. */
export function compact(value: number): string {
  return COMPACT.format(value);
}
