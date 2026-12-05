"use client";

import "./fonts";
import "./globals.css";

// The root layout itself failed. Our own page, with classes rather than inline styles, so
// the content security policy holds even here.
export default function GlobalError({ reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <html lang="en">
      <body>
        <main className="page">
          <h1>Something went wrong</h1>
          <p>ClaimLens could not show this page.</p>
          <button type="button" className="commit" onClick={() => reset()}>
            Try again
          </button>
        </main>
      </body>
    </html>
  );
}
