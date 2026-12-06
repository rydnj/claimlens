import { compact, type ChartShape } from "@/lib/result-chart";

import styles from "./ResultChart.module.css";

// An answer's table as bars, beside the table, when it reads as one (lib/result-chart.ts).
// Labels and values come from the agent's cells and are text children of SVG text, so
// markup in them shows as characters and makes no element. Lengths are attributes, never
// a style attribute (the content security policy's style-src 'self').

const WIDTH = 420;
const ROW = 26;
const LABEL_WIDTH = 120;
const BAR_WIDTH = 228;
const LABEL_CHARS = 12;

function shortLabel(label: string): string {
  const chars = [...label];
  return chars.length > LABEL_CHARS ? `${chars.slice(0, LABEL_CHARS - 1).join("")}…` : label;
}

export function ResultChart({ shape }: { shape: ChartShape }) {
  const height = shape.bars.length * ROW + 4;
  const name = `${shape.valueColumn} by ${shape.labelColumn}`;
  return (
    <figure className={styles.figure}>
      <svg className={styles.chart} viewBox={`0 0 ${WIDTH} ${height}`} role="img" aria-label={name} data-testid="result-chart">
        {shape.bars.map((bar, index) => {
          const y = index * ROW;
          const length = Math.max(Math.round((bar.value / shape.max) * BAR_WIDTH * 10) / 10, 1);
          return (
            <g key={index}>
              <title>{`${bar.label}: ${bar.shown}`}</title>
              <text className={styles.label} x={0} y={y + 17}>
                {shortLabel(bar.label)}
              </text>
              <rect className={styles.bar} x={LABEL_WIDTH} y={y + 5} width={length} height={15} />
              <text x={Math.round((LABEL_WIDTH + length + 6) * 10) / 10} y={y + 17}>
                {compact(bar.value)}
              </text>
            </g>
          );
        })}
      </svg>
      <figcaption className={styles.caption}>{name}</figcaption>
    </figure>
  );
}
