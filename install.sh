#!/usr/bin/env bash
# Zero-intrusion installer for handoff-mem across Antigravity, Claude Code, Codex CLI, Cursor, Cline, and OpenCode.
# Never overwrites existing private user skills or injects CLAUDE.md into project subdirectories.

set -euo pipefail

TARGET="all"
WORKSPACE="$(pwd)"
DRY_RUN=0
FORCE=0
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_SRC="${SCRIPT_DIR}/skills/handoff-mem/SKILL.md"

usage() {
  cat <<'EOF'
Usage: ./install.sh [--target all|antigravity|claude-code|codex|cursor|cline|opencode] [--workspace DIR] [--dry-run] [--force]
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target)
      TARGET="${2:-all}"
      shift 2
      ;;
    --workspace)
      WORKSPACE="${2:-$(pwd)}"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --force)
      FORCE=1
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

case "$TARGET" in
  all|antigravity|claude-code|codex|cursor|cline|opencode) ;;
  *)
    echo "Invalid --target: ${TARGET}" >&2
    usage >&2
    exit 2
    ;;
esac

write_cursor_rule_fallback() {
  local dst="$1"
  cat > "$dst" <<'EOF'
---
description: Cache-aware session governance, lossless handoff, and state-machine cold memory rules
globs:
alwaysApply: true
---

# handoff-mem Session Governance

- Treat the active chat window as temporary working RAM, not long-term memory.
- Never switch windows on fixed turn counts; evaluate Accuracy (A) x Flow (F) x Media Wire Bytes (W5) x Prompt Cache TTL.
- Protect warm Prompt Cache windows (5-10 min): avoid breaking prefix discounts in YELLOW zone; prefer zero-loss opportunistic handoff once idle exceeds cache TTL.
- Never interrupt an active Freeze Zone (mid-refactor / unconfirmed external ops); finish a recoverable checkpoint first.
- Pack multi-image screenshots into a single contact sheet via `handoff-mem slim` before attaching.
- Use the 6 `handoff-mem` MCP tools (`session_status`, `memory_search`, `memory_detail`, `memory_record`, `receipt_search`, `handoff_create`) instead of pasting raw logs.
- Never revive `[DEAD_END / 禁区]` approaches or `superseded` decisions.
EOF
}

install_skill_file() {
  local dst="$1"
  if [[ ! -f "$SKILL_SRC" ]]; then
    echo "[warn] SKILL.md not found at ${SKILL_SRC}"
    return
  fi
  if [[ -f "$dst" && "$FORCE" -ne 1 ]]; then
    echo "[skip] Existing file preserved: ${dst} (use --force to update handoff-mem skill)"
    return
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] Would install skill -> ${dst}"
  else
    mkdir -p "$(dirname "$dst")"
    cp "$SKILL_SRC" "$dst"
    echo "[ok] Installed skill -> ${dst}"
  fi
}

install_antigravity() {
  install_skill_file "${HOME}/.agents/skills/handoff-mem/SKILL.md"
  echo "[info] Antigravity MCP snippet: run 'handoff-mem install --target antigravity --dry-run'"
}

install_claude_code() {
  install_skill_file "${HOME}/.claude/skills/handoff-mem/SKILL.md"
  echo "[info] Claude Code Hooks/MCP snippet: run 'handoff-mem install --target claude-code --dry-run'"
  echo "[info] Note: handoff-mem never writes CLAUDE.md into your project subdirectories."
}

install_codex() {
  install_skill_file "${HOME}/.agents/skills/handoff-mem/SKILL.md"
  echo "[info] Codex CLI 272K config snippet: run 'handoff-mem install --target codex --dry-run'"
}

install_cursor() {
  local dst="${WORKSPACE}/.cursor/rules/handoff-mem.mdc"
  if [[ -f "$dst" && "$FORCE" -ne 1 ]]; then
    echo "[skip] Existing Cursor rule preserved: ${dst}"
    return
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] Would write Cursor rule -> ${dst}"
  else
    mkdir -p "$(dirname "$dst")"
    python3 -c 'from handoff_mem.adapters.cursor_cline import generate_cursor_rule_mdc; print(generate_cursor_rule_mdc(), end="")' > "$dst" 2>/dev/null || \
    python -c 'from handoff_mem.adapters.cursor_cline import generate_cursor_rule_mdc; print(generate_cursor_rule_mdc(), end="")' > "$dst" 2>/dev/null || \
    write_cursor_rule_fallback "$dst"
    echo "[ok] Installed Cursor rule -> ${dst}"
  fi
}

install_cline() {
  echo "[info] Cline rules snippet: run 'handoff-mem install --target cline --dry-run'"
}

install_opencode() {
  echo "[info] OpenCode MCP snippet: run 'handoff-mem install --target opencode --dry-run'"
}

if [[ "$TARGET" == "all" || "$TARGET" == "antigravity" ]]; then install_antigravity; fi
if [[ "$TARGET" == "all" || "$TARGET" == "claude-code" ]]; then install_claude_code; fi
if [[ "$TARGET" == "all" || "$TARGET" == "codex" ]]; then install_codex; fi
if [[ "$TARGET" == "all" || "$TARGET" == "cursor" ]]; then install_cursor; fi
if [[ "$TARGET" == "all" || "$TARGET" == "cline" ]]; then install_cline; fi
if [[ "$TARGET" == "all" || "$TARGET" == "opencode" ]]; then install_opencode; fi

echo "Done (target=${TARGET}, dry_run=${DRY_RUN})."
