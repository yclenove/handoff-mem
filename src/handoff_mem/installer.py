"""Zero-intrusion, atomic, backup-protected auto-installer & uninstaller for all 6 AI coding harnesses.

Pure Python 3.9+ stdlib only (no third-party TOML/JSON libraries).
Guarantees:
- Never overwrites or destroys existing user MCP servers, hooks, or Codex `notify` / plugins.
- Never writes CLAUDE.md into project subdirectories.
- Never puts `mcpServers` into `~/.claude/settings.json`.
- Global MCP & Hook configs never pin a single `--workspace` by default (opt-in via `--pin-workspace`).
- Validates TOML via stdlib `tomllib` (Python 3.11+) before and after mutation; handles UTF-8 BOM cleanly.
- Creates timestamped `.bak.<YYYYMMDDHHMMSS>` backups before modifying any existing file.
- Writes atomically via temp file + fsync + os.replace with UTF-8 LF newlines.
"""

from __future__ import annotations

import copy
import importlib.resources as importlib_resources
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from handoff_mem.adapters.antigravity import (
    default_antigravity_config_dir,
    default_brain_dir,
    generate_antigravity_hooks_config,
    generate_antigravity_mcp_config,
)
from handoff_mem.adapters.claude_code import (
    CLAUDE_MCP_ADD_COMMAND,
    generate_claude_hooks_config,
    generate_claude_mcp_config,
)
from handoff_mem.adapters.codex_cli import (
    CODEX_AUTO_COMPACT_TOKEN_LIMIT,
    generate_codex_config_toml,
    generate_codex_hooks_config,
)
from handoff_mem.adapters.cursor_cline import (
    generate_cline_rule_markdown,
    generate_cursor_hooks_config,
    generate_cursor_mcp_config,
    generate_cursor_rule_mdc,
    generate_opencode_config,
)

ALL_TARGETS: Tuple[str, ...] = (
    "antigravity",
    "claude-code",
    "codex",
    "cursor",
    "cline",
    "opencode",
)

HARNESS_CATALOG: Tuple[Tuple[str, str], ...] = (
    ("antigravity", "~/.gemini/config"),
    ("claude-code", "~/.claude"),
    ("codex", "~/.codex"),
    ("cursor", "~/.cursor / .cursor"),
    ("cline", ".clinerules"),
    ("opencode", "opencode.json"),
)

_TARGET_ALIASES: Dict[str, str] = {
    "agy": "antigravity",
    "claude": "claude-code",
    "claude_code": "claude-code",
    "codex-cli": "codex",
    "codex_cli": "codex",
}

TOML_MANAGED_BEGIN = "# >>> handoff-mem managed >>>"
TOML_MANAGED_END = "# <<< handoff-mem managed <<<"
TOML_LIMIT_TAG = "# handoff-mem managed"

_TOML_LIMIT_RE = re.compile(r'^\s*(?:["\']?)model_auto_compact_token_limit(?:["\']?)\s*=')
_TOML_HANDOFF_MCP_RE = re.compile(
    r'^\s*\[\s*mcp_servers\s*\.\s*(?:"handoff_mem"|\'handoff_mem\'|handoff_mem)\s*\]\s*(?:#.*)?$'
)
_TOML_HANDOFF_SUBTABLE_RE = re.compile(
    r'^\s*\[\s*mcp_servers\s*\.\s*(?:"handoff_mem"|\'handoff_mem\'|handoff_mem)\s*\.'
)

# Precise handoff-mem hook command matchers (never false-matches user scripts located inside a handoff-mem folder)
_HM_HOOK_BIN_RE = re.compile(
    r'^\s*(?:call\s+)?(?:"(?:[^"]*[\\/])?handoff-mem(?:\.(?:exe|cmd|bat))?"|\'(?:[^\']*[\\/])?handoff-mem(?:\.(?:exe|cmd|bat))?\'|(?:[^\s"\']*[\\/])?handoff-mem(?:\.(?:exe|cmd|bat))?)\s+(?:hook|status|search)(?:\s|$)',
    re.IGNORECASE,
)
_HM_HOOK_MOD_RE = re.compile(
    r'(?:^|\s)-m\s+handoff_mem\.cli\s+(?:hook|status|search)(?:\s|$)',
    re.IGNORECASE,
)


class TomlMergeError(ValueError):
    """Raised when a Codex config.toml file is malformed, unclosed, or fails post-merge validation."""


def _load_tomllib() -> Any:
    try:
        import tomllib  # type: ignore[import-not-found]

        return tomllib
    except ImportError:
        return None


def load_bundled_skill_text() -> Optional[str]:
    """Read bundled SKILL.md from repo root first, falling back to wheel package data."""
    here = Path(__file__).resolve()
    for parent in (here.parents[2], here.parents[1], Path.cwd()):
        cand = parent / "skills" / "handoff-mem" / "SKILL.md"
        if cand.exists():
            return cand.read_text(encoding="utf-8")
    try:
        pkg_file = importlib_resources.files("handoff_mem").joinpath("data", "SKILL.md")
        return pkg_file.read_text(encoding="utf-8")
    except Exception:
        return None


def resolve_binary_paths_detailed(
    *,
    cli_override: Optional[str] = None,
    mcp_override: Optional[str] = None,
) -> Tuple[str, str, bool, bool]:
    """Resolve absolute paths for `handoff-mem` and `handoff-mem-mcp`, plus whether each was found on disk/PATH."""
    is_win = os.name == "nt"
    exe_dir = Path(sys.executable).resolve().parent

    def _find_bin(name: str, override: Optional[str]) -> Tuple[str, bool]:
        if override:
            return str(override), True
        candidates = [f"{name}.exe", f"{name}.cmd", name] if is_win else [name]
        for cand_name in candidates:
            cand = exe_dir / cand_name
            if cand.exists() and cand.is_file():
                return str(cand), True
        for subdir in ("Scripts", "bin"):
            for cand_name in candidates:
                cand = exe_dir / subdir / cand_name
                if cand.exists() and cand.is_file():
                    return str(cand), True
        found = shutil.which(name)
        if found:
            return str(Path(found).resolve()), True
        return name, False

    cli_bin, cli_found = _find_bin("handoff-mem", cli_override)
    mcp_bin, mcp_found = _find_bin("handoff-mem-mcp", mcp_override)
    return cli_bin, mcp_bin, cli_found, mcp_found


def resolve_binary_paths(
    *,
    cli_override: Optional[str] = None,
    mcp_override: Optional[str] = None,
) -> Tuple[str, str]:
    """Resolve absolute paths for `handoff-mem` and `handoff-mem-mcp` in the active Python env."""
    cli_bin, mcp_bin, _, _ = resolve_binary_paths_detailed(
        cli_override=cli_override, mcp_override=mcp_override
    )
    return cli_bin, mcp_bin


def atomic_write_utf8_lf(path: Path, text: str) -> None:
    """Atomically write UTF-8 LF text via same-directory temp file + fsync + os.replace (Python 3.9+)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n")
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(normalized)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp_path), str(path))
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def backup_file(path: Path, *, timestamp: Optional[str] = None) -> Optional[Path]:
    """Create `<file>.bak.<YYYYMMDDHHMMSS>` before mutating an existing file."""
    if not path.exists() or not path.is_file():
        return None
    ts = timestamp or datetime.now().strftime("%Y%m%d%H%M%S")
    bak = path.with_name(f"{path.name}.bak.{ts}")
    counter = 1
    while bak.exists():
        bak = path.with_name(f"{path.name}.bak.{ts}.{counter}")
        counter += 1
    shutil.copy2(str(path), str(bak))
    return bak


def detect_installed_harnesses(
    *,
    home_dir: Optional[Union[str, Path]] = None,
    workspace: Optional[Union[str, Path]] = None,
) -> List[str]:
    """Detect installed AI coding harnesses on the local machine / workspace."""
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    ws = Path(workspace).expanduser().resolve() if workspace is not None else Path.cwd().resolve()

    detected: List[str] = []
    if (home / ".gemini" / "config").exists() or (home / ".gemini" / "antigravity").exists():
        detected.append("antigravity")
    if (home / ".claude").exists():
        detected.append("claude-code")
    if (home / ".codex").exists():
        detected.append("codex")
    if (home / ".cursor").exists() or (ws / ".cursor").exists():
        detected.append("cursor")
    if (ws / ".clinerules").exists():
        detected.append("cline")
    if (ws / "opencode.json").exists():
        detected.append("opencode")
    return detected


def _read_json_dict(path: Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Load an existing JSON file (BOM-safe) as a dict, returning (data, error_message)."""
    if not path.exists():
        return {}, None
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"Failed to read UTF-8 JSON from {path}: {exc}"
    if not raw.strip():
        return {}, None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON in {path} (line {exc.lineno}, col {exc.colno}); refused to overwrite."
    if not isinstance(parsed, dict):
        return None, f"Expected top-level JSON object in {path}; refused to overwrite."
    return parsed, None


