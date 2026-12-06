import styles from "./diagrams.module.css";

// The life of one question, as a sequence: one lane per participant, a row per step. The
// policy server and the database sit in the enforced band. The same steps render as a
// numbered list, which a phone shows instead of the drawing and a screen reader always reads.

type Lane = "you" | "web" | "models" | "agent" | "policy" | "database";

const LANES: readonly { id: Lane; name: string; x: number; enforced?: boolean }[] = [
  { id: "you", name: "You", x: 80 },
  { id: "web", name: "Web app", x: 230 },
  { id: "models", name: "Models", x: 395 },
  { id: "agent", name: "Agent", x: 555 },
  { id: "policy", name: "Policy server", x: 725, enforced: true },
  { id: "database", name: "PostgreSQL", x: 880, enforced: true },
];

interface Step {
  from: Lane;
  to: Lane;
  label: string;
  says: string;
  reply?: boolean;
}

export const STEPS: readonly Step[] = [
  { from: "you", to: "web", label: "question", says: "You ask in plain English. Your login's token never reaches the page." },
  { from: "web", to: "agent", label: "question + your token", says: "The web app passes the question to the agent with your token." },
  { from: "agent", to: "agent", label: "token, quotas, caps", says: "The agent checks your token, your quotas and the spend caps, and logs the question." },
  { from: "agent", to: "models", label: "classify", says: "A model classifies it: answer, ask back, or decline." },
  { from: "agent", to: "models", label: "plan SQL, no rows", says: "A model plans SQL from your role's schema and metrics. It never sees a row." },
  { from: "agent", to: "policy", label: "run_readonly_sql, as you", says: "The agent sends the SQL to the policy server, with your token." },
  { from: "policy", to: "policy", label: "verify, parse, check", says: "The server verifies the token, parses the SQL, checks it against allowlists and rebuilds it." },
  { from: "policy", to: "database", label: "read-only, role's login", says: "It runs the query as your role's own database login, in a read-only transaction." },
  { from: "database", to: "policy", label: "masked rows", says: "Rows come back from your role's masked views.", reply: true },
  { from: "policy", to: "agent", label: "filtered, wrapped, audited", says: "The server filters identifiers, wraps the rows as untrusted data and writes an audit event.", reply: true },
  { from: "agent", to: "models", label: "answer, no tools", says: "A model writes the answer from the rows. It has no tool to call." },
  { from: "agent", to: "policy", label: "check_answer", says: "The server checks the answer's text for identifiers before anyone sees it." },
  { from: "agent", to: "you", label: "plain-text answer", says: "You see the answer as plain text, with its table, SQL and trace.", reply: true },
];

const TOP = 78;
const ROW = 34;
const HEIGHT = TOP + (STEPS.length - 1) * ROW + 50;

function laneX(id: Lane): number {
  const lane = LANES.find((entry) => entry.id === id);
  if (lane === undefined) throw new Error(`no lane ${id}`);
  return lane.x;
}

/** Where a step's label sits: over the gap next to where the arrow starts. */
function labelX(from: number, to: number): number {
  const xs = LANES.map((lane) => lane.x);
  const next = to > from ? Math.min(...xs.filter((x) => x > from)) : Math.max(...xs.filter((x) => x < from));
  return Math.round((from + next) / 2);
}

function Message({ step, index }: { step: Step; index: number }) {
  const y = TOP + index * ROW;
  const from = laneX(step.from);
  const to = laneX(step.to);
  if (from === to) {
    return (
      <g className={styles.message}>
        <title>{`${index + 1}. ${step.says}`}</title>
        <rect className={styles.activation} x={from - 5} y={y - 11} width={10} height={22} />
        <text x={from + 12} y={y + 4}>
          {step.label}
        </text>
      </g>
    );
  }
  const right = to > from;
  const start = from + (right ? 5 : -5);
  const end = to + (right ? -7 : 7);
  return (
    <g className={step.reply === true ? `${styles.message} ${styles.reply}` : styles.message}>
      <title>{`${index + 1}. ${step.says}`}</title>
      <path d={`M${start} ${y}H${end}`} markerEnd="url(#sequence-head)" />
      <text x={labelX(from, to)} y={y - 6} textAnchor="middle">
        {step.label}
      </text>
    </g>
  );
}

export function QuestionSequence() {
  return (
    <figure className={styles.figure}>
      <svg
        className={`${styles.svg} ${styles.wide}`}
        viewBox={`0 0 960 ${HEIGHT}`}
        role="img"
        aria-label="The life of a question, step by step; the numbered list below says each step in words"
      >
        <defs>
          <marker
            id="sequence-head"
            viewBox="0 0 8 8"
            refX={7.5}
            refY={4}
            markerWidth={7}
            markerHeight={7}
            orient="auto-start-reverse"
          >
            <path className={styles.head} d="M0 0L8 4L0 8z" />
          </marker>
        </defs>
        <rect className={styles.band} x={642} y={0} width={316} height={HEIGHT} />
        <text className={styles.bandLabel} x={800} y={HEIGHT - 10} textAnchor="middle">
          ENFORCED
        </text>
        {LANES.map((lane) => (
          <g key={lane.id}>
            <line className={styles.lifeline} x1={lane.x} x2={lane.x} y1={46} y2={HEIGHT - 28} />
            <g className={lane.enforced === true ? `${styles.laneHead} ${styles.enforced}` : styles.laneHead}>
              <rect x={lane.x - 62} y={10} width={124} height={34} />
              <text x={lane.x} y={32} textAnchor="middle">
                {lane.name}
              </text>
            </g>
          </g>
        ))}
        {STEPS.map((step, index) => (
          <g key={`${step.from}-${step.to}-${step.label}`}>
            <g className={styles.number}>
              <circle cx={18} cy={TOP + index * ROW} r={9} />
              <text x={18} y={TOP + index * ROW + 3.5} textAnchor="middle">
                {index + 1}
              </text>
            </g>
            <Message step={step} index={index} />
          </g>
        ))}
      </svg>
    </figure>
  );
}
