import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { McpServer } from "@/api/mcp";

const api = vi.hoisted(() => ({
  startOAuth: vi.fn(),
  oauthStatus: vi.fn(),
  signOut: vi.fn(),
}));
vi.mock("@/api/mcp", () => ({ mcpApi: api }));

import McpSignIn from "./McpSignIn";

const server = (oauth: McpServer["oauth"]): McpServer => ({
  name: "linear",
  source: "local",
  transport: "http",
  description: "",
  enabled: true,
  last_health_status: "unhealthy",
  last_error: null,
  last_health_check_at: null,
  tool_count: null,
  oauth,
});

const apiError = (body: Record<string, unknown>) => Object.assign(new Error(String(body.error)), { body });

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  Object.values(api).forEach((fn) => fn.mockReset());
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("McpSignIn", () => {
  it("opens the provider's page and reports back once the sign-in lands", async () => {
    api.startOAuth.mockResolvedValue({ authorization_url: "https://idp.example/authorize?x=1", redirect_uri: "r", status: "pending" });
    api.oauthStatus
      .mockResolvedValueOnce({ status: "pending", error: null, tool_count: null })
      .mockResolvedValueOnce({ status: "signed_in", error: null, tool_count: 3 });
    const open = vi.spyOn(window, "open").mockReturnValue({} as Window);
    const onChange = vi.fn();
    render(<McpSignIn server={server("sign_in_required")} onChange={onChange} />);

    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
    await waitFor(() => expect(open).toHaveBeenCalledWith("https://idp.example/authorize?x=1", "_blank"));
    expect(screen.getByText(/finish signing in/i)).toBeTruthy();

    await act(() => vi.advanceTimersByTimeAsync(3200));
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/finish signing in/i)).toBeNull();
  });

  it("offers a link when the browser blocks the new tab", async () => {
    api.startOAuth.mockResolvedValue({ authorization_url: "https://idp.example/authorize", redirect_uri: "r", status: "pending" });
    api.oauthStatus.mockResolvedValue({ status: "pending", error: null, tool_count: null });
    vi.spyOn(window, "open").mockReturnValue(null);
    render(<McpSignIn server={server("sign_in_required")} onChange={() => {}} />);

    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
    const link = await screen.findByRole("link", { name: /open the sign-in page/i });
    expect(link.getAttribute("href")).toBe("https://idp.example/authorize");
  });

  it("asks for the user's own OAuth app when the server can't register Hive", async () => {
    api.startOAuth
      .mockRejectedValueOnce(
        apiError({ error: "can't register", code: "MCP_OAUTH_CLIENT_REQUIRED", redirect_uri: "http://localhost:8787/api/mcp/oauth/callback" }),
      )
      .mockResolvedValueOnce({ authorization_url: "https://slack.example/authorize", redirect_uri: "r", status: "pending" });
    api.oauthStatus.mockResolvedValue({ status: "pending", error: null, tool_count: null });
    vi.spyOn(window, "open").mockReturnValue({} as Window);
    render(<McpSignIn server={server("sign_in_required")} onChange={() => {}} />);

    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
    expect(await screen.findByText("http://localhost:8787/api/mcp/oauth/callback")).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/client id/i), { target: { value: " app-123 " } });
    fireEvent.change(screen.getByLabelText(/client secret/i), { target: { value: "s3cret" } });
    fireEvent.click(screen.getAllByRole("button", { name: /^sign in$/i }).at(-1)!);

    await waitFor(() =>
      expect(api.startOAuth).toHaveBeenLastCalledWith("linear", { client_id: "app-123", client_secret: "s3cret", scope: undefined }),
    );
  });

  it("shows why a sign-in failed and lets the user try again", async () => {
    api.startOAuth.mockRejectedValue(apiError({ error: "Sign-in could not start: discovery failed" }));
    render(<McpSignIn server={server("sign_in_required")} onChange={() => {}} />);

    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
    const retry = await screen.findByRole("button", { name: /retry sign-in/i });
    expect(retry.getAttribute("title")).toMatch(/discovery failed/);
  });

  it("signs out a signed-in server", async () => {
    api.signOut.mockResolvedValue({ name: "linear", signed_in: false });
    const onChange = vi.fn();
    render(<McpSignIn server={server("signed_in")} onChange={onChange} />);

    fireEvent.click(screen.getByRole("button", { name: /sign out/i }));
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(api.signOut).toHaveBeenCalledWith("linear");
  });
});
