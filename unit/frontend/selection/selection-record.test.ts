/**
 * lib/selection.ts at its boundaries: the values either side of each rule,
 * and records no backend should send but the module promises to survive.
 */

import { describe, expect, it } from "vitest";
import {
  NEW_AGENT_DISPATCHES,
  readStepSelection,
  reasonCounts,
} from "@/lib/selection";

type Wire = Record<string, unknown>;

const metrics = (over: Wire = {}): Wire => ({
  delivered: 38,
  counted_failures: 2,
  delivered_bps: 9500,
  p90_ms: 3100,
  settled_jobs: 31,
  dispute_ub_bps: 420,
  verdict: "fresh",
  ...over,
});

const candidate = (over: Wire = {}): Wire => ({
  agent_id: "weather_bot",
  agent_name: "Weather Bot",
  admission: "admitted",
  executor: "external",
  score: 7240,
  metrics: metrics(),
  eligible: true,
  exclusion: null,
  exploration: false,
  shortlisted: true,
  chosen: false,
  ...over,
});

const record = (over: Wire = {}): Wire => ({
  role: "copy",
  reason: "strongest record",
  path: "planner",
  exploration: false,
  candidates: [candidate({ chosen: true })],
  excluded_more: 0,
  ...over,
});

const read = (...candidates: unknown[]) =>
  readStepSelection(record({ candidates }));
const row = (over: Wire) => read(candidate(over))?.rows[0];
const left = (agent_id: string, exclusion: unknown) =>
  candidate({ agent_id, exclusion, shortlisted: false, eligible: false });

describe("the score a buyer reads", () => {
  // OD-C14: "new" below the evidence threshold, a number at it.
  it.each([
    [NEW_AGENT_DISPATCHES - 1, 0, "new"],
    [0, NEW_AGENT_DISPATCHES - 1, "new"],
    [NEW_AGENT_DISPATCHES, 0, "72"],
    [0, NEW_AGENT_DISPATCHES, "72"],
  ])(
    "a canary with %i delivered and %i failed reads %s",
    (delivered, counted_failures, score) => {
      const m = metrics({ delivered, counted_failures });
      expect(row({ admission: "canary", metrics: m })?.score).toBe(score);
    },
  );

  it("does not count dispatches that were not the agent's to answer for", () => {
    const m = metrics({ dispatches: 50, delivered: 1, counted_failures: 1 });
    expect(row({ admission: "canary", metrics: m })?.score).toBe("new");
  });

  it("holds only canaries to the threshold", () => {
    const m = metrics({ delivered: 1, counted_failures: 0 });
    expect(row({ admission: "admitted", metrics: m })?.score).toBe("72");
    expect(row({ admission: "built_in", metrics: m })?.score).toBe("72");
  });

  it("calls a canary with no readable record new, not proven", () => {
    expect(row({ admission: "canary", metrics: undefined })?.score).toBe("new");
    const m = metrics({ delivered: "38", counted_failures: null });
    expect(row({ admission: "canary", metrics: m })?.score).toBe("new");
  });

  it("prints a zero score as zero: only a missing one is new", () => {
    expect(row({ score: 0 })?.score).toBe("0");
    expect(row({ score: 10_000 })?.score).toBe("100");
  });

  it.each([[Number.NaN], [Number.POSITIVE_INFINITY], ["7240"], [undefined]])(
    "never prints the unusable score %s",
    (score) => {
      expect(row({ score })?.score).toBe("new");
    },
  );
});

describe("the measured figures", () => {
  it("prints a measured zero as a figure, never as missing", () => {
    const m = metrics({
      delivered_bps: 0,
      p90_ms: 0,
      settled_jobs: 0,
      dispute_ub_bps: 0,
    });
    expect(row({ metrics: m })).toMatchObject({
      delivered: "0%",
      p90: "0.0s",
      jobs: "0",
      disputes: "≤0%",
    });
  });

  // Rounding down would print a bound the measured rate can exceed.
  it.each([
    [100, "≤1%"],
    [101, "≤2%"],
    [9_999, "≤100%"],
  ])("bounds a dispute rate of %i bps by %s", (dispute_ub_bps, shown) => {
    expect(row({ metrics: metrics({ dispute_ub_bps }) })?.disputes).toBe(shown);
  });
});

