/**
 * lib/store-outage.ts at its edges, and its codes against the backend's.
 */

import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api";
import { isStoreUnavailableCode, storeOutage } from "@/lib/store-outage";
import { outageRetryMs } from "@/lib/use-outage-retry";
import { siblingRepo } from "./checkouts";

const err = (over: {
  status?: number;
  wait?: number;
  code?: string;
  body?: unknown;
}) =>
  new ApiError(
    "GET /x → 503",
    over.status ?? 503,
    over.wait,
    over.code ?? "store_unavailable",
    over.body,
  );

describe("storeOutage", () => {
  it.each([[501], [505], [599], [499], [0]])(
    "does not call a %i something a moment cures, whatever its code",
    (status) => {
      expect(storeOutage(err({ status }))).toBeNull();
    },
  );

  it("does not take a longer or differently cased code for the store's", () => {
    expect(isStoreUnavailableCode("STORE_UNAVAILABLE")).toBe(false);
    expect(isStoreUnavailableCode("bookstore_unavailable")).toBe(false);
    expect(isStoreUnavailableCode("")).toBe(false);
  });

  it.each([
    [undefined],
    [null],
    ["<html>"],
    [[{ error: { request_id: "r" } }]],
    [{ error: null }],
    [{ error: "down" }],
    [{ error: { request_id: 503 } }],
    [{ error: { request_id: "   " } }],
  ])("quotes no request id from the body %j", (body) => {
    expect(storeOutage(err({ body }))?.requestId).toBeNull();
  });

  it("trims the request id a support request will quote", () => {
    const body = { error: { request_id: " req_1 " } };
    expect(storeOutage(err({ body }))?.requestId).toBe("req_1");
  });

  // "Retry-After: 0" is permission to ask now; the backoff still applies.
  it("keeps a zero wait apart from none, and never retries at once on it", () => {
    const outage = storeOutage(err({ wait: 0 }));
    expect(outage?.retryAfterMs).toBe(0);
    expect(outageRetryMs(0, outage!)).toBe(3_000);
  });

  it("drops an endless wait rather than never asking again", () => {
    const outage = storeOutage(err({ wait: Number.POSITIVE_INFINITY }));
    expect(outage?.retryAfterMs).toBeNull();
  });
});

const BE = siblingRepo("Orizon-Agents-BE-Stellar", "ORIZON_BE_DIR", "app");

describe.skipIf(BE === null)("the codes the backend raises a store 503 with", () => {
  it("are all read as the store's", () => {
    const files = ["main.py", "task_auth.py", "routers/orchestrator.py"].map(
      (f) => path.join(BE!, "app", f),
    );
    expect(files.every(existsSync)).toBe(true);
    const codes = new Set(
      files.flatMap((f) =>
        [
          ...readFileSync(f, "utf8").matchAll(
            /^\s*(?:raise HTTPException\(503, )?"(\w*store_unavailable)",/gm,
          ),
        ].map((m) => m[1]),
      ),
    );
    expect(codes).toEqual(
      new Set([
        "store_unavailable",
        "task_store_unavailable",
        "plan_store_unavailable",
      ]),
    );
    for (const code of codes) {
      expect(storeOutage(err({ code }))?.kind, code).toBe("store");
    }
  });
});
