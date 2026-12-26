// @vitest-environment jsdom
/**
 * The outage retry's promises about load: one read per failure, whatever the
 * reader does with the tab or the page meanwhile. On the hook, then on the
 * receipt panel that uses it.
 */

import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { getTaskDisputes } from "@/lib/disputes";
import type { StoreOutage } from "@/lib/store-outage";
import type { TaskDisputes } from "@/lib/types";
import { useAsyncAction } from "@/lib/use-async-action";
import { useDisputePanel } from "@/lib/use-dispute-panel";
import {
  OUTAGE_MAX_RETRIES,
  OUTAGE_RETRY_BASE_MS,
  useOutageRetry,
} from "@/lib/use-outage-retry";

vi.mock("@/lib/wallet", () => ({ useWallet: () => ({ address: null }) }));
vi.mock("@/lib/disputes", async (original) => ({
  ...(await original<typeof import("@/lib/disputes")>()),
  getTaskDisputes: vi.fn(),
}));
const fetchDisputes = vi.mocked(getTaskDisputes);

const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

function show(state: DocumentVisibilityState) {
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => state,
  });
  act(() => void document.dispatchEvent(new Event("visibilitychange")));
}
const glanceAway = () => {
  show("hidden");
  show("visible");
};

beforeEach(() => {
  vi.useFakeTimers();
  fetchDisputes.mockReset();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  Reflect.deleteProperty(document, "visibilityState");
});

const outage = (): StoreOutage => ({
  kind: "store",
  retryAfterMs: null,
  requestId: null,
});

type Props = { outage: StoreOutage | null; retry: () => void; enabled?: boolean };
const mount = (props: Props) =>
  renderHook((p: Props) => useOutageRetry(p.outage, p.retry, p.enabled), {
    initialProps: props,
  });

describe("useOutageRetry", () => {
  it("does not restart the wait when the page redraws around the same outage", async () => {
    const seen = outage();
    const retry = vi.fn();
    const { rerender } = mount({ outage: seen, retry });
    for (let i = 0; i < 5; i++) {
      await advance(500);
      rerender({ outage: seen, retry });
    }
    await advance(OUTAGE_RETRY_BASE_MS - 2_500);
    expect(retry).toHaveBeenCalledTimes(1);
  });

  it("retries with what the page would ask for now, not when it failed", async () => {
    const seen = outage();
    const [stale, current] = [vi.fn(), vi.fn()];
    const { rerender } = mount({ outage: seen, retry: stale });
    rerender({ outage: seen, retry: current });
    await advance(OUTAGE_RETRY_BASE_MS);
    expect(stale).not.toHaveBeenCalled();
    expect(current).toHaveBeenCalledTimes(1);
  });

  it("drops a retry already waiting when another reader takes over", async () => {
    const seen = outage();
    const retry = vi.fn();
    const { rerender } = mount({ outage: seen, retry });
    await advance(OUTAGE_RETRY_BASE_MS - 1);
    rerender({ outage: seen, retry, enabled: false });
    expect(vi.getTimerCount()).toBe(0);
    await advance(60_000);
    expect(retry).not.toHaveBeenCalled();
  });

  it("asks nothing for a tab that was never seen, then once when it is", async () => {
    show("hidden");
    const retry = vi.fn();
    mount({ outage: outage(), retry });
    await advance(60_000);
    expect(retry).not.toHaveBeenCalled();
    show("visible");
    await advance(0);
    expect(retry).toHaveBeenCalledTimes(1);
  });

  it("keeps one timer however often the tab changes inside the wait", async () => {
    const retry = vi.fn();
    mount({ outage: outage(), retry });
    for (let i = 0; i < 6; i++) glanceAway();
    show("visible");
    expect(vi.getTimerCount()).toBe(1);
    await advance(OUTAGE_RETRY_BASE_MS);
    expect(retry).toHaveBeenCalledTimes(1);
  });

  // DEFECT Orizon-Agents-FE-Stellar#150. "One retry per outage seen … there is never more than
  // one read in the air on this hook's account".
  it.fails("does not ask again on a return to the tab while its retry is out", async () => {
    const retry = vi.fn();
    mount({ outage: outage(), retry });
    await advance(OUTAGE_RETRY_BASE_MS);
    if (retry.mock.calls.length !== 1) return;
    glanceAway();
    await advance(0);
    expect(retry).toHaveBeenCalledTimes(1);
  });
});

describe("the receipt panel", () => {
  const down = () =>
    new ApiError("GET /x → 503", 503, undefined, "store_unavailable");
  const settledNothing = (task_id: string): TaskDisputes => ({
    task_id,
    window_closes_at: null,
    settlement: null,
    disputes: [],
  });
  const panel = (taskId = "task_a") =>
    renderHook(
      (p: { taskId: string }) =>
        useDisputePanel(p.taskId, { workflowDone: false, demo: false }),
      { initialProps: { taskId } },
    );

  it("carries no outage, and no retry, from one run's receipt to the next", async () => {
    fetchDisputes.mockRejectedValueOnce(down());
    const { result, rerender } = panel();
    await advance(0);
    expect(result.current.outage?.kind).toBe("store");

    fetchDisputes.mockResolvedValue(settledNothing("task_b"));
    rerender({ taskId: "task_b" });
    await advance(0);
    expect(result.current).toMatchObject({ outage: null, error: null });
    await advance(60_000);
    expect(fetchDisputes.mock.calls.map(([id]) => id)).toEqual([
      "task_a",
      "task_b",
    ]);
  });

  it("stops retrying when the outage turns into an answer a retry cannot change", async () => {
    fetchDisputes.mockRejectedValueOnce(down());
    const { result } = panel();
    await advance(0);
    fetchDisputes.mockRejectedValue(
      new ApiError("GET /x → 403", 403, undefined, "forbidden"),
    );
    await advance(OUTAGE_RETRY_BASE_MS);
    expect(result.current.outage).toBeNull();
    expect(result.current.error).toContain("403");
    await advance(10 * 60_000);
    expect(fetchDisputes).toHaveBeenCalledTimes(2);
  });

  // DEFECT Orizon-Agents-FE-Stellar#150, as the reader meets it: the panel announces that it
  // stopped after one retry, with that retry still unanswered.
  it.fails("does not spend its retries on a reader switching tabs", async () => {
    fetchDisputes.mockRejectedValueOnce(down());
    const { result } = panel();
    await advance(0);
    fetchDisputes.mockReturnValue(new Promise(() => {}));
    await advance(OUTAGE_RETRY_BASE_MS);
    if (fetchDisputes.mock.calls.length !== 2) return;
    for (let i = 0; i < OUTAGE_MAX_RETRIES; i++) {
      glanceAway();
      await advance(0);
    }
    expect(result.current.outageGaveUp).toBe(false);
  });
});

describe("useAsyncAction's cause", () => {
  it("is the latest run's: a slower, older failure does not replace it", async () => {
    const settle: ((e: unknown) => void)[] = [];
    const { result } = renderHook(() =>
      useAsyncAction(() => new Promise<string>((_, no) => settle.push(no))),
    );
    act(() => {
      void result.current.run();
      void result.current.run();
    });
    const [older, newer] = [new Error("older"), new Error("newer")];
    await act(async () => settle[1](newer));
    await act(async () => settle[0](older));
    expect(result.current.cause).toBe(newer);
    expect(result.current.error).toBe("newer");
  });
});
