import { useEffect, useRef, useState } from "react";
import { AlertCircle, ExternalLink, KeyRound, Loader2, X } from "lucide-react";
import type { ApiError } from "@/api/client";
import { mcpApi, type McpErrorBody, type McpOAuthClient, type McpServer } from "@/api/mcp";

const POLL_MS = 1500;
// The backend lets an unfinished attempt lapse after 10 minutes.
const GIVE_UP_MS = 10 * 60 * 1000;

type Phase = "idle" | "starting" | "waiting";

/** Sign in to (or out of) a remote MCP server that uses OAuth.
 *
 * Sign in opens the provider's page in a new tab; the provider sends the
 * browser back to Hive, and this polls until the backend reports how it went.
 * A server that can't register Hive on its own asks for the user's own OAuth
 * app (client ID and secret) instead. */
export default function McpSignIn({
  server,
  disabled,
  onChange,
}: {
  server: McpServer;
  disabled?: boolean;
  onChange: () => void;
}) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [error, setError] = useState<string | null>(null);
  // Set when the browser blocked the new tab: the user opens it themselves.
  const [blockedUrl, setBlockedUrl] = useState<string | null>(null);
  const [needsClient, setNeedsClient] = useState<{ redirectUri: string } | null>(null);
  const timer = useRef<number | null>(null);

  const stopPolling = () => {
    if (timer.current !== null) window.clearInterval(timer.current);
    timer.current = null;
  };
  useEffect(() => stopPolling, []);

  const pollUntilDone = () => {
    const startedAt = Date.now();
    stopPolling();
    timer.current = window.setInterval(async () => {
      try {
        const status = await mcpApi.oauthStatus(server.name);
        if (status.status === "pending" && Date.now() - startedAt < GIVE_UP_MS) return;
        stopPolling();
        setPhase("idle");
        setBlockedUrl(null);
        if (status.status === "failed") setError(status.error || "Sign-in failed");
        else if (status.status === "pending") setError("Sign-in wasn't finished in time");
        onChange();
      } catch {
        /* a blip; keep waiting */
      }
    }, POLL_MS);
  };

  const start = async (client: McpOAuthClient = {}) => {
    setPhase("starting");
    setError(null);
    setBlockedUrl(null);
    try {
      const started = await mcpApi.startOAuth(server.name, client);
      setNeedsClient(null);
      if (!started.authorization_url) {
        setPhase("idle");
        onChange();
        return;
      }
      // Opened after an await, so some browsers block it; offer a link then.
      if (!window.open(started.authorization_url, "_blank")) setBlockedUrl(started.authorization_url);
      setPhase("waiting");
      pollUntilDone();
    } catch (e: unknown) {
      setPhase("idle");
      const body = (e as ApiError).body as McpErrorBody | undefined;
      if (body?.code === "MCP_OAUTH_CLIENT_REQUIRED" && body.redirect_uri) {
        setNeedsClient({ redirectUri: body.redirect_uri });
        return;
      }
      setError(body?.error || (e as Error)?.message || "Sign-in could not start");
    }
  };

  const cancel = () => {
    stopPolling();
    setPhase("idle");
    setBlockedUrl(null);
  };

  const signOut = async () => {
    try {
      await mcpApi.signOut(server.name);
    } catch (e: unknown) {
      setError((e as Error)?.message || "Sign-out failed");
    }
    onChange();
  };

  const signedIn = server.oauth === "signed_in";

  return (
    <>
      {phase === "waiting" ? (
        <span className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          <Loader2 className="w-3 h-3 animate-spin" />
          {blockedUrl ? (
            <a
              href={blockedUrl}
              target="_blank"
              rel="noreferrer"
              className="flex items-center gap-1 text-primary hover:underline"
            >
              Open the sign-in page <ExternalLink className="w-3 h-3" />
            </a>
          ) : (
            "Finish signing in in the new tab…"
          )}
          <button onClick={cancel} className="p-0.5 hover:text-foreground" title="Stop waiting">
            <X className="w-3 h-3" />
          </button>
        </span>
      ) : signedIn ? (
        <button
          onClick={signOut}
          disabled={disabled}
          className="px-2.5 py-1 rounded-md text-[11px] font-medium text-muted-foreground border border-border/60 hover:text-foreground hover:bg-muted/30 disabled:opacity-50"
          title="Forget Hive's token for this server"
        >
          Sign out
        </button>
      ) : (
        <button
          onClick={() => start()}
          disabled={disabled || phase === "starting"}
          className="flex items-center gap-1 px-2.5 py-1 rounded-md text-[11px] font-semibold bg-amber-500/15 text-amber-500 border border-amber-500/40 hover:bg-amber-500/25 disabled:opacity-50"
          title={error || "Sign in with the server's provider"}
        >
          {phase === "starting" ? (
            <Loader2 className="w-3 h-3 animate-spin" />
          ) : error ? (
            <AlertCircle className="w-3 h-3" />
          ) : (
            <KeyRound className="w-3 h-3" />
          )}
          {error ? "Retry sign-in" : "Sign in"}
        </button>
      )}
      {needsClient && (
        <OAuthClientDialog
          server={server.name}
          redirectUri={needsClient.redirectUri}
          busy={phase === "starting"}
          onCancel={() => setNeedsClient(null)}
          onSubmit={start}
        />
      )}
    </>
  );
}

