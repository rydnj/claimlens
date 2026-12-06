import { component } from "@/lib/build-story";

import styles from "./diagrams.module.css";

// The system: a question's path from the browser to the database, and the services beside
// it. The policy server and the database sit in the enforced zone, the part that holds even
// when the model is jailbroken. It is drawn twice: wide for a desktop, tall for a phone, with
// CSS showing one. Every box's tooltip is its own <title>, from lib/build-story.json.

interface BoxSpec {
  id: string;
  x: number;
  y: number;
  w: number;
  h: number;
  tech: string;
  lines: readonly string[];
  enforced?: boolean;
}

function Box({ id, x, y, w, h, tech, lines, enforced = false }: BoxSpec) {
  const entry = component(id);
  return (
    <g className={enforced ? `${styles.box} ${styles.enforced}` : styles.box}>
      <title>{`${entry.name} (${entry.tech}): ${entry.does}`}</title>
      <rect x={x} y={y} width={w} height={h} />
      <text className={styles.boxTitle} x={x + 12} y={y + 22}>
        {entry.name}
      </text>
      <text className={styles.boxTech} x={x + 12} y={y + 38}>
        {tech}
      </text>
      {lines.map((line, index) => (
        <text key={line} x={x + 12} y={y + 57 + index * 15}>
          {line}
        </text>
      ))}
    </g>
  );
}

interface LinkSpec {
  d: string;
  label?: { text: string; x: number; y: number; anchor?: "start" | "middle" | "end" };
  both?: boolean;
  enforced?: boolean;
}

function Link({ d, label, both = false, enforced = false, marker }: LinkSpec & { marker: string }) {
  const head = enforced ? `url(#${marker}-enforced)` : `url(#${marker})`;
  return (
    <g className={enforced ? `${styles.link} ${styles.enforced}` : styles.link}>
      <path d={d} markerEnd={head} markerStart={both ? head : undefined} />
      {label !== undefined && (
        <text x={label.x} y={label.y} textAnchor={label.anchor ?? "middle"}>
          {label.text}
        </text>
      )}
    </g>
  );
}

function Markers({ id }: { id: string }) {
  return (
    <defs>
      {[
        [id, styles.head],
        [`${id}-enforced`, styles.headEnforced],
      ].map(([marker, className]) => (
        <marker
          key={marker}
          id={marker}
          viewBox="0 0 8 8"
          refX={7.5}
          refY={4}
          markerWidth={7}
          markerHeight={7}
          orient="auto-start-reverse"
        >
          <path className={className} d="M0 0L8 4L0 8z" />
        </marker>
      ))}
    </defs>
  );
}

function Zone({ x, y, w, h, wide }: { x: number; y: number; w: number; h: number; wide: boolean }) {
  return (
    <g>
      <rect className={styles.zone} x={x} y={y} width={w} height={h} />
      <text className={styles.zoneLabel} x={x + 14} y={y + 20}>
        ENFORCED
      </text>
      <text className={styles.zoneNote} x={wide ? x + w - 14 : x + 14} y={wide ? y + 20 : y + 36} textAnchor={wide ? "end" : "start"}>
        holds even if the model is jailbroken
      </text>
    </g>
  );
}

const WIDE_BOXES: BoxSpec[] = [
  { id: "you", x: 15, y: 140, w: 130, h: 96, tech: "a browser", lines: ["asks in English,", "reads plain text"] },
  { id: "web", x: 195, y: 140, w: 160, h: 96, tech: "Next.js", lines: ["logs you in, keeps", "your token server-side"] },
  { id: "agent", x: 395, y: 140, w: 160, h: 96, tech: "FastAPI · LangGraph", lines: ["classify, plan, check,", "answer, within caps"] },
  { id: "policy", x: 605, y: 140, w: 150, h: 96, tech: "MCP · sqlglot", lines: ["validates the SQL,", "filters and audits"], enforced: true },
  { id: "database", x: 805, y: 140, w: 140, h: 96, tech: "PostgreSQL 17", lines: ["a login per role,", "masked views"], enforced: true },
  { id: "login", x: 195, y: 14, w: 160, h: 50, tech: "Cognito / dev issuer", lines: [] },
  { id: "models", x: 395, y: 300, w: 160, h: 66, tech: "OpenAI", lines: ["classify, plan, answer"] },
  { id: "traces", x: 195, y: 300, w: 160, h: 66, tech: "OpenTelemetry", lines: ["Langfuse, local only"] },
];

