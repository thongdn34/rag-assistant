import { describe, expect, test } from "vitest";

import { contentSecurityPolicy } from "./csp";

describe("contentSecurityPolicy", () => {
  test("allows scripts only with the nonce, and the API origin", () => {
    const csp = contentSecurityPolicy({ nonce: "abc", apiUrl: "https://demo.example/api", dev: false });
    expect(csp).toContain("script-src 'self' 'nonce-abc' 'strict-dynamic';");
    expect(csp).toContain("connect-src 'self' https://demo.example;");
    expect(csp).toContain("upgrade-insecure-requests");
    expect(csp).not.toContain("unsafe-eval");
  });

  test("does not upgrade requests to a plain-HTTP local API", () => {
    const csp = contentSecurityPolicy({ nonce: "abc", apiUrl: "http://localhost:8000", dev: true });
    expect(csp).toContain("connect-src 'self' http://localhost:8000 ws:");
    expect(csp).not.toContain("upgrade-insecure-requests");
  });
});
