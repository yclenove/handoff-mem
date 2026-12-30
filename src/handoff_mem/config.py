"""config.json v2 schema, v1 auto-migration, 4 built-in presets, rule specificity merge, and 6-level role=auto resolution.

Override precedence (highest to lowest):
  call_args > session_override > workspace .handoff-mem/config.json > global ~/.handoff-mem/config.json > built-in preset & capabilities.

Pure Python 3.9+ stdlib with atomic writes + `.bak.<timestamp>` backups on first mutation of existing files.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from handoff_mem.capabilities import normalize_model_id

SCHEMA_VERSION = 2

CONFIG_PRESETS: Dict[str, Dict[str, Any]] = {
    "strict": {
        "yellow_pct": 60.0,
        "red_pct": 75.0,
        "critical_pct": 90.0,
        "hysteresis_pct": 5.0,
        "notifications": True,
        "compaction.first_compact_advisory": False,
        "notifications.locale": "auto",
    },
    "balanced": {
        "yellow_pct": 70.0,
        "red_pct": 85.0,
        "critical_pct": 95.0,
        "hysteresis_pct": 5.0,
        "notifications": True,
        "compaction.first_compact_advisory": True,
        "notifications.locale": "auto",
    },
    "relaxed": {
        "yellow_pct": 80.0,
        "red_pct": 90.0,
        "critical_pct": 97.0,
        "hysteresis_pct": 5.0,
        "notifications": True,
        "compaction.first_compact_advisory": True,
        "notifications.locale": "auto",
    },
    "silent": {
        "yellow_pct": 70.0,
        "red_pct": 85.0,
        "critical_pct": 95.0,
        "hysteresis_pct": 5.0,
        "notifications": False,
        "compaction.first_compact_advisory": True,
        "notifications.locale": "auto",
    },
}

DEFAULT_SPAWN_CONFIG: Dict[str, str] = {
    "pin_mode": "auto",
    "source_retire": "mark",
}

DEFAULT_QUALITY_CONFIG: Dict[str, Optional[int]] = {
    "soft_limit_tokens": None,
    "hard_limit_tokens": None,
}

_HARNESS_NORM_ALIASES: Dict[str, str] = {
    "agy": "antigravity",
    "claude": "claude-code",
    "claude_code": "claude-code",
    "codex-cli": "codex",
    "codex_cli": "codex",
    "api": "direct-api",
    "direct_api": "direct-api",
}

_SNAPSHOT_ROLE_RE = re.compile(r"^\s*[-*]?\s*role\s*:\s*([A-Za-z0-9_-]+)", re.IGNORECASE | re.MULTILINE)
_SNAPSHOT_SCOPE_RE = re.compile(r"^\s*[-*]?\s*scope\s*:\s*([A-Za-z0-9._-]+)", re.IGNORECASE | re.MULTILINE)
_SNAPSHOT_SESSION_RE = re.compile(r"^\s*[-*]?\s*source_session\s*:\s*(\S+)", re.IGNORECASE | re.MULTILINE)
_SNAPSHOT_TARGET_SESSION_RE = re.compile(r"^\s*[-*]?\s*target_session\s*:\s*(\S+)", re.IGNORECASE | re.MULTILINE)


class ConfigError(ValueError):
    """Base configuration error."""


class ConfigConflictError(ConfigError):
    """Raised when two rules in the same scope have equal match specificity and conflicting values."""


@dataclass
class ResolvedPolicy:
    """Fully resolved effective policy with per-key provenance for `config show --explain`."""

    preset: str
    yellow_pct: float
    red_pct: float
    critical_pct: float
    hysteresis_pct: float
    notifications: bool
    role: str
    role_source: str
    billing_mode: str
    cache_ttl_policy: str
    cache_ttl_sec: Optional[int]
    context_window_tokens: Optional[int]
    auto_compact_tokens: Optional[int]
    user_budget_tokens: Optional[int]
    api_price_tier_tokens: Optional[int]
    quality_soft_limit_tokens: Optional[int]
    quality_hard_limit_tokens: Optional[int]
    spawn_pin_mode: str
    spawn_source_retire: str
    scope: str = ""
    scope_source: str = ""
    harness_default: str = "antigravity"
    cache_ttl_source: str = ""
    first_compact_advisory: bool = True
    notification_locale: str = "auto"
    session_binding: Optional[Dict[str, Any]] = None
    explain: Dict[str, str] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _normalize_harness_key(val: str) -> str:
    low = (val or "").strip().lower()
    return _HARNESS_NORM_ALIASES.get(low, low)


def default_global_config_path(home_dir: Optional[Union[str, Path]] = None) -> Path:
    base = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    return base / ".handoff-mem" / "config.json"


def default_workspace_config_path(workspace: Optional[Union[str, Path]] = None) -> Path:
    ws = Path(workspace).expanduser().resolve() if workspace is not None else Path.cwd().resolve()
    return ws / ".handoff-mem" / "config.json"


def _atomic_write_json(path: Path, data: Dict[str, Any], *, backup_existing: bool = True) -> Optional[Path]:
    path.parent.mkdir(parents=True, exist_ok=True)
    bak_path: Optional[Path] = None
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if path.exists():
        try:
            old_text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
            if old_text == text:
                return None
        except (OSError, UnicodeDecodeError):
            pass
        if backup_existing:
            ts = datetime.now().strftime("%Y%m%d%H%M%S")
            bak_path = path.with_name(f"{path.name}.bak.{ts}")
            c = 1
            while bak_path.exists():
                bak_path = path.with_name(f"{path.name}.bak.{ts}.{c}")
                c += 1
            shutil.copy2(str(path), str(bak_path))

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
            fh.write(text)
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
    return bak_path


def default_v2_config(*, preset: str = "balanced") -> Dict[str, Any]:
    """Create a minimal clean v2 config dictionary."""
    if preset not in CONFIG_PRESETS:
        raise ConfigError(f"Unknown preset {preset!r}; expected one of {sorted(CONFIG_PRESETS)}.")
    return {
        "schema_version": SCHEMA_VERSION,
        "preset": preset,
    }


def migrate_v1_to_v2_in_memory(raw: Dict[str, Any]) -> Tuple[Dict[str, Any], bool, List[str]]:
    """Migrate a v1 config.json dict to v2 in memory without letting v1 machine defaults hijack v2 behavior.

    - Skips legacy v1 auto-generated `cache_ttl_sec == 300` so implicit-cache hosts stay honest `UNKNOWN`.
    - Skips legacy v1 auto-generated `default_role == "coding"` (when no sessions/rules exist) so unbound
      multi-studio sessions fall back cleanly to `unresolved` instead of all turning into CODING.
    """
    if not isinstance(raw, dict):
        return default_v2_config(), False, []
    if raw.get("schema_version") == SCHEMA_VERSION:
        out = copy.deepcopy(raw)
        out.setdefault("preset", "balanced")
        return out, False, []

    notes: List[str] = []
    migrated: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "preset": str(raw.get("preset") or "balanced"),
        "defaults": {},
    }
    defaults = migrated["defaults"]
    if isinstance(raw.get("defaults"), dict):
        defaults.update(copy.deepcopy(raw["defaults"]))

    if "default_role" in raw and "role" not in defaults:
        v1_role = str(raw["default_role"] or "").strip().lower()
        has_explicit_v2_routing = bool(raw.get("sessions") or raw.get("rules"))
        if v1_role == "coding" and not has_explicit_v2_routing:
            notes.append(
                "Dropped legacy v1 auto-generated default_role='coding' during v2 migration so unbound sessions resolve to 'unresolved'."
            )
        elif v1_role and v1_role != "auto":
            defaults["role"] = v1_role

    if "default_harness" in raw and "harness" not in defaults:
        defaults["harness"] = _normalize_harness_key(str(raw["default_harness"]))

    if "cache_ttl_sec" in raw and "cache_ttl_sec" not in defaults:
        raw_ttl = raw["cache_ttl_sec"]
        if isinstance(raw_ttl, (int, float)) and not isinstance(raw_ttl, bool) and int(raw_ttl) == 300:
            notes.append(
                "Dropped legacy v1 default cache_ttl_sec=300 during v2 migration so implicit-cache hosts report honest UNKNOWN."
            )
        else:
            defaults["cache_ttl_sec"] = raw_ttl

    for keep_key in ("version", "db_path", "hot_dir", "rules", "sessions", "host_profiles"):
        if keep_key in raw:
            migrated[keep_key] = copy.deepcopy(raw[keep_key])
    if not defaults:
        migrated.pop("defaults", None)
    return migrated, True, notes


def load_config_file(path: Path) -> Tuple[Dict[str, Any], bool, Optional[str], List[str]]:
    """Load and auto-migrate a config.json file in memory. Returns (config_dict, was_v1, error, migration_notes)."""
    if not path.exists():
        return {}, False, None, []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return {}, False, f"Failed to read {path}: {exc}", []
    if not text.strip():
        return {}, False, None, []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        return {}, False, f"Invalid JSON in {path} (line {exc.lineno}, col {exc.colno}).", []
    if not isinstance(parsed, dict):
        return {}, False, f"Config root must be a JSON object in {path}.", []
    migrated, was_v1, notes = migrate_v1_to_v2_in_memory(parsed)
    return migrated, was_v1, None, notes


def _flatten_nested_settings(obj: Dict[str, Any], prefix: str = "") -> Dict[str, Any]:
    flat: Dict[str, Any] = {}
    for k, v in obj.items():
        full = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            flat.update(_flatten_nested_settings(v, full))
        else:
            flat[full] = v
    return flat


def _set_nested_key(target: Dict[str, Any], dotted_key: str, value: Any) -> None:
    parts = [p.strip() for p in dotted_key.split(".") if p.strip()]
    if not parts:
        raise ConfigError("Key must be non-empty.")
    cur = target
    for part in parts[:-1]:
        nxt = cur.get(part)
        if isinstance(nxt, bool) and part == "notifications":
            nxt = {"enabled": nxt}
            cur[part] = nxt
        elif not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _unset_nested_key(target: Dict[str, Any], dotted_key: str) -> bool:
    parts = [p.strip() for p in dotted_key.split(".") if p.strip()]
    if not parts:
        return False
    stack: List[Tuple[Dict[str, Any], str]] = []
    cur: Any = target
    for part in parts[:-1]:
        if not isinstance(cur, dict) or part not in cur:
            return False
        stack.append((cur, part))
        cur = cur[part]
    if not isinstance(cur, dict) or parts[-1] not in cur:
        return False
    del cur[parts[-1]]
    for parent, key in reversed(stack):
        if isinstance(parent.get(key), dict) and not parent[key]:
            del parent[key]
    return True


def parse_config_value(raw_value: str) -> Any:
    text = raw_value.strip()
    low = text.lower()
    if low in ("null", "none"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return text


def _normalize_match_dict(match: Dict[str, Any]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, val in match.items():
        v = str(val or "").strip()
        if not v or v == "*":
            continue
        k = str(key).strip().lower()
        if k == "harness":
            out[k] = _normalize_harness_key(v)
        elif k == "model":
            out[k] = normalize_model_id(v)
        else:
            out[k] = v.lower()
    return out


def _rule_matches(match: Dict[str, Any], context: Dict[str, str]) -> Tuple[bool, int]:
    if not isinstance(match, dict) or not match:
        return False, 0
    norm_m = _normalize_match_dict(match)
    if not norm_m:
        return False, 0
    for key, exp_val in norm_m.items():
        actual_raw = str(context.get(key) or "").strip()
        if key == "harness":
            actual = _normalize_harness_key(actual_raw)
            if actual != exp_val:
                return False, 0
        elif key == "model":
            if normalize_model_id(actual_raw) != exp_val and actual_raw.lower() != exp_val:
                return False, 0
        else:
            if actual_raw.lower() != exp_val:
                return False, 0
    return True, len(norm_m)


def _match_clauses_can_overlap(m1: Dict[str, str], m2: Dict[str, str]) -> bool:
    """Return True if two normalized match clauses can simultaneously match some session (no mutually exclusive key)."""
    for k in set(m1.keys()) & set(m2.keys()):
        if m1[k] != m2[k]:
            return False
    return True


def _apply_rules_with_conflict_check(
    rules: Any,
    context: Dict[str, str],
    layer_name: str,
) -> Dict[str, Tuple[Any, str]]:
    if not isinstance(rules, list):
        return {}
    matched_rules: List[Tuple[int, int, Dict[str, Any], Dict[str, Any]]] = []
    for idx, rule in enumerate(rules):
        if not isinstance(rule, dict):
            continue
        m_clause = rule.get("match")
        s_clause = rule.get("set")
        if not isinstance(m_clause, dict) or not isinstance(s_clause, dict):
            continue
        ok, spec = _rule_matches(m_clause, context)
        if ok:
            matched_rules.append((spec, idx, m_clause, _flatten_nested_settings(s_clause)))

    by_spec: Dict[int, List[Tuple[int, Dict[str, Any], Dict[str, Any]]]] = {}
    for spec, idx, m_clause, flat_set in matched_rules:
        by_spec.setdefault(spec, []).append((idx, m_clause, flat_set))

    resolved: Dict[str, Tuple[Any, str]] = {}
    for spec in sorted(by_spec.keys()):
        seen_in_spec: Dict[str, Tuple[Any, int]] = {}
        for idx, m_clause, flat_set in by_spec[spec]:
            for k, v in flat_set.items():
                if k in seen_in_spec and seen_in_spec[k][0] != v:
                    raise ConfigConflictError(
                        f"Conflicting rules in {layer_name} at specificity={spec} for key {k!r}: "
                        f"rule #{seen_in_spec[k][1]} sets {seen_in_spec[k][0]!r} vs rule #{idx} sets {v!r}."
                    )
                seen_in_spec[k] = (v, idx)
                resolved[k] = (v, f"{layer_name}:rule[{idx}](spec={spec})")
    return resolved


def _lookup_binding_from_cold_db(
    workspace: Path,
    session_id: str,
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> Optional[Dict[str, Any]]:
    """Read-only lookup of `handoff_sessions` target_session binding in ColdDB (never creates DB if absent)."""
    if not session_id:
        return None
    candidate = Path(db_path).expanduser() if db_path is not None else (workspace / ".handoff-mem" / "memory.sqlite3")
    if not candidate.exists():
        return None
    try:
        from handoff_mem.cold_db import ColdDB

        with ColdDB(candidate) as db:
            return db.get_session_binding(session_id, include_source_fallback=True)
    except Exception:
        return None


def _lookup_identity_from_handoff_snapshots(
    workspace: Path,
    session_id: str,
) -> Tuple[Optional[str], Optional[str], str]:
    """Fallback snapshot scan returning (role, scope, match_kind) preferring target_session over source_session."""
    if not session_id:
        return None, None, ""
    hot_dir = workspace / ".handoff-mem" / "hot"
    if not hot_dir.exists():
        return None, None, ""
    source_fallback: Optional[Tuple[Optional[str], Optional[str]]] = None
    for md in hot_dir.rglob("CURRENT.md"):
        try:
            text = md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rm = _SNAPSHOT_ROLE_RE.search(text)
        scm = _SNAPSHOT_SCOPE_RE.search(text)
        role_val = rm.group(1).strip().lower() if rm else None
        scope_val = scm.group(1).strip() if scm else None
        tm = _SNAPSHOT_TARGET_SESSION_RE.search(text)
        if tm and tm.group(1).strip() == session_id:
            return role_val, scope_val, "target_session"
        sm = _SNAPSHOT_SESSION_RE.search(text)
        if sm and sm.group(1).strip() == session_id and source_fallback is None:
            source_fallback = (role_val, scope_val)
    if source_fallback is not None:
        return source_fallback[0], source_fallback[1], "source_session"
    return None, None, ""


def resolve_effective_policy(
    *,
    workspace: Optional[Union[str, Path]] = None,
    home_dir: Optional[Union[str, Path]] = None,
    db_path: Optional[Union[str, Path]] = None,
    harness: str = "",
    model_name: str = "",
    mode: str = "",
    provider: str = "",
    session_id: str = "",
    call_overrides: Optional[Dict[str, Any]] = None,
) -> ResolvedPolicy:
    """Resolve v2 policy across all 5 config layers + target_session binding + 6-level `role=auto`."""
    ws = Path(workspace).expanduser().resolve() if workspace is not None else Path.cwd().resolve()
    global_path = default_global_config_path(home_dir)
    ws_path = default_workspace_config_path(ws)

    global_cfg, g_v1, g_err, g_notes = load_config_file(global_path)
    ws_cfg, w_v1, w_err, w_notes = load_config_file(ws_path)
    warnings: List[str] = []
    if g_err:
        warnings.append(g_err)
    if w_err:
        warnings.append(w_err)
    if g_v1:
        warnings.append(f"Auto-migrated v1 global config in memory ({global_path}).")
        warnings.extend(g_notes)
    if w_v1:
        warnings.append(f"Auto-migrated v1 workspace config in memory ({ws_path}).")
        warnings.extend(w_notes)

    call_flat = _flatten_nested_settings(
        {k: v for k, v in (call_overrides or {}).items() if v is not None}
    )

    preset_name = "balanced"
    preset_source = "builtin:balanced"
    if isinstance(global_cfg.get("preset"), str) and global_cfg["preset"] in CONFIG_PRESETS:
        preset_name = global_cfg["preset"]
        preset_source = "global:preset"
    if isinstance(ws_cfg.get("preset"), str) and ws_cfg["preset"] in CONFIG_PRESETS:
        preset_name = ws_cfg["preset"]
        preset_source = "workspace:preset"

    for cfg_obj, cname in ((global_cfg, "global"), (ws_cfg, "workspace")):
        sess_map = cfg_obj.get("sessions")
        if session_id and isinstance(sess_map, dict) and isinstance(sess_map.get(session_id), dict):
            sp = sess_map[session_id].get("preset")
            if isinstance(sp, str) and sp in CONFIG_PRESETS:
                preset_name = sp
                preset_source = f"{cname}:session[{session_id}].preset"

    if isinstance(call_flat.get("preset"), str) and call_flat["preset"] in CONFIG_PRESETS:
        preset_name = call_flat["preset"]
        preset_source = "call_arg:preset"

    preset_vals = CONFIG_PRESETS[preset_name]
    vals: Dict[str, Any] = {
        "yellow_pct": preset_vals["yellow_pct"],
        "red_pct": preset_vals["red_pct"],
        "critical_pct": preset_vals["critical_pct"],
        "hysteresis_pct": preset_vals["hysteresis_pct"],
        "notifications": preset_vals["notifications"],
        "notifications.locale": preset_vals.get("notifications.locale", "auto"),
        "compaction.first_compact_advisory": preset_vals.get("compaction.first_compact_advisory", True),
        "billing_mode": "auto",
        "cache_ttl_policy": "",
        "cache_ttl_sec": None,
        "context_window_tokens": None,
        "auto_compact_tokens": None,
        "user_budget_tokens": None,
        "api_price_tier_tokens": None,
        "quality.soft_limit_tokens": DEFAULT_QUALITY_CONFIG["soft_limit_tokens"],
        "quality.hard_limit_tokens": DEFAULT_QUALITY_CONFIG["hard_limit_tokens"],
        "spawn.pin_mode": DEFAULT_SPAWN_CONFIG["pin_mode"],
        "spawn.source_retire": DEFAULT_SPAWN_CONFIG["source_retire"],
        "scope": "",
        "harness": "antigravity",
    }
    explain: Dict[str, str] = {k: f"preset:{preset_name}" for k in vals}
    explain["preset"] = preset_source

    norm_harness = _normalize_harness_key(harness)
    match_ctx = {
        "harness": norm_harness,
        "model": normalize_model_id(model_name),
        "mode": (mode or "").strip().lower(),
        "provider": (provider or "").strip().lower(),
        "session": session_id,
    }

    def _apply_flat_entry(k: str, v: Any, src: str) -> None:
        if k == "notifications.enabled":
            vals["notifications"] = bool(v)
            explain["notifications"] = src
            return
        if k == "first_compact_advisory":
            vals["compaction.first_compact_advisory"] = bool(v)
            explain["compaction.first_compact_advisory"] = src
            return
        if k == "notification_locale":
            vals["notifications.locale"] = str(v or "auto").strip().lower()
            explain["notifications.locale"] = src
            return
        vals[k] = v
        explain[k] = src

    for cfg_obj, layer_name in ((global_cfg, "global"), (ws_cfg, "workspace")):
        if isinstance(cfg_obj.get("defaults"), dict):
            for k, v in _flatten_nested_settings(cfg_obj["defaults"]).items():
                if k == "role":
                    continue
                _apply_flat_entry(k, v, f"{layer_name}:defaults")
        rule_vals = _apply_rules_with_conflict_check(cfg_obj.get("rules"), match_ctx, layer_name)
        for k, (v, src) in rule_vals.items():
            if k == "role":
                continue
            _apply_flat_entry(k, v, src)

    # Check persistent target_session binding in ColdDB + snapshot fallback with strict priority:
    #   db target_session > snapshot target_session > db source_session > snapshot source_session (S1-8)
    db_binding = _lookup_binding_from_cold_db(ws, session_id, db_path=db_path) if session_id else None
    db_kind = str(db_binding.get("match_kind") or "") if db_binding else ""
    snap_role: Optional[str] = None
    snap_scope: Optional[str] = None
    snap_match_kind = ""
    if session_id and db_kind != "target_session":
        snap_role, snap_scope, snap_match_kind = _lookup_identity_from_handoff_snapshots(ws, session_id)

    # Apply bound scope by strict target_session-first priority (explicit session override & call_arg still win below)
    bound_scope_val = ""
    bound_scope_src = ""
    if db_binding and db_kind == "target_session" and db_binding.get("scope"):
        bound_scope_val = str(db_binding["scope"]).strip()
        bound_scope_src = "handoff_binding:target_session"
    elif snap_scope and snap_match_kind == "target_session":
        bound_scope_val = snap_scope
        bound_scope_src = "handoff_snapshot:target_session"
    elif db_binding and db_binding.get("scope"):
        bound_scope_val = str(db_binding["scope"]).strip()
        bound_scope_src = f"handoff_binding:{db_kind or 'source_session'}"
    elif snap_scope:
        bound_scope_val = snap_scope
        bound_scope_src = f"handoff_snapshot:{snap_match_kind or 'source_session'}"
    if bound_scope_val:
        vals["scope"] = bound_scope_val
        explain["scope"] = bound_scope_src

    for cfg_obj, layer_name in ((global_cfg, "global"), (ws_cfg, "workspace")):
        sess_map = cfg_obj.get("sessions")
        if session_id and isinstance(sess_map, dict) and isinstance(sess_map.get(session_id), dict):
            for k, v in _flatten_nested_settings(sess_map[session_id]).items():
                if k in ("role", "preset"):
                    continue
                _apply_flat_entry(k, v, f"{layer_name}:session[{session_id}]")

    for k, v in call_flat.items():
        if k in ("role", "preset") or v is None:
            continue
        _apply_flat_entry(k, v, "call_arg")

    # 6-level `role=auto` resolution (strictly: db target_session > snapshot target_session > db source_session > snapshot source_session)
    role = "unresolved"
    role_source = "fallback:unresolved"
    call_role = str(call_flat.get("role") or "").strip().lower()
    if call_role and call_role != "auto":
        role = call_role
        role_source = "call_arg"
    else:
        found_role: Optional[Tuple[str, str]] = None
        for cfg_obj, layer_name in ((ws_cfg, "workspace"), (global_cfg, "global")):
            sess_map = cfg_obj.get("sessions")
            if session_id and isinstance(sess_map, dict) and isinstance(sess_map.get(session_id), dict):
                sr = str(sess_map[session_id].get("role") or "").strip().lower()
                if sr and sr != "auto":
                    found_role = (sr, f"{layer_name}:session[{session_id}]")
                    break
        if found_role is None and db_binding is not None and db_kind == "target_session":
            br = str(db_binding.get("role") or "").strip().lower()
            if br and br not in ("auto", "unresolved"):
                found_role = (br, "handoff_binding:target_session")
        if found_role is None and snap_role and snap_match_kind == "target_session" and snap_role not in ("auto", "unresolved"):
            found_role = (snap_role, "handoff_snapshot:target_session")
        if found_role is None and db_binding is not None:
            br = str(db_binding.get("role") or "").strip().lower()
            if br and br not in ("auto", "unresolved"):
                found_role = (br, f"handoff_binding:{db_kind or 'source_session'}")
        if found_role is None and snap_role and snap_role not in ("auto", "unresolved"):
            found_role = (snap_role, f"handoff_snapshot:{snap_match_kind or 'source_session'}")
        if found_role is None and session_id:
            for cfg_obj, layer_name in ((ws_cfg, "workspace"), (global_cfg, "global")):
                hp = cfg_obj.get("host_profiles")
                if isinstance(hp, dict):
                    for key_cand in (f"{norm_harness}:{session_id}", f"{harness}:{session_id}", session_id):
                        hr = str(hp.get(key_cand) or "").strip().lower()
                        if hr and hr != "auto":
                            found_role = (hr, f"{layer_name}:host_profile[{key_cand}]")
                            break
                if found_role is not None:
                    break
        if found_role is None:
            for cfg_obj, layer_name in ((ws_cfg, "workspace"), (global_cfg, "global")):
                defs = cfg_obj.get("defaults")
                if isinstance(defs, dict):
                    dr = str(defs.get("role") or "").strip().lower()
                    if dr and dr != "auto":
                        found_role = (dr, f"{layer_name}:defaults")
                        break
        if found_role is not None:
            role, role_source = found_role

    explain["role"] = role_source

    eff_cache_ttl_src = explain.get("cache_ttl_policy", "") if vals.get("cache_ttl_policy") else explain.get("cache_ttl_sec", "")
    if eff_cache_ttl_src.startswith("preset:"):
        eff_cache_ttl_src = ""

    raw_loc = str(vals.get("notifications.locale") or "auto").strip().lower()
    if raw_loc not in ("auto", "zh", "en"):
        raw_loc = "auto"

    return ResolvedPolicy(
        preset=preset_name,
        yellow_pct=float(vals["yellow_pct"]),
        red_pct=float(vals["red_pct"]),
        critical_pct=float(vals["critical_pct"]),
        hysteresis_pct=float(vals["hysteresis_pct"]),
        notifications=bool(vals["notifications"]),
        role=role,
        role_source=role_source,
        billing_mode=str(vals.get("billing_mode") or "auto"),
        cache_ttl_policy=str(vals.get("cache_ttl_policy") or ""),
        cache_ttl_sec=int(vals["cache_ttl_sec"]) if vals.get("cache_ttl_sec") is not None else None,
        context_window_tokens=(
            int(vals["context_window_tokens"]) if vals.get("context_window_tokens") is not None else None
        ),
        auto_compact_tokens=(
            int(vals["auto_compact_tokens"]) if vals.get("auto_compact_tokens") is not None else None
        ),
        user_budget_tokens=(
            int(vals["user_budget_tokens"]) if vals.get("user_budget_tokens") is not None else None
        ),
        api_price_tier_tokens=(
            int(vals["api_price_tier_tokens"]) if vals.get("api_price_tier_tokens") is not None else None
        ),
        quality_soft_limit_tokens=(
            int(vals["quality.soft_limit_tokens"]) if vals.get("quality.soft_limit_tokens") is not None else None
        ),
        quality_hard_limit_tokens=(
            int(vals["quality.hard_limit_tokens"]) if vals.get("quality.hard_limit_tokens") is not None else None
        ),
        spawn_pin_mode=str(vals.get("spawn.pin_mode") or DEFAULT_SPAWN_CONFIG["pin_mode"]),
        spawn_source_retire=str(vals.get("spawn.source_retire") or DEFAULT_SPAWN_CONFIG["source_retire"]),
        scope=str(vals.get("scope") or "").strip(),
        scope_source=explain.get("scope", "") if str(vals.get("scope") or "").strip() else "",
        harness_default=_normalize_harness_key(str(vals.get("harness") or "antigravity")),
        cache_ttl_source=eff_cache_ttl_src,
        first_compact_advisory=bool(vals.get("compaction.first_compact_advisory", True)),
        notification_locale=raw_loc,
        session_binding=db_binding,
        explain=explain,
        warnings=warnings,
    )


def update_config_preset(
    preset: str,
    *,
    scope: str = "workspace",
    workspace: Optional[Union[str, Path]] = None,
    home_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    if preset not in CONFIG_PRESETS:
        raise ConfigError(f"Unknown preset {preset!r}. Expected one of: {', '.join(sorted(CONFIG_PRESETS))}.")
    path = default_global_config_path(home_dir) if scope == "global" else default_workspace_config_path(workspace)
    cfg, _, err, _ = load_config_file(path)
    if err:
        raise ConfigError(err)
    if not cfg:
        cfg = default_v2_config(preset=preset)
    else:
        cfg["schema_version"] = SCHEMA_VERSION
        cfg["preset"] = preset
    bak = _atomic_write_json(path, cfg)
    return {"path": str(path), "scope": scope, "preset": preset, "backup_path": str(bak) if bak else None}


def update_config_key(
    key: str,
    value: Any,
    *,
    scope: str = "workspace",
    workspace: Optional[Union[str, Path]] = None,
    home_dir: Optional[Union[str, Path]] = None,
    session_id: Optional[str] = None,
    match_harness: Optional[str] = None,
    match_model: Optional[str] = None,
    match_mode: Optional[str] = None,
    match_provider: Optional[str] = None,
) -> Dict[str, Any]:
    path = default_global_config_path(home_dir) if scope == "global" else default_workspace_config_path(workspace)
    cfg, _, err, _ = load_config_file(path)
    if err:
        raise ConfigError(err)
    if not cfg:
        cfg = default_v2_config()
    cfg["schema_version"] = SCHEMA_VERSION

    match: Dict[str, str] = {}
    if match_harness:
        match["harness"] = _normalize_harness_key(match_harness)
    if match_model:
        match["model"] = normalize_model_id(match_model)
    if match_mode:
        match["mode"] = match_mode.strip().lower()
    if match_provider:
        match["provider"] = match_provider.strip().lower()

    if session_id:
        sessions = cfg.setdefault("sessions", {})
        s_obj = sessions.setdefault(session_id, {})
        _set_nested_key(s_obj, key, value)
        target_desc = f"sessions[{session_id}].{key}"
    elif match:
        rules = cfg.setdefault("rules", [])
        existing_rule = None
        for r in rules:
            if isinstance(r, dict) and _normalize_match_dict(r.get("match") or {}) == match:
                existing_rule = r
                break
        if existing_rule is None:
            existing_rule = {"match": match, "set": {}}
            rules.append(existing_rule)
        _set_nested_key(existing_rule.setdefault("set", {}), key, value)
        target_desc = f"rules(match={match}).{key}"
    elif key == "preset":
        if str(value) not in CONFIG_PRESETS:
            raise ConfigError(f"Unknown preset {value!r}.")
        cfg["preset"] = str(value)
        target_desc = "preset"
    else:
        defaults = cfg.setdefault("defaults", {})
        _set_nested_key(defaults, key, value)
        target_desc = f"defaults.{key}"

    bak = _atomic_write_json(path, cfg)
    return {
        "path": str(path),
        "scope": scope,
        "target": target_desc,
        "value": value,
        "backup_path": str(bak) if bak else None,
    }


def unset_config_key(
    key: str,
    *,
    scope: str = "workspace",
    workspace: Optional[Union[str, Path]] = None,
    home_dir: Optional[Union[str, Path]] = None,
    session_id: Optional[str] = None,
    match_harness: Optional[str] = None,
    match_model: Optional[str] = None,
    match_mode: Optional[str] = None,
    match_provider: Optional[str] = None,
) -> Dict[str, Any]:
    path = default_global_config_path(home_dir) if scope == "global" else default_workspace_config_path(workspace)
    cfg, _, err, _ = load_config_file(path)
    if err:
        raise ConfigError(err)
    if not cfg:
        return {"path": str(path), "scope": scope, "removed": False}

    match: Dict[str, str] = {}
    if match_harness:
        match["harness"] = _normalize_harness_key(match_harness)
    if match_model:
        match["model"] = normalize_model_id(match_model)
    if match_mode:
        match["mode"] = match_mode.strip().lower()
    if match_provider:
        match["provider"] = match_provider.strip().lower()

    removed = False
    if session_id:
        sessions = cfg.get("sessions")
        if isinstance(sessions, dict) and isinstance(sessions.get(session_id), dict):
            removed = _unset_nested_key(sessions[session_id], key)
            if not sessions[session_id]:
                del sessions[session_id]
    elif match:
        rules = cfg.get("rules")
        if isinstance(rules, list):
            new_rules = []
            for r in rules:
                if (
                    isinstance(r, dict)
                    and _normalize_match_dict(r.get("match") or {}) == match
                    and isinstance(r.get("set"), dict)
                ):
                    if _unset_nested_key(r["set"], key):
                        removed = True
                    if r["set"]:
                        new_rules.append(r)
                else:
                    new_rules.append(r)
            cfg["rules"] = new_rules
    elif key == "preset":
        if "preset" in cfg:
            cfg["preset"] = "balanced"
            removed = True
    else:
        defaults = cfg.get("defaults")
        if isinstance(defaults, dict):
            removed = _unset_nested_key(defaults, key)

    bak = _atomic_write_json(path, cfg) if removed else None
    return {
        "path": str(path),
        "scope": scope,
        "key": key,
        "removed": removed,
        "backup_path": str(bak) if bak else None,
    }


def validate_configs(
    *,
    workspace: Optional[Union[str, Path]] = None,
    home_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Validate global and workspace config files for syntax, preset names, and ALL same-specificity overlapping rule conflicts."""
    ws = Path(workspace).expanduser().resolve() if workspace is not None else Path.cwd().resolve()
    errors: List[str] = []
    warnings: List[str] = []
    for label, path in (
        ("global", default_global_config_path(home_dir)),
        ("workspace", default_workspace_config_path(ws)),
    ):
        cfg, was_v1, err, m_notes = load_config_file(path)
        if err:
            errors.append(err)
            continue
        if not cfg:
            continue
        if was_v1:
            warnings.append(f"{label} config ({path}) is v1 and will auto-migrate to v2 on first write.")
            warnings.extend(m_notes)
        p_name = cfg.get("preset", "balanced")
        if p_name not in CONFIG_PRESETS:
            errors.append(f"{label} config has unknown preset {p_name!r}.")

        def _validate_setting_block(flat: Dict[str, Any], where: str) -> None:
            for fk in ("compaction.first_compact_advisory", "first_compact_advisory"):
                if fk in flat and not isinstance(flat[fk], bool):
                    errors.append(
                        f"{label} config {where}.{fk} must be a boolean (got {flat[fk]!r})."
                    )
            for lk in ("notifications.locale", "notification_locale"):
                if lk in flat:
                    lv = flat[lk]
                    if not isinstance(lv, str) or lv.strip().lower() not in ("auto", "zh", "en"):
                        errors.append(
                            f"{label} config {where}.{lk} must be one of 'auto', 'zh', 'en' (got {lv!r})."
                        )
            for nk in ("notifications", "notifications.enabled"):
                if nk in flat and not isinstance(flat[nk], bool):
                    errors.append(
                        f"{label} config {where}.{nk} must be a boolean (got {flat[nk]!r})."
                    )

        if isinstance(cfg.get("defaults"), dict):
            _validate_setting_block(_flatten_nested_settings(cfg["defaults"]), "defaults")
        if isinstance(cfg.get("sessions"), dict):
            for sid_k, s_obj in cfg["sessions"].items():
                if isinstance(s_obj, dict):
                    _validate_setting_block(_flatten_nested_settings(s_obj), f"sessions[{sid_k}]")

        rules = cfg.get("rules")
        if rules is not None:
            if not isinstance(rules, list):
                errors.append(f"{label} config 'rules' must be a list.")
            else:
                parsed_rules: List[Tuple[int, int, Dict[str, str], Dict[str, Any]]] = []
                for idx, r in enumerate(rules):
                    if not isinstance(r, dict) or not isinstance(r.get("match"), dict) or not isinstance(r.get("set"), dict):
                        errors.append(f"{label} config rule[{idx}] must have object 'match' and 'set'.")
                        continue
                    norm_m = _normalize_match_dict(r["match"])
                    if not norm_m:
                        errors.append(f"{label} config rule[{idx}] has empty 'match' clause.")
                        continue
                    flat_s = _flatten_nested_settings(r["set"])
                    _validate_setting_block(flat_s, f"rule[{idx}].set")
                    parsed_rules.append((idx, len(norm_m), norm_m, flat_s))

                # S1-3 fix: pairwise check ALL rules with equal specificity whose match clauses can overlap!
                for i in range(len(parsed_rules)):
                    idx1, spec1, m1, s1 = parsed_rules[i]
                    for j in range(i + 1, len(parsed_rules)):
                        idx2, spec2, m2, s2 = parsed_rules[j]
                        if spec1 != spec2:
                            continue
                        if not _match_clauses_can_overlap(m1, m2):
                            continue
                        for k in set(s1.keys()) & set(s2.keys()):
                            if s1[k] != s2[k]:
                                errors.append(
                                    f"{label} config conflict between rule[{idx1}] ({m1}) and rule[{idx2}] ({m2}) "
                                    f"at specificity={spec1} on key {k!r}: {s1[k]!r} vs {s2[k]!r}."
                                )
    return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}