def _is_handoff_mem_hook_command(command: Any) -> bool:
    """Strictly detect whether a shell command invokes `handoff-mem hook|status|search`."""
    if not isinstance(command, str):
        return False
    cmd = command.strip()
    if not cmd:
        return False
    return bool(_HM_HOOK_BIN_RE.search(cmd) or _HM_HOOK_MOD_RE.search(cmd))


def _is_handoff_mem_hook_entry(entry: Any) -> bool:
    """Detect whether a flat or nested hook entry contains a handoff-mem hook command."""
    if not isinstance(entry, dict):
        return False
    if _is_handoff_mem_hook_command(entry.get("command")):
        return True
    nested = entry.get("hooks")
    if isinstance(nested, list):
        for item in nested:
            if isinstance(item, dict) and _is_handoff_mem_hook_command(item.get("command")):
                return True
    return False


def _strip_handoff_mem_from_hook_entries(entries: List[Any]) -> List[Any]:
    """Strip ONLY handoff-mem commands from hook entries while preserving co-located user hooks inside shared matchers."""
    preserved: List[Any] = []
    for entry in entries:
        if not isinstance(entry, dict):
            preserved.append(entry)
            continue
        if isinstance(entry.get("hooks"), list):
            kept_nested = [
                h
                for h in entry["hooks"]
                if not (isinstance(h, dict) and _is_handoff_mem_hook_command(h.get("command")))
            ]
            if kept_nested:
                new_entry = dict(entry)
                new_entry["hooks"] = kept_nested
                preserved.append(new_entry)
            # Only drop the outer matcher wrapper if its nested hooks list became completely empty
            continue
        if _is_handoff_mem_hook_command(entry.get("command")):
            continue
        preserved.append(entry)
    return preserved


def _apply_json_mutation(
    *,
    target: str,
    action: str,
    path: Path,
    mutator: Any,
    snippet: Any,
    dry_run: bool,
    print_only: bool,
    note: str = "",
) -> Dict[str, Any]:
    """Read, safely mutate, backup, and atomically write a JSON config file."""
    base_record: Dict[str, Any] = {
        "target": target,
        "action": action,
        "path": str(path),
        "target_path": str(path),
        "snippet": snippet,
    }
    if note:
        base_record["note"] = note

    if print_only:
        base_record["status"] = "print_only"
        return base_record

    existing, err = _read_json_dict(path)
    if err is not None or existing is None:
        base_record["status"] = "error_invalid_json"
        base_record["error"] = err or "Failed to load JSON"
        return base_record

    updated = copy.deepcopy(existing)
    mutator(updated)

    if updated == existing:
        base_record["status"] = "unchanged"
        return base_record

    if dry_run:
        base_record["status"] = "would_update" if path.exists() else "would_create"
        return base_record

    bak = backup_file(path)
    if bak is not None:
        base_record["backup_path"] = str(bak)
    existed_before = path.exists()
    atomic_write_utf8_lf(path, json.dumps(updated, ensure_ascii=False, indent=2) + "\n")
    base_record["status"] = "updated" if existed_before else "created"
    return base_record


def _merge_hooks_list_map(existing: Dict[str, Any], incoming_hooks: Dict[str, List[Any]]) -> None:
    """Merge Claude Code / Codex style `hooks: {Event: [...]}` without disturbing user hooks."""
    hooks_obj = existing.get("hooks")
    if not isinstance(hooks_obj, dict):
        hooks_obj = {}
        existing["hooks"] = hooks_obj
    for ev_name, new_entries in incoming_hooks.items():
        cur_list = hooks_obj.get(ev_name)
        if not isinstance(cur_list, list):
            cur_list = []
        preserved = _strip_handoff_mem_from_hook_entries(cur_list)
        hooks_obj[ev_name] = preserved + list(new_entries)


def _remove_hooks_list_map(existing: Dict[str, Any], event_names: Sequence[str]) -> None:
    """Remove only handoff-mem entries from Claude Code / Codex style `hooks`, cleaning empty containers."""
    hooks_obj = existing.get("hooks")
    if not isinstance(hooks_obj, dict):
        return
    for ev_name in list(hooks_obj.keys()):
        if event_names and ev_name not in event_names:
            continue
        cur_list = hooks_obj.get(ev_name)
        if not isinstance(cur_list, list):
            continue
        preserved = _strip_handoff_mem_from_hook_entries(cur_list)
        if preserved:
            hooks_obj[ev_name] = preserved
        else:
            hooks_obj.pop(ev_name, None)
    if not hooks_obj:
        existing.pop("hooks", None)


# ---------------------------------------------------------------------------
# Pure-stdlib TOML Lexical Scanner & Safe Merger for Codex config.toml
# ---------------------------------------------------------------------------


def _scan_toml_table_headers(lines: List[str]) -> List[int]:
    """Return 0-based line indices of genuine top-level TOML `[table]` / `[[array]]` headers.

    Properly tracks multiline strings (`\"\"\"` / `'''`), single-line strings, `#` comments, and
    nested array `[` `]` depth so multiline arrays or strings are never mistaken for table headers.
    """
    headers: List[int] = []
    multiline_delim: Optional[str] = None
    bracket_depth = 0

    for idx, line in enumerate(lines):
        if multiline_delim is None and bracket_depth == 0:
            if line.lstrip().startswith("["):
                headers.append(idx)

        i = 0
        n = len(line)
        in_single_quote = False
        in_double_quote = False

        while i < n:
            if multiline_delim is not None:
                if multiline_delim == '"""' and line[i] == "\\":
                    i += 2
                    continue
                if line.startswith(multiline_delim, i):
                    multiline_delim = None
                    i += 3
                    continue
                i += 1
                continue

            if in_double_quote:
                if line[i] == "\\":
                    i += 2
                    continue
                if line[i] == '"':
                    in_double_quote = False
                i += 1
                continue

            if in_single_quote:
                if line[i] == "'":
                    in_single_quote = False
                i += 1
                continue

            ch = line[i]
            if ch == "#":
                break
            if line.startswith('"""', i):
                multiline_delim = '"""'
                i += 3
                continue
            if line.startswith("'''", i):
                multiline_delim = "'''"
                i += 3
                continue
            if ch == '"':
                in_double_quote = True
                i += 1
                continue
            if ch == "'":
                in_single_quote = True
                i += 1
                continue
            if ch == "[":
                # Do not treat a genuine table header line as opening an array
                if not (idx in headers and i == len(line) - len(line.lstrip())):
                    bracket_depth += 1
                else:
                    # Skip the table header itself up to comment
                    break
            elif ch == "]":
                bracket_depth = max(0, bracket_depth - 1)
            i += 1

    return headers


def _render_codex_mcp_fence(
    *,
    mcp_command: str,
    db_path: Optional[str] = None,
    workspace: Optional[str] = None,
) -> List[str]:
    args: List[str] = []
    if workspace:
        args.extend(["--workspace", str(workspace)])
    if db_path:
        args.extend(["--db", str(db_path)])
    args_list = "[" + ", ".join(json.dumps(a) for a in args) + "]"
    return [
        TOML_MANAGED_BEGIN,
        "[mcp_servers.handoff_mem]",
        f"command = {json.dumps(str(mcp_command))}",
        f"args = {args_list}",
        TOML_MANAGED_END,
    ]


def _strip_paired_toml_managed_blocks(lines: List[str]) -> List[str]:
    """Remove ONLY properly paired `# >>> handoff-mem managed >>> ... # <<< handoff-mem managed <<<` blocks.

    Raises TomlMergeError if an unclosed BEGIN marker is detected so subsequent user config is never swallowed.
    """
    out: List[str] = []
    i = 0
    n = len(lines)
    while i < n:
        if lines[i].strip() == TOML_MANAGED_BEGIN:
            end_idx: Optional[int] = None
            j = i + 1
            while j < n:
                if lines[j].strip() == TOML_MANAGED_END:
                    end_idx = j
                    break
                if lines[j].strip() == TOML_MANAGED_BEGIN:
                    raise TomlMergeError(
                        "Nested or unclosed '# >>> handoff-mem managed >>>' marker in config.toml; refusing to modify."
                    )
                j += 1
            if end_idx is None:
                raise TomlMergeError(
                    "Unclosed '# >>> handoff-mem managed >>>' marker in config.toml; refusing to swallow user config."
                )
            i = end_idx + 1
            continue
        out.append(lines[i])
        i += 1
    return out


def _strip_simple_unmanaged_handoff_section(lines: List[str]) -> List[str]:
    """Strip a simple bare `[mcp_servers.handoff_mem]` table only when no subtable `[mcp_servers.handoff_mem.*]` exists."""
    header_indices = _scan_toml_table_headers(lines)
    header_set = set(header_indices)
    # If user defined subtables like [mcp_servers.handoff_mem.env], leave their custom config untouched
    if any(_TOML_HANDOFF_SUBTABLE_RE.match(lines[h]) for h in header_indices):
        return lines

    out: List[str] = []
    i = 0
    n = len(lines)
    while i < n:
        if i in header_set and _TOML_HANDOFF_MCP_RE.match(lines[i]):
            i += 1
            while i < n and i not in header_set:
                i += 1
            continue
        out.append(lines[i])
        i += 1
    return out


