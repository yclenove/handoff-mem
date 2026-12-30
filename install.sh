#!/usr/bin/env bash
# Zero-friction one-line installer for handoff-mem (v0.3.1) — macOS & Linux.
#
# Human interactive (remote one-liner):
#   curl -fsSL https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.sh | bash
#
# AI / CI non-blocking one-liner:
#   curl -fsSL https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.sh | bash -s -- --yes
#
# Local repo usage:
#   ./install.sh [--yes] [--target auto|all|...] [--dry-run] [--uninstall] [--no-hooks]

set -euo pipefail

parse_bool() {
  case "${1:-0}" in
    1|true|TRUE|True|yes|YES|Yes) echo "1" ;;
    *) echo "0" ;;
  esac
}

REPO_URL="${HANDOFF_MEM_REPO_URL:-https://github.com/yclenove/handoff-mem.git}"
VENV_DIR="${HANDOFF_MEM_VENV:-${HOME}/.handoff-mem/venv}"
TARGET="${HANDOFF_MEM_TARGET:-}"
WORKSPACE="$(pwd)"
ROLE="auto"
YES="$(parse_bool "${HANDOFF_MEM_YES:-0}")"
DRY_RUN="$(parse_bool "${HANDOFF_MEM_DRY_RUN:-0}")"
PRINT_ONLY="0"
UNINSTALL="0"
NO_HOOKS="$(parse_bool "${HANDOFF_MEM_NO_HOOKS:-0}")"
NO_INIT="$(parse_bool "${HANDOFF_MEM_NO_INIT:-0}")"
NO_PROJECT_MCP="0"
PIN_WORKSPACE="0"
FORCE="0"
SKIP_INSTALL="0"

usage() {
  cat <<'EOF'
handoff-mem v0.3.1 installer (macOS / Linux)

Usage:
  curl -fsSL https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.sh | bash
  curl -fsSL https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.sh | bash -s -- --yes
  ./install.sh [options]

Options:
  -y, --yes             Non-interactive mode (safe for AI agents / CI; never waits for input)
  --target TARGET       Target harness(es): auto|all|antigravity|claude-code|codex|cursor|cline|opencode
  --workspace DIR       Workspace directory (default: cwd)
  --role ROLE           Default role for hook commands (default: auto)
  --no-hooks            Install Skill + MCP only; skip automatic handoff reminder hooks
  --no-init             Skip initializing .handoff-mem/ cold vault in current workspace
  --dry-run             Preview changes without writing files (never creates a venv)
  --print-only          Print config snippets only without modifying files
  --uninstall           Safely remove only handoff-mem managed entries & files
  --no-project-mcp      For Claude Code: skip writing project .mcp.json
  --pin-workspace       Pin --workspace into global MCP & hook configs
  --force               Overwrite existing handoff-mem SKILL.md / rule files
  --skip-install        Skip creating/updating the isolated Python venv
  --venv-dir DIR        Override isolated venv path (default: ~/.handoff-mem/venv)
  --repo-url URL        Override Git repository URL for remote installs
  -h, --help            Show this help
EOF
}

require_value() {
  if [[ "$2" -lt 2 ]]; then
    echo "Error: Option $1 requires a value." >&2
    usage >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -y|--yes)
      YES="1"
      shift
      ;;
    --target)
      require_value "$1" "$#"
      TARGET="$2"
      shift 2
      ;;
    --workspace)
      require_value "$1" "$#"
      WORKSPACE="$2"
      shift 2
      ;;
    --role)
      require_value "$1" "$#"
      ROLE="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN="1"
      shift
      ;;
    --print-only)
      PRINT_ONLY="1"
      shift
      ;;
    --uninstall)
      UNINSTALL="1"
      shift
      ;;
    --no-hooks)
      NO_HOOKS="1"
      shift
      ;;
    --no-init)
      NO_INIT="1"
      shift
      ;;
    --no-project-mcp)
      NO_PROJECT_MCP="1"
      shift
      ;;
    --pin-workspace)
      PIN_WORKSPACE="1"
      shift
      ;;
    --force)
      FORCE="1"
      shift
      ;;
    --skip-install)
      SKIP_INSTALL="1"
      shift
      ;;
    --venv-dir)
      require_value "$1" "$#"
      VENV_DIR="$2"
      shift 2
      ;;
    --repo-url)
      require_value "$1" "$#"
      REPO_URL="$2"
      shift 2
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

