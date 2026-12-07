// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ClimateSwitch } from "@/app/components/ClimateSwitch";
import { CLIMATE_COOKIE, climateFrom, switchClimate, type ClimateBrowser, type ClimatePage } from "@/lib/climate";

// The header's switch between Daylight and Nocturne (docs/DESIGN.md, lib/climate.ts): a
// choice is kept in a cookie for the server to read, and choosing the system's own climate
// clears it, so the page follows the system again.

afterEach(() => {
  cleanup();
  delete document.documentElement.dataset.climate;
});

function page(climate?: string): ClimatePage & { cookies: string[] } {
  const cookies: string[] = [];
  return {
    documentElement: { dataset: climate === undefined ? {} : { climate } },
    cookies,
    get cookie() {
      return cookies.at(-1) ?? "";
    },
    set cookie(value: string) {
      cookies.push(value);
    },
  };
}

function browser(dark: boolean, protocol = "http:"): ClimateBrowser {
  return { matchMedia: () => ({ matches: dark }), location: { protocol } };
}

describe("the climate cookie", () => {
  it("names a climate, and anything else is ignored", () => {
    expect(climateFrom("daylight")).toBe("daylight");
    expect(climateFrom("nocturne")).toBe("nocturne");
    for (const value of [undefined, "", "dark", "light", "Nocturne", "nocturne;", "<script>"]) {
      expect(climateFrom(value)).toBeUndefined();
    }
  });
});

describe("switching the climate", () => {
  it("chooses the other climate from the system's, and keeps the choice for a year", () => {
    const shown = page();
    expect(switchClimate(shown, browser(false))).toBe("nocturne");
    expect(shown.documentElement.dataset.climate).toBe("nocturne");
    expect(shown.cookies).toEqual([`${CLIMATE_COOKIE}=nocturne; Max-Age=31536000; Path=/; SameSite=Lax`]);
  });

  it("clears the choice when it switches back to the system's climate", () => {
    const shown = page("daylight");
    expect(switchClimate(shown, browser(true))).toBe("nocturne");
    expect(shown.documentElement.dataset.climate).toBeUndefined();
    expect(shown.cookies).toEqual([`${CLIMATE_COOKIE}=; Max-Age=0; Path=/; SameSite=Lax`]);
  });

  it("marks the cookie Secure over https", () => {
    const shown = page();
    switchClimate(shown, browser(true, "https:"));
    expect(shown.cookies[0]).toBe(`${CLIMATE_COOKIE}=daylight; Max-Age=31536000; Path=/; SameSite=Lax; Secure`);
  });

  it("treats an unknown value on the page as no choice", () => {
    const shown = page("sepia");
    expect(switchClimate(shown, browser(false))).toBe("nocturne");
    expect(shown.documentElement.dataset.climate).toBe("nocturne");
  });
});

describe("the switch", () => {
  it("is one button named for each climate it can switch to, with no style attribute", () => {
    const { container } = render(<ClimateSwitch />);
    const button = screen.getByRole("button");
    expect(button.getAttribute("type")).toBe("button");
    // CSS shows one label, for the climate the page is not in; jsdom applies no stylesheet.
    expect(button.textContent).toContain("Switch to dark");
    expect(button.textContent).toContain("Switch to light");
    expect(container.querySelector("[style]")).toBeNull();
  });

  it("switches the page's climate when pressed", () => {
    vi.stubGlobal("matchMedia", () => ({ matches: false }));
    render(<ClimateSwitch />);
    fireEvent.click(screen.getByRole("button"));
    expect(document.documentElement.dataset.climate).toBe("nocturne");
    expect(document.cookie).toContain(`${CLIMATE_COOKIE}=nocturne`);
    fireEvent.click(screen.getByRole("button"));
    expect(document.documentElement.dataset.climate).toBeUndefined();
    expect(document.cookie).not.toContain(CLIMATE_COOKIE);
  });
});