def _validate_toml_text(text: str, *, context: str) -> Optional[Dict[str, Any]]:
    tomllib = _load_tomllib()
    if tomllib is None or not text.strip():
        return None
    try:
        parsed = tomllib.loads(text)
    except Exception as exc:
        raise TomlMergeError(f"TOML validation failed ({context}): {exc}") from exc
    if not isinstance(parsed, dict):
        raise TomlMergeError(f"TOML validation failed ({context}): root must be a table.")
    return parsed


def merge_codex_config_toml_text(
    existing_text: str,
    *,
    mcp_command: str = "handoff-mem-mcp",
    token_limit: Optional[int] = None,
    db_path: Optional[str] = None,
    workspace: Optional[str] = None,
) -> str:
    """Safely merge `[mcp_servers.handoff_mem]` into Codex config.toml without self-planting auto-compact limits.

    Validates input and output via stdlib `tomllib` (Python 3.11+), strips UTF-8 BOM, removes legacy
    v0.2 `# handoff-mem managed` self-planted limit lines while preserving any user-authored
    `model_auto_compact_token_limit`, refuses unclosed markers, and never destroys user config.
    """
    clean_input = existing_text.lstrip("\ufeff").replace("\r\n", "\n")
    _validate_toml_text(clean_input, context="before merge")

    raw_lines = clean_input.splitlines()
    lines = _strip_paired_toml_managed_blocks(raw_lines)
    lines = _strip_simple_unmanaged_handoff_section(lines)
    # Clean up legacy v0.2 self-planted `# handoff-mem managed` limit lines without touching user-authored limits
    lines = [ln for ln in lines if not (_TOML_LIMIT_RE.match(ln) and TOML_LIMIT_TAG in ln)]

    while lines and not lines[-1].strip():
        lines.pop()

    remaining_text = "\n".join(lines) + ("\n" if lines else "")
    parsed_remaining = _validate_toml_text(remaining_text, context="intermediate")

    headers = _scan_toml_table_headers(lines)
    first_table_idx: Optional[int] = headers[0] if headers else None

    if parsed_remaining is not None:
        has_root_limit = "model_auto_compact_token_limit" in parsed_remaining
        mcp_tbl = parsed_remaining.get("mcp_servers")
        still_has_custom_handoff_mcp = isinstance(mcp_tbl, dict) and "handoff_mem" in mcp_tbl
    else:
        root_slice = lines[:first_table_idx] if first_table_idx is not None else lines
        has_root_limit = any(_TOML_LIMIT_RE.match(ln) for ln in root_slice)
        still_has_custom_handoff_mcp = any(
            _TOML_HANDOFF_MCP_RE.match(lines[h]) or _TOML_HANDOFF_SUBTABLE_RE.match(lines[h])
            for h in headers
        )

    # Only insert model_auto_compact_token_limit when explicitly requested by caller (never auto-plant 272000!)
    if token_limit is not None and int(token_limit) > 0 and not has_root_limit:
        limit_line = f"model_auto_compact_token_limit = {int(token_limit)}  {TOML_LIMIT_TAG}"
        if first_table_idx is None:
            if lines:
                lines.append(limit_line)
            else:
                lines = [limit_line]
        else:
            insert_at = first_table_idx
            while insert_at > 0 and not lines[insert_at - 1].strip():
                insert_at -= 1
            lines.insert(insert_at, limit_line)
            if insert_at + 1 < len(lines) and lines[insert_at + 1].strip():
                lines.insert(insert_at + 1, "")

    if not still_has_custom_handoff_mcp:
        fence = _render_codex_mcp_fence(mcp_command=mcp_command, db_path=db_path, workspace=workspace)
        if lines:
            lines.append("")
        lines.extend(fence)

    merged = "\n".join(lines) + "\n"
    _validate_toml_text(merged, context="after merge")
    return merged


def uninstall_codex_config_toml_text(existing_text: str) -> str:
    """Cleanly remove handoff-mem managed blocks from Codex config.toml while keeping all user settings intact."""
    clean_input = existing_text.lstrip("\ufeff").replace("\r\n", "\n")
    _validate_toml_text(clean_input, context="before uninstall")

    raw_lines = clean_input.splitlines()
    lines = _strip_paired_toml_managed_blocks(raw_lines)
    lines = _strip_simple_unmanaged_handoff_section(lines)

    cleaned: List[str] = []
    for ln in lines:
        if _TOML_LIMIT_RE.match(ln) and TOML_LIMIT_TAG in ln:
            continue
        cleaned.append(ln)
    while cleaned and not cleaned[-1].strip():
        cleaned.pop()
    while cleaned and not cleaned[0].strip():
        cleaned.pop(0)
    if not cleaned:
        return ""
    result = "\n".join(cleaned) + "\n"
    _validate_toml_text(result, context="after uninstall")
    return result


def _write_text_artifact(
    *,
    target: str,
    action: str,
    path: Path,
    content: str,
    dry_run: bool,
    print_only: bool,
    force: bool,
    note: str = "",
) -> Dict[str, Any]:
    """Install or update a standalone handoff-mem skill/rule markdown file."""
    rec: Dict[str, Any] = {
        "target": target,
        "action": action,
        "path": str(path),
        "target_path": str(path),
    }
    if note:
        rec["note"] = note
    if print_only:
        rec["status"] = "print_only"
        rec["snippet"] = content
        return rec

    norm_new = content.replace("\r\n", "\n")
    if path.exists():
        try:
            norm_old = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
        except (OSError, UnicodeDecodeError):
            norm_old = None
        if norm_old == norm_new:
            rec["status"] = "unchanged"
            if dry_run:
                rec["snippet"] = content
            return rec
        if not force:
            rec["status"] = "skipped_existing"
            if dry_run:
                rec["snippet"] = content
            return rec
        if dry_run:
            rec["status"] = "would_update"
            rec["snippet"] = content
            return rec
        bak = backup_file(path)
        if bak is not None:
            rec["backup_path"] = str(bak)
        atomic_write_utf8_lf(path, norm_new)
        rec["status"] = "updated"
        return rec

    if dry_run:
        rec["status"] = "would_create"
        rec["snippet"] = content
        return rec

    atomic_write_utf8_lf(path, norm_new)
    rec["status"] = "created"
    return rec


def _remove_standalone_file(
    *,
    target: str,
    action: str,
    path: Path,
    dry_run: bool,
) -> Dict[str, Any]:
    rec: Dict[str, Any] = {
        "target": target,
        "action": action,
        "path": str(path),
        "target_path": str(path),
    }
    if not path.exists():
        rec["status"] = "not_found"
        return rec
    if dry_run:
        rec["status"] = "would_remove"
        return rec
    path.unlink()
    rec["status"] = "removed"
    return rec