function OAuthClientDialog({
  server,
  redirectUri,
  busy,
  onCancel,
  onSubmit,
}: {
  server: string;
  redirectUri: string;
  busy: boolean;
  onCancel: () => void;
  onSubmit: (client: McpOAuthClient) => void;
}) {
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [scope, setScope] = useState("");
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center">
      <div className="absolute inset-0 bg-black/50" onClick={() => !busy && onCancel()} />
      <div className="relative bg-card border border-border/60 rounded-xl shadow-2xl w-full max-w-lg p-5 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-foreground">Sign in to {server}</h3>
          <button onClick={onCancel} className="p-1 rounded text-muted-foreground hover:text-foreground">
            <X className="w-4 h-4" />
          </button>
        </div>
        <p className="text-xs text-muted-foreground">
          This server can't register Hive for sign-in on its own. Create an OAuth app with its
          provider, add this redirect URL to the app, then enter the app's credentials.
        </p>
        <code className="block text-[11px] font-mono bg-muted/40 border border-border/50 rounded-md px-2 py-1.5 break-all select-all text-foreground">
          {redirectUri}
        </code>
        <Field label="Client ID *">
          <input value={clientId} onChange={(e) => setClientId(e.target.value)} className={inputCls} autoFocus />
        </Field>
        <Field label="Client secret">
          <input
            type="password"
            value={clientSecret}
            onChange={(e) => setClientSecret(e.target.value)}
            className={inputCls}
          />
        </Field>
        <Field label="Scopes (space-separated, optional)">
          <input
            value={scope}
            onChange={(e) => setScope(e.target.value)}
            placeholder="Leave empty for what the server asks for"
            className={inputCls}
          />
        </Field>
        <div className="flex justify-end gap-2 pt-1">
          <button
            onClick={onCancel}
            disabled={busy}
            className="px-3 py-1.5 rounded-md text-xs font-medium text-muted-foreground hover:text-foreground hover:bg-muted/30"
          >
            Cancel
          </button>
          <button
            onClick={() =>
              onSubmit({
                client_id: clientId.trim(),
                client_secret: clientSecret.trim() || undefined,
                scope: scope.trim() || undefined,
              })
            }
            disabled={!clientId.trim() || busy}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-primary text-primary-foreground text-xs font-semibold hover:bg-primary/90 disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {busy ? <Loader2 className="w-3 h-3 animate-spin" /> : <KeyRound className="w-3 h-3" />}
            Sign in
          </button>
        </div>
      </div>
    </div>
  );
}

const inputCls =
  "w-full bg-muted/30 border border-border/50 rounded-lg px-3 py-2 text-sm text-foreground focus:outline-none focus:ring-1 focus:ring-primary/40";

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  // The label wraps its input, so it names it for screen readers too.
  return (
    <label className="block">
      <span className="text-[11px] font-semibold text-muted-foreground uppercase tracking-wider mb-1.5 block">
        {label}
      </span>
      {children}
    </label>
  );
}
