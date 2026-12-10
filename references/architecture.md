# Gateway & Isolation Architecture

## 1. Physical Directory Isolation (Zero Subscription Collision)

```text
Personal Subscription Track (UNTOUCHED)
  Claude Desktop / Claude Shield / default `claude` CLI
       │
       └── reads ~/.claude/ (settings.json, personal auth, subscription proxy)

Gateway / Team Quota Track (ISOLATED)
  CC Switch (claudeConfigDir = ~/.claude-ccswitch, enableClaudePluginIntegration = true)
       │  writes settings.json + .claude.json (hasCompletedOnboarding = true)
       ▼
  ~/.claude-ccswitch/
       ▲
       ├── VS Code Claude Code extension (claudeCode.environmentVariables -> CLAUDE_CONFIG_DIR)
       └── Terminal runs (`CLAUDE_CONFIG_DIR=~/.claude-ccswitch claude`)
```

### Why Physical Isolation Beats Toggling `~/.claude`
- **Parallel execution**: Official Claude Desktop and VS Code gateway sessions run simultaneously on completely separate networks and credentials.
- **Zero re-login churn**: Switching gateway tiers in CC Switch never overwrites personal OAuth/session files in `~/.claude/`.
- **Subscription guard compatibility (e.g. Claude Shield v5.1.18+)**: Process auditors that exempt non-Anthropic custom `ANTHROPIC_BASE_URL` + API token processes will never kill isolated VS Code gateway sessions, while keeping strict protection on `api.anthropic.com`.
- **Hard L1 boundary**: `scripts/gateway_setup.py` explicitly rejects `--isolated-claude-dir` if it resolves to `~/.claude`.

### L1 Process Wrapper (`claudeCode.claudeProcessWrapper`)
Relying solely on users "never opening `$HOME`" is fragile. `gateway_setup.py apply --targets vscode` installs a minimal POSIX wrapper at `<isolated_dir>/bin/claude-gateway-wrapper.sh` and wires it to VS Code's official `claudeCode.claudeProcessWrapper` setting:
1. Unconditionally exports `CLAUDE_CONFIG_DIR=<isolated_dir>` and unsets any leaked personal proxy env vars (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, lowercase variants).
2. When `pwd == $HOME`, rewrites `--setting-sources=user,project,local` → `--setting-sources=user` so `$HOME/.claude/settings.json` can **never** load as a project config—even if `$HOME` is opened and trusted by mistake. Inside real project subfolders, `user,project,local` passes through untouched.
3. Calls `exec "$BIN" "$@"` in-place so PID and `CLAUDE_CONFIG_DIR` stay intact for subscription guards like Claude Shield v5.1.18+.

### Known Edge Cases to Avoid
1. **Never click "Log in to Anthropic"** inside a VS Code Claude Code extension running outside your personal subscription guard; `apply --targets vscode` automatically sets `"claudeCode.disableLoginPrompt": true` and `"claudeCode.hideOnboarding": true`.
2. **Avoid running Claude Code in an empty Welcome window (`$HOME`)**: Claude Code never persists trust for `$HOME` (so it re-prompts on every empty window). `apply --targets vscode` sets `"window.restoreWindows": "all"` and the L1 wrapper prevents `$HOME/.claude/settings.json` contamination; still open a project folder (`~/workspace` or a repo) and trust once for zero popups.
3. **Why VS Code *Recent sessions* can still show `~/.claude` history (and how to isolate it cleanly with ONE icon)**: `claudeCode.environmentVariables` only applies to the spawned `claude` CLI child process, while VS Code's Extension Host (`Code Helper (Plugin)`) reads `process.env.CLAUDE_CONFIG_DIR || ~/.claude` to populate the sidebar history list. **Do not create duplicate wrapper `.app` bundles** (e.g. `~/Applications/VS Code (Gateway).app`). On macOS/Linux, native VS Code invokes the user's login shell with `VSCODE_RESOLVING_ENVIRONMENT=1` on startup to populate its environment; placing `if [ "${VSCODE_RESOLVING_ENVIRONMENT:-}" = "1" ]; then export CLAUDE_CONFIG_DIR='<isolated_dir>'; fi` in `~/.zshrc`/`~/.bashrc` isolates the Extension Host *Recent sessions* list inside the single native VS Code app while keeping normal Terminal, Claude Desktop, and Claude Shield 100% untouched. (Fully quit VS Code with `Cmd+Q` and reopen once to reload its resolved shell environment.)

---

## 2. Protocol & Endpoint Alignment Matrix

| Tool / Client | Config File | Protocol | Base URL Format | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Claude Code / CC Switch** | `~/.claude-ccswitch/settings.json` | Anthropic Messages | `https://<host>/anthropic` (no `/v1`) | `ANTHROPIC_MODEL` overrides `/model` & `model` |
| **OpenCode** | `~/.config/opencode/opencode.json` | `@ai-sdk/anthropic` | `https://<host>/anthropic/v1` (with `/v1`) | Register both `<prefix><model>` and `<model>` |
| **Codex** | `~/.codex/config.toml` | OpenAI Responses | `https://<host>/openai/v1` (with `/v1`) | `wire_api = "responses"`, `requires_openai_auth = true` |
| **OpenAI-compatible CLIs** | Tool-specific | OpenAI Chat / Models | `https://<host>/openai/v1` (with `/v1`) | `/models` check is free on most gateways |

### Telemetry & Proxy Hygiene
For isolated Claude gateway cards, always include:
```json
{
  "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
  "DISABLE_TELEMETRY": "1",
  "DISABLE_ERROR_REPORTING": "1",
  "DISABLE_GROWTHBOOK": "1",
  "DISABLE_AUTOUPDATER": "1",
  "NO_PROXY": "localhost,127.0.0.1,::1,<gateway-host>,.<gateway-domain>"
}
```

### TUN / Fake-IP Proxy Pitfall
If your workstation uses Clash / Mihomo / Sing-Box in TUN Fake-IP mode, internal or corporate gateways may resolve to `198.18.0.x` and time out or fail TLS:
- Add direct routing rule: `DOMAIN-SUFFIX,<gateway-domain>,DIRECT`
- Add Fake-IP exclusion: `fake-ip-filter: '+.<gateway-domain>'`
- Run `python3 scripts/gateway_setup.py doctor --profile <profile>` to detect `198.18.0.0/15` resolution automatically.
