import { describe, expect, it } from "vitest";

import { component, decisionUrl, githubAnchor, repoUrl, STORY } from "@/lib/build-story";

describe("the page's links to GitHub", () => {
  it("gives a heading the anchor GitHub gives it", () => {
    expect(githubAnchor("D12. Separate login roles instead of `SET ROLE`")).toBe(
      "d12-separate-login-roles-instead-of-set-role",
    );
    expect(githubAnchor("D129. The server checks every model-written text for identifier values (`check_answer`)")).toBe(
      "d129-the-server-checks-every-model-written-text-for-identifier-values-check_answer",
    );
    expect(
      githubAnchor(
        "D22. Sales cube: additive measures, complementary suppression and an audit of the published cells (owner's choice)",
      ),
    ).toBe("d22-sales-cube-additive-measures-complementary-suppression-and-an-audit-of-the-published-cells-owners-choice");
  });

  it("links a decision to its entry in the log", () => {
    expect(decisionUrl({ id: 184, title: "Every run records its versions, and a freeze pins them" })).toBe(
      "https://github.com/rydnj/claimlens/blob/main/docs/DECISIONS.md#d184-every-run-records-its-versions-and-a-freeze-pins-them",
    );
  });

  it("links only relative paths in the repository", () => {
    const paths = [
      ...STORY.controls.flatMap((control) => [control.where, control.proof]),
      ...STORY.components.map((entry) => entry.path),
    ];
    for (const path of paths) {
      expect(path).not.toMatch(/^([a-z]+:|\/|\.\.)/i);
      expect(repoUrl(path)).toBe(`https://github.com/rydnj/claimlens/blob/main/${path}`);
    }
  });

  it("finds each component the diagrams draw", () => {
    for (const id of ["you", "web", "agent", "policy", "database", "models", "login", "traces", "cloud"]) {
      expect(component(id).id).toBe(id);
    }
    expect(() => component("nope")).toThrow();
  });
});
