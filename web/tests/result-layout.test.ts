import { describe, expect, it } from "vitest";

import { columnClass, fitsInscription } from "@/app/components/AskResult";

// How the answer card sets its title and its table's columns (docs/DESIGN.md).

describe("the result table's columns", () => {
  it("set identifiers in the mono face, even when they are numbered", () => {
    expect(columnClass({ name: "patient_key", type: "bigint" })).toBe("identifier");
    expect(columnClass({ name: "claim_id", type: "text" })).toBe("identifier");
    expect(columnClass({ name: "id", type: "integer" })).toBe("identifier");
  });

  it("align other numbers on the right, as figures", () => {
    expect(columnClass({ name: "total_charges", type: "numeric" })).toBe("figure");
    expect(columnClass({ name: "claims", type: "bigint" })).toBe("figure");
    expect(columnClass({ name: "share", type: "double precision" })).toBe("figure");
  });

  it("leave text, dates and look-alike names as they are", () => {
    expect(columnClass({ name: "initials", type: "text" })).toBeNull();
    expect(columnClass({ name: "service_date", type: "date" })).toBeNull();
    expect(columnClass({ name: "keyword", type: "text" })).toBeNull();
    expect(columnClass({ name: "monkey", type: "text" })).toBeNull();
  });
});

describe("the record's title", () => {
  it("is set in Cinzel up to 32 characters, in the scripts Cinzel has", () => {
    expect(fitsInscription("Top five patients by charges")).toBe(true);
    expect(fitsInscription("Claims in 2025, by payer?")).toBe(true);
    expect(fitsInscription("x".repeat(32))).toBe(true);
    expect(fitsInscription("x".repeat(33))).toBe(false);
    expect(fitsInscription("Сколько было заявок?")).toBe(false);
  });
});
