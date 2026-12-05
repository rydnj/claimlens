// Serve the production build the way web/Dockerfile does: Next.js's standalone server,
// with the static files copied beside it. The e2e starts the web this way in mock mode.
//
//     npm run build && node scripts/serve-standalone.mts      (PORT, HOSTNAME as for server.js)

import { spawn } from "node:child_process";
import { cpSync, existsSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const WEB = resolve(fileURLToPath(new URL("..", import.meta.url)));
const standalone = join(WEB, ".next", "standalone");

if (!existsSync(join(standalone, "server.js"))) {
  console.error("No standalone build: run `npm run build` first.");
  process.exit(1);
}
cpSync(join(WEB, ".next", "static"), join(standalone, ".next", "static"), { recursive: true });
if (existsSync(join(WEB, "public"))) {
  cpSync(join(WEB, "public"), join(standalone, "public"), { recursive: true });
}

const server = spawn(process.execPath, [join(standalone, "server.js")], { stdio: "inherit", env: process.env });
server.on("exit", (code) => process.exit(code ?? 1));
for (const signal of ["SIGINT", "SIGTERM"] as const) {
  process.on(signal, () => server.kill(signal));
}
