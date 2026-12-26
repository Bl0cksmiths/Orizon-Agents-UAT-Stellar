// @vitest-environment jsdom
/**
 * The two notices December added — an agent not admitted, an agent whose
 * reputation could not be read — beside the notices they arrive with.
 */

import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { DecomposeResponse } from "@/lib/types";
import { ExclusionsPanel } from "@/app/app/orchestrator/_components/exclusions-panel";
import { FloorSummary } from "@/app/app/orchestrator/_components/floor-summary";

afterEach(cleanup);

const notice = (agent_id: string, reason_code: string, over = {}) => ({
  kind: "excluded",
  agent_id,
  reason: `because ${reason_code}`,
  reason_code,
  lower_bound_bps: null,
  floor_bps: 5500,
  ...over,
});

const plan = (...notices: object[]) =>
  ({
    plan_id: "plan_mix",
    intent: "x",
    steps: [],
    total_usdc: 0,
    total_eta: 0,
    floor_bps: 5500,
    notices,
  }) as unknown as DecomposeResponse;

const textOf = (el: JSX.Element) =>
  (render(el).container.textContent ?? "").replace(/\s+/g, " ");

const WORDS = [
  ["not_admitted", "Those marked “not admitted”", "have not passed admission"],
  [
    "reputation_unavailable",
    "Those marked “reputation unread”",
    "could not have their reputation read",
  ],
] as const;

describe.each(WORDS)("%s", (code, marked, sentence) => {
  it("counts an agent named twice once in the summary's head count", () => {
    const one = textOf(<FloorSummary plan={plan(notice("a", code))} />);
    cleanup();
    const twice = textOf(
      <FloorSummary
        plan={plan(notice("a", code), notice("a", code, { kind: "substituted" }))}
      />,
    );
    expect(twice).toContain("1 operator agent");
    expect(twice).toBe(one);
  });

  // A bound sent anyway decided nothing, so it must not be shown as if it had.
  it("prints no bound against the floor even when one is sent", () => {
    const text = textOf(
      <ExclusionsPanel plan={plan(notice("a", code, { lower_bound_bps: 7000 }))} />,
    );
    expect(text).not.toContain("lower bound");
    expect(text).not.toContain("3.50");
  });

  it.each([
    "below_floor",
    "unbound_endpoint",
    "unreachable_endpoint",
    code === "not_admitted" ? "reputation_unavailable" : "not_admitted",
  ])("is told apart by its mark when listed beside %s", (other) => {
    const text = textOf(
      <ExclusionsPanel plan={plan(notice("a", code), notice("b", other))} />,
    );
    expect(text).toContain(`${marked} ${sentence}`);
    expect(text).not.toContain(`These agents ${sentence}`);
  });

  // DEFECT Orizon-Agents-FE-Stellar#151: the condition leaves out plan-shaping notices, so
  // the sentence is said of every agent in the list.
  it.fails.each([
    "provider_unavailable",
    "simulated_worker",
    "no_image_input",
  ])("is told apart by its mark when listed beside %s", (other) => {
    const text = textOf(
      <ExclusionsPanel plan={plan(notice("a", code), notice("b", other))} />,
    );
    expect(text).toContain(`${marked} ${sentence}`);
  });
});
