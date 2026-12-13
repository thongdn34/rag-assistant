import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { RequireAuth } from "@/components/app-shell/require-auth";
import { SsoLogin } from "@/components/auth/sso-login";
import { apiFetch } from "@/lib/api/client";
import { contentSecurityPolicy } from "@/lib/csp";
import { streamRunEvents } from "@/lib/sse/stream";

import { useDemoConfig } from "./demo-config";
import { AuthProvider, useAuth } from "./session";
import { sessionStore, SESSION_KEY } from "./store";

vi.mock("@/lib/env", () => ({ API_URL: "https://portal.test/api", SSO: true }));

const router = { replace: vi.fn() };
let search = new URLSearchParams();
vi.mock("next/navigation", () => ({ useRouter: () => router, useSearchParams: () => search }));
vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));

const USER = {
  id: "u",
  username: "an.nguyen@mhc.example",
  full_name: "Nguyễn Văn An",
  role: "engineer",
  department_code: "construction",
  project_codes: ["MHC-A"],
  acl_groups: ["all-staff", "project-MHC-A"],
};

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const calls: { url: string; init: RequestInit }[] = [];
let answer: (url: string) => Response;
const assign = vi.fn();

beforeEach(() => {
  calls.length = 0;
  answer = (url) => (url.endsWith("/me") ? json(USER) : json({}, 404));
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init: RequestInit = {}) => {
    calls.push({ url: String(input), init });
    return answer(String(input));
  });
  vi.stubGlobal("location", { ...window.location, assign });
  window.localStorage.clear();
  sessionStore.set(null);
  search = new URLSearchParams();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

function Who() {
  const { ready, session, logout } = useAuth();
  useDemoConfig();
  if (!ready) return <p>loading</p>;
  return (
    <>
      <p>{session ? session.user.username : "nobody"}</p>
      <button onClick={() => void logout()}>out</button>
    </>
  );
}

function renderWithAuth(children: ReactNode, client: QueryClient = new QueryClient()) {
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>{children}</AuthProvider>
    </QueryClientProvider>,
  );
}

const stored = () => ({ length: window.localStorage.length, session: window.localStorage.getItem(SESSION_KEY) });

