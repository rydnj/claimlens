"use client";

import { switchClimate } from "@/lib/climate";

// The header's switch between the climates (lib/climate.ts). It shows the climate it
// switches to. Which one that is comes from CSS (globals.css), because CSS knows the
// visitor's system setting and the server does not, so nothing is guessed and the server's
// markup never disagrees with the browser's.
export function ClimateSwitch() {
  return (
    <button type="button" className="climate" onClick={() => switchClimate(document, window)}>
      <span className="to-nocturne">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <title>Switch to dark</title>
          <path className="moon" d="M20.5 13.4A8.6 8.6 0 1 1 10.6 3.5a7.2 7.2 0 0 0 9.9 9.9z" />
        </svg>
        <span className="visually-hidden">Switch to dark</span>
      </span>
      <span className="to-daylight">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <title>Switch to light</title>
          <circle className="sun" cx="12" cy="12" r="4" />
          <path
            className="sun"
            d="M12 2.5V5M12 19v2.5M2.5 12H5M19 12h2.5M5.3 5.3l1.75 1.75M16.95 16.95l1.75 1.75M5.3 18.7l1.75-1.75M16.95 7.05l1.75-1.75"
          />
        </svg>
        <span className="visually-hidden">Switch to light</span>
      </span>
    </button>
  );
}
