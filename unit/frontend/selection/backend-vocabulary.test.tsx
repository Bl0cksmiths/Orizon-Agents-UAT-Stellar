// @vitest-environment jsdom
/**
 * The frontend words codes the backend owns. Neither repo can see the other,
 * so a code added to one leaves the other showing raw tokens or a neutral
 * "not shortlisted" with every suite green. This compares the two checkouts.
 *
 * Skipped without a backend checkout (ORIZON_BE_DIR, or a sibling clone).
 */

import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import {
  NEW_AGENT_DISPATCHES,
  NOT_CHOSEN_REASONS,
  SELECTION_EXCLUSIONS,
  SELECTION_PATHS,
} from "@/lib/selection";
import type { DecomposeResponse } from "@/lib/types";
import { ExclusionsPanel } from "@/app/app/orchestrator/_components/exclusions-panel";
import { FloorSummary } from "@/app/app/orchestrator/_components/floor-summary";

function backendDir(): string | null {
  if (process.env.ORIZON_BE_DIR) return path.resolve(process.env.ORIZON_BE_DIR);
  for (let dir = path.dirname(fileURLToPath(import.meta.url)); ; dir = path.dirname(dir)) {
    const candidate = path.join(dir, "Orizon-Agents-BE-Stellar");
    if (existsSync(path.join(candidate, "app"))) return candidate;
    if (dir === path.dirname(dir)) return null;
  }
}

const BE = backendDir();
const source = (file: string) =>
  readFileSync(path.join(BE ?? "", "app", file), "utf8");

/** The strings inside `NAME = Literal[...]` or `NAME = (...)`. */
function strings(text: string, name: string): string[] {
  const body = new RegExp(
    String.raw`^${name}(?::[^=\n]+)? = (?:Literal\[|\()([^\])]*)[\])]`,
    "m",
  ).exec(text)?.[1];
  if (body === undefined) throw new Error(`${name} not found in the backend`);
  const code = body.replace(/#.*$/gm, "");
  return [...code.matchAll(/"([^"]+)"/g)].map((m) => m[1]);
}

afterEach(cleanup);

describe.skipIf(BE === null)("the backend's selection vocabulary", () => {
  it("has the same exclusion codes, in gate order", () => {
    expect([...SELECTION_EXCLUSIONS]).toEqual(
      strings(source("services/selection.py"), "SelectionExclusion"),
    );
  });

  it("has the same selection paths", () => {
    expect([...SELECTION_PATHS].sort()).toEqual(
      strings(source("schemas.py"), "SelectionPath").sort(),
    );
  });

  it("has the same not-chosen reasons", () => {
    expect([...NOT_CHOSEN_REASONS].sort()).toEqual(
      strings(source("services/selection_store.py"), "NOT_CHOSEN_REASONS").sort(),
    );
  });

  it("stops calling a canary new at the same number of dispatches", () => {
    const threshold = /^DEMOTE_MIN_DISPATCHES = (\d+)$/m.exec(
      source("services/admission.py"),
    )?.[1];
    expect(NEW_AGENT_DISPATCHES).toBe(Number(threshold));
  });

  it("has every plan-notice reason worded for a buyer, in both sections", () => {
    const codes = strings(source("schemas.py"), "ExclusionReason");
    expect(codes).toContain("not_admitted");
    const prose = "raw operator prose";
    for (const reason_code of codes) {
      const plan = {
        plan_id: "plan_words",
        intent: "x",
        steps: [],
        total_usdc: 0,
        total_eta: 0,
        floor_bps: 5500,
        notices: [
          {
            kind: "excluded",
            agent_id: "weather_bot",
            reason: prose,
            reason_code,
            lower_bound_bps: null,
          },
        ],
      } as DecomposeResponse;
      const panel = render(<ExclusionsPanel plan={plan} />);
      const [headline] = panel.container.querySelectorAll("li p");
      expect(headline.textContent, reason_code).not.toBe(prose);
      cleanup();
      const summary = render(<FloorSummary plan={plan} />);
      const floorActed = ["below_floor", "floor_relaxed"].includes(reason_code);
      expect(summary.container.textContent, reason_code).toContain(
        floorActed ? "the floor acted on 1 agent" : "the floor acted on no agents",
      );
      cleanup();
    }
  });
});
