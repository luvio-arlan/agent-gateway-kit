#!/usr/bin/env python3
"""agent-gateway-kit: Zero-dep multi-tool AI gateway setup & isolation CLI.

Supports:
  - init   : Generate a local (gitignored) gateway profile JSON
  - apply  : Apply gateway config to CC Switch + isolated Claude dir, VS Code, OpenCode, Codex
  - switch : Instant toggle between discount pool and upstream fallback tiers
  - doctor : Read-only isolation, DNS/Fake-IP, and live /v1/models diagnostics

Security invariants:
  1. Never modifies ~/.claude/ (L1 hard boundary).
  2. Never prints or logs API keys in stdout, stderr, or dry-run output.
  3. Always backs up existing config files before mutating and writes secret files with 0600 mode.
"""

from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PLACEHOLDER_KEYS = {"", "xxx", "your-api-key", "replace-me", "sk-xxx"}
FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")
DEFAULT_ISOLATED_DIR = "~/.claude-ccswitch"
DEFAULT_API_KEY_ENV = "AGENT_GATEWAY_API_KEY"
DEFAULT_CONTEXT_1M_ROLES = ("sonnet", "opus", "fable", "subagent", "default")
MIN_CLAUDE_SHIELD_VERSION = (5, 1, 18)


# ---------------------------------------------------------------------------
# URL, Model, and Safety Helpers (L1 Boundaries)
# ---------------------------------------------------------------------------

def normalize_anthropic_base(url: str) -> str:
    """Anthropic base URL for Claude Code / CC Switch (NO trailing /v1)."""
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        raise ValueError("anthropicBaseUrl must not be empty")
    if cleaned.endswith("/v1"):
        cleaned = cleaned[:-3].rstrip("/")
    return cleaned


def normalize_anthropic_v1_base(url: str) -> str:
    """Anthropic base URL for OpenCode @ai-sdk/anthropic (WITH trailing /v1)."""
    return f"{normalize_anthropic_base(url)}/v1"


def normalize_openai_v1_base(url: str) -> str:
    """OpenAI-compatible base URL for Codex and /v1/models (WITH trailing /v1)."""
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        raise ValueError("openaiBaseUrl must not be empty")
    if not cleaned.endswith("/v1"):
        cleaned = f"{cleaned}/v1"
    return cleaned


def strip_context_suffix(model: str) -> str:
    return re.sub(r"\[[^\]]+\]$", "", model.strip())


def format_model_id(
    base_model: str,
    prefix: str = "",
    tier: str = "discount",
    context_suffix: str = "",
) -> str:
    """Build tier-specific model ID without double-prefixing or double-suffixing."""
    raw = strip_context_suffix(base_model)
    if prefix and raw.startswith(prefix):
        raw = raw[len(prefix):]
    model = f"{prefix}{raw}" if (tier == "discount" and prefix) else raw
    return f"{model}{context_suffix}" if context_suffix else model


def resolve_home(home_override: Optional[str] = None) -> Path:
    return Path(home_override).expanduser().resolve() if home_override else Path.home().resolve()


def expand_under_home(raw_path: str, home: Path) -> Path:
    if raw_path.startswith("~/"):
        return (home / raw_path[2:]).resolve()
    if raw_path == "~":
        return home.resolve()
    return Path(raw_path).expanduser().resolve()


def assert_isolated_claude_dir(isolated_dir: Path, home: Path) -> Path:
    """L1 boundary: refuse to mutate ~/.claude or anything inside it."""
    official = (home / ".claude").resolve()
    target = isolated_dir.resolve()
    if target == official or official in target.parents:
        raise ValueError(
            f"Refusing to write to official Claude directory ({official}). "
            f"Use an isolated directory such as {home / '.claude-ccswitch'}."
        )
    return target


def build_no_proxy(profile: Dict[str, Any]) -> str:
    hosts: List[str] = ["localhost", "127.0.0.1", "::1"]
    for url_key in ("anthropicBaseUrl", "openaiBaseUrl"):
        raw_url = str(profile.get(url_key, "")).strip()
        if raw_url:
            parsed = urllib.parse.urlparse(raw_url)
            if parsed.hostname and parsed.hostname not in hosts:
                hosts.append(parsed.hostname)
    for domain in profile.get("noProxyDomains", []) or []:
        d = str(domain).strip()
        if d and d not in hosts:
            hosts.append(d)
    return ",".join(hosts)


def is_fake_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
        return addr in FAKE_IP_NET
    except ValueError:
        return False


def parse_semver(text: str) -> Optional[Tuple[int, int, int]]:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def mask_secrets(obj: Any) -> Any:
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            kl = k.lower()
            if any(tok in kl for tok in ("key", "token", "secret", "password")):
                out[k] = "xxx" if v else ""
            else:
                out[k] = mask_secrets(v)
        return out
    if isinstance(obj, list):
        return [mask_secrets(i) for i in obj]
    return obj


# ---------------------------------------------------------------------------
# File I/O Helpers (Backups, Atomic Writes, JSONC)
# ---------------------------------------------------------------------------

def load_jsonc(path: Path) -> Dict[str, Any]:
    """Load JSON or simple JSONC (line comments & trailing commas) safely."""
    raw = path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(f"{path} root must be a JSON object")
        return data
    except json.JSONDecodeError:
        # Strip // comments outside strings and trailing commas
        cleaned_lines: List[str] = []
        for line in raw.splitlines():
            in_str = False
            escaped = False
            cut_idx: Optional[int] = None
            for i, ch in enumerate(line):
                if escaped:
                    escaped = False
                    continue
                if ch == "\\" and in_str:
                    escaped = True
                    continue
                if ch == '"':
                    in_str = not in_str
                elif not in_str and ch == "/" and i + 1 < len(line) and line[i + 1] == "/":
                    cut_idx = i
                    break
            cleaned_lines.append(line[:cut_idx] if cut_idx is not None else line)
        stripped = "\n".join(cleaned_lines)
        stripped = re.sub(r",(\s*[}\]])", r"\1", stripped)
        data = json.loads(stripped)
        if not isinstance(data, dict):
            raise ValueError(f"{path} root must be a JSON object")
        return data


def backup_file(path: Path, ts: int) -> Optional[Path]:
    if not path.exists():
        return None
    bak = path.with_name(f"{path.name}.bak.{ts}")
    shutil.copy2(path, bak)
    return bak


def atomic_write_text(path: Path, content: str, mode: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, data: Dict[str, Any], mode: Optional[int] = None, indent: int = 2) -> None:
    text = json.dumps(data, indent=indent, ensure_ascii=False) + "\n"
    atomic_write_text(path, text, mode=mode)


def default_vscode_settings_path(home: Path) -> Path:
    if platform.system() == "Darwin":
        return home / "Library" / "Application Support" / "Code" / "User" / "settings.json"
    return home / ".config" / "Code" / "User" / "settings.json"


