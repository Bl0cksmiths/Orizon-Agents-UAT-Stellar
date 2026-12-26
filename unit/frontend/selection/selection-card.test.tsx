// @vitest-environment jsdom
/**
 * The two places a selection record is drawn, in the states their own suites
 * leave out: records with little to say on the buyer's card, and the
 * operator's panel while it recovers or changes agent.
 */

import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentSelectionSummary, PlanStep } from "@/lib/types";

const { getAgentSelection } = vi.hoisted(() => ({
  getAgentSelection: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ getAgentSelection }));

import { SelectionPanel } from "@/app/app/operator/selection-panel";
import { WhyThisAgent } from "@/app/app/orchestrator/_components/why-this-agent";

const pageText = () => (document.body.textContent ?? "").replace(/\s+/g, " ");

const chosen = {
  agent_id: "weather_bot",
  agent_name: "Weather Bot",
  eligible: true,
  shortlisted: true,
  chosen: true,
};

const step = (selection: Record<string, unknown>) =>
  ({
    agent_id: "weather_bot",
    rationale: "r",
    price_stroops: 1,
    est_eta_seconds: 1,
    selection: {
      role: "copy",
      reason: "r",
      path: "planner",
      candidates: [chosen],
      ...selection,
    },
  }) as unknown as PlanStep;

afterEach(cleanup);

describe("WhyThisAgent", () => {
  it("keeps the disclosures of one plan apart", () => {
    render(
      <>
        <WhyThisAgent step={step({ reason: "first" })} index={0} />
        <WhyThisAgent step={step({ reason: "second" })} index={1} />
      </>,
    );
    fireEvent.click(screen.getByRole("button", { name: /for step 2/ }));
    const panels = screen.getAllByRole("button").map((b) => {
      const panel = document.getElementById(b.getAttribute("aria-controls")!);
      return [panel?.hidden, panel?.textContent?.includes("second")];
    });
    expect(panels).toEqual([
      [true, false],
      [false, true],
    ]);
  });

  it("counts agents left off even when none of them was itemised", () => {
    render(<WhyThisAgent step={step({ excluded_more: 4 })} index={0} />);
    expect(pageText()).toContain(
      "4 other agents considered for the copy role did not make the shortlist.",
    );
  });

  it("draws no empty table, and claims no sole candidate, for a record naming nobody", () => {
    render(<WhyThisAgent step={step({ candidates: [] })} index={0} />);
    fireEvent.click(screen.getByRole("button"));
    expect(screen.queryByRole("table")).toBeNull();
    expect(pageText()).not.toContain("only agent considered");
  });

  it("does not say who runs an agent the record does not say it of", () => {
    render(<WhyThisAgent step={step({})} index={0} />);
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByRole("rowheader").textContent).toBe(
      "✓ Weather Bot (chosen)",
    );
  });

  // The reason is a model's words over a buyer's request.
  it("shows markup in a reason or a name as text", () => {
    const html = "<img src=x onerror=alert(1)>";
    render(
      <WhyThisAgent
        step={step({
          reason: html,
          candidates: [{ ...chosen, agent_name: html }],
        })}
        index={0}
      />,
    );
    expect(document.querySelector("img")).toBeNull();
    expect(pageText().split(html)).toHaveLength(3);
  });
});

describe("SelectionPanel", () => {
  const summary = (
    over: Partial<AgentSelectionSummary> = {},
  ): AgentSelectionSummary => ({
    agent_id: "a",
    window_days: 30,
    shortlisted: 5,
    chosen: 2,
    not_chosen: 3,
    excluded: 4,
    ...over,
  });
  const settle = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));

  beforeEach(() => {
    vi.useFakeTimers();
    getAgentSelection.mockReset();
  });
  afterEach(() => vi.useRealTimers());

  it("keeps the failure on screen through its automatic retry, then shows the counts", async () => {
    getAgentSelection.mockRejectedValueOnce(
      new Error("GET /agents/a/selection → 503"),
    );
    let answer!: (s: AgentSelectionSummary) => void;
    getAgentSelection.mockReturnValueOnce(
      new Promise((resolve) => (answer = resolve)),
    );
    render(<SelectionPanel agentId="a" />);
    await settle();
    expect(pageText()).toContain("not a zero");

    await settle(2_000);
    expect(getAgentSelection).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("alert")).toBeTruthy();
    expect(pageText()).not.toContain("Reading selection history");

    answer(summary());
    await settle();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText("left off the shortlist")).toBeTruthy();
  });

  it("never shows one agent's counts, or its late answer, under another", async () => {
    getAgentSelection.mockResolvedValueOnce(summary({ chosen: 2 }));
    const { rerender } = render(<SelectionPanel agentId="a" />);
    await settle();
    expect(screen.getByText("chosen")).toBeTruthy();

    const late: Record<string, (s: AgentSelectionSummary) => void> = {};
    getAgentSelection.mockImplementation(
      (id: string) => new Promise((resolve) => (late[id] = resolve)),
    );
    rerender(<SelectionPanel agentId="b" />);
    await settle();
    expect(screen.queryByText("chosen")).toBeNull();
    const signalOfB = getAgentSelection.mock.lastCall?.[1] as AbortSignal;

    rerender(<SelectionPanel agentId="c" />);
    await settle();
    expect(signalOfB.aborted).toBe(true);
    late.b(summary({ shortlisted: 777 }));
    await settle();
    expect(pageText()).not.toContain("777");
    late.c(summary({ shortlisted: 888 }));
    await settle();
    expect(pageText()).toContain("888");
  });

  // Considered and always left off is a history, not an absence of one.
  it("shows the counts of an agent that never made a shortlist", async () => {
    getAgentSelection.mockResolvedValue(
      summary({
        shortlisted: 0,
        chosen: 0,
        not_chosen: 0,
        excluded: 1,
        window_days: 7,
        exclusion_reasons: { demoted: 1 },
      }),
    );
    render(<SelectionPanel agentId="a" />);
    await settle();
    expect(pageText()).toContain("in the last 7 days");
    expect(pageText()).not.toContain("No plan in the last");
    expect(pageText()).toContain("Admission had demoted it");
  });
});
