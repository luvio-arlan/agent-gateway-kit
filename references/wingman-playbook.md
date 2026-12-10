# Headless OpenCode Wingman Playbook

Use a **controller + headless wingman** split to maximize code quality while keeping token costs low on discounted gateway pools:
- **Controller Agent** (Antigravity / Gemini / Claude): breaks down requirements, picks models, inspects `git diff`, runs tests, and owns final sign-off.
- **Headless Wingman** (`opencode run --auto`): performs heavy multi-file implementation, refactoring, and test generation via your configured gateway.

---

## 1. Binary Discovery

Check `which opencode` first; on macOS with OpenCode Desktop installed, fall back to:
```sh
/Applications/OpenCode.app/Contents/Resources/opencode-cli
```

---

## 2. Smart Routing Matrix (Two-Tier Pool + Upstream)

Verify registered models with `opencode models` (never print `apiKey`) and **always pass `--model` explicitly** so stale top-level defaults never take over.

| Task Profile | Primary (Discount Pool) | Fallback / Escalation |
| :--- | :--- | :--- |
| **Hard architecture / concurrency / deep refactor / high-bar UI** | `<provider>/<prefix><opus>` | `<provider>/<prefix><longContext>` → `<provider>/<opus>` (upstream) |
| **Everyday feature work / standard refactor / unit tests** | `<provider>/<prefix><sonnet>` | `<provider>/<prefix><fast>` → `<provider>/<sonnet>` (upstream) |
| **Large codebase ingestion / long document analysis** | `<provider>/<prefix><longContext>` | `<provider>/<prefix><sonnet>` (same 1M context on `503`) |
| **Mechanical batch edits / quick helper scripts** | `<provider>/<prefix><sonnet>` or `<fast>` | `<provider>/<sonnet>` (upstream) |

### Fail-Fast Switching Rules
1. On `503 No available accounts` (common on shared model pools), switch immediately to your stable Sonnet/Opus tier rather than retrying blindly.
2. On systemic pool slowness or time-critical releases, drop `<discountPrefix>` to route directly to upstream using the exact same URL and API key.

---

## 3. Standard Dispatch Patterns

```sh
# Standard implementation
cd "<project_dir>" && opencode run \
  --model "<provider>/<prefix><sonnet>" --auto \
  "<clear task, target files, constraints, and acceptance tests>"

# High-risk Git refactor in an isolated branch/worktree
cd "<project_dir>" && opencode run \
  --model "<provider>/<prefix><opus>" --worktree --auto \
  "<refactor spec>"

# Ephemeral check (excluded from session history)
cd "<project_dir>" && opencode run \
  --model "<provider>/<prefix><sonnet>" --archived --auto \
  "<one-off task>"

# Continue a previous wingman session
cd "<project_dir>" && opencode run --session "<session_id>" --auto "<follow-up>"
```

## 4. Parallel Execution & Cross-Model Verification

- For independent modules (e.g., backend API + frontend UI + test suite), launch parallel `opencode run --worktree` workers and merge/review sequentially.
- Cross-model loop: let a Claude-family wingman implement while a Gemini-family controller (or vice versa) reviews `git diff` and executes the repository's build/lint/test suite.
- Never trust wingman self-reports without verifying `git status`, `git diff`, and live command exit codes.