# ---------------------------------------------------------------------------
# Profile & API Key Resolution
# ---------------------------------------------------------------------------

def load_profile(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Profile not found: {path}")
    data = load_jsonc(path)
    required = ("anthropicBaseUrl", "openaiBaseUrl", "models")
    missing = [k for k in required if not data.get(k)]
    if missing:
        raise ValueError(f"Profile {path} is missing required keys: {', '.join(missing)}")
    models = data["models"]
    if not isinstance(models, dict) or not models.get("sonnet") or not models.get("opus"):
        raise ValueError("Profile 'models' must include at least 'sonnet' and 'opus'")
    return data


def read_existing_local_key(home: Path, isolated_dir: Path, provider_id: str) -> Optional[str]:
    """Silently reuse an existing locally configured key without ever printing it."""
    iso_settings = isolated_dir / "settings.json"
    if iso_settings.exists():
        try:
            d = load_jsonc(iso_settings)
            tok = str(d.get("env", {}).get("ANTHROPIC_AUTH_TOKEN", "")).strip()
            if tok and tok.lower() not in PLACEHOLDER_KEYS:
                return tok
        except Exception:
            pass
    opencode_cfg = home / ".config" / "opencode" / "opencode.json"
    if opencode_cfg.exists():
        try:
            d = load_jsonc(opencode_cfg)
            tok = str(
                d.get("provider", {}).get(provider_id, {}).get("options", {}).get("apiKey", "")
            ).strip()
            if tok and tok.lower() not in PLACEHOLDER_KEYS:
                return tok
        except Exception:
            pass
    return None


def resolve_api_key(
    profile: Dict[str, Any],
    home: Path,
    isolated_dir: Path,
    api_key_env: Optional[str] = None,
    api_key_stdin: bool = False,
    reuse_existing: bool = False,
    dry_run: bool = False,
    allow_missing: bool = False,
) -> Optional[str]:
    env_name = api_key_env or str(profile.get("apiKeyEnv") or DEFAULT_API_KEY_ENV)
    val = os.environ.get(env_name, "").strip()
    if val and val.lower() not in PLACEHOLDER_KEYS:
        return val

    if api_key_stdin:
        stdin_val = sys.stdin.readline().strip()
        if stdin_val and stdin_val.lower() not in PLACEHOLDER_KEYS:
            return stdin_val

    if reuse_existing:
        reused = read_existing_local_key(home, isolated_dir, str(profile.get("providerId") or "company"))
        if reused:
            return reused

    if dry_run or allow_missing:
        return "xxx" if dry_run else None

    if sys.stdin.isatty():
        entered = getpass.getpass(f"Enter gateway API key (or set {env_name}): ").strip()
        if entered and entered.lower() not in PLACEHOLDER_KEYS:
            return entered

    raise ValueError(
        f"Missing gateway API key. Export {env_name}, pass --api-key-stdin, "
        f"or pass --reuse-existing-key."
    )


# ---------------------------------------------------------------------------
# Config Builders & Target Appliers
# ---------------------------------------------------------------------------

UPPERCASE_MODEL_TOKENS = {"gpt", "glm", "qwen", "ai", "api"}


def format_display_name(base_model: str, prefix: str = "") -> str:
    """Convert raw model slug to clean Title-Case display name.

    Examples:
      pool-claude-sonnet-5-5[1m] -> Claude Sonnet 5.5
      claude-opus-5-5            -> Claude Opus 5.5
      gemini-4-neon              -> Gemini 4 Neon
      gemini-4-hydrogen          -> Gemini 4 Hydrogen
      glm-5.4                    -> GLM 5.4
    """
    raw = strip_context_suffix(base_model)
    if prefix and raw.startswith(prefix):
        raw = raw[len(prefix):]
    tokens = [t for t in raw.split("-") if t]
    merged: List[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        # Join consecutive pure-digit version segments (e.g. "5", "5" -> "5.5")
        if tok.isdigit() and i + 1 < len(tokens) and tokens[i + 1].isdigit():
            parts = [tok]
            while i + 1 < len(tokens) and tokens[i + 1].isdigit():
                i += 1
                parts.append(tokens[i])
            merged.append(".".join(parts))
        else:
            low = tok.lower()
            if low in UPPERCASE_MODEL_TOKENS:
                merged.append(low.upper())
            elif re.match(r"^\d", tok):
                merged.append(tok)
            else:
                merged.append(tok[:1].upper() + tok[1:])
        i += 1
    return " ".join(merged)


def resolve_role_model(profile: Dict[str, Any], role: str, tier: str) -> Tuple[str, str]:
    """Return (request_model_with_optional_1m, canonical_display_name) for a role."""
    prefix = str(profile.get("discountPrefix") or "")
    models = profile["models"]
    overrides = profile.get("upstreamOverrides") or {}
    display_overrides = profile.get("displayNames") or {}
    ctx_suffix = str(profile.get("contextSuffix") or "")
    roles_1m = {str(r).lower() for r in (profile.get("context1mRoles") or DEFAULT_CONTEXT_1M_ROLES)}

    fallback_map = {
        "fable": models.get("opus", models["sonnet"]),
        "haiku": models["sonnet"],
        "subagent": models.get("haiku", models["sonnet"]),
        "default": models.get("subagent", models["sonnet"]),
    }
    base = str(models.get(role) or fallback_map.get(role, models["sonnet"]))
    used_override = False
    if tier == "upstream" and isinstance(overrides, dict) and overrides.get(role):
        base = str(overrides[role])
        used_override = True

    if not used_override and isinstance(display_overrides, dict) and display_overrides.get(role):
        display = str(display_overrides[role]).strip()
    else:
        display = format_display_name(base, prefix)
    suffix = ctx_suffix if role in roles_1m else ""
    request_model = format_model_id(base, prefix, tier, suffix)
    return request_model, display


def build_claude_env(profile: Dict[str, Any], api_key: str, tier: str) -> Dict[str, str]:
    sonnet_req, sonnet_name = resolve_role_model(profile, "sonnet", tier)
    opus_req, opus_name = resolve_role_model(profile, "opus", tier)
    fable_req, fable_name = resolve_role_model(profile, "fable", tier)
    haiku_req, haiku_name = resolve_role_model(profile, "haiku", tier)
    subagent_req, _ = resolve_role_model(profile, "subagent", tier)
    default_req, _ = resolve_role_model(profile, "default", tier)

    env: Dict[str, str] = {
        "ANTHROPIC_BASE_URL": normalize_anthropic_base(profile["anthropicBaseUrl"]),
        "ANTHROPIC_AUTH_TOKEN": api_key,
        "ANTHROPIC_MODEL": default_req,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": sonnet_req,
        "ANTHROPIC_DEFAULT_SONNET_MODEL_NAME": sonnet_name,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": opus_req,
        "ANTHROPIC_DEFAULT_OPUS_MODEL_NAME": opus_name,
        "ANTHROPIC_DEFAULT_FABLE_MODEL": fable_req,
        "ANTHROPIC_DEFAULT_FABLE_MODEL_NAME": fable_name,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": haiku_req,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL_NAME": haiku_name,
        "CLAUDE_CODE_SUBAGENT_MODEL": subagent_req,
        "CLAUDE_CODE_AUTO_MODE_SERVER": "0",
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(profile.get("autoCompactWindow", 1000000)),
        "ENABLE_TOOL_SEARCH": "true",
        "NO_PROXY": build_no_proxy(profile),
    }
    if profile.get("disableTelemetry", True):
        env.update(
            {
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "DISABLE_TELEMETRY": "1",
                "DISABLE_ERROR_REPORTING": "1",
                "DISABLE_GROWTHBOOK": "1",
                "DISABLE_AUTOUPDATER": "1",
            }
        )
    return env


def card_names(profile: Dict[str, Any]) -> Tuple[str, str]:
    base = str(profile.get("providerName") or "Gateway").strip()
    disc_lbl = str(profile.get("discountLabel") or "Discount Pool").strip()
    up_lbl = str(profile.get("upstreamLabel") or "Upstream Fallback").strip()
    return f"{base} ({disc_lbl})", f"{base} ({up_lbl})"


def apply_isolated_claude_dir(
    profile: Dict[str, Any],
    api_key: str,
    tier: str,
    isolated_dir: Path,
    home: Path,
    ts: int,
    dry_run: bool,
) -> Dict[str, Any]:
    target = assert_isolated_claude_dir(isolated_dir, home)
    settings_path = target / "settings.json"
    claude_json_path = target / ".claude.json"

    existing_settings = load_jsonc(settings_path) if settings_path.exists() else {}
    existing_settings["env"] = build_claude_env(profile, api_key, tier)

    existing_onboarding = load_jsonc(claude_json_path) if claude_json_path.exists() else {}
    existing_onboarding["hasCompletedOnboarding"] = True

    if not dry_run:
        target.mkdir(parents=True, exist_ok=True)
        os.chmod(target, 0o700)
        backup_file(settings_path, ts)
        atomic_write_json(settings_path, existing_settings, mode=0o600)
        atomic_write_json(claude_json_path, existing_onboarding, mode=0o600)

    return {
        "target": "isolated-claude-dir",
        "dir": str(target),
        "tier": tier,
        "settings": mask_secrets(existing_settings),
    }


def apply_ccswitch(
    profile: Dict[str, Any],
    api_key: str,
    tier: str,
    isolated_dir: Path,
    home: Path,
    ts: int,
    dry_run: bool,
) -> Dict[str, Any]:
    target_iso = assert_isolated_claude_dir(isolated_dir, home)
    iso_result = apply_isolated_claude_dir(profile, api_key, tier, target_iso, home, ts, dry_run)

    cc_dir = home / ".cc-switch"
    cc_settings_path = cc_dir / "settings.json"
    cc_db_path = cc_dir / "cc-switch.db"
    disc_name, up_name = card_names(profile)
    has_discount = bool(str(profile.get("discountPrefix") or "").strip())

    active_provider_id: Optional[str] = None
    db_updated = False

    if cc_db_path.exists():
        if not dry_run:
            backup_file(cc_db_path, ts)
            conn = sqlite3.connect(str(cc_db_path))
            try:
                cur = conn.cursor()
                tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "providers" in tables:
                    cols = {r[1] for r in cur.execute("PRAGMA table_info(providers)").fetchall()}
                    existing = cur.execute(
                        "SELECT id, name, meta FROM providers WHERE app_type='claude'"
                    ).fetchall()
                    by_name = {name: (pid, meta) for pid, name, meta in existing}

                    disable_balance = bool(profile.get("disableBalanceQuery", True))

                    def sanitize_meta(existing_meta: Optional[str]) -> str:
                        try:
                            meta_obj = json.loads(existing_meta) if existing_meta else {}
                            if not isinstance(meta_obj, dict):
                                meta_obj = {}
                        except json.JSONDecodeError:
                            meta_obj = {}
                        meta_obj.setdefault("apiFormat", "anthropic")
                        meta_obj.setdefault("commonConfigEnabled", True)
                        if disable_balance and isinstance(meta_obj.get("usage_script"), dict):
                            meta_obj["usage_script"]["enabled"] = False
                        return json.dumps(meta_obj, ensure_ascii=False)

                    def upsert_card(card_name: str, card_tier: str, is_active: bool) -> str:
                        env_cfg = {"env": build_claude_env(profile, api_key, card_tier)}
                        cfg_json = json.dumps(env_cfg, ensure_ascii=False)
                        if card_name in by_name:
                            pid, old_meta = by_name[card_name]
                            if "meta" in cols:
                                cur.execute(
                                    "UPDATE providers SET settings_config=?, meta=?, is_current=? WHERE id=? AND app_type='claude'",
                                    (cfg_json, sanitize_meta(old_meta), 1 if is_active else 0, pid),
                                )
                            else:
                                cur.execute(
                                    "UPDATE providers SET settings_config=?, is_current=? WHERE id=? AND app_type='claude'",
                                    (cfg_json, 1 if is_active else 0, pid),
                                )
                            return pid
                        pid = str(uuid.uuid4())
                        default_meta = sanitize_meta(None)
                        insert_cols = ["id", "app_type", "name", "settings_config", "is_current"]
                        insert_vals: List[Any] = [pid, "claude", card_name, cfg_json, 1 if is_active else 0]
                        if "category" in cols:
                            insert_cols.append("category")
                            insert_vals.append("custom")
                        if "created_at" in cols:
                            insert_cols.append("created_at")
                            insert_vals.append(ts * 1000)
                        if "meta" in cols:
                            insert_cols.append("meta")
                            insert_vals.append(default_meta)
                        if "in_failover_queue" in cols:
                            insert_cols.append("in_failover_queue")
                            insert_vals.append(0)
                        placeholders = ",".join("?" for _ in insert_cols)
                        cur.execute(
                            f"INSERT INTO providers ({','.join(insert_cols)}) VALUES ({placeholders})",
                            insert_vals,
                        )
                        return pid

                    cur.execute("UPDATE providers SET is_current=0 WHERE app_type='claude'")
                    if has_discount:
                        disc_id = upsert_card(disc_name, "discount", tier == "discount")
                        up_id = upsert_card(up_name, "upstream", tier == "upstream")
                        active_provider_id = disc_id if tier == "discount" else up_id
                    else:
                        active_provider_id = upsert_card(up_name, "upstream", True)
                    conn.commit()
                    db_updated = True
            finally:
                conn.close()
        else:
            db_updated = True

    settings_updated = False
    if cc_dir.exists() or cc_settings_path.exists():
        cc_settings = load_jsonc(cc_settings_path) if cc_settings_path.exists() else {}
        cc_settings["claudeConfigDir"] = str(target_iso)
        cc_settings["enableClaudePluginIntegration"] = True
        if active_provider_id:
            cc_settings["currentProviderClaude"] = active_provider_id
        if not dry_run:
            backup_file(cc_settings_path, ts)
            atomic_write_json(cc_settings_path, cc_settings)
        settings_updated = True

    return {
        "target": "ccswitch",
        "isolatedDir": iso_result["dir"],
        "ccSwitchSettingsUpdated": settings_updated,
        "ccSwitchDbUpdated": db_updated,
        "cards": [disc_name, up_name] if has_discount else [up_name],
        "activeTier": tier,
    }


def render_vscode_wrapper(isolated_dir: Path) -> str:
    """Generate a zero-dep POSIX sh L1 isolation wrapper for claudeCode.claudeProcessWrapper.

    Guarantees:
      1. Pins CLAUDE_CONFIG_DIR to isolated_dir.
      2. Clears leaked personal subscription proxy env vars (HTTP(S)_PROXY / ALL_PROXY).
      3. When cwd == $HOME, narrows --setting-sources to 'user' so $HOME/.claude/settings.json
         can never be loaded as a project-level config even if $HOME is accidentally opened.
    """
    escaped_dir = str(isolated_dir).replace("'", "'\"'\"'")
    return (
        "#!/usr/bin/env sh\n"
        "# Generated by agent-gateway-kit — L1 isolation wrapper for VS Code claudeCode.claudeProcessWrapper.\n"
        "set -eu\n\n"
        f"export CLAUDE_CONFIG_DIR='{escaped_dir}'\n"
        "unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy\n\n"
        'if [ "$#" -lt 1 ]; then\n'
        '  echo "claude-gateway-wrapper: missing Claude executable argument" >&2\n'
        "  exit 2\n"
        "fi\n"
        'BIN="$1"\n'
        "shift\n\n"
        'CUR_DIR=$(pwd -P 2>/dev/null || pwd)\n'
        'HOME_DIR=$(CDPATH= cd -- "${HOME}" 2>/dev/null && pwd -P || printf \'%s\' "${HOME}")\n\n'
        'if [ "${CUR_DIR}" = "${HOME_DIR}" ]; then\n'
        '  n="$#"\n'
        "  replace_next=0\n"
        '  while [ "$n" -gt 0 ]; do\n'
        '    arg="$1"\n'
        "    shift\n"
        '    if [ "${replace_next}" -eq 1 ]; then\n'
        '      set -- "$@" "user"\n'
        "      replace_next=0\n"
        "    else\n"
        '      case "${arg}" in\n'
        "        --setting-sources=*)\n"
        '          set -- "$@" "--setting-sources=user"\n'
        "          ;;\n"
        "        --setting-sources)\n"
        '          set -- "$@" "--setting-sources"\n'
        "          replace_next=1\n"
        "          ;;\n"
        "        *)\n"
        '          set -- "$@" "${arg}"\n'
        "          ;;\n"
        "      esac\n"
        "    fi\n"
        '    n=$((n - 1))\n'
        "  done\n"
        "fi\n\n"
        'exec "${BIN}" "$@"\n'
    )


def render_macos_vscode_launcher(isolated_dir: Path, default_workspace: Optional[Path] = None) -> Tuple[str, str]:
    """Return (launch_script, Info.plist) for ~/Applications/VS Code (Gateway).app."""
    esc_iso = str(isolated_dir).replace("'", "'\"'\"'")
    ws_body = "  :\n"
    if default_workspace is not None:
        esc_ws = str(default_workspace).replace("'", "'\"'\"'")
        ws_body = f"  set -- '{esc_ws}'\n"

    script = (
        "#!/usr/bin/env sh\n"
        "# Generated by agent-gateway-kit — launches VS Code with CLAUDE_CONFIG_DIR on the Extension Host\n"
        "# so even Recent sessions / local history stay 100% isolated from ~/.claude.\n"
        "set -eu\n\n"
        f"export CLAUDE_CONFIG_DIR='{esc_iso}'\n"
        "unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy\n\n"
        'if [ "$#" -eq 0 ]; then\n'
        f"{ws_body}"
        "fi\n"
        'exec open --env "CLAUDE_CONFIG_DIR=${CLAUDE_CONFIG_DIR}" -a "/Applications/Visual Studio Code.app" "$@"\n'
    )

    plist = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        "  <key>CFBundleName</key>\n"
        "  <string>VS Code (Gateway)</string>\n"
        "  <key>CFBundleDisplayName</key>\n"
        "  <string>VS Code (Gateway)</string>\n"
        "  <key>CFBundleIdentifier</key>\n"
        "  <string>com.agent-gateway-kit.vscode-launcher</string>\n"
        "  <key>CFBundleVersion</key>\n"
        "  <string>1.0.0</string>\n"
        "  <key>CFBundleShortVersionString</key>\n"
        "  <string>1.0.0</string>\n"
        "  <key>CFBundleExecutable</key>\n"
        "  <string>launch</string>\n"
        "  <key>CFBundlePackageType</key>\n"
        "  <string>APPL</string>\n"
        "  <key>CFBundleIconFile</key>\n"
        "  <string>Code.icns</string>\n"
        "  <key>LSUIElement</key>\n"
        "  <true/>\n"
        "</dict>\n"
        "</plist>\n"
    )
    return script, plist


def install_macos_vscode_launcher(
    home: Path,
    isolated_dir: Path,
    default_workspace: Optional[Path] = None,
) -> Path:
    """Create ~/Applications/VS Code (Gateway).app so Spotlight/Dock launches inherit CLAUDE_CONFIG_DIR."""
    app_dir = home / "Applications" / "VS Code (Gateway).app"
    macos_dir = app_dir / "Contents" / "MacOS"
    res_dir = app_dir / "Contents" / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)

    script, plist = render_macos_vscode_launcher(isolated_dir, default_workspace)
    atomic_write_text(macos_dir / "launch", script, mode=0o755)
    atomic_write_text(app_dir / "Contents" / "Info.plist", plist, mode=0o644)

    vscode_icon = Path("/Applications/Visual Studio Code.app/Contents/Resources/Code.icns")
    if vscode_icon.exists():
        shutil.copy2(vscode_icon, res_dir / "Code.icns")
    return app_dir


