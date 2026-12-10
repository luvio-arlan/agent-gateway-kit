---
name: agent-gateway-kit
description: >-
  Universal AI gateway setup, zero-pollution Claude Desktop/CLI isolation, two-tier (discount pool vs. upstream)
  routing, and headless OpenCode coding wingman workflow. Use when configuring enterprise/custom Anthropic & OpenAI
  gateways across CC Switch, VS Code Claude Code, OpenCode, or Codex without affecting personal subscriptions,
  troubleshooting gateway protocol/proxy errors, or delegating coding tasks to a headless OpenCode worker.
  中英通用：企业/自定义 AI 网关一键配置、CC Switch + VS Code 物理分目录隔离（零串号不伤桌面版订阅）、
  折扣通道/上游兜底双档路由，以及 OpenCode 无头编码副手全流程。
license: MIT
compatibility: Zero-dep Python 3.8+ (stdlib only) + POSIX shell. Works on macOS & Linux.
metadata:
  author: luvio-arlan
  version: "1.0.0"
---

# agent-gateway-kit

> **One profile, zero subscription collision, instant fallback.**
> Configure custom Anthropic/OpenAI AI gateways across **CC Switch + VS Code Claude Code + OpenCode + Codex** with one command—keeping personal `~/.claude/` 100% untouched—and delegate heavy code edits to a headless OpenCode wingman.

> **Security Redline**: Never print, log, commit, or echo real API keys in chat, terminal output, docs, or Git. Always represent keys as `xxx` and load real keys from environment variables (`AGENT_GATEWAY_API_KEY`) or masked stdin.

---

## 1. Golden Rules (Gateway & Isolation)

1. **Strict Protocol Alignment (Mismatch Always Fails)**
   | Client / SDK | Protocol | Required Base URL Shape |
   | :--- | :--- | :--- |
   | Claude Code / CC Switch | Anthropic Messages | `<gateway>/anthropic` (**no** trailing `/v1`) |
   | OpenCode (`@ai-sdk/anthropic`) | Anthropic Messages | `<gateway>/anthropic/v1` (**with** `/v1`) |
   | Codex / OpenAI SDK / `/models` | OpenAI Responses / Chat | `<gateway>/openai/v1` (**with** `/v1`) |
2. **Physical Directory Isolation (Zero Subscription Collision)**
   - **Never mutate `~/.claude/`**—reserve it exclusively for official Claude Desktop / personal subscription guards (e.g., Claude Shield).
   - Point **CC Switch** (`claudeConfigDir`) and **VS Code Claude Code** (`claudeCode.environmentVariables` → `CLAUDE_CONFIG_DIR`) to a dedicated directory (default `~/.claude-ccswitch`), and wire `claudeCode.claudeProcessWrapper` to `<isolated_dir>/bin/claude-gateway-wrapper.sh` (generated automatically by `apply --targets vscode`) alongside `"claudeCode.disableLoginPrompt": true`, `"claudeCode.hideOnboarding": true`, and `"window.restoreWindows": "all"`.
   - **Extension Host History Isolation Without Duplicate Icons (`VSCODE_RESOLVING_ENVIRONMENT=1`)**: `claudeCode.environmentVariables` only injects into the spawned `claude` subprocess, not VS Code's Extension Host—so launching plain VS Code normally makes the sidebar *Recent sessions* list read `~/.claude/projects/`. **Never generate duplicate wrapper `.app` icons** (such as `~/Applications/VS Code (Gateway).app`) that clutter Spotlight/Launchpad. Instead, `apply --targets vscode` installs a scoped `if [ "${VSCODE_RESOLVING_ENVIRONMENT:-}" = "1" ]; then export CLAUDE_CONFIG_DIR=...; fi` block in `~/.zshrc` (and `~/.bashrc` if present): native `/Applications/Visual Studio Code.app` resolves its shell environment on startup with `VSCODE_RESOLVING_ENVIRONMENT=1`, giving the Extension Host 100% isolated *Recent sessions* while leaving normal Terminal, Claude Desktop, and Claude Shield completely untouched. (Quit any already-running VS Code with `Cmd+Q` and reopen once for it to take effect.)
   - **L1 Mechanical `$HOME` Protection**: Even if VS Code lands on an empty Welcome window (`cwd == $HOME`) and someone clicks Trust, `claude-gateway-wrapper.sh` mechanically pins `CLAUDE_CONFIG_DIR`, clears leaked personal proxy env vars, and narrows `--setting-sources` to `user` when `cwd == $HOME` so `$HOME/.claude/settings.json` can **never** contaminate the isolated session (while preserving full `user,project,local` inside real project folders). Still prefer opening a project subfolder (`Cmd+O`) so folder trust persists permanently.
   - Enable `enableClaudePluginIntegration: true` in CC Switch (and write `{"hasCompletedOnboarding": true}` in the isolated dir) so gateway sessions never prompt for personal Anthropic login.
   - Disable unsupported `/user/balance` `usage_script` queries (`disableBalanceQuery: true`) to avoid false `HTTP 403 Forbidden` badge errors in CC Switch; if Claude Shield is installed, ensure `claude-shield-core >= v5.1.18` (checked automatically by `doctor`).
   - For isolated terminal runs, prefix with `CLAUDE_CONFIG_DIR=~/.claude-ccswitch claude`.
