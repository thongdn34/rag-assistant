/** Public runtime config. `NEXT_PUBLIC_API_URL` is the only public env var (inlined at build time). */
export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