const WIDE_LINKS: LinkSpec[] = [
  { d: "M145 188H191", label: { text: "HTTPS", x: 170, y: 181 } },
  { d: "M355 188H391", label: { text: "token", x: 373, y: 181 } },
  { d: "M555 188H601", label: { text: "MCP", x: 573, y: 181 } },
  { d: "M755 188H801", label: { text: "SQL", x: 778, y: 181 }, enforced: true },
  { d: "M275 64V136", label: { text: "role as a group", x: 283, y: 104, anchor: "start" } },
  { d: "M475 240V296", both: true },
  { d: "M410 236V268H275V296" },
];

const TALL_BOXES: BoxSpec[] = [
  { id: "you", x: 16, y: 12, w: 200, h: 66, tech: "a browser", lines: ["asks in plain English"] },
  { id: "web", x: 16, y: 116, w: 200, h: 81, tech: "Next.js", lines: ["logs you in, keeps your", "token on the server"] },
  { id: "login", x: 232, y: 126, w: 112, h: 50, tech: "Cognito", lines: [] },
  { id: "agent", x: 16, y: 237, w: 200, h: 81, tech: "FastAPI · LangGraph", lines: ["classify, plan, check,", "answer, within caps"] },
  { id: "models", x: 232, y: 232, w: 112, h: 50, tech: "OpenAI", lines: [] },
  { id: "traces", x: 232, y: 296, w: 112, h: 50, tech: "Langfuse", lines: [] },
  { id: "policy", x: 24, y: 424, w: 312, h: 81, tech: "MCP · sqlglot", lines: ["verifies the token, validates the SQL,", "filters identifiers, audits each call"], enforced: true },
  { id: "database", x: 24, y: 566, w: 312, h: 81, tech: "PostgreSQL 17", lines: ["one read-only login per role,", "masked views, a suppressed sales cube"], enforced: true },
];

const TALL_LINKS: LinkSpec[] = [
  { d: "M116 78V112", label: { text: "HTTPS", x: 126, y: 100, anchor: "start" } },
  { d: "M116 197V233", label: { text: "your token", x: 126, y: 219, anchor: "start" } },
  { d: "M232 151H220" },
  { d: "M216 257H228" },
  { d: "M216 300H224V321H228" },
  { d: "M116 318V420", label: { text: "MCP, as you", x: 126, y: 352, anchor: "start" } },
  { d: "M116 505V562", label: { text: "SQL, as the role's login", x: 126, y: 538, anchor: "start" }, enforced: true },
];

export function Architecture() {
  const label = "Architecture: you, the web app, the agent, then the policy server and the database in the enforced zone";
  return (
    <figure className={styles.figure}>
      <svg className={`${styles.svg} ${styles.wide}`} viewBox="0 0 960 372" role="img" aria-label={label}>
        <Markers id="arch-wide" />
        <Zone x={590} y={106} w={365} h={160} wide />
        {WIDE_LINKS.map((link) => (
          <Link key={link.d} {...link} marker="arch-wide" />
        ))}
        {WIDE_BOXES.map((box) => (
          <Box key={box.id} {...box} />
        ))}
      </svg>
      <svg className={`${styles.svg} ${styles.tall}`} viewBox="0 0 360 664" role="img" aria-label={label}>
        <Markers id="arch-tall" />
        <Zone x={8} y={372} w={344} h={288} wide={false} />
        {TALL_LINKS.map((link) => (
          <Link key={link.d} {...link} marker="arch-tall" />
        ))}
        {TALL_BOXES.map((box) => (
          <Box key={box.id} {...box} />
        ))}
      </svg>
    </figure>
  );
}
