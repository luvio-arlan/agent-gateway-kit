<h1 align="center">agent-gateway-kit</h1>

<p align="center">
  <strong>一份 Profile，一键配置多工具，零串号隔离个人订阅，折扣/上游秒级切流。</strong><br/>
  <sub>通用 AI 网关一键配置工具、CC Switch + VS Code 物理分目录无痛隔离方案，以及 OpenCode 无头编码副手 Skill。</sub>
</p>

<p align="center">
  <a href="./README.md">English</a> ·
  <strong>简体中文</strong> ·
  <a href="./SKILL.md">SKILL.md</a> ·
  <a href="https://github.com/luvio-arlan/agent-gateway-kit/actions/workflows/ci.yml"><img src="https://github.com/luvio-arlan/agent-gateway-kit/actions/workflows/ci.yml/badge.svg" alt="CI" valign="middle" /></a> ·
  <code>v1.0.0</code> · <code>零依赖 Python 3.8+</code> · <code>MIT</code>
</p>

---

## 解决什么痛点

当你在同一台电脑上同时使用 **Claude 桌面版个人订阅（及 Claude Shield 等防护工具）** 与 **公司/团队自定义 AI 网关额度**（VS Code Claude Code、CC Switch、OpenCode、Codex）时，最常踩 4 个坑：

1. **订阅与网关互相覆盖**：直接改 `~/.claude/settings.json` 会干扰桌面版个人订阅，切换来回重登甚至触发风控。
2. **协议入口极易错配**：Claude Code 要不带 `/v1` 的 Anthropic 地址，OpenCode `@ai-sdk/anthropic` 要带 `/v1`，Codex 要 OpenAI `/v1`，差一个路径就报 `403` / `Not Found`。
3. **折扣池波动切流繁琐**：企业网关常提供内部折扣前缀通道（2 折/内部池）与上游直连通道，一旦折扣池 `503 No available accounts` 或超时，逐个手改配置极其打断心流。
4. **Key 泄露风险**：临时脚本容易把真实 Key 写进文档、仓库或打印到终端历史。

`agent-gateway-kit` 把以上全部最佳实践收敛为：**一份本地 gitignored Profile + 一个零依赖 Python CLI + 一个高密度 Agent Skill**。

---

## 核心架构：物理分目录零串号隔离

```text
个人订阅轨（原封不动）                      公司 / 团队网关轨（完全隔离）
─────────────────────────────────         ────────────────────────────────────
Claude 桌面版 / Claude Shield             CC Switch (claudeConfigDir = ~/.claude-ccswitch)
        │                                         │  写入 settings.json + .claude.json
        ▼                                         ▼
    ~/.claude/                            ~/.claude-ccswitch/
  （硬边界禁止写入）                           ▲         ▲
                                               │         │
                                  VS Code Claude Code   CLAUDE_CONFIG_DIR=... claude
```

- **L1 硬边界防误伤**：`scripts/gateway_setup.py` 在入口强制拦截，如果 `isolatedClaudeDir` 指向 `~/.claude` 直接报错退出，物理上杜绝误改桌面版配置。
- **6 档精细模型映射 + 上游兜底覆写**：支持分别配置 `sonnet / opus / fable / haiku / subagent / default`（默认除 Haiku 外均开 `[1m]`），并通过 `upstreamOverrides` 自动将仅限折扣池的模型在上游卡片里平滑回退，避免 `403 model not allowed`。
- **内置真实避坑门禁**：默认关闭无效的 CC Switch `/user/balance` 余额查询（`disableBalanceQuery: true`，彻底消除红字 `HTTP 403 Forbidden`）；`doctor` 自动校验本机 `claude-shield-core >= v5.1.18`，提前拦住旧版本误杀 VS Code 隔离进程的坑。
- **零泄露保证**：API Key 从环境变量（或隐藏输入）读取，任何子命令（`apply` / `doctor` / `switch` / `--dry-run`）都不会把 Key 输出到终端或日志。
- **自动备份 + 原子写入**：修改任意配置前自动生成 `*.bak.<时间戳>` 备份，含凭证的文件以 `0600` 权限原子替换。

---

## 30 秒一键上手

### 1. 一键安装 Agent Skill（支持 Antigravity / Claude / OpenCode / Codex / Cursor 等）

```sh
curl -fsSL https://raw.githubusercontent.com/luvio-arlan/agent-gateway-kit/main/install.sh | sh
```