def install_harnesses(
    *,
    target: str = "auto",
    targets_override: Optional[Sequence[str]] = None,
    workspace: Optional[Union[str, Path]] = None,
    home_dir: Optional[Union[str, Path]] = None,
    role: str = "auto",
    dry_run: bool = False,
    print_only: bool = False,
    force: bool = False,
    install_hooks: bool = True,
    no_project_mcp: bool = False,
    pin_workspace: bool = False,
    cli_command: Optional[str] = None,
    mcp_command: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Install / safely merge handoff-mem skills, MCP configs, and auto-sentinel hooks for selected harnesses."""
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    ws = Path(workspace).expanduser().resolve() if workspace is not None else Path.cwd().resolve()
    cli_bin, mcp_bin, cli_found, mcp_found = resolve_binary_paths_detailed(
        cli_override=cli_command, mcp_override=mcp_command
    )
    skill_text = load_bundled_skill_text()

    detected = detect_installed_harnesses(home_dir=home, workspace=ws)
    if targets_override is not None:
        targets = [t for t in targets_override if t in ALL_TARGETS]
    elif target == "auto":
        targets = list(detected)
    elif target == "all":
        targets = list(ALL_TARGETS)
    elif "," in target:
        targets = []
        for piece in target.split(","):
            tok = _TARGET_ALIASES.get(piece.strip().lower(), piece.strip().lower())
            if tok in ALL_TARGETS and tok not in targets:
                targets.append(tok)
    else:
        targets = [_TARGET_ALIASES.get(target.strip().lower(), target.strip().lower())]

    warnings: List[str] = []
    if (not dry_run) and (not print_only):
        missing_bins: List[str] = []
        if not cli_found:
            missing_bins.append("handoff-mem")
        if not mcp_found:
            missing_bins.append("handoff-mem-mcp")
        if missing_bins:
            warnings.append(
                f"warning: executable not found on PATH ({', '.join(missing_bins)}) — run `pip install -e .` first"
            )

    actions: List[Dict[str, Any]] = []
    ws_str = str(ws)
    # Global MCP & Hook configs never pin a single workspace unless `--pin-workspace` is explicitly requested
    # so switching repositories never causes cross-project cold-memory split-brain.
    global_ws = ws_str if pin_workspace else None

    for tgt in targets:
        if tgt == "antigravity":
            skill_dst = home / ".agents" / "skills" / "handoff-mem" / "SKILL.md"
            if skill_text is not None:
                actions.append(
                    _write_text_artifact(
                        target=tgt,
                        action="install_skill",
                        path=skill_dst,
                        content=skill_text,
                        dry_run=dry_run,
                        print_only=print_only,
                        force=force,
                    )
                )
            else:
                actions.append(
                    {
                        "target": tgt,
                        "action": "install_skill",
                        "path": str(skill_dst),
                        "status": "skill_source_not_found",
                    }
                )

            agy_cfg_dir = default_antigravity_config_dir(home)
            mcp_cfg = generate_antigravity_mcp_config(
                db_path=db_path, mcp_command=mcp_bin, workspace=global_ws
            )

            def _mut_agy_mcp(d: Dict[str, Any], entry: Dict[str, Any] = mcp_cfg["mcpServers"]["handoff-mem"]) -> None:
                servers = d.get("mcpServers")
                if not isinstance(servers, dict):
                    servers = {}
                    d["mcpServers"] = servers
                servers["handoff-mem"] = entry

            actions.append(
                _apply_json_mutation(
                    target=tgt,
                    action="merge_mcp_config",
                    path=agy_cfg_dir / "mcp_config.json",
                    mutator=_mut_agy_mcp,
                    snippet=mcp_cfg,
                    dry_run=dry_run,
                    print_only=print_only,
                    note="Safely merges mcpServers['handoff-mem'] while preserving all other Antigravity MCP servers.",
                )
            )

            if install_hooks:
                hooks_cfg = generate_antigravity_hooks_config(
                    cli_command=cli_bin, role=role, workspace=global_ws
                )

                def _mut_agy_hooks(d: Dict[str, Any], block: Dict[str, Any] = hooks_cfg["handoff-mem"]) -> None:
                    d["handoff-mem"] = block

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="merge_hooks_config",
                        path=agy_cfg_dir / "hooks.json",
                        mutator=_mut_agy_hooks,
                        snippet=hooks_cfg,
                        dry_run=dry_run,
                        print_only=print_only,
                        note="Registers SessionStart cold-memory wakeup & PreInvocation 4D sentinel in ~/.gemini/config/hooks.json.",
                    )
                )

        elif tgt == "claude-code":
            skill_dst = home / ".claude" / "skills" / "handoff-mem" / "SKILL.md"
            if skill_text is not None:
                actions.append(
                    _write_text_artifact(
                        target=tgt,
                        action="install_skill",
                        path=skill_dst,
                        content=skill_text,
                        dry_run=dry_run,
                        print_only=print_only,
                        force=force,
                    )
                )

            if install_hooks:
                cc_hooks = generate_claude_hooks_config(
                    cli_command=cli_bin, role=role, workspace=global_ws
                )

                def _mut_cc_hooks(d: Dict[str, Any], incoming: Dict[str, Any] = cc_hooks["hooks"]) -> None:
                    _merge_hooks_list_map(d, incoming)

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="merge_hooks_config",
                        path=home / ".claude" / "settings.json",
                        mutator=_mut_cc_hooks,
                        snippet=cc_hooks,
                        dry_run=dry_run,
                        print_only=print_only,
                        note=(
                            "Safely merges PreCompact/Stop/SessionStart hooks into ~/.claude/settings.json "
                            "(never writes mcpServers into settings.json; never writes CLAUDE.md)."
                        ),
                    )
                )

            cc_mcp = generate_claude_mcp_config(
                db_path=db_path, mcp_command=mcp_bin, workspace=ws_str
            )
            if no_project_mcp:
                actions.append(
                    {
                        "target": tgt,
                        "action": "mcp_registration",
                        "status": "print_only",
                        "target_path": f".mcp.json (or run: {CLAUDE_MCP_ADD_COMMAND})",
                        "cli_command": CLAUDE_MCP_ADD_COMMAND,
                        "snippet": cc_mcp,
                        "note": "Skipped writing project .mcp.json (--no-project-mcp); register via CLI or copy snippet.",
                    }
                )
            else:
                def _mut_cc_mcp(d: Dict[str, Any], entry: Dict[str, Any] = cc_mcp["mcpServers"]["handoff-mem"]) -> None:
                    servers = d.get("mcpServers")
                    if not isinstance(servers, dict):
                        servers = {}
                        d["mcpServers"] = servers
                    servers["handoff-mem"] = entry

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="merge_mcp_config",
                        path=ws / ".mcp.json",
                        mutator=_mut_cc_mcp,
                        snippet=cc_mcp,
                        dry_run=dry_run,
                        print_only=print_only,
                        note=f"Safely merges project .mcp.json (or register globally via `{CLAUDE_MCP_ADD_COMMAND}`).",
                    )
                )

        elif tgt == "codex":
            skill_dst = home / ".agents" / "skills" / "handoff-mem" / "SKILL.md"
            if skill_text is not None:
                actions.append(
                    _write_text_artifact(
                        target=tgt,
                        action="install_skill",
                        path=skill_dst,
                        content=skill_text,
                        dry_run=dry_run,
                        print_only=print_only,
                        force=force,
                    )
                )

            toml_path = home / ".codex" / "config.toml"
            toml_snippet = generate_codex_config_toml(
                mcp_command=mcp_bin,
                db_path=db_path,
                workspace=global_ws,
            )
            toml_rec: Dict[str, Any] = {
                "target": tgt,
                "action": "merge_codex_toml",
                "path": str(toml_path),
                "target_path": str(toml_path),
                "snippet": toml_snippet,
                "note": "Safely merges fenced [mcp_servers.handoff_mem] without planting auto-compact limits or touching notify/plugins.",
            }
            if print_only:
                toml_rec["status"] = "print_only"
            else:
                existing_toml = ""
                read_err: Optional[str] = None
                if toml_path.exists():
                    try:
                        existing_toml = toml_path.read_text(encoding="utf-8-sig")
                    except (OSError, UnicodeDecodeError) as exc:
                        read_err = f"Failed to read UTF-8 TOML from {toml_path}: {exc}"
                if read_err is not None:
                    toml_rec["status"] = "error_invalid_toml"
                    toml_rec["error"] = read_err
                else:
                    try:
                        merged_toml = merge_codex_config_toml_text(
                            existing_toml,
                            mcp_command=mcp_bin,
                            db_path=db_path,
                            workspace=global_ws,
                        )
                    except TomlMergeError as exc:
                        toml_rec["status"] = "error_invalid_toml"
                        toml_rec["error"] = str(exc)
                    else:
                        if merged_toml == existing_toml.replace("\r\n", "\n"):
                            toml_rec["status"] = "unchanged"
                        elif dry_run:
                            toml_rec["status"] = "would_update" if toml_path.exists() else "would_create"
                        else:
                            existed_before = toml_path.exists()
                            bak = backup_file(toml_path)
                            if bak is not None:
                                toml_rec["backup_path"] = str(bak)
                            atomic_write_utf8_lf(toml_path, merged_toml)
                            toml_rec["status"] = "updated" if existed_before else "created"
            actions.append(toml_rec)

            if install_hooks:
                cdx_hooks = generate_codex_hooks_config(
                    cli_command=cli_bin, role=role, workspace=global_ws
                )

                def _mut_cdx_hooks(d: Dict[str, Any], incoming: Dict[str, Any] = cdx_hooks["hooks"]) -> None:
                    _merge_hooks_list_map(d, incoming)

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="merge_hooks_config",
                        path=home / ".codex" / "hooks.json",
                        mutator=_mut_cdx_hooks,
                        snippet=cdx_hooks,
                        dry_run=dry_run,
                        print_only=print_only,
                        note="Safely merges Codex SessionStart & Stop hooks into ~/.codex/hooks.json.",
                    )
                )

        elif tgt == "cursor":
            rule_path = ws / ".cursor" / "rules" / "handoff-mem.mdc"
            actions.append(
                _write_text_artifact(
                    target=tgt,
                    action="write_cursor_rule",
                    path=rule_path,
                    content=generate_cursor_rule_mdc(),
                    dry_run=dry_run,
                    print_only=print_only,
                    force=force,
                )
            )

            cur_mcp = generate_cursor_mcp_config(
                mcp_command=mcp_bin, db_path=db_path, workspace=ws_str
            )

            def _mut_cur_mcp(d: Dict[str, Any], entry: Dict[str, Any] = cur_mcp["mcpServers"]["handoff-mem"]) -> None:
                servers = d.get("mcpServers")
                if not isinstance(servers, dict):
                    servers = {}
                    d["mcpServers"] = servers
                servers["handoff-mem"] = entry

            actions.append(
                _apply_json_mutation(
                    target=tgt,
                    action="merge_mcp_config",
                    path=ws / ".cursor" / "mcp.json",
                    mutator=_mut_cur_mcp,
                    snippet=cur_mcp,
                    dry_run=dry_run,
                    print_only=print_only,
                    note="Safely merges .cursor/mcp.json without overwriting existing Cursor MCP servers.",
                )
            )

            if install_hooks:
                cur_hooks = generate_cursor_hooks_config(
                    cli_command=cli_bin, role=role, workspace=ws_str
                )

                def _mut_cur_hooks(d: Dict[str, Any], entry_list: List[Any] = cur_hooks["hooks"]["stop"]) -> None:
                    d.setdefault("version", 1)
                    hooks_obj = d.get("hooks")
                    if not isinstance(hooks_obj, dict):
                        hooks_obj = {}
                        d["hooks"] = hooks_obj
                    cur_stop = hooks_obj.get("stop")
                    if not isinstance(cur_stop, list):
                        cur_stop = []
                    preserved = _strip_handoff_mem_from_hook_entries(cur_stop)
                    hooks_obj["stop"] = preserved + list(entry_list)

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="merge_hooks_config",
                        path=ws / ".cursor" / "hooks.json",
                        mutator=_mut_cur_hooks,
                        snippet=cur_hooks,
                        dry_run=dry_run,
                        print_only=print_only,
                        note="Safely merges Cursor v1 stop hook into .cursor/hooks.json.",
                    )
                )

        elif tgt == "cline":
            actions.append(
                _write_text_artifact(
                    target=tgt,
                    action="write_cline_rule",
                    path=ws / ".clinerules" / "handoff-mem.md",
                    content=generate_cline_rule_markdown(),
                    dry_run=dry_run,
                    print_only=print_only,
                    force=force,
                )
            )

        elif tgt == "opencode":
            oc_cfg = generate_opencode_config(
                db_path=db_path, mcp_command=mcp_bin, workspace=ws_str
            )

            def _mut_oc(d: Dict[str, Any], entry: Dict[str, Any] = oc_cfg["mcp"]["handoff-mem"]) -> None:
                mcp_obj = d.get("mcp")
                if not isinstance(mcp_obj, dict):
                    mcp_obj = {}
                    d["mcp"] = mcp_obj
                mcp_obj["handoff-mem"] = entry

            actions.append(
                _apply_json_mutation(
                    target=tgt,
                    action="merge_opencode_config",
                    path=ws / "opencode.json",
                    mutator=_mut_oc,
                    snippet=oc_cfg,
                    dry_run=dry_run,
                    print_only=print_only,
                    note="Safely merges mcp['handoff-mem'] into opencode.json.",
                )
            )

    errors = [a for a in actions if str(a.get("status", "")).startswith("error_")]
    return {
        "mode": "print_only" if print_only else ("dry_run" if dry_run else "install"),
        "dry_run": dry_run,
        "print_only": print_only,
        "target": target,
        "targets_resolved": targets,
        "detected_harnesses": detected,
        "cli_command": cli_bin,
        "mcp_command": mcp_bin,
        "cli_found": cli_found,
        "mcp_found": mcp_found,
        "warnings": warnings,
        "workspace": ws_str,
        "ok": len(errors) == 0,
        "actions": actions,
    }


def _shared_agents_skill_in_use_by_peer(
    *,
    uninstalling_targets: Sequence[str],
    home: Path,
    ws: Path,
) -> Optional[str]:
    """Return peer harness name ('codex' or 'antigravity') if it still uses shared ~/.agents/skills/handoff-mem/SKILL.md."""
    tgt_set = set(uninstalling_targets)
    status = inspect_harness_installations(home_dir=home, workspace=ws)
    if "antigravity" in tgt_set and "codex" not in tgt_set:
        cdx = status["codex"]
        if cdx.get("mcp_configured") or cdx.get("hooks_configured"):
            return "codex"
    if "codex" in tgt_set and "antigravity" not in tgt_set:
        agy = status["antigravity"]
        if agy.get("mcp_configured") or agy.get("hooks_configured"):
            return "antigravity"
    return None


def uninstall_harnesses(
    *,
    target: str = "auto",
    workspace: Optional[Union[str, Path]] = None,
    home_dir: Optional[Union[str, Path]] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Safely remove ONLY handoff-mem managed entries & files while preserving all user configs."""
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    ws = Path(workspace).expanduser().resolve() if workspace is not None else Path.cwd().resolve()

    detected = detect_installed_harnesses(home_dir=home, workspace=ws)
    if target == "auto":
        targets = list(detected)
    elif target == "all":
        targets = list(ALL_TARGETS)
    else:
        targets = [target]

    actions: List[Dict[str, Any]] = []
    handled_shared_agents_skill = False
    shared_skill_peer = _shared_agents_skill_in_use_by_peer(
        uninstalling_targets=targets, home=home, ws=ws
    )

    for tgt in targets:
        if tgt == "antigravity":
            if not handled_shared_agents_skill:
                skill_path = home / ".agents" / "skills" / "handoff-mem" / "SKILL.md"
                if shared_skill_peer is not None and skill_path.exists():
                    actions.append(
                        {
                            "target": tgt,
                            "action": "remove_skill",
                            "path": str(skill_path),
                            "target_path": str(skill_path),
                            "status": "kept_shared_skill",
                            "note": f"Preserved shared SKILL.md because '{shared_skill_peer}' still has handoff-mem configured.",
                        }
                    )
                else:
                    actions.append(
                        _remove_standalone_file(
                            target=tgt,
                            action="remove_skill",
                            path=skill_path,
                            dry_run=dry_run,
                        )
                    )
                handled_shared_agents_skill = True

            agy_cfg_dir = default_antigravity_config_dir(home)
            mcp_path = agy_cfg_dir / "mcp_config.json"
            if mcp_path.exists():
                def _unmut_agy_mcp(d: Dict[str, Any]) -> None:
                    if isinstance(d.get("mcpServers"), dict):
                        d["mcpServers"].pop("handoff-mem", None)

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="unmerge_mcp_config",
                        path=mcp_path,
                        mutator=_unmut_agy_mcp,
                        snippet={},
                        dry_run=dry_run,
                        print_only=False,
                    )
                )

            hooks_path = agy_cfg_dir / "hooks.json"
            if hooks_path.exists():
                def _unmut_agy_hooks(d: Dict[str, Any]) -> None:
                    d.pop("handoff-mem", None)

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="unmerge_hooks_config",
                        path=hooks_path,
                        mutator=_unmut_agy_hooks,
                        snippet={},
                        dry_run=dry_run,
                        print_only=False,
                    )
                )

        elif tgt == "claude-code":
            actions.append(
                _remove_standalone_file(
                    target=tgt,
                    action="remove_skill",
                    path=home / ".claude" / "skills" / "handoff-mem" / "SKILL.md",
                    dry_run=dry_run,
                )
            )
            cc_settings = home / ".claude" / "settings.json"
            if cc_settings.exists():
                def _unmut_cc_hooks(d: Dict[str, Any]) -> None:
                    _remove_hooks_list_map(d, ("PreCompact", "Stop", "SessionStart"))

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="unmerge_hooks_config",
                        path=cc_settings,
                        mutator=_unmut_cc_hooks,
                        snippet={},
                        dry_run=dry_run,
                        print_only=False,
                    )
                )
            proj_mcp = ws / ".mcp.json"
            if proj_mcp.exists():
                def _unmut_cc_mcp(d: Dict[str, Any]) -> None:
                    if isinstance(d.get("mcpServers"), dict):
                        d["mcpServers"].pop("handoff-mem", None)

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="unmerge_mcp_config",
                        path=proj_mcp,
                        mutator=_unmut_cc_mcp,
                        snippet={},
                        dry_run=dry_run,
                        print_only=False,
                    )
                )

        elif tgt == "codex":
            if not handled_shared_agents_skill:
                skill_path = home / ".agents" / "skills" / "handoff-mem" / "SKILL.md"
                if shared_skill_peer is not None and skill_path.exists():
                    actions.append(
                        {
                            "target": tgt,
                            "action": "remove_skill",
                            "path": str(skill_path),
                            "target_path": str(skill_path),
                            "status": "kept_shared_skill",
                            "note": f"Preserved shared SKILL.md because '{shared_skill_peer}' still has handoff-mem configured.",
                        }
                    )
                else:
                    actions.append(
                        _remove_standalone_file(
                            target=tgt,
                            action="remove_skill",
                            path=skill_path,
                            dry_run=dry_run,
                        )
                    )
                handled_shared_agents_skill = True

            toml_path = home / ".codex" / "config.toml"
            if toml_path.exists():
                rec: Dict[str, Any] = {
                    "target": tgt,
                    "action": "unmerge_codex_toml",
                    "path": str(toml_path),
                    "target_path": str(toml_path),
                }
                try:
                    existing_toml = toml_path.read_text(encoding="utf-8-sig")
                    unmerged_toml = uninstall_codex_config_toml_text(existing_toml)
                except (OSError, UnicodeDecodeError, TomlMergeError) as exc:
                    rec["status"] = "error_invalid_toml"
                    rec["error"] = str(exc)
                else:
                    if unmerged_toml == existing_toml.replace("\r\n", "\n"):
                        rec["status"] = "unchanged"
                    elif dry_run:
                        rec["status"] = "would_update"
                    else:
                        bak = backup_file(toml_path)
                        if bak is not None:
                            rec["backup_path"] = str(bak)
                        atomic_write_utf8_lf(toml_path, unmerged_toml)
                        rec["status"] = "updated"
                actions.append(rec)

            cdx_hooks_path = home / ".codex" / "hooks.json"
            if cdx_hooks_path.exists():
                def _unmut_cdx_hooks(d: Dict[str, Any]) -> None:
                    _remove_hooks_list_map(d, ("SessionStart", "Stop"))

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="unmerge_hooks_config",
                        path=cdx_hooks_path,
                        mutator=_unmut_cdx_hooks,
                        snippet={},
                        dry_run=dry_run,
                        print_only=False,
                    )
                )

        elif tgt == "cursor":
            actions.append(
                _remove_standalone_file(
                    target=tgt,
                    action="remove_cursor_rule",
                    path=ws / ".cursor" / "rules" / "handoff-mem.mdc",
                    dry_run=dry_run,
                )
            )
            cur_mcp_path = ws / ".cursor" / "mcp.json"
            if cur_mcp_path.exists():
                def _unmut_cur_mcp(d: Dict[str, Any]) -> None:
                    if isinstance(d.get("mcpServers"), dict):
                        d["mcpServers"].pop("handoff-mem", None)

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="unmerge_mcp_config",
                        path=cur_mcp_path,
                        mutator=_unmut_cur_mcp,
                        snippet={},
                        dry_run=dry_run,
                        print_only=False,
                    )
                )
            cur_hooks_path = ws / ".cursor" / "hooks.json"
            if cur_hooks_path.exists():
                def _unmut_cur_hooks(d: Dict[str, Any]) -> None:
                    hooks_obj = d.get("hooks")
                    if isinstance(hooks_obj, dict) and isinstance(hooks_obj.get("stop"), list):
                        preserved = _strip_handoff_mem_from_hook_entries(hooks_obj["stop"])
                        if preserved:
                            hooks_obj["stop"] = preserved
                        else:
                            hooks_obj.pop("stop", None)
                        if not hooks_obj:
                            d.pop("hooks", None)

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="unmerge_hooks_config",
                        path=cur_hooks_path,
                        mutator=_unmut_cur_hooks,
                        snippet={},
                        dry_run=dry_run,
                        print_only=False,
                    )
                )

        elif tgt == "cline":
            actions.append(
                _remove_standalone_file(
                    target=tgt,
                    action="remove_cline_rule",
                    path=ws / ".clinerules" / "handoff-mem.md",
                    dry_run=dry_run,
                )
            )

        elif tgt == "opencode":
            oc_path = ws / "opencode.json"
            if oc_path.exists():
                def _unmut_oc(d: Dict[str, Any]) -> None:
                    if isinstance(d.get("mcp"), dict):
                        d["mcp"].pop("handoff-mem", None)

                actions.append(
                    _apply_json_mutation(
                        target=tgt,
                        action="unmerge_opencode_config",
                        path=oc_path,
                        mutator=_unmut_oc,
                        snippet={},
                        dry_run=dry_run,
                        print_only=False,
                    )
                )

    errors = [a for a in actions if str(a.get("status", "")).startswith("error_")]
    return {
        "mode": "uninstall",
        "dry_run": dry_run,
        "target": target,
        "targets_resolved": targets,
        "detected_harnesses": detected,
        "workspace": str(ws),
        "ok": len(errors) == 0,
        "actions": actions,
    }


