"use client";

// A page failed while rendering. Nothing about the failure is shown: its digest is in the
// server's log.
export default function PageError({ reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <>
      <h1>Something went wrong</h1>
      <p>The page could not be shown.</p>
      <button type="button" className="commit" onClick={() => reset()}>
        Try again
      </button>
    </>
  );
}
