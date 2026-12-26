import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { pinnedEscrowV3Id } from "@/lib/escrow-v3-address";

describe("harness", () => {
  it("resolves the frontend's modules and packages", () => {
    expect(typeof pinnedEscrowV3Id).toBe("function");
    expect(renderToStaticMarkup(<p>ok</p>)).toBe("<p>ok</p>");
  });
});
