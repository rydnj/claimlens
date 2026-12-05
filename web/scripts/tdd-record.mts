// Run Vitest and save its summary under results/tdd/, in the layout of
// scripts/tdd_record.py, with local paths stripped.
//
//     npm run tdd-record -- NAME "TITLE" -- VITEST_ARGS...
//
// Writes results/tdd/NAME.txt: the title, the command, then each failing test by file and
// name (with the first line of its error), and the final counts. A policy control gets
// two records: NAME-red while its test fails, before the code exists, and NAME-green once
// it passes (CLAUDE.md).

import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const WEB = resolve(fileURLToPath(new URL("..", import.meta.url)));
const ROOT = resolve(WEB, "..");
const USAGE = 'usage: npm run tdd-record -- NAME "TITLE" -- VITEST_ARGS...';

interface Assertion {
  ancestorTitles: string[];
  title: string;
  status: string;
  failureMessages?: string[];
}

interface FileResult {
  name: string;
  status: string;
  message?: string;
  startTime?: number;
  endTime?: number;
  assertionResults: Assertion[];
}

interface Report {
  numFailedTests: number;
  numPassedTests: number;
  startTime: number;
  testResults: FileResult[];
}

/** The text with this checkout as `.`, the home folder as `~`, and any Windows user folder as `~`. */
function scrub(text: string): string {
  let out = text;
  for (const [path, label] of [
    [ROOT, "."],
    [homedir(), "~"],
  ] as const) {
    for (const form of new Set([path, path.replaceAll("\\", "/"), path.toLowerCase()])) {
      out = out.replaceAll(form, label);
    }
  }
  return out.replace(/[A-Za-z]:[\\/][Uu]sers[\\/][^\\/\s]+/g, "~");
}

function firstLine(text: string | undefined): string {
  const line = (text ?? "").split("\n").find((part) => part.trim() !== "") ?? "";
  const short = line.trim().replace(/\s+/g, " ");
  return scrub(short.length > 100 ? `${short.slice(0, 97)}...` : short);
}

function fileLabel(path: string): string {
  return relative(ROOT, path).replaceAll("\\", "/");
}

function record(name: string, title: string, args: string[]): string {
  const scratch = mkdtempSync(join(tmpdir(), "tdd-record-"));
  const out = join(scratch, "vitest.json");
  try {
    spawnSync(
      process.execPath,
      [join(WEB, "node_modules", "vitest", "vitest.mjs"), "run", "--reporter=json", `--outputFile=${out}`, ...args],
      { cwd: WEB, encoding: "utf-8", stdio: ["ignore", "pipe", "pipe"] },
    );
    let report: Report;
    try {
      report = JSON.parse(readFileSync(out, "utf-8")) as Report;
    } catch {
      throw new Error("vitest wrote no report; run it by hand to see why");
    }
    const kept: string[] = [];
    let errors = 0;
    for (const file of report.testResults) {
      const label = fileLabel(file.name);
      if (file.status === "failed" && file.assertionResults.length === 0) {
        errors += 1;
        kept.push(`ERROR ${label} - ${firstLine(file.message)}`);
      }
      for (const test of file.assertionResults) {
        if (test.status === "failed") {
          const path = [...test.ancestorTitles, test.title].join(" > ");
          kept.push(`FAILED ${label} > ${path} - ${firstLine(test.failureMessages?.[0])}`);
        }
      }
    }
    const ends = report.testResults.map((file) => file.endTime ?? report.startTime);
    const seconds = (Math.max(report.startTime, ...ends) - report.startTime) / 1000;
    const counts = [
      report.numFailedTests > 0 ? `${report.numFailedTests} failed` : "",
      report.numPassedTests > 0 ? `${report.numPassedTests} passed` : "",
      errors > 0 ? `${errors} error${errors === 1 ? "" : "s"}` : "",
    ].filter((part) => part !== "");
    const summary = `${counts.join(", ") || "no tests ran"} in ${seconds.toFixed(2)}s`;
    const body =
      `${title}\n\n$ cd web && npx vitest run ${args.join(" ")}\n\n` +
      kept.map((line) => `${line}\n`).join("") +
      `${kept.length > 0 ? "\n" : ""}${summary}\n`;
    writeFileSync(join(ROOT, "results", "tdd", `${name}.txt`), body, { encoding: "utf-8" });
    return summary;
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

function main(argv: string[]): number {
  const split = argv.indexOf("--");
  if (argv.length < 3 || split < 2) {
    console.error(USAGE);
    return 2;
  }
  const [name = "", title = ""] = argv;
  if (!/^web-[a-z0-9][a-z0-9-]*$/.test(name)) {
    console.error("NAME starts with web- and holds lowercase letters, digits and hyphens");
    return 2;
  }
  const summary = record(name, title, argv.slice(split + 1));
  console.log(`results/tdd/${name}.txt: ${summary}`);
  return 0;
}

process.exitCode = main(process.argv.slice(2));
