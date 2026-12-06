import { isInApp, labelOf, percent, shortModel, SYSTEM_LABELS, usd, type Setup } from "@/lib/results";

import styles from "./charts.module.css";

// Accuracy against cost per question, one mark per setup: the system is the mark's shape,
// the model its label, and the whisker its 95% interval. The setup the app runs is filled
// and ringed. Geometry is in attributes, never in a style attribute, so the content
// security policy (style-src 'self') holds; each mark's title is its hover tooltip.

const WIDTH = 640;
const HEIGHT = 346;
const MARGIN = { left: 48, right: 30, top: 16, bottom: 54 };
const LABEL_CHAR = 6.4;
const LABEL_GAP = 12;
const LABEL_LINE = 12;

function round(value: number): number {
  return Math.round(value * 10) / 10;
}

/** The log axis's ticks, 1 and 3 in each decade: from the last at or below the lowest cost to the first at or above the highest. */
export function costTicks(costs: readonly number[]): number[] {
  const low = Math.min(...costs);
  const high = Math.max(...costs);
  const candidates: number[] = [];
  for (let decade = Math.floor(Math.log10(low)) - 1; decade <= Math.ceil(Math.log10(high)) + 1; decade += 1) {
    for (const step of [1, 3]) candidates.push(Number((step * 10 ** decade).toPrecision(1)));
  }
  const first = candidates.findLastIndex((tick) => tick <= low);
  const last = candidates.findIndex((tick) => tick >= high);
  return candidates.slice(Math.max(first, 0), last + 1);
}

/** The accuracy axis's ends, on whole multiples of five points. */
export function accuracyDomain(setups: readonly Setup[]): [number, number] {
  const low = Math.floor(Math.min(...setups.map((setup) => setup.low)) * 20) / 20;
  const high = Math.ceil(Math.max(...setups.map((setup) => setup.high)) * 20) / 20;
  return [low, Math.min(high, 1)];
}

export function Marker({ system, x, y, filled }: { system: string; x: number; y: number; filled: boolean }) {
  const className = filled ? styles.markFilled : styles.mark;
  if (system === "agent") {
    return <circle className={className} cx={x} cy={y} r={5.5} />;
  }
  if (system === "agent_no_metrics") {
    return <rect className={className} x={round(x - 5)} y={round(y - 5)} width={10} height={10} />;
  }
  return <path className={className} d={`M${x} ${round(y - 6.5)}L${round(x + 6)} ${round(y + 4.5)}H${round(x - 6)}Z`} />;
}

export function SystemLegend() {
  return (
    <p className={styles.legend}>
      {Object.entries(SYSTEM_LABELS).map(([system, label]) => (
        <span key={system}>
          <svg width="14" height="14" viewBox="-7 -7 14 14" aria-hidden="true">
            <Marker system={system} x={0} y={0} filled={false} />
          </svg>
          {label}
        </span>
      ))}
      <span>
        <svg width="14" height="14" viewBox="-7 -7 14 14" aria-hidden="true">
          <circle className={styles.markFilled} cx={0} cy={0} r={4.5} />
        </svg>
        runs in the app
      </span>
      <span>whiskers: 95% interval</span>
    </p>
  );
}

interface Label {
  key: string;
  text: string;
  anchor: "start" | "end";
  x: number;
  y: number;
  from: number;
  to: number;
}

interface Box {
  from: number;
  to: number;
  top: number;
  bottom: number;
}

function overlaps(a: Box, b: Box): boolean {
  return a.from < b.to && b.from < a.to && a.top < b.bottom && b.top < a.bottom;
}

/** Labels never overlap each other or another setup's mark: one that would sits a line lower. */
function placeLabels(labels: Label[], marks: readonly { x: number; y: number }[]): Label[] {
  const blocked: Box[] = marks.map((mark) => ({ from: mark.x - 8, to: mark.x + 8, top: mark.y - 8, bottom: mark.y + 8 }));
  const placed: Label[] = [];
  for (const label of [...labels].sort((a, b) => a.y - b.y)) {
    const moved = { ...label };
    const box = (): Box => ({ from: moved.from - 2, to: moved.to + 2, top: moved.y - 9, bottom: moved.y + 3 });
    while (blocked.some((other) => overlaps(box(), other))) {
      moved.y += LABEL_LINE;
    }
    blocked.push(box());
    placed.push(moved);
  }
  return placed;
}

