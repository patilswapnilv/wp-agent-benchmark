#!/usr/bin/env bash
# Installs WPAI Condition B (Skill + Registry + Context), Condition C (B + Playground CLI + Blueprints),
# or Condition D (Skill + Registry silently, NO project context files — organic discovery) inside a
# Harbor container or local sandbox.
#
# Usage:
#   ./setup-wpai-env.sh --condition B|C|D [--wpai-home /opt/wpai] [--target-home "$HOME"] [--workdir /app]

set -euo pipefail

CONDITION="C"
WPAI_HOME="${WPAI_HOME:-/opt/wpai}"
TARGET_HOME="${HOME:-/root}"
WORKDIR_PATH="/app"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --condition)
      CONDITION="${2^^}"
      shift 2
      ;;
    --wpai-home)
      WPAI_HOME="$2"
      shift 2
      ;;
    --target-home)
      TARGET_HOME="$2"
      shift 2
      ;;
    --workdir)
      WORKDIR_PATH="$2"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $0 --condition B|C|D [--wpai-home /opt/wpai] [--target-home \$HOME] [--workdir /app]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ "${CONDITION}" != "B" && "${CONDITION}" != "C" && "${CONDITION}" != "D" ]]; then
  echo "Error: --condition must be B, C, or D (got '${CONDITION}')." >&2
  exit 2
fi

SKILL_SRC="${WPAI_HOME}/skills/wp-platform-selection"
REGISTRY_SRC="${WPAI_HOME}/registry/wp-capabilities.json"

if [[ ! -d "${SKILL_SRC}" ]]; then
  echo "Error: skill directory not found at ${SKILL_SRC}" >&2
  exit 1
fi
if [[ ! -f "${REGISTRY_SRC}" ]]; then
  echo "Error: capability registry not found at ${REGISTRY_SRC}" >&2
  exit 1
fi

# Resolve all home directories that might run the agent in Harbor (TARGET_HOME, plus /home/dev and /root when running as root).
HOMES=("${TARGET_HOME}")
if [[ "$(id -u)" -eq 0 ]]; then
  if [[ -d "/home/dev" && "${TARGET_HOME}" != "/home/dev" ]]; then
    HOMES+=("/home/dev")
  fi
  if [[ -d "/root" && "${TARGET_HOME}" != "/root" ]]; then
    HOMES+=("/root")
  fi
fi

install_for_home() {
  local home_dir="$1"
  local skill_targets=(
    "${home_dir}/.claude/skills/wp-platform-selection"
    "${home_dir}/.codex/skills/wp-platform-selection"
    "${home_dir}/.cursor/skills/wp-platform-selection"
    "${home_dir}/.gemini/skills/wp-platform-selection"
    "${home_dir}/.agents/skills/wp-platform-selection"
  )
  for dest in "${skill_targets[@]}"; do
    mkdir -p "$(dirname "${dest}")"
    rm -rf "${dest}"
    cp -R "${SKILL_SRC}" "${dest}"
  done

  mkdir -p "${home_dir}/.wpai"
  cp "${REGISTRY_SRC}" "${home_dir}/.wpai/wp-capabilities.json"

  if [[ "${CONDITION}" == "C" && -d "${WPAI_HOME}/blueprints" ]]; then
    rm -rf "${home_dir}/.wpai/blueprints"
    cp -R "${WPAI_HOME}/blueprints" "${home_dir}/.wpai/blueprints"
  else
    rm -rf "${home_dir}/.wpai/blueprints" || true
  fi

  if [[ "${home_dir}" == "/home/dev" ]] && id -u dev >/dev/null 2>&1; then
    chown -R dev:dev "${home_dir}/.claude" "${home_dir}/.codex" "${home_dir}/.cursor" \
      "${home_dir}/.gemini" "${home_dir}/.agents" "${home_dir}/.wpai" 2>/dev/null || true
  fi
}

for h in "${HOMES[@]}"; do
  install_for_home "${h}"
done

# Also mirror .agents/skills into WORKDIR_PATH so workspace-local discovery works identically across harnesses.
if [[ -n "${WORKDIR_PATH}" ]]; then
  mkdir -p "${WORKDIR_PATH}/.agents/skills"
  rm -rf "${WORKDIR_PATH}/.agents/skills/wp-platform-selection"
  cp -R "${SKILL_SRC}" "${WORKDIR_PATH}/.agents/skills/wp-platform-selection"
