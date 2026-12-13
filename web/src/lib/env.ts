/** Public runtime config. `NEXT_PUBLIC_*` values are inlined at build time. */
export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/**
 * Sign-on with the company account (SPEC §7, `AUTH_MODE=oidc`) instead of the demo accounts. Unset means demo, for
 * local development and tests; the image's build argument defaults to `oidc`.
 */
export const SSO = (process.env.NEXT_PUBLIC_AUTH_MODE || "demo") !== "demo";
