// The page's climate (docs/DESIGN.md): Daylight or Nocturne. With no choice made, the
// visitor's system setting decides, through CSS alone. The header's switch makes a choice:
// it sets `data-climate` on <html> and keeps it in a cookie, which the root layout reads,
// so the server draws every later page in it and nothing flashes. Switching back to the
// system's own climate clears the cookie, so the page follows the system again.

export const CLIMATES = ["daylight", "nocturne"] as const;
export type Climate = (typeof CLIMATES)[number];

export const CLIMATE_COOKIE = "cl_climate";
const YEAR_SECONDS = 60 * 60 * 24 * 365;

/** The cookie's climate; any other value, from an old version or a hand edit, is ignored. */
export function climateFrom(value: string | undefined): Climate | undefined {
  return CLIMATES.find((climate) => climate === value);
}

/** What the switch needs of the page and the browser; `document` and `window` qualify. */
export interface ClimatePage {
  documentElement: { dataset: DOMStringMap };
  cookie: string;
}
export interface ClimateBrowser {
  matchMedia(query: string): { matches: boolean };
  location: { protocol: string };
}

/** Switches to the other climate from the one shown, and returns it. */
export function switchClimate(page: ClimatePage, browser: ClimateBrowser): Climate {
  const root = page.documentElement;
  const system: Climate = browser.matchMedia("(prefers-color-scheme: dark)").matches ? "nocturne" : "daylight";
  const shown = climateFrom(root.dataset.climate) ?? system;
  const next: Climate = shown === "daylight" ? "nocturne" : "daylight";
  // A preference, not a secret: the script sets it, so it cannot be HttpOnly.
  const flags = `Path=/; SameSite=Lax${browser.location.protocol === "https:" ? "; Secure" : ""}`;
  if (next === system) {
    delete root.dataset.climate;
    page.cookie = `${CLIMATE_COOKIE}=; Max-Age=0; ${flags}`;
  } else {
    root.dataset.climate = next;
    page.cookie = `${CLIMATE_COOKIE}=${next}; Max-Age=${YEAR_SECONDS}; ${flags}`;
  }
  return next;
}
