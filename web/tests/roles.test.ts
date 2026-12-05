import { describe, expect, it } from "vitest";

import { parseRole, ROLES, roleFromGroups } from "@/lib/roles";

// The role decides what the agent and the MCP server let a user see; the web shows it and
// refuses a login without exactly one (docs/plans/phase-7.md, section 1).

describe("parseRole", () => {
  it.each(ROLES)("accepts %s", (role) => {
    expect(parseRole(role)).toBe(role);
  });

  it.each([
    ["another case", "Sales"],
    ["surrounding space", " analyst "],
    ["an unknown role", "admin"],
    ["an empty string", ""],
    ["a list", ["sales"]],
    ["a number", 1],
    ["null", null],
    ["nothing", undefined],
    ["an inherited property name", "toString"],
  ])("refuses %s", (_label, value) => {
    expect(parseRole(value)).toBeNull();
  });
});

describe("roleFromGroups (Cognito's cognito:groups claim)", () => {
  it.each(ROLES)("accepts exactly one group, %s", (role) => {
    expect(roleFromGroups([role])).toBe(role);
  });

  it.each([
    ["no group", []],
    ["two known groups", ["sales", "analyst"]],
    ["the same group twice", ["analyst", "analyst"]],
    ["a known group and an unknown one", ["supervisor", "admins"]],
    ["one unknown group", ["admins"]],
    ["a group in another case", ["Analyst"]],
    ["a bare string, not Cognito's list", "analyst"],
    ["a group that is not a string", [7]],
    ["a missing claim", undefined],
    ["null", null],
  ])("refuses %s", (_label, groups) => {
    expect(roleFromGroups(groups)).toBeNull();
  });
});
