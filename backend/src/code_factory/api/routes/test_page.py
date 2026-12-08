"""Development-only integration test page.

Served from the backend origin so the OAuth callback and the session cookie
share an origin. Disabled in production (see ``main.py``).
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(tags=["test-page"])

TEST_PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Code Factory — Integration Test Page</title>
<style>
  :root {
    color-scheme: light;
    --bg: #f6f7f9;
    --card: #ffffff;
    --ink: #17202a;
    --muted: #5d6d7e;
    --line: #d5dbe2;
    --accent: #1f6feb;
    --ok-bg: #e7f6ec;
    --ok-ink: #0f6b3a;
    --warn-bg: #fff4d6;
    --warn-ink: #7a5b00;
    --err-bg: #fdecec;
    --err-ink: #a12622;
    --code: #eef1f5;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      color-scheme: dark;
      --bg: #11161d;
      --card: #1a212a;
      --ink: #e7edf3;
      --muted: #9aa8b6;
      --line: #303b47;
      --accent: #58a6ff;
      --ok-bg: #12351f;
      --ok-ink: #7ee2a8;
      --warn-bg: #3a2f0d;
      --warn-ink: #f2cf6b;
      --err-bg: #3d1b1b;
      --err-ink: #ff9b9b;
      --code: #232c36;
    }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 24px 16px 48px;
    font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
    background: var(--bg); color: var(--ink);
  }
  main { max-width: 980px; margin: 0 auto; }
  header { margin-bottom: 18px; }
  h1 { font-size: 1.6rem; margin: 0 0 6px; }
  h2 { font-size: 1.05rem; margin: 0 0 10px; }
  p { margin: 6px 0; color: var(--muted); }
  code { background: var(--code); padding: 1px 5px; border-radius: 4px; }
  .banner {
    border: 1px solid var(--line); background: var(--card);
    padding: 10px 12px; border-radius: 10px; margin: 12px 0;
  }
  .banner.warn { background: var(--warn-bg); color: var(--warn-ink); border-color: transparent; }
  .grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; }
  .grid > section { min-width: 0; }
  @media (min-width: 800px) { .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  section {
    background: var(--card); border: 1px solid var(--line);
    border-radius: 12px; padding: 16px;
  }
  .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 8px 0; }
  button {
    font: inherit; border: 1px solid var(--line); background: var(--card);
    color: var(--ink); border-radius: 8px; padding: 7px 12px; cursor: pointer;
  }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  button:disabled { opacity: .45; cursor: not-allowed; }
  input {
    font: inherit; color: var(--ink); background: var(--card);
    border: 1px solid var(--line); border-radius: 8px; padding: 7px 10px;
    min-width: 180px;
  }
  .status {
    display: inline-block; padding: 2px 8px; border-radius: 999px;
    font-size: .85rem; font-weight: 600;
  }
  .status.ok { background: var(--ok-bg); color: var(--ok-ink); }
  .status.warn { background: var(--warn-bg); color: var(--warn-ink); }
  .status.error { background: var(--err-bg); color: var(--err-ink); }
  pre {
    background: var(--code); padding: 10px; border-radius: 8px;
    overflow: auto; max-height: 220px; font-size: .85rem; margin: 8px 0 0;
    white-space: pre-wrap; overflow-wrap: anywhere;
  }
  .hint { font-size: .9rem; }
  footer { margin-top: 24px; color: var(--muted); font-size: .85rem; }
</style>
</head>
<body>
<main>
  <header>
    <h1>Code Factory — Integration Test Page</h1>
    <p>Development-only page for exercising the Phase 2 identity and integration endpoints.
    It logs in automatically as the configured local user on load.</p>
    <div id="origin-warning" class="banner warn" hidden>
      For OAuth, open this page at <code>http://127.0.0.1:8000/test</code> (the default
      redirect origin), or change the Atlassian/GitHub redirect URIs to this origin.
      Cookies are not shared between <code>localhost</code> and <code>127.0.0.1</code>.
    </div>
  </header>

  <section style="margin-bottom:16px">
    <h2>1. Local session</h2>
    <p>Open-source identity is a configured local user. This is not SSO.</p>
    <p>Status: <span id="auth-status" class="status warn">checking…</span></p>
    <div class="row">
      <button id="login" class="primary">Local login</button>
      <button id="logout" disabled>Logout</button>
    </div>
    <pre id="auth-detail"></pre>
  </section>

  <div class="grid">
    <section>
      <h2>2. Atlassian / Jira</h2>
      <p>Remote MCP OAuth 2.1 with dynamic client registration.</p>
      <p>Status: <span id="atlassian-status" class="status warn">login required</span></p>
      <div class="row">
        <button id="atlassian-connect" class="primary" disabled>Connect Atlassian</button>
        <button id="atlassian-disconnect" disabled>Disconnect</button>
      </div>
      <div class="row">
        <input id="issue-key" value="PROJ-123" aria-label="Jira issue key">
        <button id="issue-read" disabled>Read issue</button>
      </div>
      <pre id="atlassian-detail"></pre>
      <p class="hint">Set <code>CODE_FACTORY_ATLASSIAN_SITE_URL</code> and confirm
      Rovo MCP is enabled for your site.</p>
    </section>

    <section>
      <h2>3. GitHub</h2>
      <p>OAuth App + backend-only self-hosted GitHub MCP metadata.</p>
      <p>Status: <span id="github-status" class="status warn">login required</span></p>
      <div class="row">
        <button id="github-connect" class="primary" disabled>Connect GitHub</button>
        <button id="github-disconnect" disabled>Disconnect</button>
      </div>
      <div class="row">
        <input id="repo" value="owner/repo" aria-label="GitHub repository as owner/repo">
        <button id="repo-read" disabled>Read repository</button>
      </div>
      <pre id="github-detail"></pre>
      <p class="hint">Set the OAuth client ID/secret and
      <code>CODE_FACTORY_GITHUB_MCP_URL</code>.</p>
    </section>
  </div>

  <section style="margin-top:16px">
    <h2>4. LLM readiness</h2>
    <p>Checks the configured OpenAI-compatible endpoint without sending a chat prompt.</p>
    <div class="row">
      <button id="llm-check" disabled>Check LLM</button>
    </div>
    <pre id="llm-detail"></pre>
  </section>

  <footer>
    No access token, refresh token, client secret, or API key is displayed by this page.
    OAuth callbacks return JSON in the popup; this page polls the status endpoint and closes
    the popup when the connection completes.
  </footer>
</main>
<script>
(() => {
  let csrf = null;
  let pollTimer = null;

  const $ = (id) => document.getElementById(id);

  function setStatus(id, text, kind) {
    const el = $(id);
    el.textContent = text;
    el.className = "status " + (kind || "warn");
  }

  function show(id, value) {
    $(id).textContent = value
      ? (typeof value === "string" ? value : JSON.stringify(value, null, 2))
      : "";
  }

  async function api(path, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (csrf && options.method && options.method !== "GET") {
      headers["X-CSRF-Token"] = csrf;
    }
    const response = await fetch(path, {
      credentials: "same-origin",
      ...options,
      headers,
    });
    const text = await response.text();
    let body = null;
    try { body = text ? JSON.parse(text) : null; } catch (_) { body = { raw: text }; }
    if (!response.ok) {
      const code = body?.error?.code || "http_error";
      const message = body?.error?.message || ("HTTP " + response.status);
      throw new Error(code + ": " + message);
    }
    return body;
  }

  async function refreshSession() {
    try {
      const body = await api("/api/auth/session");
      csrf = body.csrf_token;
      const label = "logged in as " + body.user.user_key + " (" + body.user.provider + ")";
      setStatus("auth-status", label, "ok");
      $("login").disabled = true;
      $("logout").disabled = false;
      $("atlassian-connect").disabled = false;
      $("github-connect").disabled = false;
      $("issue-read").disabled = false;
      $("repo-read").disabled = false;
      $("llm-check").disabled = false;
      show("auth-detail", body);
      await Promise.all([refreshAtlassian(), refreshGitHub()]);
      return true;
    } catch (error) {
      csrf = null;
      setStatus("auth-status", "not logged in", "warn");
      $("login").disabled = false;
      $("logout").disabled = true;
      $("atlassian-connect").disabled = true;
      $("github-connect").disabled = true;
      $("atlassian-disconnect").disabled = true;
      $("github-disconnect").disabled = true;
      $("issue-read").disabled = true;
      $("repo-read").disabled = true;
      $("llm-check").disabled = true;
      show("auth-detail", "");
      setStatus("atlassian-status", "login required", "warn");
      setStatus("github-status", "login required", "warn");
      return false;
    }
  }

  async function bootstrap() {
    const authenticated = await refreshSession();
    if (authenticated) return;
    try {
      const body = await api("/api/auth/local-login", { method: "POST" });
      csrf = body.csrf_token;
      await refreshSession();
    } catch (error) {
      show("auth-detail", "Automatic local login failed: " + error.message);
    }
  }

  async function refreshAtlassian() {
    try {
      const body = await api("/api/integrations/atlassian/status");
      const connected = body.status === "connected";
      setStatus("atlassian-status", body.status, connected ? "ok" : "warn");
      $("atlassian-connect").disabled = connected;
      $("atlassian-disconnect").disabled = !connected;
    } catch (error) {
      setStatus("atlassian-status", error.message, "error");
    }
  }

  async function refreshGitHub() {
    try {
      const body = await api("/api/integrations/github/status");
      const connected = body.status === "connected";
      setStatus("github-status", body.status, connected ? "ok" : "warn");
      $("github-connect").disabled = connected || body.status === "not_configured";
      $("github-disconnect").disabled = !connected;
    } catch (error) {
      setStatus("github-status", error.message, "error");
    }
  }

  async function statusFor(provider) {
    if (provider === "atlassian") {
      return (await api("/api/integrations/atlassian/status")).status;
    }
    return (await api("/api/integrations/github/status")).status;
  }

  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPolling(provider, popup) {
    stopPolling();
    const started = Date.now();
    pollTimer = setInterval(async () => {
      if (Date.now() - started > 5 * 60 * 1000) {
        stopPolling();
        if (popup && !popup.closed) popup.close();
        return;
      }
      try {
        const status = await statusFor(provider);
        if (status === "connected") {
          stopPolling();
          if (popup && !popup.closed) popup.close();
          if (provider === "atlassian") await refreshAtlassian();
          else await refreshGitHub();
        }
      } catch (_) {
        // Keep polling until the callback completes or the timeout expires.
      }
    }, 2000);
  }

  async function connect(provider) {
    const detailId = provider + "-detail";
    try {
      show(detailId, "Requesting authorization URL…");
      const body = await api("/api/integrations/" + provider + "/connect", { method: "POST" });
      const popup = window.open(
        body.authorization_url,
        provider + "-oauth",
        "width=760,height=880"
      );
      if (!popup) {
        show(detailId, "Popup blocked. Open this URL manually:\\n" + body.authorization_url);
        return;
      }
      show(detailId, "Authorization started in a popup. Complete the provider consent screen.");
      startPolling(provider, popup);
    } catch (error) {
      show(detailId, error.message);
      setStatus(provider + "-status", error.message, "error");
    }
  }

  async function disconnect(provider) {
    const detailId = provider + "-detail";
    try {
      const body = await api("/api/integrations/" + provider + "/disconnect", { method: "POST" });
      show(detailId, body);
      if (provider === "atlassian") await refreshAtlassian();
      else await refreshGitHub();
    } catch (error) {
      show(detailId, error.message);
    }
  }

  async function readIssue() {
    const key = $("issue-key").value.trim();
    if (!key) { show("atlassian-detail", "Enter an issue key."); return; }
    try {
      const body = await api("/api/integrations/atlassian/issues/" + encodeURIComponent(key));
      show("atlassian-detail", body);
    } catch (error) {
      show("atlassian-detail", error.message);
    }
  }

  async function readRepository() {
    const value = $("repo").value.trim();
    const parts = value.split("/");
    if (parts.length !== 2 || !parts[0] || !parts[1]) {
      show("github-detail", "Enter a repository as owner/repo.");
      return;
    }
    try {
      const body = await api(
        "/api/integrations/github/repositories/" +
        encodeURIComponent(parts[0]) + "/" + encodeURIComponent(parts[1])
      );
      show("github-detail", body);
    } catch (error) {
      show("github-detail", error.message);
    }
  }

  async function checkLlm() {
    try {
      const body = await api("/api/integrations/llm/readiness");
      show("llm-detail", body);
    } catch (error) {
      show("llm-detail", error.message);
    }
  }

  $("login").addEventListener("click", async () => {
    try {
      const body = await api("/api/auth/local-login", { method: "POST" });
      csrf = body.csrf_token;
      await refreshSession();
    } catch (error) {
      show("auth-detail", error.message);
    }
  });

  $("logout").addEventListener("click", async () => {
    try {
      await api("/api/auth/logout", { method: "POST" });
    } catch (error) {
      // Logout still clears the local cookie on the server response.
    }
    csrf = null;
    await refreshSession();
  });

  $("atlassian-connect").addEventListener("click", () => connect("atlassian"));
  $("atlassian-disconnect").addEventListener("click", () => disconnect("atlassian"));
  $("github-connect").addEventListener("click", () => connect("github"));
  $("github-disconnect").addEventListener("click", () => disconnect("github"));
  $("issue-read").addEventListener("click", readIssue);
  $("repo-read").addEventListener("click", readRepository);
  $("llm-check").addEventListener("click", checkLlm);

  if (window.location.origin !== "http://127.0.0.1:8000") {
    $("origin-warning").hidden = false;
  }

  bootstrap();
})();
</script>
</body>
</html>
"""


@router.get("/test", response_class=HTMLResponse, include_in_schema=False)
def integration_test_page() -> str:
    """Serve the development-only integration test page."""
    return TEST_PAGE_HTML
