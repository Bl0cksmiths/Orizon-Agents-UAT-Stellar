// @vitest-environment jsdom
/**
 * The binding screen through an outage of the binding records: what the
 * current-binding panel says and asks, and how the submit waits.
 */

import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OUTAGE_MAX_RETRIES } from "@/lib/use-outage-retry";

const OWNER = "GDB4N25UYM3YNTTAWX7LSGI2P7OR62QZQXRNQWAGF5TFVENDKCTTCDHP";

const api = vi.hoisted(() => ({
  listAgents: vi.fn(),
  checkBindEndpoint: vi.fn(),
  createBindChallenge: vi.fn(),
  bindAgent: vi.fn(),
  getAgentBindingOrNull: vi.fn(),
}));
const { signMessage } = vi.hoisted(() => ({ signMessage: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  ...api,
}));
vi.mock("@/lib/wallet", () => ({
  useWallet: () => ({ connected: true, address: OWNER, signMessage }),
}));
vi.mock("@/components/ui/connect-wallet", () => ({ ConnectWallet: () => null }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams("agent=weather_bot"),
}));

import { ApiError } from "@/lib/api";
import BindPage from "@/app/app/bind/page";

const down = (retryAfterMs?: number, code = "store_unavailable", status = 503) =>
  new ApiError(`GET /x → ${status} — down`, status, retryAfterMs, code);
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const pageText = () => (document.body.textContent ?? "").replace(/\s+/g, " ");
const lookups = () => api.getAgentBindingOrNull.mock.calls.map(([id]) => id);
const UNREACHABLE = "The endpoint binding records are temporarily unreachable";

/** Renders the page and lets the debounced lookup go out. */
async function open() {
  render(<BindPage />);
  await advance(400);
}

beforeEach(() => {
  vi.useFakeTimers();
  for (const fn of [...Object.values(api), signMessage]) fn.mockReset();
  api.listAgents.mockResolvedValue([]);
  api.checkBindEndpoint.mockResolvedValue({ allowed: true });
  api.getAgentBindingOrNull.mockResolvedValue(null);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("the current binding, during an outage", () => {
  it("claims nothing about the binding, and recovers on its own", async () => {
    api.getAgentBindingOrNull.mockRejectedValueOnce(down(10_000));
    await open();
    expect(pageText()).toContain(UNREACHABLE);
    expect(pageText()).toContain("Retrying automatically.");
    expect(pageText()).not.toContain("no endpoint bound yet");

    await advance(9_999);
    expect(lookups()).toHaveLength(1);
    await advance(1);
    expect(lookups()).toHaveLength(2);
    expect(pageText()).not.toContain(UNREACHABLE);
    expect(pageText()).toContain("no endpoint bound yet");
  });

  it("does not blame the records for a failure that did not name them", async () => {
    api.getAgentBindingOrNull.mockRejectedValue(down(undefined, "x", 500));
    await open();
    expect(pageText()).toContain("couldn't read the current binding just now");
    expect(pageText()).not.toContain("unreachable");
  });

  it("says when it stops asking, and a press starts it again", async () => {
    api.getAgentBindingOrNull.mockImplementation(() => Promise.reject(down()));
    await open();
    for (let i = 0; i < OUTAGE_MAX_RETRIES + 3; i++) await advance(30_000);
    expect(lookups()).toHaveLength(1 + OUTAGE_MAX_RETRIES);
    expect(pageText()).toContain("Stopped retrying automatically");

    fireEvent.click(screen.getByRole("button", { name: "retry" }));
    await advance(0);
    expect(lookups()).toHaveLength(2 + OUTAGE_MAX_RETRIES);
    expect(pageText()).toContain("Retrying automatically.");
    await advance(3_000);
    expect(lookups()).toHaveLength(3 + OUTAGE_MAX_RETRIES);
  });

  it("asks only for the agent the field names now", async () => {
    api.getAgentBindingOrNull.mockRejectedValueOnce(down(5_000));
    await open();
    fireEvent.change(screen.getByLabelText("agent id"), {
      target: { value: "other_bot" },
    });
    await advance(0);
    expect(pageText()).not.toContain(UNREACHABLE);
    await advance(60_000);
    expect(lookups()).toEqual(["weather_bot", "other_bot"]);
  });
});

describe("a bind that meets the outage", () => {
  async function submit() {
    await open();
    fireEvent.change(screen.getByLabelText(/endpoint url/i), {
      target: { value: "https://agent.example.com/run" },
    });
    await advance(400);
    fireEvent.click(screen.getByRole("button", { name: /Bind endpoint/ }));
    await advance(0);
  }
  const button = () =>
    screen.getByRole("button", { name: /Bind endpoint/ }) as HTMLButtonElement;

  it("says nothing was bound, spends no signature, and waits as asked", async () => {
    api.createBindChallenge.mockRejectedValue(down(5_000));
    await submit();
    expect(pageText()).toContain("so nothing was bound");
    expect(signMessage).not.toHaveBeenCalled();
    expect(button().disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "try again" })).toBeNull();

    await advance(6_000);
    expect(button().disabled).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "try again" }));
    await advance(0);
    expect(api.createBindChallenge).toHaveBeenCalledTimes(2);
  });

  it("calls a wait the limiter asked for a rate limit", async () => {
    api.createBindChallenge.mockRejectedValue(down(5_000, "rate_limited", 429));
    await submit();
    expect(pageText()).toContain("rate limited · retry in 5s");
  });

  // DEFECT Orizon-Agents-FE-Stellar#152: the label beside the button predates outages that
  // carry a wait, and blames the operator's request rate for one.
  it.fails("does not call an outage's wait a rate limit", async () => {
    api.createBindChallenge.mockRejectedValue(down(5_000));
    await submit();
    if (!button().disabled) return; // the wait must be on for this to mean anything
    expect(pageText()).not.toContain("rate limited");
  });
});
