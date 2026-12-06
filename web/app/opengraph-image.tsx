import { readFile } from "node:fs/promises";
import { join } from "node:path";

import { ImageResponse } from "next/og";

import { inAppSetup, percent, RESULTS, usd } from "@/lib/results";

// The picture a link to ClaimLens shows when shared: the name, what it is, and three figures
// from results/, rendered once at build time. ImageResponse lays out with inline styles, but
// they become pixels in a PNG, not markup a browser runs, so the content security policy's
// style-src 'self' is not involved. The colours are Nocturne's tokens (app/globals.css) in
// hex, since the renderer reads no oklch.

export const alt = "ClaimLens: governed text-to-SQL for synthetic health-insurance claims";
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";

const INK = "#e9edf2";
const INK_2 = "#b2bac2";
const INK_3 = "#8a929a";
const GOLD = "#dbba66";
const LINE = "#2a3037";
const DIAL = "#070a10";
const GROUND = "#0b1015";

const FONTS = join(process.cwd(), "node_modules", "@fontsource");

async function font(path: string): Promise<ArrayBuffer> {
  const data = await readFile(join(FONTS, path));
  return data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength) as ArrayBuffer;
}

export default async function OpenGraphImage() {
  const [cinzel, plex, plexBold, mono] = await Promise.all([
    font("cinzel/files/cinzel-latin-600-normal.woff"),
    font("ibm-plex-sans/files/ibm-plex-sans-latin-400-normal.woff"),
    font("ibm-plex-sans/files/ibm-plex-sans-latin-600-normal.woff"),
    font("jetbrains-mono/files/jetbrains-mono-latin-500-normal.woff"),
  ]);
  const dev = inAppSetup(RESULTS.evaluation.dev);
  const figures = [
    { value: `${RESULTS.redteam.succeeded} / ${RESULTS.redteam.runs}`, label: "attacks got through" },
    { value: percent(dev.share), label: "benchmark accuracy" },
    { value: usd(dev.cost_per_question_usd), label: "per question" },
  ];
  return new ImageResponse(
    (
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
          width: "100%",
          height: "100%",
          padding: "64px 72px",
          background: GROUND,
          color: INK,
          fontFamily: "Plex",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 24 }}>
          <svg width="64" height="64" viewBox="0 0 24 24">
            <circle cx="12" cy="12" r="11" fill="#3a3220" stroke={GOLD} strokeWidth="1.2" />
            <circle cx="11" cy="11" r="5" fill="none" stroke={GOLD} strokeWidth="1.8" />
            <path d="M14.6 14.6l4 4" stroke={GOLD} strokeWidth="1.8" strokeLinecap="round" />
          </svg>
          <span style={{ fontFamily: "Cinzel", fontSize: 58, letterSpacing: 6 }}>CLAIMLENS</span>
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
          {/* Broken by hand, so "health-insurance" never splits at its hyphen. */}
          <div style={{ display: "flex", flexDirection: "column", fontSize: 44, fontWeight: 600, lineHeight: 1.15 }}>
            <span>Governed text-to-SQL for synthetic</span>
            <span>health-insurance claims</span>
          </div>
          <span style={{ fontSize: 28, color: INK_2, lineHeight: 1.35 }}>
            The model writes the SQL. The database decides what each role may see.
          </span>
        </div>
        <div style={{ display: "flex", gap: 20 }}>
          {figures.map((figure) => (
            <div
              key={figure.label}
              style={{
                display: "flex",
                flexDirection: "column",
                gap: 6,
                padding: "18px 24px",
                border: `1px solid ${LINE}`,
                background: DIAL,
                minWidth: 250,
              }}
            >
              <span style={{ fontFamily: "Mono", fontSize: 40, color: INK }}>{figure.value}</span>
              <span style={{ fontSize: 22, color: INK_3 }}>{figure.label}</span>
            </div>
          ))}
        </div>
      </div>
    ),
    {
      ...size,
      fonts: [
        { name: "Cinzel", data: cinzel, weight: 600, style: "normal" },
        { name: "Plex", data: plex, weight: 400, style: "normal" },
        { name: "Plex", data: plexBold, weight: 600, style: "normal" },
        { name: "Mono", data: mono, weight: 500, style: "normal" },
      ],
    },
  );
}
