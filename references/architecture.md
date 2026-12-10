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

### Known Edge Cases to Avoid
1. **Never click "Log in to Anthropic"** inside a VS Code Claude Code extension running outside your personal subscription guard; set `"claudeCode.disableLoginPrompt": true` in VS Code `settings.json` (handled automatically by `gateway_setup.py apply --targets vscode`).
2. **Never open Claude Code directly in `$HOME` (`~`)**: When VS Code opens an empty Welcome window with no folder, Claude Code defaults to `$HOME` and shows *"Trust this folder in Claude Code? /Users/<user>"* every single time—because Claude Code intentionally never persists trust for `$HOME`. Worse, trusting `$HOME` loads `$HOME/.claude/settings.json` as a project-level `.claude/settings.json`, leaking your personal subscription proxy/env into the isolated gateway session. Always open a project subfolder (trust once, remembered permanently).
3. Some VS Code Claude Code extension versions occasionally list local history entries from `~/.claude` in the sidebar—that is local file enumeration only (no network request to Anthropic); simply start a new session in VS Code.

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