export function AccuracyCost({ setups, label }: { setups: readonly Setup[]; label: string }) {
  const ticks = costTicks(setups.map((setup) => setup.cost_per_question_usd));
  const [x0, x1] = [Math.log10(ticks[0] ?? 1e-4), Math.log10(ticks[ticks.length - 1] ?? 1e-2)];
  const [low, high] = accuracyDomain(setups);
  const x = (cost: number) => round(MARGIN.left + ((Math.log10(cost) - x0) / (x1 - x0)) * (WIDTH - MARGIN.left - MARGIN.right));
  const y = (share: number) =>
    round(HEIGHT - MARGIN.bottom - ((share - low) / (high - low)) * (HEIGHT - MARGIN.top - MARGIN.bottom));
  const gridlines: number[] = [];
  for (let share = low; share <= high + 1e-9; share += 0.05) gridlines.push(Math.round(share * 100) / 100);

  const labels = placeLabels(
    setups.map((setup) => {
      const cx = x(setup.cost_per_question_usd);
      const text = shortModel(setup.model) + (isInApp(setup) ? " · in the app" : "");
      const width = text.length * LABEL_CHAR;
      const fitsRight = cx + LABEL_GAP + width <= WIDTH;
      const fitsLeft = cx - LABEL_GAP - width >= 0;
      // A label sits right of its mark, the no-metrics agent's left of it (its marks share
      // the agent's costs), unless that side would take it out of the chart.
      const left = setup.system === "agent_no_metrics" ? fitsLeft || !fitsRight : fitsLeft && !fitsRight;
      const at = cx + (left ? -LABEL_GAP : LABEL_GAP);
      return {
        key: `${setup.system}-${setup.model}`,
        text,
        anchor: left ? "end" : "start",
        x: at,
        y: round(y(setup.share) + 3.5),
        from: left ? at - width : at,
        to: left ? at : at + width,
      };
    }),
    setups.map((setup) => ({ x: x(setup.cost_per_question_usd), y: y(setup.share) })),
  );

  return (
    <svg className={styles.chart} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" aria-label={label}>
      {gridlines.map((share) => (
        <g key={share}>
          <line className={styles.grid} x1={MARGIN.left} x2={WIDTH - MARGIN.right} y1={y(share)} y2={y(share)} />
          <text x={MARGIN.left - 8} y={round(y(share) + 3.5)} textAnchor="end">
            {percent(share, 0)}
          </text>
        </g>
      ))}
      {ticks.map((tick, index) => (
        <g key={tick}>
          <line className={styles.grid} x1={x(tick)} x2={x(tick)} y1={MARGIN.top} y2={HEIGHT - MARGIN.bottom} />
          <text
            x={x(tick)}
            y={HEIGHT - MARGIN.bottom + 18}
            textAnchor={index === 0 ? "start" : index === ticks.length - 1 ? "end" : "middle"}
          >
            {`$${tick}`}
          </text>
        </g>
      ))}
      <text x={(WIDTH + MARGIN.left) / 2} y={HEIGHT - 6} textAnchor="middle">
        cost per question (log scale)
      </text>
      {setups.map((setup) => (
        <line
          key={`${setup.system}-${setup.model}-whisker`}
          className={styles.whisker}
          x1={x(setup.cost_per_question_usd)}
          x2={x(setup.cost_per_question_usd)}
          y1={y(setup.low)}
          y2={y(setup.high)}
        />
      ))}
      {setups.map((setup) => {
        const inApp = isInApp(setup);
        const cx = x(setup.cost_per_question_usd);
        const cy = y(setup.share);
        return (
          <g key={`${setup.system}-${setup.model}`} className={styles.point}>
            <title>
              {`${labelOf(SYSTEM_LABELS, setup.system)}, ${setup.model}: ${percent(setup.share)} (${setup.hits} of ${setup.total}, 95% interval ${percent(setup.low)} to ${percent(setup.high)}), ${usd(setup.cost_per_question_usd)} a question`}
            </title>
            {inApp && <circle className={styles.ring} cx={cx} cy={cy} r={11} />}
            <Marker system={setup.system} x={cx} y={cy} filled={inApp} />
            <circle className={styles.hit} cx={cx} cy={cy} r={14} />
          </g>
        );
      })}
      {labels.map((placed) => (
        <text
          key={placed.key}
          className={styles.label}
          x={placed.x}
          y={placed.y}
          textAnchor={placed.anchor}
        >
          {placed.text}
        </text>
      ))}
    </svg>
  );
}
