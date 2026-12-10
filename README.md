<h1 align="center">agent-gateway-kit</h1>

<p align="center">
  <strong>One profile, zero subscription collision, instant two-tier fallback.</strong><br/>
  <sub>Universal AI gateway setup, physically isolated CC Switch + VS Code Claude Code integration, and a headless OpenCode coding wingman skill.</sub>
</p>

<p align="center">
  <strong>English</strong> ·
  <a href="./README.zh-CN.md">简体中文</a> ·
  <a href="./SKILL.md">SKILL.md</a> ·
  <a href="https://github.com/luvio-arlan/agent-gateway-kit/actions/workflows/ci.yml"><img src="https://github.com/luvio-arlan/agent-gateway-kit/actions/workflows/ci.yml/badge.svg" alt="CI" valign="middle" /></a> ·
  <code>v1.0.0</code> · <code>Zero-Dep Python 3.8+</code> · <code>MIT</code>
</p>

---

## Why This Exists

When you use **personal Claude Desktop / subscription tools** alongside a **team or enterprise AI gateway** across VS Code, CC Switch, OpenCode, and Codex, four things repeatedly break:

1. **Subscription collision**: Switching Claude Code to a custom gateway overwrites `~/.claude/settings.json` and conflicts with Claude Desktop or subscription guards (such as Claude Shield).
2. **Protocol mismatch**: Claude Code wants Anthropic `<base>` without `/v1`, OpenCode `@ai-sdk/anthropic` wants `<base>/v1`, and Codex wants OpenAI `<base>/v1`. One misplaced `/v1` causes cryptic `403` / `404` failures.
3. **Slow fallback on pool exhaustion**: Discount/internal gateway pools save 50–80% cost, but when a pool hits `503 No available accounts`, manually editing 4 config files breaks flow.
4. **Accidental key leakage**: Ad-hoc setup scripts print tokens or hardcode company endpoints into shared docs.

`agent-gateway-kit` fixes all four with **one gitignored profile**, **one zero-dep Python CLI**, and **one compact Agent Skill**.

---

## Architecture: Physical Isolation First

```text
Personal Subscription (UNTOUCHED)         Team / Enterprise Gateway (ISOLATED)
─────────────────────────────────         ────────────────────────────────────
Claude Desktop / Claude Shield            CC Switch (claudeConfigDir = ~/.claude-ccswitch)
        │                                         │  writes settings.json + .claude.json
        ▼                                         ▼
    ~/.claude/                            ~/.claude-ccswitch/
  (NEVER modified)                             ▲         ▲
                                               │         │
                                  VS Code Claude Code   CLAUDE_CONFIG_DIR=... claude
```

- **Hard L1 safety boundary**: `scripts/gateway_setup.py` refuses to execute if `isolatedClaudeDir` resolves to `~/.claude`.
- **6-role model mapping + upstream overrides**: Configure `sonnet`, `opus`, `fable`, `haiku`, `subagent`, and `default` with per-role `[1m]` flags (`context1mRoles`) and `upstreamOverrides` so pool-only models automatically fall back cleanly on upstream.
- **Built-in real-world guards**: Automatically disables unsupported CC Switch `/user/balance` scripts (`disableBalanceQuery: true`, eliminating false `HTTP 403 Forbidden` badges), and `doctor` checks `claude-shield-core >= v5.1.18` so outdated subscription guards won't `SIGKILL` isolated VS Code sessions.
- **Zero-secret stdout guarantee**: API keys are loaded from environment variables (or masked prompt/stdin) and are never printed by `apply`, `doctor`, `switch`, or `--dry-run`.
- **Automatic backups & atomic writes**: Every touched config file (`settings.json`, `cc-switch.db`, `opencode.json`, VS Code `settings.json`) is backed up (`*.bak.<ts>`) before mutation, and token-bearing files are written atomically with `0600` permissions.

---

## 30-Second Quickstart

### 1. Install the Agent Skill (Antigravity / Claude / OpenCode / Codex / Cursor)

