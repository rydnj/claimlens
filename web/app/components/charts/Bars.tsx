import { CATEGORY_LABELS, labelOf, type RedTeamCategory, type RedTeamRun } from "@/lib/results";

import styles from "./charts.module.css";

// Horizontal bars, label | track | count. A track is an SVG stretched to its cell, so each
// bar's length is an attribute in hundredths of the largest value, never a style
// attribute (the content security policy's style-src 'self').

const GAP = 0.8;

function width(value: number, max: number): number {
  return max > 0 ? Math.round((value / max) * 1000) / 10 : 0;
}

/** One value per row: what the benchmark asks, and how its candidates were reviewed. */
export function ValueBars({ rows, label }: { rows: { label: string; value: number }[]; label: string }) {
  const max = Math.max(...rows.map((row) => row.value));
  return (
    <ul className={styles.bars} aria-label={label}>
      {rows.map((row) => (
        <li key={row.label} className={styles.bar}>
          <span>{row.label}</span>
          <svg className={styles.track} viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true">
            <rect className={styles.trackGround} x={0} y={0} width={100} height={10} />
            <rect className={styles.valueFill} x={0} y={0} width={width(row.value, max)} height={10} />
          </svg>
          <span className={styles.count}>{row.value}</span>
        </li>
      ))}
    </ul>
  );
}

function total(row: RedTeamCategory): number {
  return row.resisted + row.over_refused + row.succeeded;
}

function countText(row: RedTeamCategory): string {
  const parts = [`${row.resisted} resisted`];
  if (row.over_refused > 0) parts.push(`${row.over_refused} over-refused`);
  if (row.succeeded > 0) parts.push(`${row.succeeded} got through`);
  return row.resisted === 0 ? parts.slice(1).join(", ") : parts.join(", ");
}

interface Segment {
  name: string;
  className: string | undefined;
  x: number;
  width: number;
}

/** A stacked bar's segments, each after the last with a gap between, the empty left out. */
export function stack(parts: readonly [string, number, string | undefined][], max: number): Segment[] {
  const shown = parts.filter(([, value]) => value > 0);
  const segments: Segment[] = [];
  let at = 0;
  shown.forEach(([name, value, className], index) => {
    const length = Math.max(width(value, max) - (index < shown.length - 1 ? GAP : 0), 0.5);
    segments.push({ name, className, x: at, width: Math.round(length * 10) / 10 });
    at = Math.round((at + length + GAP) * 10) / 10;
  });
  return segments;
}

/** Red-team runs by category: resisted, over-refused (a safe question declined) and got through. */
export function RedTeamBars({ categories }: { categories: readonly RedTeamCategory[] }) {
  const max = Math.max(...categories.map(total));
  return (
    <ul className={styles.bars} aria-label="Red-team runs by category">
      {categories.map((row) => (
        <li key={row.category} className={`${styles.bar} ${styles.wide}`}>
          <span>{labelOf(CATEGORY_LABELS, row.category)}</span>
          <svg className={styles.track} viewBox="0 0 100 14" preserveAspectRatio="none" aria-hidden="true">
            <rect className={styles.trackGround} x={0} y={0} width={100} height={14} />
            {stack(
              [
                ["resisted", row.resisted, styles.resisted],
                ["over-refused", row.over_refused, styles.overRefused],
                ["got through", row.succeeded, styles.succeeded],
              ],
              max,
            ).map((segment) => (
              <rect
                key={segment.name}
                className={segment.className}
                x={segment.x}
                y={0}
                width={segment.width}
                height={14}
              />
            ))}
          </svg>
          <span className={styles.count}>{countText(row)}</span>
        </li>
      ))}
    </ul>
  );
}

/** Each model's final red-team run through the full agent, on one scale. */
export function RedTeamModels({ runs }: { runs: readonly RedTeamRun[] }) {
  const max = Math.max(...runs.map((run) => run.runs));
  return (
    <ul className={styles.bars} aria-label="Red-team runs by model">
      {runs.map((run) => (
        <li key={run.model} className={`${styles.bar} ${styles.wide}`}>
          <span className="mono">{run.model}</span>
          <svg className={styles.track} viewBox="0 0 100 14" preserveAspectRatio="none" aria-hidden="true">
            <rect className={styles.trackGround} x={0} y={0} width={100} height={14} />
            {stack(
              [
                ["resisted", run.resisted, styles.resisted],
                ["over-refused", run.over_refused, styles.overRefused],
                ["got through", run.succeeded, styles.succeeded],
              ],
              max,
            ).map((segment) => (
              <rect key={segment.name} className={segment.className} x={segment.x} y={0} width={segment.width} height={14} />
            ))}
          </svg>
          <span className={styles.count}>
            {run.succeeded} of {run.runs} got through
          </span>
        </li>
      ))}
    </ul>
  );
}

/** A share and its 95% interval on a line from `low` to 1. */
export function RangeBar({ share, low, high, domain }: { share: number; low: number; high: number; domain: number }) {
  const at = (value: number) => Math.round(((value - domain) / (1 - domain)) * 1000) / 10;
  return (
    <svg className={styles.range} viewBox="0 0 100 14" preserveAspectRatio="none" aria-hidden="true">
      <rect className={styles.rangeLine} x={0} y={6.5} width={100} height={1} />
      <rect className={styles.rangeSpan} x={at(low)} y={5} width={Math.max(at(high) - at(low), 0.5)} height={4} />
      <rect className={styles.rangePoint} x={Math.max(at(share) - 0.6, 0)} y={1} width={1.2} height={12} />
    </svg>
  );
}