3. **Two-Tier Routing & 6-Role Mapping (Discount Pool vs. Upstream Fallback)**
   - Many gateways serve a discounted/internal model pool via a model prefix (e.g. `<discountPrefix><model>`) alongside direct upstream models on the **same Base URL and API Key**.
   - Default 6-role preference (canonical display names; 1M enabled on all except Haiku):
     - **Sonnet**: `Claude Sonnet 5.5` → `<prefix>claude-sonnet-5-5[1m]`
     - **Opus**: `Claude Opus 5.5` → `<prefix>claude-opus-5-5[1m]`
     - **Fable**: `Gemini 4 Neon` → `<prefix>gemini-4-neon[1m]` (upstream fallback via `upstreamOverrides.fable` → `Claude Opus 5.5`)
     - **Haiku**: `Gemini 4 Hydrogen` → `<prefix>gemini-4-hydrogen` (no `[1m]`)
     - **Subagent & Default (`ANTHROPIC_MODEL`)**: `<prefix>gemini-4-hydrogen[1m]`
   - Default to the discounted tier for everyday coding; drop `<discountPrefix>` to fail over to upstream immediately on `503 No available accounts`, rate spikes, or timeouts.

---

## 2. One-Command CLI (`scripts/gateway_setup.py`)

Create a gitignored local profile from [gateway.example.json](./gateway.example.json) (e.g., `~/.config/agent-gateway-kit/profile.json`), export your key in the shell (`export AGENT_GATEWAY_API_KEY=...`), then run:

```sh
# 1. Dry-run preview (zero writes)
python3 "<skill-dir>/scripts/gateway_setup.py" apply \
  --profile ~/.config/agent-gateway-kit/profile.json --dry-run

# 2. One-command apply (CC Switch + isolated ~/.claude-ccswitch + VS Code + OpenCode)
#    Pass --open-workspace <dir> to launch VS Code straight into your workspace (never $HOME)
python3 "<skill-dir>/scripts/gateway_setup.py" apply \
  --profile ~/.config/agent-gateway-kit/profile.json \
  --targets ccswitch,vscode,opencode \
  --open-workspace ~/workspace

# 3. Verify isolation, DNS/Fake-IP bypass, and live /v1/models connectivity (never prints key)
python3 "<skill-dir>/scripts/gateway_setup.py" doctor \
  --profile ~/.config/agent-gateway-kit/profile.json

# 4. Instant tier switch (discount <-> upstream)
python3 "<skill-dir>/scripts/gateway_setup.py" switch \
  --profile ~/.config/agent-gateway-kit/profile.json --tier upstream
```

---

## 3. Headless OpenCode Wingman Closed Loop

When delegating implementation or refactoring to headless OpenCode (`opencode` or `/Applications/OpenCode.app/Contents/Resources/opencode-cli`):

1. **Discover available models first**: Run `opencode models` (or inspect `provider.<id>.models` keys—never print `apiKey`). Always pass `--model` explicitly.
2. **Route by task complexity** (using the active profile's tier):
   - **Hard architecture / deep refactor / high-bar UI**: Opus-class flagship (`<provider>/<prefix><opus>`).
   - **Daily feature work / tests / routine fixes**: Sonnet-class primary (`<provider>/<prefix><sonnet>`).
   - **Large repo / long-context ingestion**: 1M-context long-context model (`<provider>/<prefix><longContext>`), falling back to Sonnet-class on `503`.
   - **High-volume batch / lightweight scripts**: Fast lightweight model (`<provider>/<prefix><fast>`).
3. **Dispatch cleanly**:
   ```sh
   cd "<project_dir>" && opencode run \
     --model "<provider>/<model>" --auto \
     "<clear objective, constraints, and acceptance criteria>"
   ```
   Use `--worktree` for high-risk Git refactors, `--archived` for one-off checks, and `--session <id>` / `--continue` to resume.
4. **Controller Verification (Mandatory)**:
   - Review `git status` and `git diff` for scope creep or subtle bugs.
   - Run project lint/build/test commands directly.
   - Report concisely: model chosen & why, files changed, and verification evidence.

---

## 4. Progressive Disclosure References

Load under `<skill-dir>/references/` strictly on demand:
- Isolation architecture, protocol matrix, Claude Shield coexistence, proxy/Fake-IP bypass → [references/architecture.md](./references/architecture.md)
- Headless OpenCode wingman routing, parallel worktrees, dual-model review → [references/wingman-playbook.md](./references/wingman-playbook.md)
- Error-code diagnosis & instant fix matrix (`401`, `403`, `404`, `503`, Fake-IP `198.18.0.x`) → [references/troubleshooting.md](./references/troubleshooting.md)
