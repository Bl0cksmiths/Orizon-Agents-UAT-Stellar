/**
 * scripts/check-contract-addresses.mjs, run as CI runs it, on the escrow v3
 * pin files a hand edit is likely to leave behind. None may pass.
 */

import { spawnSync } from "node:child_process";
import {
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { afterAll, describe, expect, it } from "vitest";
import { frontendDir } from "../vitest.config.mjs";

const id = (tag: string) => `C${tag.padEnd(55, tag.at(-1))}`;
const TESTNET = {
  network: "testnet",
  reputation_ledger: id("TL"),
  payment_escrow_v3_xlm: id("TX"),
  payment_escrow_v3_usdc: id("TU"),
};
const MAINNET = { network: "mainnet", reputation_ledger: id("ML") };
const GOOD = { xlm: id("TX"), usdc: id("TU") };

const scratch = mkdtempSync(path.join(tmpdir(), "uat-addresses-"));
afterAll(() => rmSync(scratch, { recursive: true, force: true }));
let runs = 0;

function check(pins: unknown) {
  const root = path.join(scratch, String(++runs));
  const put = (file: string, value: unknown) => {
    const at = path.join(root, file);
    mkdirSync(path.dirname(at), { recursive: true });
    writeFileSync(
      at,
      typeof value === "string" ? value : JSON.stringify(value),
    );
  };
  put("lib/contract-addresses.json", {
    reputation_ledger: { public: id("ML"), testnet: id("TL") },
  });
  put("lib/escrow-address.json", { public: null, testnet: null });
  put("lib/escrow-v3-address.json", pins as object);
  put("README.md", "# Orizon\n");
  put("contracts/addresses.json", TESTNET);
  put("contracts/addresses.mainnet.json", MAINNET);
  put("scripts/keep", "");
  const script = path.join(root, "scripts", "check-contract-addresses.mjs");
  copyFileSync(
    path.join(frontendDir(), "scripts", "check-contract-addresses.mjs"),
    script,
  );
  const run = spawnSync(process.execPath, [script], {
    encoding: "utf8",
    env: { ...process.env, ORIZON_CONTRACTS_DIR: path.join(root, "contracts") },
  });
  return { status: run.status, out: run.stdout + run.stderr };
}

describe("check-contract-addresses on the escrow v3 pins", () => {
  it("passes the pins the address book records", () => {
    const { status, out } = check({ public: null, testnet: GOOD });
    expect(status, out).toBe(0);
  }, 30_000);

  it.each<[string, unknown, string]>([
    ["an empty pin", { ...GOOD, xlm: "" }, "FAIL  escrow v3 xlm pin"],
    ["a false pin", { ...GOOD, usdc: false }, "FAIL  escrow v3 usdc pin"],
    [
      "a pin in the wrong case",
      { ...GOOD, xlm: id("TX").toLowerCase() },
      "FAIL  escrow v3 xlm pin",
    ],
    ["a list of pins", [id("TX"), id("TU")], "must be null or"],
    ["an empty network", "", "must be null or"],
  ])("fails %s on testnet", (_name, testnet, says) => {
    const { status, out } = check({ public: null, testnet });
    expect(status, out).toBe(1);
    expect(out).toContain(says);
  }, 30_000);

  // Escrow v3 is testnet only: the testnet ids must not pass as mainnet's.
  it("fails testnet's pins copied to a network v3 has not reached", () => {
    const { status, out } = check({ public: GOOD, testnet: GOOD });
    expect(status, out).toBe(1);
    expect(out).toContain('no "payment_escrow_v3_xlm" in addresses.mainnet.json');
  }, 30_000);
});