def launch_vscode_workspace(workspace_dir: Path, isolated_dir: Path) -> bool:
    """Open workspace_dir in VS Code with CLAUDE_CONFIG_DIR injected into the Extension Host."""
    workspace_dir.mkdir(parents=True, exist_ok=True)
    if platform.system() == "Darwin" and Path("/Applications/Visual Studio Code.app").exists():
        proc = subprocess.run(
            [
                "open",
                "--env",
                f"CLAUDE_CONFIG_DIR={isolated_dir}",
                "-a",
                "/Applications/Visual Studio Code.app",
                str(workspace_dir),
            ],
            capture_output=True,
            check=False,
        )
        return proc.returncode == 0
    code_cli = shutil.which("code")
    if code_cli:
        env = {**os.environ, "CLAUDE_CONFIG_DIR": str(isolated_dir)}
        for pvar in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env.pop(pvar, None)
        proc = subprocess.run([code_cli, str(workspace_dir)], env=env, capture_output=True, check=False)
        return proc.returncode == 0
    return False


def apply_vscode(
    isolated_dir: Path,
    home: Path,
    vscode_settings_override: Optional[str],
    ts: int,
    dry_run: bool,
    open_workspace: Optional[str] = None,
) -> Dict[str, Any]:
    target_iso = assert_isolated_claude_dir(isolated_dir, home)
    wrapper_path = target_iso / "bin" / "claude-gateway-wrapper.sh"
    vsc_path = (
        expand_under_home(vscode_settings_override, home)
        if vscode_settings_override
        else default_vscode_settings_path(home)
    )
    data = load_jsonc(vsc_path) if vsc_path.exists() else {}
    env_list = data.get("claudeCode.environmentVariables")
    if not isinstance(env_list, list):
        env_list = []
    # Preserve unrelated env entries; update or append CLAUDE_CONFIG_DIR
    filtered = [
        item
        for item in env_list
        if not (isinstance(item, dict) and item.get("name") == "CLAUDE_CONFIG_DIR")
    ]
    filtered.append({"name": "CLAUDE_CONFIG_DIR", "value": str(target_iso)})
    data["claudeCode.environmentVariables"] = filtered
    data["claudeCode.claudeProcessWrapper"] = str(wrapper_path)
    data["claudeCode.disableLoginPrompt"] = True
    data["claudeCode.hideOnboarding"] = True
    data.setdefault("window.restoreWindows", "all")

    workspace_path: Optional[Path] = None
    workspace_opened = False
    launcher_app: Optional[Path] = None
    if open_workspace:
        workspace_path = expand_under_home(open_workspace, home)
        if workspace_path == home.resolve():
            raise ValueError("Refusing to use $HOME as defaultWorkspace; pick a dedicated subfolder (e.g. ~/workspace).")

    if not dry_run:
        atomic_write_text(wrapper_path, render_vscode_wrapper(target_iso), mode=0o700)
        backup_file(vsc_path, ts)
        atomic_write_json(vsc_path, data, indent=4)
        if platform.system() == "Darwin":
            launcher_app = install_macos_vscode_launcher(home, target_iso, workspace_path)
        if workspace_path is not None:
            workspace_opened = launch_vscode_workspace(workspace_path, target_iso)

    result: Dict[str, Any] = {
        "target": "vscode",
        "settingsPath": str(vsc_path),
        "CLAUDE_CONFIG_DIR": str(target_iso),
        "claudeProcessWrapper": str(wrapper_path),
        "disableLoginPrompt": True,
        "hideOnboarding": True,
    }
    if launcher_app is not None:
        result["macosLauncherApp"] = str(launcher_app)
    if workspace_path is not None:
        result["defaultWorkspace"] = str(workspace_path)
        result["workspaceOpened"] = workspace_opened
    return result