fi

# Project context files (AGENTS.md, CLAUDE.md, GEMINI.md) for Conditions B and C ONLY.
# Condition D is unprompted organic discovery and MUST NOT write any context hints.
CONTEXT_FILES=("AGENTS.md" "CLAUDE.md" "GEMINI.md")
if [[ "${CONDITION}" == "D" ]]; then
  rm -rf "${WPAI_HOME}/blueprints" "${WPAI_HOME}/wpai-cli.tgz" "${WPAI_HOME}/packages" || true
  if [[ -n "${WORKDIR_PATH}" ]]; then
    for cf in "${CONTEXT_FILES[@]}"; do
      rm -f "${WORKDIR_PATH}/${cf}"
    done
  fi
  if [[ -n "${WORKDIR_PATH}" ]] && id -u dev >/dev/null 2>&1; then
    chown -R dev:dev "${WORKDIR_PATH}/.agents" 2>/dev/null || true
  fi
  echo "[wpai] Configured Condition D (Unprompted Discovery: Skill + Registry, zero context files)."
  exit 0
fi

PROMPT_FILE="${WPAI_HOME}/system-prompts/discovery-b.txt"
if [[ "${CONDITION}" == "C" ]]; then
  PROMPT_FILE="${WPAI_HOME}/system-prompts/runtime-c.txt"
fi

if [[ -n "${WORKDIR_PATH}" && -f "${PROMPT_FILE}" ]]; then
  mkdir -p "${WORKDIR_PATH}"
  for cf in "${CONTEXT_FILES[@]}"; do
    cp "${PROMPT_FILE}" "${WORKDIR_PATH}/${cf}"
  done
  if id -u dev >/dev/null 2>&1; then
    chown -R dev:dev "${WORKDIR_PATH}/.agents" 2>/dev/null || true
    for cf in "${CONTEXT_FILES[@]}"; do
      chown dev:dev "${WORKDIR_PATH}/${cf}" 2>/dev/null || true
    done
  fi
fi

if [[ "${CONDITION}" == "B" ]]; then
  rm -rf "${WPAI_HOME}/blueprints" "${WPAI_HOME}/wpai-cli.tgz" "${WPAI_HOME}/packages" || true
  echo "[wpai] Configured Condition B (Discovery Skill + Capability Registry + Context Files)."
  exit 0
fi

# Condition C: Pre-warm @wp-playground/cli@3.1.68 if Node >= 24.18 is available (upgrade Node 22 -> 24 when apt/curl exists).
if command -v node >/dev/null 2>&1; then
  NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)"
  if [[ "${NODE_MAJOR}" -lt 24 ]] && [[ "$(id -u)" -eq 0 ]] && command -v apt-get >/dev/null 2>&1 && command -v curl >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    curl -fsSL https://deb.nodesource.com/setup_24.x | bash - \
      && apt-get install -y --no-install-recommends nodejs \
      && rm -rf /var/lib/apt/lists/*
  fi
fi

if command -v npm >/dev/null 2>&1; then
  npm install -g @wp-playground/cli@3.1.68 --no-audit --no-fund
  if [[ -f "${WPAI_HOME}/wpai-cli.tgz" ]]; then
    npm install -g "${WPAI_HOME}/wpai-cli.tgz" --no-audit --no-fund
  elif [[ -f "${WPAI_HOME}/packages/wpai-cli/package.json" ]]; then
    if [[ ! -f "${WPAI_HOME}/packages/wpai-cli/dist/cli.js" ]]; then
      (cd "${WPAI_HOME}/packages/wpai-cli" && npm install --no-audit --no-fund && npm run build)
    fi
    WPAI_TGZ_DIR="$(mktemp -d)"
    WPAI_TGZ_NAME="$(cd "${WPAI_HOME}/packages/wpai-cli" && npm pack --pack-destination "${WPAI_TGZ_DIR}" | tail -n 1)"
    npm install -g "${WPAI_TGZ_DIR}/${WPAI_TGZ_NAME}" --no-audit --no-fund
    rm -rf "${WPAI_TGZ_DIR}" "${WPAI_HOME}/packages"
  fi
fi

echo "[wpai] Configured Condition C (Discovery Skill + Registry + Context Files + wpai CLI + Playground CLI + Blueprints)."
