// @vitest-environment jsdom
/**
 * What the receipt section says when an outage does not simply end: it turns
 * into another failure, or the reader's own retry is loading.
 */

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { useDisputePanel } from "@/lib/use-dispute-panel";

type Panel = ReturnType<typeof useDisputePanel>;
const { panel } = vi.hoisted(() => ({ panel: {} as Panel }));
vi.mock("@/lib/use-dispute-panel", () => ({
  useDisputePanel: () => ({ ...panel }),
}));
vi.mock("@/lib/use-reason-unlock", () => ({
  useReasonUnlock: () => ({
    status: { kind: "idle" },
    unavailable: true,
    unlock: vi.fn(),
  }),
}));
vi.mock("@/lib/wallet", () => ({
  useWallet: () => ({ connected: false, address: null, connect: vi.fn(), signXdr: vi.fn(), refreshBalance: vi.fn() }),
}));

import { DisputeSection } from "@/components/disputes/dispute-section";

/** Draws the section; `redraw` flips a prop to get past its memo. */
function draw() {
  let asset: string | null = "native";
  const section = () => (
    <DisputeSection
      taskId="task_1"
      workflowDone
      demo={false}
      asset={asset}
      escrowGeneration="v2"
    />
  );
  const { rerender } = render(section());
  return (next: Partial<Panel>) => {
    Object.assign(panel, next);
    asset = asset === null ? "native" : null;
    rerender(section());
  };
}
const polite = () =>
  document.querySelector('output[aria-live="polite"]')?.textContent ?? "";

beforeEach(() => {
  Object.assign(panel, {
    view: { kind: "hidden" },
    loading: false,
    error: "GET /x → 503",
    outage: { kind: "store", retryAfterMs: null, requestId: null },
    outageGaveUp: false,
    refresh: vi.fn(async () => {}),
    offsetMs: 0,
    adopt: vi.fn(),
  } satisfies Panel);
});
afterEach(cleanup);

it("never says the records are back when another failure replaced the outage", () => {
  const redraw = draw();
  expect(polite()).toBe("Retrying automatically.");
  redraw({ error: "Failed to fetch", outage: null });
  expect(polite()).toBe("");
  redraw({ error: null, view: { kind: "not_settled", running: false } });
  expect(polite()).not.toContain("reachable again");
});

it("does not say the records are back while a retry is only loading", () => {
  const redraw = draw();
  redraw({ loading: true, error: null, outage: null });
  expect(document.body.textContent).not.toContain("reachable again");
  redraw({ loading: false, view: { kind: "not_settled", running: false } });
  expect(polite()).toContain("reachable again");
  expect(screen.queryByRole("alert")).toBeNull();
});
