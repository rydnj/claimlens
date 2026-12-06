import { duration, type TimelineRow } from "@/lib/trace-summary";
import type { SpanKind } from "@/lib/types";

import styles from "./TraceTimeline.module.css";

// Where a question's time went: a row per span, indented under its parent, with a bar from
// its start to its end on one time axis. Bars are SVG stretched to their cell, their x and
// width attributes in thousandths of the total, so no style attribute is needed (the
// content security policy's style-src 'self'). Names and notes are text children.

const KIND_WORDS: Record<SpanKind, string> = { graph: "step", model: "model", tool: "tool", other: "ask" };
const BAR: Record<SpanKind, { y: number; height: number }> = {
  model: { y: 3, height: 10 },
  tool: { y: 3, height: 10 },
  graph: { y: 6, height: 4 },
  other: { y: 7, height: 2 },
};
const GRID = [250, 500, 750];

function per1000(value: number, total: number): number {
  return total > 0 ? Math.round((value / total) * 10000) / 10 : 0;
}

export function TraceTimeline({
  rows,
  totalMs,
  mini = false,
  label,
}: {
  rows: readonly TimelineRow[];
  totalMs: number;
  mini?: boolean;
  label: string;
}) {
  const shown = mini ? rows.filter((row) => row.depth > 0) : rows;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((share) => duration(share * totalMs));
  return (
    <div className={mini ? `${styles.timeline} ${styles.mini}` : styles.timeline} aria-label={label} role="group">
      {!mini && (
        <div className={styles.axis} aria-hidden="true">
          <span />
          <span className={styles.ticks}>
            {ticks.map((tick, index) => (
              <span key={index}>{tick}</span>
            ))}
          </span>
          <span />
        </div>
      )}
      <ol className={styles.rows}>
        {shown.map((row) => {
          const bar = BAR[row.kind];
          const x = per1000(row.offsetMs, totalMs);
          return (
            <li key={row.id} className={styles.row}>
              <span className={styles.label} data-depth={Math.min(mini ? Math.max(row.depth - 1, 0) : row.depth, 4)}>
                <span className={styles.kind}>{KIND_WORDS[row.kind]}</span>
                <span className={styles.name}>
                  {row.label}
                  {row.note !== null && !mini && <small>{row.note}</small>}
                </span>
              </span>
              <svg className={styles.track} viewBox="0 0 1000 16" preserveAspectRatio="none" aria-hidden="true">
                {!mini &&
                  GRID.map((at) => (
                    <line key={at} className={styles.grid} x1={at} x2={at} y1={0} y2={16} vectorEffect="non-scaling-stroke" />
                  ))}
                <rect
                  className={styles[row.kind]}
                  x={Math.min(x, 998)}
                  y={bar.y}
                  width={Math.max(per1000(row.durationMs, totalMs), 2)}
                  height={bar.height}
                  vectorEffect="non-scaling-stroke"
                />
              </svg>
              <span className={styles.duration}>{duration(row.durationMs)}</span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

export function TimelineLegend() {
  return (
    <p className={styles.legend}>
      <span>
        <svg width="18" height="10" viewBox="0 0 18 10" aria-hidden="true">
          <rect className={styles.model} x={0} y={1} width={18} height={8} />
        </svg>
        model call
      </span>
      <span>
        <svg width="18" height="10" viewBox="0 0 18 10" aria-hidden="true">
          <rect className={styles.tool} x={0.5} y={1.5} width={17} height={7} />
        </svg>
        policy server tool
      </span>
      <span>
        <svg width="18" height="10" viewBox="0 0 18 10" aria-hidden="true">
          <rect className={styles.graph} x={0} y={3} width={18} height={4} />
        </svg>
        agent step
      </span>
    </p>
  );
}