def apply_opencode(
    profile: Dict[str, Any],
    api_key: str,
    tier: str,
    home: Path,
    ts: int,
    dry_run: bool,
) -> Dict[str, Any]:
    oc_path = home / ".config" / "opencode" / "opencode.json"
    data = load_jsonc(oc_path) if oc_path.exists() else {"$schema": "https://opencode.ai/config.json"}
    providers = data.setdefault("provider", {})
    if not isinstance(providers, dict):
        providers = {}
        data["provider"] = providers

    provider_id = str(profile.get("providerId") or "company").strip()
    prefix = str(profile.get("discountPrefix") or "")
    models_cfg = profile["models"]

    registered: Dict[str, Any] = {}
    unique_base_models: List[str] = []
    for role in ("sonnet", "opus", "fable", "haiku", "subagent", "default", "longContext", "fast"):
        m = models_cfg.get(role)
        if m:
            base = strip_context_suffix(str(m))
            if prefix and base.startswith(prefix):
                base = base[len(prefix):]
            if base not in unique_base_models:
                unique_base_models.append(base)

    for base in unique_base_models:
        pretty = format_display_name(base, prefix)
        spec = {
            "name": pretty,
            "limit": {"context": 1000000, "output": 128000},
            "modalities": {"input": ["text", "image", "pdf"], "output": ["text"]},
            "reasoning": True,
        }
        if prefix:
            disc_id = f"{prefix}{base}"
            registered[disc_id] = {**spec, "name": f"{pretty} ({profile.get('discountLabel', 'Discount')})"}
        registered[base] = spec

    providers[provider_id] = {
        "npm": "@ai-sdk/anthropic",
        "options": {
            "baseURL": normalize_anthropic_v1_base(profile["anthropicBaseUrl"]),
            "apiKey": api_key,
        },
        "models": registered,
    }
    default_sonnet = format_model_id(models_cfg["sonnet"], prefix, tier, "")
    data["model"] = f"{provider_id}/{default_sonnet}"

    if not dry_run:
        backup_file(oc_path, ts)
        atomic_write_json(oc_path, data, mode=0o600)

    return {
        "target": "opencode",
        "configPath": str(oc_path),
        "providerId": provider_id,
        "baseURL": normalize_anthropic_v1_base(profile["anthropicBaseUrl"]),
        "defaultModel": data["model"],
        "registeredModels": list(registered.keys()),
    }