def inspect_harness_installations(
    *,
    home_dir: Optional[Union[str, Path]] = None,
    workspace: Optional[Union[str, Path]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Inspect real Skill/Rule + MCP + Hooks installation state across Antigravity, Claude Code, Codex, and Cursor."""
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    ws = Path(workspace).expanduser().resolve() if workspace is not None else Path.cwd().resolve()

    # 1. Antigravity
    agy_cfg_dir = default_antigravity_config_dir(home)
    agy_mcp_data, _ = _read_json_dict(agy_cfg_dir / "mcp_config.json")
    agy_hooks_data, _ = _read_json_dict(agy_cfg_dir / "hooks.json")
    agy_status = {
        "detected": agy_cfg_dir.exists() or default_brain_dir(home).exists(),
        "skill_installed": (home / ".agents" / "skills" / "handoff-mem" / "SKILL.md").exists(),
        "mcp_configured": bool(
            isinstance(agy_mcp_data, dict)
            and isinstance(agy_mcp_data.get("mcpServers"), dict)
            and "handoff-mem" in agy_mcp_data["mcpServers"]
        ),
        "hooks_configured": bool(
            isinstance(agy_hooks_data, dict) and "handoff-mem" in agy_hooks_data
        ),
        "config_dir": str(agy_cfg_dir),
    }

    # 2. Claude Code
    cc_settings, _ = _read_json_dict(home / ".claude" / "settings.json")
    cc_proj_mcp, _ = _read_json_dict(ws / ".mcp.json")
    cc_hooks_ok = False
    if isinstance(cc_settings, dict) and isinstance(cc_settings.get("hooks"), dict):
        for ev_entries in cc_settings["hooks"].values():
            if isinstance(ev_entries, list) and any(_is_handoff_mem_hook_entry(e) for e in ev_entries):
                cc_hooks_ok = True
                break
    cc_status = {
        "detected": (home / ".claude").exists(),
        "skill_installed": (home / ".claude" / "skills" / "handoff-mem" / "SKILL.md").exists(),
        "mcp_configured": bool(
            isinstance(cc_proj_mcp, dict)
            and isinstance(cc_proj_mcp.get("mcpServers"), dict)
            and "handoff-mem" in cc_proj_mcp["mcpServers"]
        ),
        "hooks_configured": cc_hooks_ok,
        "settings_path": str(home / ".claude" / "settings.json"),
    }

    # 3. Codex CLI
    cdx_toml = home / ".codex" / "config.toml"
    cdx_mcp_ok = False
    if cdx_toml.exists():
        try:
            txt = cdx_toml.read_text(encoding="utf-8-sig")
            tomllib = _load_tomllib()
            if tomllib is not None and txt.strip():
                parsed_cdx = tomllib.loads(txt)
                cdx_mcp_ok = isinstance(parsed_cdx.get("mcp_servers"), dict) and "handoff_mem" in parsed_cdx["mcp_servers"]
            else:
                cdx_mcp_ok = any(_TOML_HANDOFF_MCP_RE.match(ln) for ln in txt.splitlines())
        except Exception:
            cdx_mcp_ok = False
    cdx_hooks_data, _ = _read_json_dict(home / ".codex" / "hooks.json")
    cdx_hooks_ok = False
    if isinstance(cdx_hooks_data, dict) and isinstance(cdx_hooks_data.get("hooks"), dict):
        for ev_entries in cdx_hooks_data["hooks"].values():
            if isinstance(ev_entries, list) and any(_is_handoff_mem_hook_entry(e) for e in ev_entries):
                cdx_hooks_ok = True
                break
    cdx_status = {
        "detected": (home / ".codex").exists(),
        "skill_installed": (home / ".agents" / "skills" / "handoff-mem" / "SKILL.md").exists(),
        "mcp_configured": cdx_mcp_ok,
        "hooks_configured": cdx_hooks_ok,
        "config_path": str(cdx_toml),
    }

    # 4. Cursor
    cur_mcp_data, _ = _read_json_dict(ws / ".cursor" / "mcp.json")
    cur_hooks_data, _ = _read_json_dict(ws / ".cursor" / "hooks.json")
    cur_hooks_ok = False
    if isinstance(cur_hooks_data, dict) and isinstance(cur_hooks_data.get("hooks"), dict):
        stop_list = cur_hooks_data["hooks"].get("stop")
        if isinstance(stop_list, list) and any(_is_handoff_mem_hook_entry(e) for e in stop_list):
            cur_hooks_ok = True
    cur_status = {
        "detected": (home / ".cursor").exists() or (ws / ".cursor").exists(),
        "rule_installed": (ws / ".cursor" / "rules" / "handoff-mem.mdc").exists(),
        "mcp_configured": bool(
            isinstance(cur_mcp_data, dict)
            and isinstance(cur_mcp_data.get("mcpServers"), dict)
            and "handoff-mem" in cur_mcp_data["mcpServers"]
        ),
        "hooks_configured": cur_hooks_ok,
        "cursor_dir": str(ws / ".cursor"),
    }

    return {
        "antigravity": agy_status,
        "claude-code": cc_status,
        "codex": cdx_status,
        "cursor": cur_status,
    }


# ---------------------------------------------------------------------------
# Human-Friendly Interactive Setup Wizard & Non-Interactive AI One-Shot Setup
# ---------------------------------------------------------------------------


def ensure_gitignore_entry(
    workspace: Union[str, Path],
    entry: str = ".handoff-mem/",
    *,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Idempotently ensure `.handoff-mem/` is listed in `<workspace>/.gitignore` without altering existing newlines."""
    ws = Path(workspace).expanduser().resolve()
    gi_path = ws / ".gitignore"
    normalized_targets = {
        entry.strip(),
        entry.strip().rstrip("/"),
        "/" + entry.strip().lstrip("/"),
        "/" + entry.strip().lstrip("/").rstrip("/"),
    }

    if gi_path.exists():
        try:
            raw_bytes = gi_path.read_bytes()
            raw_text = raw_bytes.decode("utf-8-sig")
            has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        except (OSError, UnicodeDecodeError) as exc:
            return {"status": "error", "path": str(gi_path), "error": str(exc)}

        for line in raw_text.splitlines():
            if line.strip() in normalized_targets:
                return {"status": "unchanged", "path": str(gi_path)}

        if dry_run:
            return {"status": "would_update", "path": str(gi_path)}

        # Preserve existing line-ending convention (CRLF vs LF) cleanly
        eol = "\r\n" if "\r\n" in raw_text else "\n"
        prefix = "" if (not raw_text or raw_text.endswith(("\n", "\r"))) else eol
        new_text = raw_text + prefix + entry + eol
        encoded = (b"\xef\xbb\xbf" if has_bom else b"") + new_text.encode("utf-8")
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(gi_path.parent),
                prefix=".gitignore.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(encoded)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            os.replace(str(tmp_path), str(gi_path))
        except Exception:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise
        return {"status": "updated", "path": str(gi_path)}

    if dry_run:
        return {"status": "would_create", "path": str(gi_path)}

    atomic_write_utf8_lf(gi_path, entry + "\n")
    return {"status": "created", "path": str(gi_path)}


def init_workspace_cold_vault(
    workspace: Union[str, Path],
    *,
    db_path: Optional[Union[str, Path]] = None,
    role: str = "auto",
    harness: str = "antigravity",
    force: bool = False,
) -> Dict[str, Any]:
    """Initialize `.handoff-mem/` SQLite WAL cold vault, hot handoff dir, and config.json."""
    from handoff_mem import __version__
    from handoff_mem.cold_db import ColdDB

    ws = Path(workspace).expanduser().resolve()
    state_dir = ws / ".handoff-mem"
    resolved_db = Path(db_path).expanduser() if db_path else state_dir / "memory.sqlite3"
    hot_dir = state_dir / "hot"
    hot_dir.mkdir(parents=True, exist_ok=True)

    with ColdDB(resolved_db) as db:
        report = db.verify_integrity()

    cfg_path = state_dir / "config.json"
    if not cfg_path.exists() or force:
        cfg_obj: Dict[str, Any] = {
            "schema_version": 2,
            "version": __version__,
            "preset": "balanced",
            "defaults": {
                "harness": harness,
                "billing_mode": "auto",
            },
            "db_path": str(resolved_db),
            "hot_dir": str(hot_dir),
        }
        if role and role.strip().lower() != "auto":
            cfg_obj["defaults"]["role"] = role.strip().lower()
        atomic_write_utf8_lf(
            cfg_path,
            json.dumps(cfg_obj, ensure_ascii=False, indent=2) + "\n",
        )

    return {
        "initialized": True,
        "state_dir": str(state_dir),
        "db_path": str(resolved_db),
        "hot_dir": str(hot_dir),
        "integrity_ok": report.ok,
    }


def _parse_target_selection(raw: str, detected: Sequence[str]) -> Optional[List[str]]:
    """Parse user target selection (`''`, `'all'`, `'1,2'`, `'1 3'`, `'cursor,claude-code'`). Returns None if invalid."""
    text = (raw or "").strip()
    if not text:
        return list(detected)
    low = text.lower()
    if low == "all":
        return list(ALL_TARGETS)
    if low in ("none", "skip", "0"):
        return []

    tokens = [tok for tok in re.split(r"[\s,;]+", low) if tok]
    if not tokens:
        return list(detected)

    selected: List[str] = []
    for tok in tokens:
        if tok == "all":
            return list(ALL_TARGETS)
        if tok.isdigit():
            idx = int(tok)
            if 1 <= idx <= len(HARNESS_CATALOG):
                name = HARNESS_CATALOG[idx - 1][0]
                if name not in selected:
                    selected.append(name)
                continue
            return None
        mapped = _TARGET_ALIASES.get(tok, tok)
        if mapped in ALL_TARGETS:
            if mapped not in selected:
                selected.append(mapped)
            continue
        return None
    return selected


def _prompt_yes_no(
    prompt: str,
    *,
    default: bool,
    input_fn: Callable[[str], str],
) -> bool:
    ans = (input_fn(prompt) or "").strip().lower()
    if not ans:
        return default
    if ans in ("y", "yes", "1", "true"):
        return True
    if ans in ("n", "no", "0", "false"):
        return False
    return default


def run_setup_wizard(
    *,
    workspace: Optional[Union[str, Path]] = None,
    home_dir: Optional[Union[str, Path]] = None,
    target: str = "auto",
    role: str = "auto",
    yes: bool = False,
    dry_run: bool = False,
    print_only: bool = False,
    uninstall: bool = False,
    force: bool = False,
    install_hooks: Optional[bool] = None,
    no_project_mcp: bool = False,
    pin_workspace: bool = False,
    init_project: Optional[bool] = None,
    db_path: Optional[str] = None,
    cli_command: Optional[str] = None,
    mcp_command: Optional[str] = None,
    interactive: Optional[bool] = None,
    input_fn: Optional[Callable[[str], str]] = None,
    output_fn: Optional[Callable[[str], None]] = None,
    emit_json: bool = False,
) -> Dict[str, Any]:
    """Run human-friendly interactive setup OR guaranteed non-blocking AI one-shot setup.

    Never calls `input()` when `yes=True`, `dry_run=True`, `print_only=True`, `uninstall=True`,
    `emit_json=True`, or stdin is not a TTY.
    """
    from handoff_mem import __version__
    from handoff_mem.hooks import run_hook_self_test

    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    ws = Path(workspace).expanduser().resolve() if workspace is not None else Path.cwd().resolve()
    say: Callable[[str], None] = output_fn if output_fn is not None else (lambda _s: None) if emit_json else print
    ask: Callable[[str], str] = input_fn if input_fn is not None else input

    # Strict anti-deadlock guard for AI / piped / headless callers
    if yes or dry_run or print_only or uninstall or emit_json:
        is_interactive = False
    elif interactive is not None:
        is_interactive = bool(interactive)
    else:
        try:
            is_interactive = bool(sys.stdin is not None and sys.stdin.isatty())
        except Exception:
            is_interactive = False

    if uninstall:
        un_res = uninstall_harnesses(target=target, workspace=ws, home_dir=home, dry_run=dry_run)
        say(f"[handoff-mem v{__version__} setup --uninstall] ok={un_res['ok']}")
        for act in un_res["actions"]:
            say(f"  - [{act['target']}] {act['action']}: {act.get('status')} ({act.get('path', '')})")
        return {
            "mode": "uninstall",
            "interactive": False,
            "cancelled": False,
            "ok": bool(un_res.get("ok", True)),
            "uninstall": un_res,
        }

    detected = detect_installed_harnesses(home_dir=home, workspace=ws)
    vault_path = Path(db_path).expanduser() if db_path else ws / ".handoff-mem" / "memory.sqlite3"
    vault_exists = vault_path.exists()

    selected_targets: Optional[List[str]] = None
    do_init: bool = (not vault_exists) if init_project is None else bool(init_project)
    use_hooks: bool = True if install_hooks is None else bool(install_hooks)

    # S1-3: Validate explicit --target upfront in BOTH interactive and non-interactive modes (never silently succeed on typos!)
    explicit_targets: Optional[List[str]] = None
    if target not in ("auto", "all"):
        parsed_explicit = _parse_target_selection(target, detected)
        if parsed_explicit is None:
            err_msg = (
                f"Invalid --target value {target!r}. Expected 'auto', 'all', or valid harness name(s): "
                f"{', '.join(ALL_TARGETS)}."
            )
            say(f"Error: {err_msg}")
            return {
                "mode": "setup",
                "interactive": is_interactive,
                "cancelled": False,
                "ok": False,
                "error": err_msg,
                "workspace": str(ws),
            }
        explicit_targets = parsed_explicit

    if is_interactive:
        say(f"\n=== handoff-mem v{__version__} Interactive Setup ===")
        say(f"Workspace: {ws}")
        say("\nDetected AI coding harnesses:")
        for idx, (hname, loc_hint) in enumerate(HARNESS_CATALOG, start=1):
            badge = "[detected]" if hname in detected else "[not found]"
            say(f"  [{idx}] {hname:<12} ({loc_hint:<20}) {badge}")

        # Step 2: Select targets
        if target == "all":
            selected_targets = list(ALL_TARGETS)
        elif explicit_targets is not None:
            selected_targets = list(explicit_targets)
        else:
            if detected:
                prompt_tgt = (
                    f"\nSelect targets [Enter = detected ({', '.join(detected)}), "
                    "numbers e.g. 1,2 / names / all]: "
                )
            else:
                prompt_tgt = "\nNo harnesses auto-detected. Select targets [numbers e.g. 1,2 / names / all, Enter = skip]: "
            for _attempt in range(3):
                try:
                    raw_sel = ask(prompt_tgt)
                except (EOFError, KeyboardInterrupt):
                    say("\nSetup cancelled. No files were modified.")
                    return {"mode": "setup", "interactive": True, "cancelled": True, "ok": True}
                parsed = _parse_target_selection(raw_sel, detected)
                if parsed is not None:
                    selected_targets = parsed
                    break
                say("  Invalid selection. Enter numbers (e.g. 1,2), harness names, 'all', or press Enter.")
            if selected_targets is None:
                selected_targets = list(detected)

        # Step 3: Ask whether to initialize workspace cold memory
        if vault_exists:
            say(f"\nCold memory already initialized at {vault_path} (ready).")
            do_init = False
        elif init_project is None:
            try:
                do_init = _prompt_yes_no(
                    f"Initialize .handoff-mem/ in {ws} and add to .gitignore? [Y/n]: ",
                    default=True,
                    input_fn=ask,
                )
            except (EOFError, KeyboardInterrupt):
                say("\nSetup cancelled. No files were modified.")
                return {"mode": "setup", "interactive": True, "cancelled": True, "ok": True}

        # Step 4: Ask whether to enable automatic handoff reminder hooks
        if install_hooks is None and selected_targets:
            try:
                use_hooks = _prompt_yes_no(
                    "Enable automatic handoff reminder hooks (event-driven; silent when GREEN)? [Y/n]: ",
                    default=True,
                    input_fn=ask,
                )
            except (EOFError, KeyboardInterrupt):
                say("\nSetup cancelled. No files were modified.")
                return {"mode": "setup", "interactive": True, "cancelled": True, "ok": True}

        # Step 5: Dry-run preview + confirmation (including .gitignore update even when cold vault already exists!)
        preview = install_harnesses(
            target=target,
            targets_override=selected_targets,
            workspace=ws,
            home_dir=home,
            role=role,
            dry_run=True,
            force=force,
            install_hooks=use_hooks,
            no_project_mcp=no_project_mcp,
            pin_workspace=pin_workspace,
            cli_command=cli_command,
            mcp_command=mcp_command,
            db_path=db_path,
        )
        should_check_gitignore = do_init or (vault_exists and init_project is not False)
        gi_preview = ensure_gitignore_entry(ws, ".handoff-mem/", dry_run=True) if should_check_gitignore else None
        show_gi_preview = gi_preview is not None and (do_init or gi_preview.get("status") != "unchanged")

        say("\nPlanned changes:")
        if do_init:
            say(f"  - [project] init cold vault -> {vault_path} (would_create)")
        if show_gi_preview and gi_preview is not None:
            say(f"  - [project] .gitignore -> {gi_preview['path']} ({gi_preview['status']})")
        if not preview["actions"] and not do_init and not show_gi_preview:
            say("  (nothing to change)")
        for act in preview["actions"]:
            say(f"  - [{act['target']}] {act['action']} -> {act.get('path', act.get('target_path', ''))} ({act.get('status')})")

        try:
            proceed = _prompt_yes_no(
                "\nExisting configs will be backed up to *.bak.<timestamp>; your other MCP servers & hooks will never be touched. Proceed? [Y/n]: ",
                default=True,
                input_fn=ask,
            )
        except (EOFError, KeyboardInterrupt):
            proceed = False

        if not proceed:
            say("Setup cancelled. No files were modified.")
            return {
                "mode": "setup",
                "interactive": True,
                "cancelled": True,
                "ok": True,
                "planned_actions": preview["actions"],
            }
    else:
        # Non-interactive one-shot mode (AI / --yes / pipe / --dry-run / --json)
        if target == "auto":
            selected_targets = list(detected)
        elif target == "all":
            selected_targets = list(ALL_TARGETS)
        else:
            selected_targets = list(explicit_targets or [])

    # Step 6: Execute workspace init + .gitignore + safe-merge install + doctor self-test
    init_res: Optional[Dict[str, Any]] = None
    gi_res: Optional[Dict[str, Any]] = None
    if do_init and not print_only:
        if dry_run:
            init_res = {
                "initialized": False,
                "status": "would_create" if not vault_exists else "existing",
                "db_path": str(vault_path),
            }
            gi_res = ensure_gitignore_entry(ws, ".handoff-mem/", dry_run=True)
        else:
            primary_harness = selected_targets[0] if selected_targets else "antigravity"
            init_res = init_workspace_cold_vault(
                ws,
                db_path=db_path,
                role=role,
                harness=primary_harness,
                force=force,
            )
            gi_res = ensure_gitignore_entry(ws, ".handoff-mem/", dry_run=False)
    elif vault_exists and not dry_run and not print_only and (init_project is not False):
        # Vault already exists: still ensure .gitignore cleanly ignores .handoff-mem/ (idempotent)
        gi_res = ensure_gitignore_entry(ws, ".handoff-mem/", dry_run=False)

    install_res = install_harnesses(
        target=target,
        targets_override=selected_targets,
        workspace=ws,
        home_dir=home,
        role=role,
        dry_run=dry_run,
        print_only=print_only,
        force=force,
        install_hooks=use_hooks,
        no_project_mcp=no_project_mcp,
        pin_workspace=pin_workspace,
        cli_command=cli_command,
        mcp_command=mcp_command,
        db_path=db_path,
    )

    installations: Optional[Dict[str, Any]] = None
    hook_self_test: Optional[Dict[str, Any]] = None
    if not print_only:
        installations = inspect_harness_installations(home_dir=home, workspace=ws)
        hook_self_test = run_hook_self_test()

    ok = (
        bool(install_res.get("ok", True))
        and (init_res is None or dry_run or bool(init_res.get("integrity_ok", True)))
        and (hook_self_test is None or bool(hook_self_test.get("passed", True)))
    )

    # Human summary output
    say(f"\n=== handoff-mem v{__version__} Setup Summary ({'OK' if ok else 'ISSUES FOUND'}) ===")
    if init_res is not None:
        st_lbl = init_res.get("status") or ("OK" if init_res.get("integrity_ok") else "FAIL")
        say(f"  [OK] Cold vault: {init_res['db_path']} ({st_lbl})")
    elif vault_exists:
        say(f"  [OK] Cold vault: {vault_path} (already initialized)")
    if gi_res is not None:
        if gi_res.get("status") == "error":
            say(f"  [WARN] .gitignore: {gi_res['path']} (error: {gi_res.get('error', 'unknown')})")
        else:
            say(f"  [OK] .gitignore: {gi_res['path']} ({gi_res['status']})")

    for warn in install_res.get("warnings") or []:
        say(f"  [WARN] {warn}")

    if install_res["actions"]:
        for act in install_res["actions"]:
            bak_note = f" | backup: {act['backup_path']}" if act.get("backup_path") else ""
            say(f"  - [{act['target']}] {act['action']}: {act.get('status')} ({act.get('path', act.get('target_path', ''))}){bak_note}")
    else:
        say("  (No harness configs selected or detected. Run `handoff-mem setup --target all` to configure explicitly.)")

    if hook_self_test is not None:
        say(f"  [{'OK' if hook_self_test['passed'] else 'FAIL'}] Hook protocol self-test: {'PASS' if hook_self_test['passed'] else 'FAIL'}")

    if not dry_run and not print_only:
        say("\nNext step: Restart your AI client to activate MCP & automatic hooks.")

    return {
        "mode": "print_only" if print_only else ("dry_run" if dry_run else "setup"),
        "interactive": is_interactive,
        "cancelled": False,
        "ok": ok,
        "workspace": str(ws),
        "targets_selected": list(selected_targets),
        "install_hooks": use_hooks,
        "init": init_res,
        "gitignore": gi_res,
        "install": install_res,
        "harness_installations": installations,
        "hook_self_test": hook_self_test,
    }
