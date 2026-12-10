# Gateway Troubleshooting Matrix

Run the built-in read-only diagnostic first (never prints your API key):

```sh
python3 scripts/gateway_setup.py doctor --profile <profile.json>
```

| Symptom / HTTP Error | Root Cause | Fix |
| :--- | :--- | :--- |
| `401 Unauthorized: invalid api key` | Missing or wrong key in env/profile | Re-export `AGENT_GATEWAY_API_KEY` and re-run `apply` |
| `403 forbidden: model not allowed` (Anthropic) / `404 not authorized or not found` (OpenAI) | Model ID not permitted on this key, or wrong prefix separator (`_` vs `-`) | Run `doctor` to inspect `/v1/models` and match exact model IDs |
| `403 forbidden` (bare) or `{"detail":"Not Found"}` | **Protocol mismatch**: OpenAI payload sent to Anthropic endpoint, or Anthropic payload sent to OpenAI endpoint | Verify Claude Code uses `<anthropic>` (no `/v1`), OpenCode `@ai-sdk/anthropic` uses `<anthropic>/v1`, Codex uses `<openai>/v1` |
| `503 No available accounts` | Discount/shared account pool temporarily exhausted | Run `gateway_setup.py switch --tier upstream` or switch to your stable Sonnet/Opus card in CC Switch |
| Timeout / TLS failure on gateway host | Proxy TUN Fake-IP (`198.18.0.x`) hijacked DNS for internal gateway | Add `DOMAIN-SUFFIX,<domain>,DIRECT` and `fake-ip-filter: '+.<domain>'`, reload TUN, re-run `doctor` |
| Settings look right, but CLI still hits old provider | Shell exported `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`, or `OPENAI_API_KEY`, OR session wasn't restarted | Check `env \| grep -E 'ANTHROPIC\|OPENAI\|CLAUDE_CONFIG_DIR'`, unset stale exports, open a new session |
| VS Code still asks to log in to Anthropic | Missing `CLAUDE_CONFIG_DIR` / `claudeCode.disableLoginPrompt` in VS Code `settings.json`, or missing `hasCompletedOnboarding: true` in isolated `.claude.json` | Re-run `gateway_setup.py apply --targets ccswitch,vscode` and reload VS Code window |
| VS Code repeatedly pops up *"Trust this folder in Claude Code? `/Users/<user>`"* | VS Code has no workspace folder open so Claude Code falls back to `$HOME`, which never persists trust (and trusting `$HOME` would also read `~/.claude/settings.json` as project config!) | Always open a project subfolder (e.g. `~/projects/<repo>`) in VS Code and click *Trust folder* once; `apply --targets vscode` also installs the L1 wrapper to prevent `$HOME/.claude/settings.json` contamination |
| VS Code *Recent sessions* still lists Claude Desktop history from `~/.claude` | `claudeCode.environmentVariables` only injects into the `claude` CLI subprocess; VS Code's Extension Host reads its own `process.env.CLAUDE_CONFIG_DIR` (falling back to `~/.claude/projects/` for UI history) | Re-run `gateway_setup.py apply --targets vscode` (writes the `VSCODE_RESOLVING_ENVIRONMENT=1` hook to `~/.zshrc` without creating duplicate `.app` icons), then fully quit VS Code (`Cmd+Q`) and reopen `/Applications/Visual Studio Code.app` |
| `Claude Shield` kills VS Code `claude` (`SIGKILL / 缺少代理环境变量`) | Installed `claude-shield-core` is older than `v5.1.18` (lacks fail-closed custom gateway exemption) | Run `doctor` to confirm version, upgrade Claude Shield to `v5.1.18+`, restart `gate-daemon`, reload VS Code |
| CC Switch card shows red `HTTP 403 Forbidden` on quota/balance check | Card `meta.usage_script` queries `{{baseUrl}}/user/balance`, which custom Anthropic endpoints don't expose | Set `"disableBalanceQuery": true` in profile (default) and re-run `gateway_setup.py apply --targets ccswitch` |
| `ValueError: Refusing to use ~/.claude` | Safety guard prevented overwriting personal Claude Desktop directory | Set `isolatedClaudeDir` to a dedicated path such as `~/.claude-ccswitch` |