def apply_codex(
    profile: Dict[str, Any],
    api_key: str,
    tier: str,
    home: Path,
    ts: int,
    dry_run: bool,
) -> Dict[str, Any]:
    codex_path = home / ".codex" / "config.toml"
    provider_id = re.sub(r"[^a-zA-Z0-9_-]", "_", str(profile.get("providerId") or "company"))
    prefix = str(profile.get("discountPrefix") or "")
    models_cfg = profile["models"]
    codex_model = format_model_id(
        models_cfg.get("codex", models_cfg["sonnet"]), prefix, tier, ""
    )
    openai_base = normalize_openai_v1_base(profile["openaiBaseUrl"])

    existing = codex_path.read_text(encoding="utf-8") if codex_path.exists() else ""

    # Replace or prepend top-level model & model_provider cleanly
    def upsert_top_key(text: str, key: str, value: str) -> str:
        lines = text.splitlines()
        first_section = next((i for i, ln in enumerate(lines) if ln.strip().startswith("[")), len(lines))
        pat = re.compile(rf"^\s*{re.escape(key)}\s*=")
        for i in range(first_section):
            if pat.match(lines[i]):
                lines[i] = f'{key} = "{value}"'
                return "\n".join(lines) + ("\n" if lines else "")
        lines.insert(0, f'{key} = "{value}"')
        return "\n".join(lines) + "\n"

    updated = upsert_top_key(existing, "model", codex_model)
    updated = upsert_top_key(updated, "model_provider", provider_id)

    section_header = f"[model_providers.{provider_id}]"
    section_block = (
        f"{section_header}\n"
        f'name = "{profile.get("providerName", provider_id)}"\n'
        f'base_url = "{openai_base}"\n'
        f'wire_api = "responses"\n'
        f"requires_openai_auth = true\n"
        f'experimental_bearer_token = "{api_key}"\n'
    )

    lines = updated.splitlines()
    start_idx = next((i for i, ln in enumerate(lines) if ln.strip() == section_header), None)
    if start_idx is not None:
        end_idx = next(
            (i for i in range(start_idx + 1, len(lines)) if lines[i].strip().startswith("[")),
            len(lines),
        )
        new_lines = lines[:start_idx] + section_block.strip().splitlines() + [""] + lines[end_idx:]
        updated = "\n".join(new_lines).rstrip() + "\n"
    else:
        updated = updated.rstrip() + ("\n\n" if updated.strip() else "") + section_block

    if not dry_run:
        backup_file(codex_path, ts)
        atomic_write_text(codex_path, updated, mode=0o600)

    return {
        "target": "codex",
        "configPath": str(codex_path),
        "providerId": provider_id,
        "baseUrl": openai_base,
        "model": codex_model,
        "authJsonUntouched": True,
    }


