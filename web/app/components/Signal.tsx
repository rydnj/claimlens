import styles from "./Signal.module.css";

// The design language's four signals (docs/DESIGN.md): alert, caution, live and done. Light
// marks state only, so a signal is a glyph in its colour beside a word set in ink; the word
// carries the meaning and the glyph is hidden from assistive technology.
//
// The glyph is a CSS mask over an empty span, never an inline <svg>: the result and trace
// views must hold no svg element at all, which keeps their test for injected markup strict
// (tests/plain-text.test.tsx).

export type SignalKind = "alert" | "caution" | "live" | "done";

export function Signal({ kind }: { kind: SignalKind }) {
  return <span className={styles.signal} data-signal={kind} aria-hidden="true" />;
}