# Detect whether running from a local handoff-mem source checkout or remote `curl | bash`
SCRIPT_PATH="${BASH_SOURCE[0]:-}"
SCRIPT_DIR=""
IS_LOCAL_REPO="0"
if [[ -n "$SCRIPT_PATH" && -f "$SCRIPT_PATH" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
  if [[ -f "${SCRIPT_DIR}/pyproject.toml" && -d "${SCRIPT_DIR}/src/handoff_mem" ]]; then
    IS_LOCAL_REPO="1"
  fi
fi

find_python39() {
  local cand
  for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then
      if "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
        echo "$cand"
        return 0
      fi
    fi
  done
  return 1
}

link_local_bin() {
  local src_bin="$1"
  local bin_name="$2"
  local local_bin="${HOME}/.local/bin"
  local dst="${local_bin}/${bin_name}"
  if [[ ! -x "$src_bin" ]]; then
    return 0
  fi
  mkdir -p "$local_bin" 2>/dev/null || return 0
  if [[ -L "$dst" ]]; then
    local cur_target
    cur_target="$(readlink "$dst" 2>/dev/null || true)"
    if [[ "$cur_target" == *"handoff-mem"* ]]; then
      ln -sf "$src_bin" "$dst" 2>/dev/null || true
    fi
  elif [[ ! -e "$dst" ]]; then
    ln -s "$src_bin" "$dst" 2>/dev/null || true
  fi
}

# Resolve CLI binary: reuse existing installation for --skip-install / --dry-run / --print-only / --uninstall
HM_CLI=""
USE_DIRECT_PY="0"
PY_BIN=""
NO_MUTATE_VENV="0"
if [[ "$SKIP_INSTALL" == "1" || "$DRY_RUN" == "1" || "$PRINT_ONLY" == "1" || "$UNINSTALL" == "1" ]]; then
  NO_MUTATE_VENV="1"
  if [[ -x "${VENV_DIR}/bin/handoff-mem" ]]; then
    HM_CLI="${VENV_DIR}/bin/handoff-mem"
  elif command -v handoff-mem >/dev/null 2>&1; then
    HM_CLI="$(command -v handoff-mem)"
  elif [[ "$IS_LOCAL_REPO" == "1" ]] && PY_BIN="$(find_python39)"; then
    USE_DIRECT_PY="1"
  fi
fi

# Never create a venv or invoke pip during --dry-run / --print-only / --uninstall / --skip-install
if [[ "$NO_MUTATE_VENV" == "1" && -z "$HM_CLI" && "$USE_DIRECT_PY" == "0" ]]; then
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[dry-run] handoff-mem is not yet installed. Would create isolated venv at ${VENV_DIR} and install from ${REPO_URL}."
    exit 0
  elif [[ "$UNINSTALL" == "1" ]]; then
    echo "[handoff-mem] No installed CLI found at ${VENV_DIR}/bin/handoff-mem or PATH. Nothing to uninstall."
    exit 0
  else
    echo "Error: handoff-mem CLI not found. Re-run without --skip-install / --print-only to install." >&2
    exit 1
  fi
fi

# Provision isolated venv (avoids PEP 668 externally-managed-environment errors completely)
if [[ -z "$HM_CLI" && "$USE_DIRECT_PY" == "0" ]]; then
  if ! PY_BIN="$(find_python39)"; then
    echo "Error: Python 3.9+ is required to install handoff-mem." >&2
    echo "Install Python 3.9+ (e.g. brew install python3 / apt install python3 python3-venv) and re-run." >&2
    exit 1
  fi

  if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
    echo "[handoff-mem] Creating isolated virtual environment at ${VENV_DIR}..."
    mkdir -p "$(dirname "$VENV_DIR")"
    if ! "$PY_BIN" -m venv "$VENV_DIR"; then
      echo "Error: Failed to create venv at ${VENV_DIR}. On Debian/Ubuntu run: sudo apt install python3-venv" >&2
      exit 1
    fi
  fi

  VENV_PIP="${VENV_DIR}/bin/pip"
  "$VENV_PIP" install --quiet --upgrade pip >/dev/null 2>&1 || true

  if [[ "$IS_LOCAL_REPO" == "1" ]]; then
    echo "[handoff-mem] Installing from local repo (${SCRIPT_DIR}) into ${VENV_DIR}..."
    if ! "$VENV_PIP" install --upgrade -e "${SCRIPT_DIR}[media]"; then
      echo "[handoff-mem] Optional Pillow [media] extra failed to build; falling back to pure-stdlib core..."
      "$VENV_PIP" install --upgrade -e "${SCRIPT_DIR}"
    fi
  else
    echo "[handoff-mem] Installing handoff-mem from ${REPO_URL} into ${VENV_DIR}..."
    if ! "$VENV_PIP" install --upgrade "handoff-mem[media] @ git+${REPO_URL}"; then
      echo "[handoff-mem] Optional Pillow [media] extra failed to build; falling back to pure-stdlib core..."
      "$VENV_PIP" install --upgrade "handoff-mem @ git+${REPO_URL}"
    fi
  fi

  HM_CLI="${VENV_DIR}/bin/handoff-mem"
  link_local_bin "${VENV_DIR}/bin/handoff-mem" "handoff-mem"
  link_local_bin "${VENV_DIR}/bin/handoff-mem-mcp" "handoff-mem-mcp"
fi

run_hm() {
  if [[ "$USE_DIRECT_PY" == "1" ]]; then
    PYTHONPATH="${SCRIPT_DIR}/src${PYTHONPATH:+:${PYTHONPATH}}" "$PY_BIN" -m handoff_mem.cli "$@"
  else
    "$HM_CLI" "$@"
  fi
}

# Route to `install` for preview/snippet/uninstall flows; route all setup flows (including `--target <h>`) to `setup`
if [[ "$DRY_RUN" == "1" || "$PRINT_ONLY" == "1" || "$UNINSTALL" == "1" ]]; then
  EFF_TARGET="${TARGET:-auto}"
  ARGS=("install" "--target" "$EFF_TARGET" "--workspace" "$WORKSPACE" "--role" "$ROLE")
  if [[ "$YES" == "1" ]]; then ARGS+=("--yes"); fi
  if [[ "$DRY_RUN" == "1" ]]; then ARGS+=("--dry-run"); fi
  if [[ "$PRINT_ONLY" == "1" ]]; then ARGS+=("--print-only"); fi
  if [[ "$UNINSTALL" == "1" ]]; then ARGS+=("--uninstall"); fi
  if [[ "$NO_HOOKS" == "1" ]]; then ARGS+=("--no-hooks"); fi
  if [[ "$NO_PROJECT_MCP" == "1" ]]; then ARGS+=("--no-project-mcp"); fi
  if [[ "$PIN_WORKSPACE" == "1" ]]; then ARGS+=("--pin-workspace"); fi
  if [[ "$FORCE" == "1" ]]; then ARGS+=("--force"); fi
  run_hm "${ARGS[@]}"
  exit $?
fi

SETUP_ARGS=("setup" "--workspace" "$WORKSPACE" "--role" "$ROLE")
if [[ -n "$TARGET" ]]; then SETUP_ARGS+=("--target" "$TARGET"); fi
if [[ "$NO_HOOKS" == "1" ]]; then SETUP_ARGS+=("--no-hooks"); fi
if [[ "$NO_INIT" == "1" ]]; then SETUP_ARGS+=("--no-init"); fi
if [[ "$NO_PROJECT_MCP" == "1" ]]; then SETUP_ARGS+=("--no-project-mcp"); fi
if [[ "$PIN_WORKSPACE" == "1" ]]; then SETUP_ARGS+=("--pin-workspace"); fi
if [[ "$FORCE" == "1" ]]; then SETUP_ARGS+=("--force"); fi

if [[ "$YES" == "1" ]]; then
  run_hm "${SETUP_ARGS[@]}" --yes
elif ( : < /dev/tty ) 2>/dev/null; then
  # Interactive wizard even when invoked via `curl -fsSL ... | bash`
  run_hm "${SETUP_ARGS[@]}" < /dev/tty
else
  # Headless / CI / AI subprocess fallback — never block on stdin
  run_hm "${SETUP_ARGS[@]}" --yes
fi
