#!/usr/bin/env sh
set -eu

REPO_SLUG="luvio-arlan/agent-gateway-kit"
REPO_URL="https://github.com/${REPO_SLUG}.git"
SKILL_NAME="agent-gateway-kit"

MODE="global"
PROJECT_DIR="."
AGENTS="auto"
USE_LINK=0
DRY_RUN=0
UNINSTALL=0
SOURCE_DIR=""
TMP_DIR=""

usage() {
  cat <<'EOF'
agent-gateway-kit · Universal One-Click Agent Skill Installer

Usage:
  ./install.sh [options]
  curl -fsSL https://raw.githubusercontent.com/luvio-arlan/agent-gateway-kit/main/install.sh | sh

Options:
  --agent <list>   Comma-separated targets: auto (default), all,
                   antigravity, agents, claude, codex, cursor, gemini, opencode
  --all            Install to every supported agent directory
  --project [dir]  Install into project-local skill directories (default: .)
  --link           Symlink from local checkout instead of copying (dev mode)
  --uninstall      Remove installed agent-gateway-kit skill from selected targets
  --dry-run        Print planned actions without modifying files
  -h, --help       Show this help
EOF
}

cleanup() {
  if [ -n "${TMP_DIR}" ] && [ -d "${TMP_DIR}" ]; then
    rm -rf "${TMP_DIR}"
  fi
}
trap cleanup EXIT INT TERM

while [ "$#" -gt 0 ]; do
  case "$1" in
    --agent)
      [ "$#" -ge 2 ] || { echo "Error: --agent requires a value" >&2; exit 2; }
      AGENTS="$2"
      shift 2
      ;;
    --all)
      AGENTS="all"
      shift
      ;;
    --project)
      MODE="project"
      if [ "$#" -ge 2 ] && [ "${2#-}" = "$2" ]; then
        PROJECT_DIR="$2"
        shift 2
      else
        shift
      fi
      ;;
    --link)
      USE_LINK=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

resolve_source() {
  SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd || true)
  if [ -n "${SCRIPT_DIR}" ] && [ -f "${SCRIPT_DIR}/SKILL.md" ] && [ -f "${SCRIPT_DIR}/scripts/gateway_setup.py" ]; then
    SOURCE_DIR="${SCRIPT_DIR}"
    return
  fi
  if [ "${USE_LINK}" -eq 1 ]; then
    echo "Error: --link requires running from a local git checkout." >&2
    exit 2
  fi
  TMP_DIR=$(mktemp -d)
  echo "Fetching ${REPO_SLUG}..."
  git clone --depth 1 "${REPO_URL}" "${TMP_DIR}/repo" >/dev/null 2>&1
  SOURCE_DIR="${TMP_DIR}/repo"
}

target_dir_for() {
  agent="$1"
  if [ "${MODE}" = "project" ]; then
    base="${PROJECT_DIR}"
    case "${agent}" in
      antigravity) echo "${base}/.agent/skills/${SKILL_NAME}" ;;
      agents)      echo "${base}/.agents/skills/${SKILL_NAME}" ;;
      claude)      echo "${base}/.claude/skills/${SKILL_NAME}" ;;
      codex)       echo "${base}/.codex/skills/${SKILL_NAME}" ;;
      cursor)      echo "${base}/.cursor/skills/${SKILL_NAME}" ;;
      gemini)      echo "${base}/.gemini/skills/${SKILL_NAME}" ;;
      opencode)    echo "${base}/.opencode/skills/${SKILL_NAME}" ;;
      *) return 1 ;;
    esac
  else
    case "${agent}" in
      antigravity) echo "${HOME}/.gemini/config/skills/${SKILL_NAME}" ;;
      agents)      echo "${HOME}/.agents/skills/${SKILL_NAME}" ;;
      claude)      echo "${HOME}/.claude/skills/${SKILL_NAME}" ;;
      codex)       echo "${HOME}/.codex/skills/${SKILL_NAME}" ;;
      cursor)      echo "${HOME}/.cursor/skills/${SKILL_NAME}" ;;
      gemini)      echo "${HOME}/.gemini/skills/${SKILL_NAME}" ;;
      opencode)    echo "${HOME}/.config/opencode/skills/${SKILL_NAME}" ;;
      *) return 1 ;;
    esac
  fi
}

detect_agents() {
  if [ "${AGENTS}" = "all" ]; then
    echo "antigravity agents claude codex cursor gemini opencode"
    return
  fi
  if [ "${AGENTS}" != "auto" ]; then
    echo "${AGENTS}" | tr ',' ' '
    return
  fi
  found=""
  [ -d "${HOME}/.gemini/config" ] && found="${found} antigravity"
  [ -d "${HOME}/.agents" ] && found="${found} agents"
  [ -d "${HOME}/.claude" ] && found="${found} claude"
  [ -d "${HOME}/.codex" ] && found="${found} codex"
  [ -d "${HOME}/.cursor" ] && found="${found} cursor"
  [ -d "${HOME}/.config/opencode" ] && found="${found} opencode"
  if [ -z "${found}" ]; then
    found="antigravity claude opencode"
  fi
  echo "${found}"
}

install_one() {
  dest="$1"
  if [ "${UNINSTALL}" -eq 1 ]; then
    if [ "${DRY_RUN}" -eq 1 ]; then
      echo "[dry-run] rm -rf ${dest}"
    elif [ -e "${dest}" ] || [ -L "${dest}" ]; then
      rm -rf "${dest}"
      echo "Removed ${dest}"
    fi
    return
  fi

  if [ "${DRY_RUN}" -eq 1 ]; then
    echo "[dry-run] install -> ${dest}"
    return
  fi

  mkdir -p "$(dirname "${dest}")"
  rm -rf "${dest}"
  if [ "${USE_LINK}" -eq 1 ]; then
    ln -s "${SOURCE_DIR}" "${dest}"
    echo "Linked ${dest} -> ${SOURCE_DIR}"
  else
    mkdir -p "${dest}/scripts" "${dest}/references"
    cp "${SOURCE_DIR}/SKILL.md" "${dest}/SKILL.md"
    cp "${SOURCE_DIR}/gateway.example.json" "${dest}/gateway.example.json"
    cp "${SOURCE_DIR}/scripts/gateway_setup.py" "${dest}/scripts/gateway_setup.py"
    chmod +x "${dest}/scripts/gateway_setup.py"
    cp "${SOURCE_DIR}/references/"*.md "${dest}/references/"
    echo "Installed ${dest}"
  fi
}

if [ "${UNINSTALL}" -eq 0 ]; then
  resolve_source
fi

SELECTED=$(detect_agents)
for agent in ${SELECTED}; do
  dest=$(target_dir_for "${agent}") || { echo "Unsupported agent: ${agent}" >&2; exit 2; }
  install_one "${dest}"
done

if [ "${UNINSTALL}" -eq 0 ] && [ "${DRY_RUN}" -eq 0 ]; then
  echo ""
  echo "Done! Next step:"
  echo "  python3 scripts/gateway_setup.py init --output ~/.config/agent-gateway-kit/profile.json"
fi
