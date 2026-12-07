import story from "./build-story.json";

// The "How it's built" page's curated text: decisions condensed from docs/DECISIONS.md, the
// policy controls with the code and the test behind each, the system's components, and the
// stack's choices with what each was weighed against.
// Every figure the page shows comes from RESULTS (lib/results.ts), never from this text;
// tests/unit/test_build_story.py checks the titles against the log, that every linked file
// exists, and that this text carries no number of its own.

export const REPO_URL = "https://github.com/rydnj/claimlens";

export interface Decision {
  id: number;
  /** The entry's heading in docs/DECISIONS.md, exactly. */
  title: string;
  short: string;
  chose: string;
  over: string;
  because: string;
}

export interface Control {
  name: string;
  does: string;
  stops: string;
  where: string;
  proof: string;
}

export interface Component {
  id: string;
  name: string;
  tech: string;
  does: string;
  path: string;
}

/** A stack choice: what was chosen, what it was weighed against, why, and the entries behind it. */
export interface StackChoice {
  layer: string;
  chose: string;
  over: string;
  because: string;
  records: Pick<Decision, "id" | "title">[];
}

export const STORY: { decisions: Decision[]; controls: Control[]; components: Component[]; stack: StackChoice[] } = story;

/** A file in the repository on GitHub. */
export function repoUrl(path: string): string {
  return `${REPO_URL}/blob/main/${path}`;
}

/** The anchor GitHub gives a heading: lowercased, punctuation dropped, each space a hyphen. */
export function githubAnchor(heading: string): string {
  return heading
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s_-]/gu, "")
    .replace(/\s/g, "-");
}

/** A decision's entry in the log on GitHub. */
export function decisionUrl(decision: Pick<Decision, "id" | "title">): string {
  return `${repoUrl("docs/DECISIONS.md")}#${githubAnchor(`D${decision.id}. ${decision.title}`)}`;
}

export function component(id: string): Component {
  const found = STORY.components.find((entry) => entry.id === id);
  if (found === undefined) {
    throw new Error(`no component ${id} in build-story.json`);
  }
  return found;
}
