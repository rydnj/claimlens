import { describe, expect, it } from "vitest";

import { chartOf, compact, MAX_BARS, numberOf } from "@/lib/result-chart";
import type { Table } from "@/lib/types";

// An answer's table gets a bar chart only when it reads as one (lib/result-chart.ts): a
// label per row, none twice, and a figure column of numbers of zero or more.

function table(columns: [string, string][], rows: Table["rows"]): Table {
  return { columns: columns.map(([name, type]) => ({ name, type })), rows, row_count: rows.length, truncated: false };
}

describe("chartOf", () => {
  it("charts a label and a figure, numeric strings included", () => {
    const shape = chartOf(
      table(
        [
          ["patient_key", "bigint"],
          ["total_charges", "numeric"],
        ],
        [
          [3651, "4142408.29"],
          [7116, "3644266.04"],
        ],
      ),
    );
    expect(shape).toEqual({
      labelColumn: "patient_key",
      valueColumn: "total_charges",
      bars: [
        { label: "3651", value: 4142408.29, shown: "4142408.29" },
        { label: "7116", value: 3644266.04, shown: "3644266.04" },
      ],
      max: 4142408.29,
    });
  });

  it("labels by the first column that is not a figure, and charts the last figure column", () => {
    const shape = chartOf(
      table(
        [
          ["patient_key", "bigint"],
          ["initials", "text"],
          ["claims", "bigint"],
          ["total_charges", "numeric"],
        ],
        [
          [1, "A.B.", 3, "10.50"],
          [2, "C.D.", 5, "20.00"],
        ],
      ),
    );
    expect(shape?.labelColumn).toBe("patient_key");
    expect(shape?.valueColumn).toBe("total_charges");
  });

  it("labels by the first column and charts the last when every column is a figure", () => {
    const shape = chartOf(
      table(
        [
          ["year", "integer"],
          ["claims", "bigint"],
        ],
        [
          [2024, 10],
          [2025, 12],
        ],
      ),
    );
    expect(shape).toMatchObject({ labelColumn: "year", valueColumn: "claims" });
  });

  it.each([
    ["one row", table([["payer", "text"], ["claims", "bigint"]], [["A", 1]])],
    ["one column", table([["claims", "bigint"]], [[1], [2]])],
    ["no figure", table([["payer", "text"], ["plan", "text"]], [["A", "x"], ["B", "y"]])],
    ["a label twice", table([["payer", "text"], ["claims", "bigint"]], [["A", 1], ["A", 2]])],
    ["a negative value", table([["payer", "text"], ["balance", "numeric"]], [["A", "-1.00"], ["B", "2.00"]])],
    ["a null value", table([["payer", "text"], ["claims", "bigint"]], [["A", null], ["B", 2]])],
    ["only zeros", table([["payer", "text"], ["claims", "bigint"]], [["A", 0], ["B", 0]])],
    [
      "too many rows",
      table(
        [
          ["payer", "text"],
          ["claims", "bigint"],
        ],
        Array.from({ length: MAX_BARS + 1 }, (_, index) => [`P${index}`, index + 1]),
      ),
    ],
  ])("draws no chart for %s", (_label, shown) => {
    expect(chartOf(shown)).toBeNull();
  });

  it("draws no chart without a table", () => {
    expect(chartOf(null)).toBeNull();
  });
});

describe("numberOf and compact", () => {
  it("reads numbers and decimal strings, and nothing else", () => {
    expect(numberOf(12)).toBe(12);
    expect(numberOf("1534.20")).toBe(1534.2);
    expect(numberOf("1e3")).toBeNull();
    expect(numberOf("12 ")).toBe(12);
    expect(numberOf("<b>1</b>")).toBeNull();
    expect(numberOf(true)).toBeNull();
  });

  it("shortens large values", () => {
    expect(compact(4142408.29)).toBe("4.14M");
    expect(compact(87)).toBe("87");
  });
});
