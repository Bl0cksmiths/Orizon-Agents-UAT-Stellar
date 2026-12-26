// Runs the frontend unit specs with the frontend checkout's own vitest.
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { frontendDir } from "./vitest.config.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const vitest = path.join(frontendDir(), "node_modules", "vitest", "vitest.mjs");
const args = ["run", "--config", path.join(here, "vitest.config.mjs"), ...process.argv.slice(2)];
const { status } = spawnSync(process.execPath, [vitest, ...args], { cwd: here, stdio: "inherit" });
process.exit(status ?? 1);
