/** Content-Security-Policy for the portal. Scripts need the per-request nonce set by `src/proxy.ts`. */
export function contentSecurityPolicy({
  nonce,
  apiUrl,
  dev,
}: {
  nonce: string;
  apiUrl: string;
  dev: boolean;
}): string {
  const api = new URL(apiUrl);
  const directives = [
    "default-src 'self'",
    // React uses eval only in development.
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    // Toasts and popovers inject styles at runtime.
    "style-src 'self' 'unsafe-inline'",
    // Page images are fetched with the bearer token and shown as blob: URLs.
    "img-src 'self' blob: data:",
    "font-src 'self'",
    // The dev server's hot reload uses a websocket.
    `connect-src 'self' ${api.origin}${dev ? " ws:" : ""}`,
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    // Only when the API is HTTPS too; it would break a plain-HTTP local API.
    ...(api.protocol === "https:" ? ["upgrade-insecure-requests"] : []),
  ];
  return directives.join("; ");
}