describe("SSO sign-on", () => {
  test("asks the server who is signed in and keeps nothing in the browser", async () => {
    renderWithAuth(<Who />);
    expect(screen.getByText("loading")).toBeInTheDocument();
    expect(await screen.findByText(USER.username)).toBeInTheDocument();
    expect(sessionStore.get()).toEqual({ user: USER });
    expect(stored()).toEqual({ length: 0, session: null });
    // No demo endpoint is asked for, and no token travels.
    expect(calls.map((call) => call.url)).toEqual(["https://portal.test/api/me"]);
    expect(calls[0].init.credentials).toBe("include");
    expect(calls[0].init.headers).not.toHaveProperty("Authorization");
  });

  test("ignores a session left in localStorage", async () => {
    window.localStorage.setItem(SESSION_KEY, JSON.stringify({ token: "old", user: USER }));
    answer = () => json({ detail: "Chưa đăng nhập." }, 401);
    renderWithAuth(<Who />);
    expect(await screen.findByText("nobody")).toBeInTheDocument();
  });

  test("a 401 ends the session", async () => {
    renderWithAuth(<Who />);
    await screen.findByText(USER.username);
    answer = () => json({ detail: "Phiên đã hết hạn." }, 401);
    await expect(apiFetch("/conversations")).rejects.toThrow("Phiên đã hết hạn.");
    expect(await screen.findByText("nobody")).toBeInTheDocument();
  });

  test("logout ends the server session, then leaves for the provider", async () => {
    answer = (url) =>
      url.endsWith("/me") ? json(USER) : json({ logout_url: "https://idp.example/logout?client_id=x" });
    renderWithAuth(<Who />);
    fireEvent.click(await screen.findByText("out"));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://idp.example/logout?client_id=x"));
    expect(calls.at(-1)).toMatchObject({ url: "https://portal.test/api/auth/logout" });
    expect(calls.at(-1)?.init).toMatchObject({ method: "POST", credentials: "include" });
    expect(sessionStore.get()).toBeNull();
  });

  test("a logout that fails does not claim to have signed out", async () => {
    answer = (url) => (url.endsWith("/me") ? json(USER) : json({}, 503));
    renderWithAuth(<Who />);
    fireEvent.click(await screen.findByText("out"));
    await waitFor(() => expect(calls.at(-1)?.url).toBe("https://portal.test/api/auth/logout"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(sessionStore.get()).toEqual({ user: USER });
    expect(assign).not.toHaveBeenCalled();
  });

  test("the run stream sends the cookie and no token", async () => {
    answer = () => new Response("id: 1\nevent: run.completed\ndata: {}\n\n", { status: 200 });
    await streamRunEvents({ runId: "r", signal: new AbortController().signal, onEvent: () => {} });
    expect(calls[0].init.credentials).toBe("include");
    expect(calls[0].init.headers).not.toHaveProperty("Authorization");
  });
});

describe("SSO with several tabs", () => {
  const OTHER = { ...USER, id: "v", username: "lan.tran@mhc.example", role: "hr" };
  const open: BroadcastChannel[] = [];

  /** Stands in for another tab of the portal. */
  function otherTab() {
    const channel = new BroadcastChannel("mhc.auth");
    const heard: unknown[] = [];
    channel.onmessage = (event) => heard.push(event.data);
    open.push(channel);
    return { channel, heard };
  }

  afterEach(() => {
    for (const channel of open.splice(0)) channel.close();
  });

  async function signedInWithData() {
    const client = new QueryClient();
    renderWithAuth(<Who />, client);
    await screen.findByText(USER.username);
    client.setQueryData(["conversations"], ["An's chat"]);
    return client;
  }

  test("a logout in another tab signs this one out and drops its data", async () => {
    const tab = otherTab();
    const client = await signedInWithData();
    answer = () => json({ detail: "Chưa đăng nhập." }, 401);
    tab.channel.postMessage("signed-out");
    expect(await screen.findByText("nobody")).toBeInTheDocument();
    expect(client.getQueryData(["conversations"])).toBeUndefined();
    expect(sessionStore.get()).toBeNull();
  });

  test("a sign-in as someone else in another tab replaces the user and the data", async () => {
    const tab = otherTab();
    const client = await signedInWithData();
    answer = () => json(OTHER);
    tab.channel.postMessage("signed-in");
    expect(await screen.findByText(OTHER.username)).toBeInTheDocument();
    expect(client.getQueryData(["conversations"])).toBeUndefined();
  });

  test("coming back to the tab asks again who is signed in", async () => {
    const client = await signedInWithData();
    fireEvent.focus(window);
    await waitFor(() => expect(calls).toHaveLength(2));
    await act(async () => {});
    expect(client.getQueryData(["conversations"])).toEqual(["An's chat"]); // the same person: nothing is dropped
    answer = () => json(OTHER);
    fireEvent.focus(window);
    expect(await screen.findByText(OTHER.username)).toBeInTheDocument();
    expect(client.getQueryData(["conversations"])).toBeUndefined();
  });

  test("a check that gets no answer changes nothing", async () => {
    const client = await signedInWithData();
    answer = () => json({}, 503);
    fireEvent.focus(window);
    await waitFor(() => expect(calls).toHaveLength(2));
    await act(async () => {});
    expect(sessionStore.get()).toEqual({ user: USER });
    expect(client.getQueryData(["conversations"])).toEqual(["An's chat"]);
  });

  test("tells the other tabs about a sign-in and a logout, naming nobody", async () => {
    const tab = otherTab();
    answer = (url) => (url.endsWith("/me") ? json(USER) : json({ logout_url: "https://idp.example/logout" }));
    renderWithAuth(<Who />);
    await waitFor(() => expect(tab.heard).toEqual(["signed-in"]));
    fireEvent.click(await screen.findByText("out"));
    await waitFor(() => expect(tab.heard).toEqual(["signed-in", "signed-out"]));
    expect(stored()).toEqual({ length: 0, session: null });
  });

  test("what a page remembers does not carry over to another user", async () => {
    function Draft() {
      const [text, setText] = useState("");
      return <input aria-label="draft" value={text} onChange={(event) => setText(event.target.value)} />;
    }
    renderWithAuth(
      <RequireAuth>
        <Draft />
      </RequireAuth>,
    );
    fireEvent.change(await screen.findByLabelText("draft"), { target: { value: "An's unsent question" } });
    answer = () => json(OTHER);
    fireEvent.focus(window);
    await waitFor(() => expect(screen.getByLabelText("draft")).toHaveValue(""));
  });
});

describe("SSO login page", () => {
  beforeEach(() => {
    answer = () => json({ detail: "Chưa đăng nhập." }, 401);
  });

  test("has one button that sends the page to the api, never by itself", async () => {
    renderWithAuth(<SsoLogin />);
    const button = await screen.findByRole("button", { name: "Đăng nhập bằng tài khoản công ty" });
    expect(assign).not.toHaveBeenCalled();
    expect(button.closest("form")).toBeNull();
    fireEvent.click(button);
    expect(assign).toHaveBeenCalledWith("https://portal.test/api/auth/oidc/login");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test.each(["failed", "no_role", "disabled", "unavailable", "busy"])("explains ?error=%s in Vietnamese", async (code) => {
    search = new URLSearchParams({ error: code });
    renderWithAuth(<SsoLogin />);
    expect(screen.getByRole("alert").textContent).toMatch(/[ăâđêôơưạảấầậắằặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹáàãéèíìóòõúùý]/);
  });

  test("repeats nothing else from the address", async () => {
    search = new URLSearchParams({ error: "<b>Tài khoản bị khoá, gọi 0900</b>" });
    renderWithAuth(<SsoLogin />);
    await screen.findByRole("button");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(document.body.textContent).not.toContain("0900");
  });

  test("goes to the chat when already signed in", async () => {
    answer = () => json(USER);
    renderWithAuth(<SsoLogin />);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/chat"));
  });
});

test("the CSP names no identity provider: the browser only navigates there", () => {
  const csp = contentSecurityPolicy({ nonce: "n", apiUrl: "https://portal.test/api", dev: false });
  expect(csp).toContain("connect-src 'self' https://portal.test;");
  expect(csp).not.toContain("login.microsoftonline.com");
});