本地克隆开发模式（软链接同步更新）：

```sh
git clone https://github.com/luvio-arlan/agent-gateway-kit.git
cd agent-gateway-kit
./install.sh --link
```

### 2. 生成你的本地网关 Profile（不会提交到 Git）

```sh
# 方式 A：交互式向导（推荐）
python3 scripts/gateway_setup.py init --output ~/.config/agent-gateway-kit/profile.json

# 方式 B：从模板复制后填入自己的网关地址与模型名
mkdir -p ~/.config/agent-gateway-kit
cp gateway.example.json ~/.config/agent-gateway-kit/profile.json
```

### 3. 一键下发配置 + 健康体检

```sh
export AGENT_GATEWAY_API_KEY="你的网关Key"

# 1) 先 Dry-Run 预览所有改动（零写入）
python3 scripts/gateway_setup.py apply \
  --profile ~/.config/agent-gateway-kit/profile.json --dry-run

# 2) 一键配置 CC Switch + 隔离目录 ~/.claude-ccswitch + VS Code + OpenCode
python3 scripts/gateway_setup.py apply \
  --profile ~/.config/agent-gateway-kit/profile.json \
  --targets ccswitch,vscode,opencode

# 3) 一键体检（校验隔离完整性、Fake-IP 198.18.0.x 劫持、/v1/models 实时连通性，绝不打印 Key）
python3 scripts/gateway_setup.py doctor \
  --profile ~/.config/agent-gateway-kit/profile.json
```

### 4. 一键切换折扣通道 ↔ 上游兜底

```sh
# 折扣池波动/503 时秒切上游兜底
python3 scripts/gateway_setup.py switch \
  --profile ~/.config/agent-gateway-kit/profile.json --tier upstream

# 恢复使用折扣通道
python3 scripts/gateway_setup.py switch \
  --profile ~/.config/agent-gateway-kit/profile.json --tier discount
```

---

## 支持的配置目标

| Target 参数 | 自动配置内容 | 对 `~/.claude/` 个人订阅的影响 |
| :--- | :--- | :--- |
| `ccswitch` | 更新 `~/.cc-switch/settings.json`（`claudeConfigDir` 与 `enableClaudePluginIntegration`）、在 `cc-switch.db` 生成/更新「折扣通道 + 上游兜底」双卡片、同步写入隔离目录 `~/.claude-ccswitch/{settings.json,.claude.json}` | **零影响（代码硬拦截）** |
| `vscode` | 自动定位 VS Code `settings.json`，注入 `CLAUDE_CONFIG_DIR`、L1 隔离 Wrapper（`claude-gateway-wrapper.sh`，防 `$HOME/.claude` 串读）、`disableLoginPrompt / hideOnboarding / window.restoreWindows`，并在 `~/.zshrc`/`~/.bashrc` 写入 `VSCODE_RESOLVING_ENVIRONMENT=1` 作用域钩子（复用唯一原版 VS Code 图标即可彻底隔离 Extension Host `Recent sessions` 历史，**绝不生成重复的 `.app` 垃圾图标**） | **零影响** |
| `opencode` | 更新 `~/.config/opencode/opencode.json`（自动补齐 `@ai-sdk/anthropic` 所需的 `/v1` 路径，同时注册折扣与上游模型列表） | **零影响** |
| `codex` | 更新 `~/.codex/config.toml`（写入 `base_url`、`wire_api = "responses"`、`model` 及可选 `experimental_bearer_token`，不覆盖 `auth.json` 官方登录） | **零影响** |

---

## 终端并行用法提示

- 直接运行 `claude`：仍然走 `~/.claude/` 个人订阅，零变化。
- 临时使用网关额度：`CLAUDE_CONFIG_DIR=~/.claude-ccswitch claude`
- 进阶参考：
  - [隔离架构与代理/Fake-IP 排障](./references/architecture.md)
  - [OpenCode 无头编码副手协同手册](./references/wingman-playbook.md)
  - [报错速查矩阵](./references/troubleshooting.md)

## 本地验证与 CI 门禁

```sh
./scripts/verify.sh
```

内置零依赖 `T0/T1/T2` 自动化测试：URL 规范化、SQLite/JSON/TOML 端到端一致性、**`~/.claude` 防覆写红灯测试**、**API Key 零输出防泄露红灯测试**以及仓库敏感词扫描。

## 协议

MIT © [luvio-arlan](https://github.com/luvio-arlan)
