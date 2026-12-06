import type { PolicyCheck } from "@/lib/policy-checks";

import styles from "./PolicyChecks.module.css";
import { Signal } from "./Signal";

// What the policy checked for one answer (lib/policy-checks.ts): each line its signal and
// its words, with the agent's own detail, when there is one, as text.

export function PolicyChecks({ checks }: { checks: readonly PolicyCheck[] }) {
  return (
    <section className={styles.checks} aria-label="What the policy checked">
      <h3 className={styles.title}>What the policy checked</h3>
      <ul className={styles.list}>
        {checks.map((check) => (
          <li key={check.text} className={styles.check}>
            <Signal kind={check.signal} />
            <span>
              {check.text}
              {check.detail !== null && check.detail !== "" && (
                <>
                  {": "}
                  <span className={styles.detail}>{check.detail}</span>
                </>
              )}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
