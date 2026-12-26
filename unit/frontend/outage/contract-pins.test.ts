/**
 * The ids this frontend ships against the repos that own them: escrow v3
 * against the contract repo's address book, the team register against the
 * backend's. Read from the checkouts; skipped where one is absent.
 */

import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { StrKey } from "@stellar/stellar-sdk";
import { describe, expect, it } from "vitest";
import type { ExplorerNetwork } from "@/lib/contract-addresses";
import v2Pins from "@/lib/escrow-address.json";
import { pinnedEscrowV3Id } from "@/lib/escrow-v3-address";
import { TEAM_WALLETS } from "@/lib/external-owners";
import { compareLiveContracts } from "@/scripts/live-contract-parity.mjs";
import { frontendDir } from "../vitest.config.mjs";
import { siblingRepo } from "./checkouts";

const SC = siblingRepo(
  "Orizon-Agents-Smart-Contract-Stellar",
  "ORIZON_SC_DIR",
  "addresses.json",
);
const BE = siblingRepo("Orizon-Agents-BE-Stellar", "ORIZON_BE_DIR", "app");

describe("the escrow v3 pins", () => {
  // The shape test in the frontend passes an id with a mistyped character.
  it("are real contract ids, one per asset, and neither is escrow v2", () => {
    const xlm = pinnedEscrowV3Id("testnet", "xlm");
    const usdc = pinnedEscrowV3Id("testnet", "usdc");
    for (const id of [xlm, usdc]) {
      expect(StrKey.isValidContract(id ?? ""), String(id)).toBe(true);
    }
    expect(new Set([xlm, usdc, v2Pins.testnet]).size).toBe(3);
  });

  it.each(["constructor", "__proto__", "toString", "mainnet", ""])(
    "read as unpinned for the network name %j",
    (name) => {
      expect(pinnedEscrowV3Id(name as ExplorerNetwork)).toBeNull();
      expect(pinnedEscrowV3Id("testnet", name as "xlm")).toBeNull();
    },
  );
});

describe.skipIf(SC === null)("the contract repo's address books", () => {
  const book = (file: string) =>
    JSON.parse(readFileSync(path.join(SC!, file), "utf8")) as Record<
      string,
      string | undefined
    >;

  it.each([
    ["testnet", "addresses.json"],
    ["public", "addresses.mainnet.json"],
  ] as const)("record the %s pins, or their absence", (network, file) => {
    const ids = book(file);
    expect(pinnedEscrowV3Id(network, "xlm")).toBe(
      ids.payment_escrow_v3_xlm ?? null,
    );
    expect(pinnedEscrowV3Id(network, "usdc")).toBe(
      ids.payment_escrow_v3_usdc ?? null,
    );
  });

  // An agent owned by a role account must never be counted as external.
  it("name no role account missing from the team register", () => {
    const accounts = Object.entries(book("addresses.json")).filter(([, v]) =>
      StrKey.isValidEd25519PublicKey(v ?? ""),
    );
    expect(accounts.map(([k]) => k)).toContain("payment_escrow_v3_arbiter");
    for (const [role, address] of accounts) {
      expect(TEAM_WALLETS.has(address!), role).toBe(true);
    }
  });
});

describe.skipIf(BE === null)("the team register", () => {
  it("is the backend's, byte for byte", () => {
    const mine = path.join(frontendDir(), "lib", "team-wallets.json");
    const theirs = path.join(BE!, "app", "data", "team_wallets.json");
    expect(existsSync(theirs)).toBe(true);
    // Git may check the two repos out with different line endings.
    const text = (f: string) =>
      readFileSync(f, "utf8").replaceAll("\r\n", "\n");
    expect(text(mine)).toBe(text(theirs));
  });
});

describe("live parity during the v3 rollout", () => {
  const id = (c: string) => `C${c.repeat(55)}`;
  const BOOK = {
    network: "testnet",
    agent_registry: id("R"),
    payment_escrow: id("E"),
    payment_escrow_v2: id("F"),
    payment_escrow_v3_xlm: id("X"),
    payment_escrow_v3_usdc: id("U"),
    usdc_sac: id("D"),
  };
  const live = (contracts: Record<string, unknown>, over = {}) => ({
    network: "testnet",
    contracts: {
      agent_registry: id("R"),
      payment_escrow: id("F"),
      ...contracts,
    },
    usdc_sac: null,
    ...over,
  });
  const names = (body: unknown) => {
    const { rows } = compareLiveContracts(body, BOOK);
    const pick = (f: (r: (typeof rows)[number]) => boolean) =>
      rows.filter(f).map((r) => r.name);
    return { pending: pick((r) => r.pending), failed: pick((r) => !r.ok) };
  };

  it("holds each instance on its own: one live, one pending", () => {
    expect(names(live({ payment_escrow_v3_xlm: id("X") }))).toEqual({
      pending: ["payment_escrow_v3_usdc", "usdc_sac"],
      failed: [],
    });
  });

  // One wasm, two tokens: crossing them points each asset at the other escrow.
  it("fails both instances when the backend has them crossed", () => {
    const crossed = live({
      payment_escrow_v3_xlm: id("U"),
      payment_escrow_v3_usdc: id("X"),
    });
    expect(names(crossed).failed).toEqual([
      "payment_escrow_v3_usdc",
      "payment_escrow_v3_xlm",
    ]);
  });

  it("fails a reported null instance, and an empty USDC SAC: neither is absent", () => {
    expect(names(live({ payment_escrow_v3_xlm: null })).failed).toEqual([
      "payment_escrow_v3_xlm",
    ]);
    expect(names(live({}, { usdc_sac: "" })).failed).toEqual(["usdc_sac"]);
  });

  it("does not let the rollout excuse a backend still settling through v1", () => {
    expect(names(live({ payment_escrow: id("E") })).failed).toEqual([
      "payment_escrow",
    ]);
  });
});