describe("who made the shortlist", () => {
  it.each([["true"], [1], [null]])(
    "falls back to the record's own fields when shortlisted is %s",
    (shortlisted) => {
      const view = read(
        candidate({ chosen: true }),
        candidate({ agent_id: "in", shortlisted }),
        candidate({ agent_id: "cut", shortlisted, exclusion: "owner_cap" }),
        candidate({ agent_id: "out", shortlisted, eligible: "yes" }),
      );
      expect(view?.rows.map((r) => r.agentId)).toEqual(["weather_bot", "in"]);
      expect(view?.excludedTotal).toBe(2);
    },
  );

  it("marks a row chosen only on a literal true", () => {
    expect(row({ chosen: "true" })?.chosen).toBe(false);
    expect(row({ chosen: 1 })?.chosen).toBe(false);
  });
});

describe("the agents left off", () => {
  it("orders reasons that tie by their words, whatever order they came in", () => {
    const codes = ["unreachable", "canary_cap", "below_floor"];
    const labels = (list: string[]) =>
      read(candidate({ chosen: true }), ...list.map((c) => left(c, c)))
        ?.excludedBy.map((g) => g.label);
    expect(labels(codes)).toEqual([
      "below the reputation floor",
      "canary slots used up",
      "endpoint unreachable",
    ]);
    expect(labels([...codes].reverse())).toEqual(labels(codes));
  });

  it("counts every unworded, blank or missing code under one neutral reason", () => {
    const view = read(
      candidate({ chosen: true }),
      left("a", "solar_flare"),
      left("b", "  "),
      left("c", null),
      left("d", 7),
    );
    expect(view?.excludedBy).toEqual([{ label: "not shortlisted", count: 4 }]);
  });

  it.each([[-3], [2.5], [Number.NaN], ["4"], [null]])(
    "takes an unitemised count of %s as none",
    (excluded_more) => {
      const view = readStepSelection(record({ excluded_more }));
      expect(view).toMatchObject({ unitemised: 0, excludedTotal: 0 });
    },
  );
});

/**
 * "Hands the components only values that are safe to render — strings and
 * finite numbers — or null". Every field takes every kind of wrong value.
 */
describe("a malformed record", () => {
  const JUNK: unknown[] = [
    undefined,
    null,
    "",
    "constructor",
    "__proto__",
    -1,
    1.5,
    Number.NaN,
    true,
    [],
    {},
    [{}],
  ];

  function expectRenderable(raw: unknown, what: string) {
    const view = readStepSelection(raw);
    if (view === null) return;
    const strings = [view.role, view.reason, view.lead];
    for (const { chosen, runBy, scoreNote, ...cells } of view.rows) {
      expect(typeof chosen, what).toBe("boolean");
      expect([null, "platform", "operator"], what).toContain(runBy);
      strings.push(...Object.values(cells), scoreNote ?? "none");
    }
    strings.push(...view.excludedBy.map((g) => g.label));
    for (const s of strings) {
      expect(typeof s, what).toBe("string");
      expect(s, what).not.toMatch(/NaN|Infinity|undefined|\[object/);
    }
    const listed = view.excludedBy.reduce((n, g) => n + g.count, 0);
    expect(listed + view.unitemised, what).toBe(view.excludedTotal);
  }

  const fields: [string, string[], (field: string, value: unknown) => Wire][] =
    [
      ["step", Object.keys(record()), (f, v) => record({ [f]: v })],
      [
        "candidate",
        Object.keys(candidate()),
        (f, v) => record({ candidates: [candidate({ [f]: v })] }),
      ],
      [
        "metrics",
        Object.keys(metrics()),
        (f, v) =>
          record({ candidates: [candidate({ metrics: metrics({ [f]: v }) })] }),
      ],
    ];

  it.each(fields)("never yields an unprintable %s field", (_n, names, make) => {
    for (const name of names) {
      for (const junk of JUNK) {
        expectRenderable(make(name, junk), `${name} = ${JSON.stringify(junk)}`);
      }
    }
  });
});

describe("reasonCounts", () => {
  it("orders tied codes by code and drops what is not a count", () => {
    const wire = JSON.parse(
      '{"fit": 2, "exploration": 2, "outscored": "9", "constructor": 1, "x": null}',
    );
    expect(
      reasonCounts(wire, () => null).map((r) => [r.code, r.count]),
    ).toEqual([
      ["exploration", 2],
      ["fit", 2],
      ["constructor", 1],
    ]);
  });
});
