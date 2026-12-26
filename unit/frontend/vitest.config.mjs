import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const NAME = "Orizon-Agents-FE-Stellar";

export function frontendDir() {
  if (process.env.ORIZON_FE_DIR) return path.resolve(process.env.ORIZON_FE_DIR);
  for (let dir = here; ; dir = path.dirname(dir)) {
    const candidate = path.join(dir, NAME);
    if (existsSync(path.join(candidate, "package.json"))) return candidate;
    if (dir === path.dirname(dir)) {
      throw new Error(`no ${NAME} checkout found; set ORIZON_FE_DIR`);
    }
  }
}

const FE = frontendDir();
const slash = (p) => p.replaceAll("\\", "/");

/** The specs live outside the frontend, so their packages resolve from it. */
const packagesFromFrontend = {
  name: "packages-from-frontend",
  enforce: "pre",
  async resolveId(source, importer) {
    if (!importer || !slash(importer).startsWith(slash(here))) return null;
    if (/^(\.|\/|@\/|node:|\0|[A-Za-z]:)/.test(source)) return null;
    return this.resolve(source, path.join(FE, "package.json"), { skipSelf: true });
  },
};

export default {
  root: here,
  resolve: { alias: { "@": FE } },
  plugins: [packagesFromFrontend],
  server: { fs: { allow: [here, FE] } },
  oxc: { jsx: { runtime: "automatic" } },
  test: {
    environment: "node",
    include: ["**/*.test.ts", "**/*.test.tsx"],
    maxWorkers: 2,
  },
};