# ---------------------------------------------------------------------------
# Commands: init, apply, switch, doctor
# ---------------------------------------------------------------------------

def cmd_init(args: argparse.Namespace) -> int:
    home = resolve_home(args.home)
    out_path = expand_under_home(args.output, home)
    interactive = sys.stdin.isatty() and not args.non_interactive

    def ask(label: str, default: str, override: Optional[str]) -> str:
        if override is not None:
            return override.strip()
        if not interactive:
            return default
        val = input(f"{label} [{default}]: ").strip()
        return val or default

    provider_name = ask("Provider display name", "Company", args.provider_name)
    provider_id = ask("Provider ID (lowercase)", re.sub(r"[^a-z0-9_-]", "-", provider_name.lower()), args.provider_id)
    anthropic_url = normalize_anthropic_base(
        ask("Anthropic base URL (no /v1)", "https://gateway.example.com/anthropic", args.anthropic_url)
    )
    openai_url = normalize_openai_v1_base(
        ask("OpenAI base URL (with /v1)", "https://gateway.example.com/openai/v1", args.openai_url)
    )
    discount_prefix = ask("Discount pool model prefix (blank if none)", "pool-", args.discount_prefix)
    sonnet = ask("Primary Sonnet model ID (without prefix)", "claude-sonnet-5-5", args.sonnet)
    opus = ask("Flagship Opus model ID (without prefix)", "claude-opus-5-5", args.opus)
    fable = ask("Fable / secondary flagship model ID", "gemini-4-neon", args.fable)
    haiku = ask("Haiku / subagent / default fallback model ID", "gemini-4-hydrogen", args.haiku)
    isolated_dir = ask("Isolated Claude config dir (NEVER ~/.claude)", DEFAULT_ISOLATED_DIR, args.isolated_claude_dir)
    assert_isolated_claude_dir(expand_under_home(isolated_dir, home), home)

    parsed_host = urllib.parse.urlparse(anthropic_url).hostname or ""
    no_proxy = [parsed_host] if parsed_host else []
    parts = parsed_host.split(".")
    if len(parts) >= 2:
        no_proxy.append("." + ".".join(parts[-2:]))

    profile = {
        "providerName": provider_name,
        "providerId": provider_id,
        "anthropicBaseUrl": anthropic_url,
        "openaiBaseUrl": openai_url,
        "apiKeyEnv": args.api_key_env or DEFAULT_API_KEY_ENV,
        "discountPrefix": discount_prefix,
        "discountLabel": "Discount Pool",
        "upstreamLabel": "Upstream Fallback",
        "isolatedClaudeDir": isolated_dir,
        "noProxyDomains": no_proxy,
        "models": {
            "sonnet": sonnet,
            "opus": opus,
            "fable": fable,
            "haiku": haiku,
            "subagent": haiku,
            "default": haiku,
            "fast": args.fast or "glm-5.4",
        },
        "upstreamOverrides": {
            "fable": opus,
        },
        "displayNames": {
            "sonnet": format_display_name(sonnet, discount_prefix),
            "opus": format_display_name(opus, discount_prefix),
            "fable": format_display_name(fable, discount_prefix),
            "haiku": format_display_name(haiku, discount_prefix),
        },
        "context1mRoles": list(DEFAULT_CONTEXT_1M_ROLES),
        "contextSuffix": args.context_suffix,
        "autoCompactWindow": 1000000,
        "disableTelemetry": True,
        "disableBalanceQuery": True,
    }
    atomic_write_json(out_path, profile)
    print(f"Created gateway profile: {out_path}")
    print(f"Next: export {profile['apiKeyEnv']}=<your-key> && python3 scripts/gateway_setup.py apply --profile {out_path}")
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    home = resolve_home(args.home)
    profile = load_profile(expand_under_home(args.profile, home))
    isolated_dir = expand_under_home(
        args.isolated_claude_dir or str(profile.get("isolatedClaudeDir") or DEFAULT_ISOLATED_DIR),
        home,
    )
    assert_isolated_claude_dir(isolated_dir, home)

    targets = [t.strip().lower() for t in args.targets.split(",") if t.strip()]
    if "all" in targets:
        targets = ["ccswitch", "vscode", "opencode", "codex"]
    valid_targets = {"ccswitch", "vscode", "opencode", "codex"}
    unknown = [t for t in targets if t not in valid_targets]
    if unknown:
        raise ValueError(f"Unknown targets: {', '.join(unknown)}. Valid: {', '.join(sorted(valid_targets))}")

    needs_key = any(t in {"ccswitch", "opencode", "codex"} for t in targets)
    api_key = (
        resolve_api_key(
            profile,
            home=home,
            isolated_dir=isolated_dir,
            api_key_env=args.api_key_env,
            api_key_stdin=args.api_key_stdin,
            reuse_existing=args.reuse_existing_key,
            dry_run=args.dry_run,
        )
        if needs_key
        else ""
    )

    ts = int(time.time())
    results: List[Dict[str, Any]] = []
    if "ccswitch" in targets:
        results.append(apply_ccswitch(profile, api_key or "", args.tier, isolated_dir, home, ts, args.dry_run))
    if "vscode" in targets:
        ws = args.open_workspace or (str(profile.get("defaultWorkspace") or "").strip() or None)
        # Do not spawn desktop GUI apps during hermetic --home test runs unless explicitly requested
        if args.home is not None and not args.open_workspace:
            ws = None
        results.append(apply_vscode(isolated_dir, home, args.vscode_settings, ts, args.dry_run, open_workspace=ws))
    if "opencode" in targets:
        results.append(apply_opencode(profile, api_key or "", args.tier, home, ts, args.dry_run))
    if "codex" in targets:
        results.append(apply_codex(profile, api_key or "", args.tier, home, ts, args.dry_run))

    summary = {
        "mode": "dry-run" if args.dry_run else "applied",
        "tier": args.tier,
        "officialClaudeDirUntouched": str(home / ".claude"),
        "results": results,
    }
    print(json.dumps(mask_secrets(summary), indent=2, ensure_ascii=False))
    return 0