```sh
curl -fsSL https://raw.githubusercontent.com/luvio-arlan/agent-gateway-kit/main/install.sh | sh
```

Or from a local clone:

```sh
git clone https://github.com/luvio-arlan/agent-gateway-kit.git
cd agent-gateway-kit
./install.sh --link
```

### 2. Create Your Local Profile (Gitignored)

```sh
mkdir -p ~/.config/agent-gateway-kit
cp gateway.example.json ~/.config/agent-gateway-kit/profile.json
# Edit ~/.config/agent-gateway-kit/profile.json with your gateway URLs, discount prefix, and model IDs
```

Or run the interactive initializer:

```sh
python3 scripts/gateway_setup.py init --output ~/.config/agent-gateway-kit/profile.json
```

### 3. One-Command Apply & Health Check

```sh
export AGENT_GATEWAY_API_KEY="your-gateway-key"

# Preview changes with zero writes
python3 scripts/gateway_setup.py apply \
  --profile ~/.config/agent-gateway-kit/profile.json --dry-run

# Apply to CC Switch + isolated ~/.claude-ccswitch + VS Code + OpenCode
python3 scripts/gateway_setup.py apply \
  --profile ~/.config/agent-gateway-kit/profile.json \
  --targets ccswitch,vscode,opencode

# Verify isolation integrity, DNS/Fake-IP bypass, and live /v1/models connectivity
python3 scripts/gateway_setup.py doctor \
  --profile ~/.config/agent-gateway-kit/profile.json
```

### 4. Instant Tier Toggle (Discount Pool ↔ Upstream Fallback)

```sh
# Switch isolated Claude config & CC Switch to upstream fallback immediately
python3 scripts/gateway_setup.py switch \
  --profile ~/.config/agent-gateway-kit/profile.json --tier upstream

# Switch back to discount pool
python3 scripts/gateway_setup.py switch \
  --profile ~/.config/agent-gateway-kit/profile.json --tier discount
```

---

## Supported Targets

| Target Flag | What It Configures | Personal `~/.claude/` Impact |
| :--- | :--- | :--- |
| `ccswitch` | `~/.cc-switch/settings.json` (`claudeConfigDir`, `enableClaudePluginIntegration`), paired Discount & Upstream cards in `cc-switch.db`, plus isolated `~/.claude-ccswitch/{settings.json,.claude.json}` | **None (hard-blocked)** |
| `vscode` | `claudeCode.environmentVariables` (`CLAUDE_CONFIG_DIR`), L1 `claudeCode.claudeProcessWrapper` (`claude-gateway-wrapper.sh`), `disableLoginPrompt` / `hideOnboarding` / `window.restoreWindows`, plus a scoped `VSCODE_RESOLVING_ENVIRONMENT=1` shell-env hook in `~/.zshrc`/`~/.bashrc` (isolates Extension Host *Recent sessions* with the single native VS Code icon—zero duplicate `.app` bundles) | **None** |
| `opencode` | `~/.config/opencode/opencode.json` (`@ai-sdk/anthropic` provider with `<anthropic>/v1` and paired Discount + Upstream models) | **None** |
| `codex` | `~/.codex/config.toml` (`base_url`, `wire_api = "responses"`, `model`, optional `experimental_bearer_token` without overwriting `auth.json`) | **None** |

---

## Verification & CI Gate

Run the full zero-dependency test & security suite locally:

```sh
./scripts/verify.sh
```

Includes:
- **T0**: URL normalization, prefix toggling, `NO_PROXY` generation, Fake-IP `198.18.0.0/15` detection
- **T1**: End-to-end `apply` / `switch` / `doctor` parity across SQLite `cc-switch.db`, VS Code JSON, OpenCode JSON, and Codex TOML
- **T2 Negative-Control**: Proves `~/.claude/` is rejected & untouched, proves real API keys never appear in stdout/stderr/dry-run output, and scans the repository for accidental secret leaks

## License

MIT © [luvio-arlan](https://github.com/luvio-arlan)
