#!/usr/bin/env python3
"""Tiered proof suite (T0 / T1 / T2) for agent-gateway-kit."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import gateway_setup as gs  # noqa: E402


def run_cli(argv: list[str], env_extra: dict[str, str] | None = None) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    old_env = os.environ.copy()
    try:
        if env_extra:
            os.environ.update(env_extra)
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            code = gs.main(argv)
        return code, stdout_buf.getvalue(), stderr_buf.getvalue()
    finally:
        os.environ.clear()
        os.environ.update(old_env)


def seed_ccswitch_db(db_path: Path, with_broken_usage_script: bool = True) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute(
        """CREATE TABLE providers (
            id TEXT, app_type TEXT, name TEXT, settings_config TEXT,
            category TEXT, created_at INTEGER, meta TEXT,
            is_current INTEGER, in_failover_queue INTEGER
        )"""
    )
    cur.execute(
        "INSERT INTO providers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("claude-official", "claude", "Claude Official", '{"env":{}}', "official", 1000, "{}", 1, 0),
    )
    if with_broken_usage_script:
        broken_meta = json.dumps(
            {
                "apiFormat": "anthropic",
                "usage_script": {
                    "enabled": True,
                    "language": "javascript",
                    "code": "({request:{url:'{{baseUrl}}/user/balance'}})",
                },
            }
        )
        cur.execute(
            "INSERT INTO providers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "existing-company-id",
                "claude",
                "Company (Discount Pool)",
                '{"env":{}}',
                "custom",
                1000,
                broken_meta,
                0,
                0,
            ),
        )
    conn.commit()
    conn.close()


class TestT0Primitives(unittest.TestCase):
    def test_url_normalization(self) -> None:
        self.assertEqual(
            gs.normalize_anthropic_base("https://gw.example.com/anthropic/v1/"),
            "https://gw.example.com/anthropic",
        )
        self.assertEqual(
            gs.normalize_anthropic_v1_base("https://gw.example.com/anthropic"),
            "https://gw.example.com/anthropic/v1",
        )
        self.assertEqual(
            gs.normalize_openai_v1_base("https://gw.example.com/openai/"),
            "https://gw.example.com/openai/v1",
        )
        self.assertEqual(
            gs.normalize_openai_v1_base("https://gw.example.com/openai/v1/"),
            "https://gw.example.com/openai/v1",
        )

    def test_six_role_mapping_and_upstream_override(self) -> None:
        self.assertEqual(gs.format_display_name("pool-claude-sonnet-5-5[1m]", "pool-"), "Claude Sonnet 5.5")
        self.assertEqual(gs.format_display_name("claude-opus-5-5"), "Claude Opus 5.5")
        self.assertEqual(gs.format_display_name("gemini-4-neon"), "Gemini 4 Neon")
        self.assertEqual(gs.format_display_name("gemini-4-hydrogen"), "Gemini 4 Hydrogen")
        self.assertEqual(gs.format_display_name("glm-5.4"), "GLM 5.4")
        self.assertEqual(gs.format_display_name("gpt-6.2-sol"), "GPT 6.2 Sol")

        profile = gs.load_profile(REPO_ROOT / "gateway.example.json")
        disc = gs.build_claude_env(profile, "canary-key", "discount")
        self.assertEqual(disc["ANTHROPIC_DEFAULT_SONNET_MODEL"], "pool-claude-sonnet-5-5[1m]")
        self.assertEqual(disc["ANTHROPIC_DEFAULT_SONNET_MODEL_NAME"], "Claude Sonnet 5.5")
        self.assertEqual(disc["ANTHROPIC_DEFAULT_OPUS_MODEL"], "pool-claude-opus-5-5[1m]")
        self.assertEqual(disc["ANTHROPIC_DEFAULT_OPUS_MODEL_NAME"], "Claude Opus 5.5")
        self.assertEqual(disc["ANTHROPIC_DEFAULT_FABLE_MODEL"], "pool-gemini-4-neon[1m]")
        self.assertEqual(disc["ANTHROPIC_DEFAULT_FABLE_MODEL_NAME"], "Gemini 4 Neon")
        # Haiku explicitly has NO [1m] suffix
        self.assertEqual(disc["ANTHROPIC_DEFAULT_HAIKU_MODEL"], "pool-gemini-4-hydrogen")
        self.assertEqual(disc["ANTHROPIC_DEFAULT_HAIKU_MODEL_NAME"], "Gemini 4 Hydrogen")
        self.assertEqual(disc["CLAUDE_CODE_SUBAGENT_MODEL"], "pool-gemini-4-hydrogen[1m]")
        self.assertEqual(disc["ANTHROPIC_MODEL"], "pool-gemini-4-hydrogen[1m]")

        up = gs.build_claude_env(profile, "canary-key", "upstream")
        # Upstream override maps fable -> claude-opus-5-5[1m] with canonical display name
        self.assertEqual(up["ANTHROPIC_DEFAULT_FABLE_MODEL"], "claude-opus-5-5[1m]")
        self.assertEqual(up["ANTHROPIC_DEFAULT_FABLE_MODEL_NAME"], "Claude Opus 5.5")
        self.assertEqual(up["ANTHROPIC_DEFAULT_HAIKU_MODEL"], "gemini-4-hydrogen")
        self.assertEqual(up["ANTHROPIC_DEFAULT_HAIKU_MODEL_NAME"], "Gemini 4 Hydrogen")
        self.assertEqual(up["ANTHROPIC_MODEL"], "gemini-4-hydrogen[1m]")

    def test_fake_ip_and_semver_and_jsonc(self) -> None:
        self.assertTrue(gs.is_fake_ip("198.18.0.42"))
        self.assertTrue(gs.is_fake_ip("198.19.255.1"))
        self.assertFalse(gs.is_fake_ip("1.1.1.1"))
        self.assertEqual(gs.parse_semver("claude-shield-core 5.1.19"), (5, 1, 19))
        self.assertIsNone(gs.parse_semver("unknown"))

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "settings.json"
            p.write_text('{\n  // comment\n  "url": "https://a.example.com//x",\n  "a": 1,\n}\n', encoding="utf-8")
            parsed = gs.load_jsonc(p)
            self.assertEqual(parsed["url"], "https://a.example.com//x")
            self.assertEqual(parsed["a"], 1)


class TestT1EndToEndParity(unittest.TestCase):
    def test_init_apply_switch_doctor_end_to_end(self) -> None:
        secret = "CANARY_SECRET_TOKEN_987654321"
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            # Pre-seed official ~/.claude (must stay untouched!)
            official_settings = home / ".claude" / "settings.json"
            official_settings.parent.mkdir(parents=True)
            official_orig = '{"env":{"HTTPS_PROXY":"http://127.0.0.1:17897"}}\n'
            official_settings.write_text(official_orig, encoding="utf-8")

            # Pre-seed CC Switch, VS Code, Codex
            seed_ccswitch_db(home / ".cc-switch" / "cc-switch.db", with_broken_usage_script=True)
            (home / ".cc-switch" / "settings.json").write_text('{"language":"zh"}\n', encoding="utf-8")

            vsc_settings = gs.default_vscode_settings_path(home)
            vsc_settings.parent.mkdir(parents=True, exist_ok=True)
            vsc_settings.write_text(
                json.dumps(
                    {
                        "workbench.colorTheme": "Light",
                        "claudeCode.environmentVariables": [{"name": "KEEP_ME", "value": "1"}],
                    }
                ),
                encoding="utf-8",
            )

            codex_cfg = home / ".codex" / "config.toml"
            codex_cfg.parent.mkdir(parents=True, exist_ok=True)
            codex_cfg.write_text('model = "old"\n\n[mcp_servers.demo]\ncommand = "demo"\n', encoding="utf-8")
            codex_auth = home / ".codex" / "auth.json"
            codex_auth.write_text('{"auth_mode":"chatgpt"}\n', encoding="utf-8")

            profile_path = home / ".config" / "agent-gateway-kit" / "profile.json"
            code, out, err = run_cli(
                [
                    "init",
                    "--home",
                    str(home),
                    "--output",
                    str(profile_path),
                    "--non-interactive",
                    "--anthropic-url",
                    "https://gw.example.com/anthropic/v1",
                    "--openai-url",
                    "https://gw.example.com/openai",
                    "--discount-prefix",
                    "pool-",
                ]
            )
            self.assertEqual(code, 0, err)
            self.assertTrue(profile_path.exists())

            # Dry-run writes nothing to isolated dir and leaks no secret
            code, out, err = run_cli(
                ["apply", "--home", str(home), "--profile", str(profile_path), "--targets", "all", "--dry-run"],
                env_extra={"AGENT_GATEWAY_API_KEY": secret},
            )
            self.assertEqual(code, 0, err)
            self.assertNotIn(secret, out + err)
            self.assertFalse((home / ".claude-ccswitch").exists())

            # Live apply across all targets
            code, out, err = run_cli(
                ["apply", "--home", str(home), "--profile", str(profile_path), "--targets", "all"],
                env_extra={"AGENT_GATEWAY_API_KEY": secret},
            )
            self.assertEqual(code, 0, err)
            self.assertNotIn(secret, out + err)

            # Verify ~/.claude untouched
            self.assertEqual(official_settings.read_text(encoding="utf-8"), official_orig)

            # Verify isolated dir + permissions
            iso_settings = home / ".claude-ccswitch" / "settings.json"
            iso_onboard = home / ".claude-ccswitch" / ".claude.json"
            self.assertTrue(iso_settings.exists())
            self.assertEqual(stat.S_IMODE(iso_settings.stat().st_mode), 0o600)
            self.assertTrue(json.loads(iso_onboard.read_text(encoding="utf-8"))["hasCompletedOnboarding"])

            # Verify CC Switch DB disabled broken usage_script & kept claude-official untouched
            conn = sqlite3.connect(str(home / ".cc-switch" / "cc-switch.db"))
            rows = {
                name: (pid, is_cur, json.loads(meta or "{}"))
                for pid, name, is_cur, meta in conn.execute(
                    "SELECT id, name, is_current, meta FROM providers WHERE app_type='claude'"
                ).fetchall()
            }
            conn.close()
            self.assertEqual(rows["Claude Official"][1], 0)
            self.assertEqual(rows["Company (Discount Pool)"][1], 1)
            self.assertFalse(rows["Company (Discount Pool)"][2]["usage_script"]["enabled"])
            self.assertEqual(rows["Company (Upstream Fallback)"][1], 0)

            # Verify VS Code preserved KEEP_ME, added CLAUDE_CONFIG_DIR, wired L1 wrapper, and disabled prompts
            vsc_data = json.loads(vsc_settings.read_text(encoding="utf-8"))
            env_map = {e["name"]: e["value"] for e in vsc_data["claudeCode.environmentVariables"]}
            self.assertEqual(env_map["KEEP_ME"], "1")
            self.assertEqual(Path(env_map["CLAUDE_CONFIG_DIR"]).resolve(), (home / ".claude-ccswitch").resolve())
            expected_wrapper = (home / ".claude-ccswitch" / "bin" / "claude-gateway-wrapper.sh").resolve()
            self.assertEqual(Path(vsc_data["claudeCode.claudeProcessWrapper"]).resolve(), expected_wrapper)
            self.assertTrue(expected_wrapper.exists())
            self.assertEqual(stat.S_IMODE(expected_wrapper.stat().st_mode), 0o700)
            self.assertTrue(vsc_data["claudeCode.disableLoginPrompt"])
            self.assertTrue(vsc_data["claudeCode.hideOnboarding"])
            self.assertEqual(vsc_data["window.restoreWindows"], "all")

            # Verify OpenCode uses /v1
            oc_data = json.loads((home / ".config" / "opencode" / "opencode.json").read_text(encoding="utf-8"))
            self.assertEqual(
                oc_data["provider"]["company"]["options"]["baseURL"],
                "https://gw.example.com/anthropic/v1",
            )
            self.assertIn("pool-claude-sonnet-5-5", oc_data["provider"]["company"]["models"])
            self.assertIn("claude-sonnet-5-5", oc_data["provider"]["company"]["models"])

            # Verify Codex kept mcp_servers and did not touch auth.json
            codex_text = codex_cfg.read_text(encoding="utf-8")
            self.assertIn("[mcp_servers.demo]", codex_text)
            self.assertIn('base_url = "https://gw.example.com/openai/v1"', codex_text)
            self.assertEqual(codex_auth.read_text(encoding="utf-8"), '{"auth_mode":"chatgpt"}\n')

            # Switch to upstream (reuses existing key without env var!)
            code, out, err = run_cli(["switch", "--home", str(home), "--profile", str(profile_path), "--tier", "upstream"])
            self.assertEqual(code, 0, err)
            self.assertNotIn(secret, out + err)
            iso_env = json.loads(iso_settings.read_text(encoding="utf-8"))["env"]
            self.assertEqual(iso_env["ANTHROPIC_DEFAULT_SONNET_MODEL"], "claude-sonnet-5-5[1m]")
            self.assertEqual(iso_env["ANTHROPIC_DEFAULT_FABLE_MODEL"], "claude-opus-5-5[1m]")

            # Offline doctor passes cleanly
            code, out, err = run_cli(["doctor", "--home", str(home), "--profile", str(profile_path), "--offline"])
            self.assertEqual(code, 0, out + err)
            self.assertNotIn(secret, out + err)
            self.assertTrue(json.loads(out)["ok"])


class TestT2SecurityAndNegativeControls(unittest.TestCase):
    def test_refuses_official_claude_dir_negative_control(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            official = home / ".claude" / "settings.json"
            official.parent.mkdir(parents=True)
            official.write_text('{"env":{"PROTECTED":"1"}}\n', encoding="utf-8")

            profile = home / "profile.json"
            profile.write_text((REPO_ROOT / "gateway.example.json").read_text(encoding="utf-8"), encoding="utf-8")

            code, out, err = run_cli(
                [
                    "apply",
                    "--home",
                    str(home),
                    "--profile",
                    str(profile),
                    "--isolated-claude-dir",
                    str(home / ".claude"),
                    "--targets",
                    "ccswitch",
                ],
                env_extra={"AGENT_GATEWAY_API_KEY": "secret-val"},
            )
            self.assertNotEqual(code, 0)
            self.assertIn("Refusing to write to official Claude directory", err)
            self.assertEqual(official.read_text(encoding="utf-8"), '{"env":{"PROTECTED":"1"}}\n')

    def test_refuses_home_as_default_workspace_negative_control(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            profile = home / "profile.json"
            profile.write_text((REPO_ROOT / "gateway.example.json").read_text(encoding="utf-8"), encoding="utf-8")
            code, _, err = run_cli(
                [
                    "apply",
                    "--home",
                    str(home),
                    "--profile",
                    str(profile),
                    "--targets",
                    "vscode",
                    "--open-workspace",
                    str(home),
                    "--dry-run",
                ]
            )
            self.assertNotEqual(code, 0)
            self.assertIn("Refusing to use $HOME as defaultWorkspace", err)

    def test_claude_shield_version_gate_negative_and_positive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            profile = home / "profile.json"
            profile.write_text((REPO_ROOT / "gateway.example.json").read_text(encoding="utf-8"), encoding="utf-8")
            run_cli(
                ["apply", "--home", str(home), "--profile", str(profile), "--targets", "ccswitch"],
                env_extra={"AGENT_GATEWAY_API_KEY": "secret-val"},
            )

            shield_bin = home / ".local" / "bin" / "claude-shield-core"
            shield_bin.parent.mkdir(parents=True, exist_ok=True)
            # Negative control: v5.1.17 must fail doctor
            shield_bin.write_text("#!/bin/sh\necho 'claude-shield-core 5.1.17'\n", encoding="utf-8")
            os.chmod(shield_bin, 0o755)
            code, out, _ = run_cli(["doctor", "--home", str(home), "--profile", str(profile), "--offline"])
            self.assertEqual(code, 1)
            report = json.loads(out)
            self.assertFalse(report["ok"])
            shield_check = next(c for c in report["checks"] if c["check"] == "claude_shield_version")
            self.assertFalse(shield_check["ok"])
            self.assertIn("SIGKILL", shield_check["detail"])

            # Positive control: v5.1.19 passes doctor
            shield_bin.write_text("#!/bin/sh\necho 'claude-shield-core 5.1.19'\n", encoding="utf-8")
            code, out, _ = run_cli(["doctor", "--home", str(home), "--profile", str(profile), "--offline"])
            self.assertEqual(code, 0, out)
            self.assertTrue(json.loads(out)["ok"])

    def test_l1_wrapper_blocks_home_settings_contamination_and_preserves_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            iso_dir = home / ".claude-ccswitch"
            project_dir = home / "my-project"
            project_dir.mkdir(parents=True)

            wrapper = iso_dir / "bin" / "claude-gateway-wrapper.sh"
            gs.atomic_write_text(wrapper, gs.render_vscode_wrapper(iso_dir), mode=0o700)

            # Fake bundled claude binary printing env + argv as JSON
            fake_claude = home / "fake-claude.py"
            fake_claude.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "print(json.dumps({\n"
                "  'dir': os.environ.get('CLAUDE_CONFIG_DIR'),\n"
                "  'https_proxy': os.environ.get('HTTPS_PROXY'),\n"
                "  'all_proxy': os.environ.get('ALL_PROXY'),\n"
                "  'argv': sys.argv[1:],\n"
                "}))\n",
                encoding="utf-8",
            )
            os.chmod(fake_claude, 0o755)

            leaked_env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(home),
                "HTTPS_PROXY": "http://127.0.0.1:17897",
                "ALL_PROXY": "socks5h://127.0.0.1:17897",
                "CLAUDE_CONFIG_DIR": str(home / ".claude"),
            }

            # 1. Invoked from $HOME with = form: strips project,local -> user & clears proxies & keeps spaces
            p_home = subprocess.run(
                [
                    str(wrapper),
                    str(fake_claude),
                    "--setting-sources=user,project,local",
                    "--prompt",
                    "hello world",
                ],
                cwd=str(home),
                env=leaked_env,
                capture_output=True,
                text=True,
                check=True,
            )
            res_home = json.loads(p_home.stdout)
            self.assertEqual(Path(res_home["dir"]).resolve(), iso_dir.resolve())
            self.assertIsNone(res_home["https_proxy"])
            self.assertIsNone(res_home["all_proxy"])
            self.assertEqual(res_home["argv"], ["--setting-sources=user", "--prompt", "hello world"])

            # 2. Invoked from $HOME with 2-arg form: narrows to 'user'
            p_home2 = subprocess.run(
                [str(wrapper), str(fake_claude), "--setting-sources", "user,project,local", "--verbose"],
                cwd=str(home),
                env=leaked_env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(json.loads(p_home2.stdout)["argv"], ["--setting-sources", "user", "--verbose"])

            # 3. Invoked from real project subdir: keeps user,project,local intact
            p_proj = subprocess.run(
                [str(wrapper), str(fake_claude), "--setting-sources=user,project,local", "--prompt", "hi there"],
                cwd=str(project_dir),
                env=leaked_env,
                capture_output=True,
                text=True,
                check=True,
            )
            res_proj = json.loads(p_proj.stdout)
            self.assertEqual(Path(res_proj["dir"]).resolve(), iso_dir.resolve())
            self.assertIsNone(res_proj["https_proxy"])
            self.assertEqual(res_proj["argv"], ["--setting-sources=user,project,local", "--prompt", "hi there"])

    def test_vscode_shell_env_hook_isolates_only_vscode_and_creates_no_app_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            iso_dir = home / ".claude-ccswitch"
            legacy_app = home / "Applications" / "VS Code (Gateway).app"
            (legacy_app / "Contents" / "MacOS").mkdir(parents=True)
            (legacy_app / "Contents" / "MacOS" / "launch").write_text("#!/bin/sh\n", encoding="utf-8")

            updated = gs.install_vscode_shell_env_hook(home, iso_dir)
            self.assertTrue(updated)
            rc = home / ".zshrc"
            self.assertTrue(rc.exists())
            # Must never leave or create duplicate .app launcher icons in ~/Applications
            self.assertFalse(legacy_app.exists())
            self.assertEqual(list((home / "Applications").glob("*.app")), [])
            # Idempotent re-run must not duplicate the managed block
            gs.install_vscode_shell_env_hook(home, iso_dir)
            content = rc.read_text(encoding="utf-8")
            self.assertEqual(content.count(gs.VSCODE_SHELL_BLOCK_START), 1)
            subprocess.run(["sh", "-n", str(rc)], check=True)

            # Normal shell: CLAUDE_CONFIG_DIR must stay unset
            p_normal = subprocess.run(
                ["sh", "-c", f'. "{rc}" && printf "%s" "${{CLAUDE_CONFIG_DIR:-}}"'],
                env={"PATH": os.environ.get("PATH", ""), "HOME": str(home)},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(p_normal.stdout, "")

            # VS Code shell env resolution: CLAUDE_CONFIG_DIR must resolve to isolated_dir
            p_vsc = subprocess.run(
                ["sh", "-c", f'. "{rc}" && printf "%s" "${{CLAUDE_CONFIG_DIR:-}}"'],
                env={
                    "PATH": os.environ.get("PATH", ""),
                    "HOME": str(home),
                    "VSCODE_RESOLVING_ENVIRONMENT": "1",
                },
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(Path(p_vsc.stdout).resolve(), iso_dir.resolve())

    def test_repo_contains_no_private_paths_or_leaked_keys(self) -> None:
        import re

        patterns = [
            re.compile(r"/Users/[A-Za-z0-9._-]+/"),
            re.compile(r"gh[po]_[A-Za-z0-9]{20,}"),
            re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}"),
            re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
        ]
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            content = path.read_text(encoding="utf-8", errors="ignore")
            for pat in patterns:
                m = pat.search(content)
                self.assertIsNone(m, f"Private path or secret matched {pat.pattern!r} in {path}")


if __name__ == "__main__":
    unittest.main()