def cmd_switch(args: argparse.Namespace) -> int:
    home = resolve_home(args.home)
    profile = load_profile(expand_under_home(args.profile, home))
    isolated_dir = expand_under_home(
        args.isolated_claude_dir or str(profile.get("isolatedClaudeDir") or DEFAULT_ISOLATED_DIR),
        home,
    )
    assert_isolated_claude_dir(isolated_dir, home)

    if args.tier == "discount" and not str(profile.get("discountPrefix") or "").strip():
        raise ValueError("Profile has no discountPrefix configured; cannot switch to discount tier.")

    api_key = resolve_api_key(
        profile,
        home=home,
        isolated_dir=isolated_dir,
        api_key_env=args.api_key_env,
        reuse_existing=True,
        dry_run=args.dry_run,
    )
    ts = int(time.time())
    results = [apply_ccswitch(profile, api_key or "", args.tier, isolated_dir, home, ts, args.dry_run)]
    if (home / ".config" / "opencode" / "opencode.json").exists():
        results.append(apply_opencode(profile, api_key or "", args.tier, home, ts, args.dry_run))

    print(
        json.dumps(
            mask_secrets({"mode": "dry-run" if args.dry_run else "switched", "tier": args.tier, "results": results}),
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    home = resolve_home(args.home)
    profile = load_profile(expand_under_home(args.profile, home))
    isolated_dir = expand_under_home(
        args.isolated_claude_dir or str(profile.get("isolatedClaudeDir") or DEFAULT_ISOLATED_DIR),
        home,
    )
    assert_isolated_claude_dir(isolated_dir, home)

    checks: List[Dict[str, Any]] = []
    failed = False

    def record(name: str, ok: bool, detail: str) -> None:
        nonlocal failed
        if not ok:
            failed = True
        checks.append({"check": name, "ok": ok, "detail": detail})

    # 1. Isolation check: official ~/.claude must not have gateway URL
    expected_anth = normalize_anthropic_base(profile["anthropicBaseUrl"])
    official_settings = home / ".claude" / "settings.json"
    if official_settings.exists():
        try:
            off_env = load_jsonc(official_settings).get("env", {})
            off_url = str(off_env.get("ANTHROPIC_BASE_URL", "")).strip()
            record(
                "official_claude_untouched",
                off_url != expected_anth,
                "~/.claude/settings.json is separate from gateway" if off_url != expected_anth else "~/.claude points to gateway!",
            )
        except Exception as exc:
            record("official_claude_untouched", True, f"~/.claude/settings.json unread ({exc})")
    else:
        record("official_claude_untouched", True, "~/.claude/settings.json not present")

    # 2. Isolated dir check
    iso_settings = isolated_dir / "settings.json"
    iso_onboarding = isolated_dir / ".claude.json"
    if iso_settings.exists():
        env = load_jsonc(iso_settings).get("env", {})
        actual_url = str(env.get("ANTHROPIC_BASE_URL", ""))
        url_ok = actual_url == expected_anth and not actual_url.endswith("/v1")
        record("isolated_claude_settings", url_ok, f"base_url={actual_url}, model={env.get('ANTHROPIC_MODEL')}")
    else:
        record("isolated_claude_settings", False, f"Missing {iso_settings}")

    onboard_ok = iso_onboarding.exists() and bool(load_jsonc(iso_onboarding).get("hasCompletedOnboarding"))
    record("isolated_onboarding_bypass", onboard_ok, f"{iso_onboarding} hasCompletedOnboarding={onboard_ok}")

    # 3. CC Switch settings check
    cc_settings_path = home / ".cc-switch" / "settings.json"
    if cc_settings_path.exists():
        ccs = load_jsonc(cc_settings_path)
        cc_ok = (
            Path(str(ccs.get("claudeConfigDir", ""))).expanduser().resolve() == isolated_dir
            and bool(ccs.get("enableClaudePluginIntegration"))
        )
        record(
            "ccswitch_isolation",
            cc_ok,
            f"claudeConfigDir={ccs.get('claudeConfigDir')}, enableClaudePluginIntegration={ccs.get('enableClaudePluginIntegration')}",
        )
    else:
        record("ccswitch_isolation", True, "~/.cc-switch/settings.json not installed (skipped)")

    # 4. VS Code check
    vsc_path = (
        expand_under_home(args.vscode_settings, home)
        if args.vscode_settings
        else default_vscode_settings_path(home)
    )
    if vsc_path.exists():
        vsc = load_jsonc(vsc_path)
        entries = vsc.get("claudeCode.environmentVariables", [])
        val = next((e.get("value") for e in entries if isinstance(e, dict) and e.get("name") == "CLAUDE_CONFIG_DIR"), None)
        vsc_ok = val is not None and Path(str(val)).expanduser().resolve() == isolated_dir
        record("vscode_claude_config_dir", vsc_ok, f"CLAUDE_CONFIG_DIR={val}")

        expected_wrapper = (isolated_dir / "bin" / "claude-gateway-wrapper.sh").resolve()
        actual_wrapper = vsc.get("claudeCode.claudeProcessWrapper")
        wrapper_ok = (
            actual_wrapper is not None
            and Path(str(actual_wrapper)).expanduser().resolve() == expected_wrapper
            and expected_wrapper.exists()
            and os.access(expected_wrapper, os.X_OK)
        )
        record(
            "vscode_l1_wrapper",
            wrapper_ok,
            f"claudeProcessWrapper={actual_wrapper}" + (" (executable OK)" if wrapper_ok else " (missing or not wired)"),
        )
    else:
        record("vscode_claude_config_dir", True, f"{vsc_path} not found (skipped)")

    # 4.5. Claude Shield version check (v5.1.18+ required for fail-closed custom gateway exemption)
    shield_candidates = [home / ".local" / "bin" / "claude-shield-core"]
    if args.home is None:
        which_shield = shutil.which("claude-shield-core")
        if which_shield:
            shield_candidates.append(Path(which_shield))
    shield_bin = next((c for c in shield_candidates if c.exists() and os.access(c, os.X_OK)), None)
    if shield_bin is not None:
        try:
            proc = subprocess.run(
                [str(shield_bin), "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            ver_out = (proc.stdout or proc.stderr).strip()
            ver = parse_semver(ver_out)
            if ver is None:
                record("claude_shield_version", True, f"Unrecognized version string: {ver_out}")
            elif ver >= MIN_CLAUDE_SHIELD_VERSION:
                record("claude_shield_version", True, f"claude-shield-core {ver[0]}.{ver[1]}.{ver[2]} (>= 5.1.18 OK)")
            else:
                record(
                    "claude_shield_version",
                    False,
                    f"claude-shield-core {ver[0]}.{ver[1]}.{ver[2]} < 5.1.18 will SIGKILL isolated VS Code Claude processes; upgrade Claude Shield to v5.1.18+",
                )
        except OSError as exc:
            record("claude_shield_version", True, f"Skipped Claude Shield check ({exc})")

    # 5. DNS / Fake-IP check & Live /v1/models check
    if not args.offline:
        host = urllib.parse.urlparse(profile["openaiBaseUrl"]).hostname or ""
        try:
            infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            ips = sorted({info[4][0] for info in infos})
            hijacked = [ip for ip in ips if is_fake_ip(ip)]
            record(
                "dns_fake_ip_check",
                not hijacked,
                f"{host} -> {', '.join(ips)}" + (" (FAKE-IP 198.18.0.0/15 detected!)" if hijacked else " (clean)"),
            )
        except OSError as exc:
            record("dns_fake_ip_check", False, f"DNS resolution failed for {host}: {exc}")

        api_key = resolve_api_key(
            profile,
            home=home,
            isolated_dir=isolated_dir,
            api_key_env=args.api_key_env,
            reuse_existing=True,
            allow_missing=True,
        )
        if api_key:
            models_url = f"{normalize_openai_v1_base(profile['openaiBaseUrl'])}/models"
            req = urllib.request.Request(models_url, headers={"Authorization": f"Bearer {api_key}"})
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    available = {m.get("id") for m in payload.get("data", []) if isinstance(m, dict)}
                    prefix = str(profile.get("discountPrefix") or "")
                    wanted = [
                        format_model_id(profile["models"]["sonnet"], prefix, "discount", ""),
                        format_model_id(profile["models"]["opus"], prefix, "discount", ""),
                        format_model_id(profile["models"]["sonnet"], prefix, "upstream", ""),
                    ]
                    missing = [m for m in dict.fromkeys(wanted) if m not in available]
                    record(
                        "gateway_models_live",
                        resp.status == 200 and not missing,
                        f"HTTP {resp.status}, total={len(available)}, missing={missing}",
                    )
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                record("gateway_models_live", False, f"Request failed: {exc}")
        else:
            record("gateway_models_live", False, "No API key available to query /v1/models")

    print(json.dumps({"ok": not failed, "checks": checks}, indent=2, ensure_ascii=False))
    return 0 if not failed else 1


# ---------------------------------------------------------------------------
# CLI Parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gateway_setup.py",
        description="Universal AI gateway setup & zero-pollution isolation CLI (agent-gateway-kit).",
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Create a local gateway profile JSON (no plaintext API key stored)")
    p_init.add_argument("--output", default="~/.config/agent-gateway-kit/profile.json")
    p_init.add_argument("--home", default=None, help="Override $HOME (mainly for testing)")
    p_init.add_argument("--non-interactive", action="store_true")
    p_init.add_argument("--provider-name", default=None)
    p_init.add_argument("--provider-id", default=None)
    p_init.add_argument("--anthropic-url", default=None)
    p_init.add_argument("--openai-url", default=None)
    p_init.add_argument("--discount-prefix", default=None)
    p_init.add_argument("--sonnet", default=None)
    p_init.add_argument("--opus", default=None)
    p_init.add_argument("--fable", default=None)
    p_init.add_argument("--haiku", default=None)
    p_init.add_argument("--fast", default=None)
    p_init.add_argument("--context-suffix", default="[1m]")
    p_init.add_argument("--isolated-claude-dir", default=None)
    p_init.add_argument("--api-key-env", default=DEFAULT_API_KEY_ENV)
    p_init.set_defaults(func=cmd_init)

    p_apply = sub.add_parser("apply", help="Apply gateway profile to selected local tools")
    p_apply.add_argument("--profile", required=True, help="Path to gateway profile JSON")
    p_apply.add_argument("--targets", default="ccswitch,vscode,opencode", help="Comma list: ccswitch,vscode,opencode,codex,all")
    p_apply.add_argument("--tier", choices=["discount", "upstream"], default="discount")
    p_apply.add_argument("--isolated-claude-dir", default=None)
    p_apply.add_argument("--vscode-settings", default=None)
    p_apply.add_argument("--open-workspace", default=None, help="Open this non-$HOME workspace folder in VS Code after apply")
    p_apply.add_argument("--api-key-env", default=None)
    p_apply.add_argument("--api-key-stdin", action="store_true", help="Read API key from stdin (shell-history safe)")
    p_apply.add_argument("--reuse-existing-key", action="store_true", help="Reuse key already present in isolated/opencode config")
    p_apply.add_argument("--dry-run", action="store_true", help="Preview changes with zero file writes")
    p_apply.add_argument("--home", default=None, help="Override $HOME (mainly for testing)")
    p_apply.set_defaults(func=cmd_apply)

    p_sw = sub.add_parser("switch", help="Switch active tier (discount <-> upstream) in one command")
    p_sw.add_argument("--profile", required=True)
    p_sw.add_argument("--tier", choices=["discount", "upstream"], required=True)
    p_sw.add_argument("--isolated-claude-dir", default=None)
    p_sw.add_argument("--api-key-env", default=None)
    p_sw.add_argument("--dry-run", action="store_true")
    p_sw.add_argument("--home", default=None)
    p_sw.set_defaults(func=cmd_switch)

    p_doc = sub.add_parser("doctor", help="Run read-only isolation, Fake-IP, and /v1/models checks")
    p_doc.add_argument("--profile", required=True)
    p_doc.add_argument("--isolated-claude-dir", default=None)
    p_doc.add_argument("--vscode-settings", default=None)
    p_doc.add_argument("--api-key-env", default=None)
    p_doc.add_argument("--offline", action="store_true", help="Skip DNS and live /v1/models network checks")
    p_doc.add_argument("--home", default=None)
    p_doc.set_defaults(func=cmd_doctor)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
