import type { AttributeValue, Span, TraceResponse } from "@/lib/types";

import styles from "./TraceView.module.css";

// A question's spans, as the agent's GET /v1/traces/{id} gives them: each under its parent,
// with its kind, start, duration and attributes. Every value is a text child, so names and
// attributes show as text whatever they hold.

interface Row {
  span: Span;
  depth: number;
}

/** The spans in tree order: each parent, then its children by start time. */
export function inTreeOrder(spans: Span[]): Row[] {
  const ids = new Set(spans.map((span) => span.span_id));
  const children = new Map<string | null, Span[]>();
  for (const span of spans) {
    const parent = span.parent_id !== null && ids.has(span.parent_id) ? span.parent_id : null;
    children.set(parent, [...(children.get(parent) ?? []), span]);
  }
  const rows: Row[] = [];
  const seen = new Set<string>();
  const visit = (parent: string | null, depth: number): void => {
    const found = [...(children.get(parent) ?? [])].sort((a, b) => a.start.localeCompare(b.start));
    for (const span of found) {
      if (seen.has(span.span_id)) continue;
      seen.add(span.span_id);
      rows.push({ span, depth });
      visit(span.span_id, depth + 1);
    }
  };
  visit(null, 0);
  return rows;
}

function formatValue(value: AttributeValue): string {
  return typeof value === "string" ? value : String(value);
}

const DEPTH_CLASSES = [styles.depth0, styles.depth1, styles.depth2, styles.depth3, styles.depth4, styles.depth5];

export function TraceView({ trace }: { trace: TraceResponse }) {
  const rows = inTreeOrder(trace.spans);
  return (
    <section aria-label="Spans">
      <p className={styles.summary}>
        {trace.spans.length} {trace.spans.length === 1 ? "span" : "spans"} in trace{" "}
        <code>{trace.trace_id}</code>
      </p>
      <ol className={styles.spans} data-testid="spans">
        {rows.map(({ span, depth }) => (
          <li key={span.span_id} className={`${styles.span} ${DEPTH_CLASSES[Math.min(depth, 5)] ?? ""}`}>
            <p className={styles.head}>
              <span className={styles.kind} data-kind={span.kind}>
                {span.kind}
              </span>
              <span className={styles.name}>{span.name}</span>
              <span className={styles.timing}>
                {span.duration_ms.toFixed(1)} ms, from {span.start}
              </span>
            </p>
            {Object.keys(span.attributes).length > 0 && (
              <dl className={styles.attributes}>
                {Object.entries(span.attributes).map(([key, value]) => (
                  <div key={key} className={styles.attribute}>
                    <dt>{key}</dt>
                    <dd>{formatValue(value)}</dd>
                  </div>
                ))}
              </dl>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}
