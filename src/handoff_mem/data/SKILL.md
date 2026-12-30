---
name: handoff-mem
description: Honest capacity-aware, multimodal-diet session governance, state-machine cold memory, and anti-dumbness structured handoff engine (`handoff-v2`) for AI coding harnesses (Antigravity, Claude Code, Codex CLI, Cursor, Cline, OpenCode). Trigger when evaluating whether to keep/trim/restore/compact/handoff a session, binding takeover session identity (`handoff-mem bind`), packing screenshots into contact sheets, recording/superseding decisions or dead ends, searching verbatim JSONL receipts, creating a <=150-line G1-G5 verified `handoff-v2` brief with Artifact Trail and Browser State, or spawning a takeover window via `handoff-mem spawn`.
---

# handoff-mem · Session Governance & Structured Handoff Skill (v0.3.1)

> **Core Principle**: A chat window is temporary working RAM, not long-term organizational memory. Never switch on fixed turn counts — evaluate **Real Effective Window Capacity (70% YELLOW / 85% First-Compact Advisory vs Second-Compact RED / 95% Critical with 5% hysteresis) × Flow Freeze Zone (`F`) × Verified Media Evidence (`W5`) × Honest Cache Evidence (`C`) × Recoverable Compaction State × Zero-LLM Local Drift**.

## When to Trigger

- The user asks to check session health, whether to `/compact`, or whether to open a fresh window (`handoff`, `换窗`, `交接`, `瘦身`, `context full`, `prompt cache`).
- The automatic event-driven `handoff-mem hook` sentinel injects a plain-spoken `[handoff-mem]` notice at `PreInvocation` / `Stop` / `PreCompact` on a genuine state transition (`GREEN->YELLOW`, `FIRST_COMPACT_ADVISORY`, `YELLOW->RED`, first `>=95%`, new full compaction, or drift escalation). Always finish answering the user's current request first, then append a concise 1–2 sentence notice (or apply the 5-line `RESTORE` anchor card for moderate drift).
- Reviewing multiple screenshots, video frames, or audio clips where inline Base64 replay drives `W5` wire bytes up even while Token% looks small.
- Recording a binding decision, marking a rejected `[DEAD_END / 禁区]`, superseding an outdated decision, or verifying verbatim quotes from past transcripts (`@receipt:<harness>:<session>:L<line>`).

## Core v0.3.1 Governance & Anti-Dumbness Model

1. **Unified `(Harness × Model × Mode)` Effective Window & First-Compaction Advisory**:
   - Separates `context_window_tokens` (C), `auto_compact_tokens` (A), and `user_budget_tokens` (B): `W = min_known(C, A, B)` with 5-level provenance (`manual > runtime > host_config > preset > unknown`).
   - Verified presets only: Antigravity Gemini 4 Neon = **`512,000`**, Claude Code confirmed `400K`/`200K` tiers, Codex CLI runtime `model_context_window` (fallback `272,000`), Cursor Standard `200,000`. Unverified models report `UNKNOWN` instead of guessing 1M.
   - **First-Compaction Advisory (`compaction.first_compact_advisory`, default `true` in `balanced`/`relaxed`, `false` in `strict`)**: at `Compact 0` approaching `85%` on ordinary non-high-risk sessions (not `ops`/`critic`, no verified media RED, no high drift, `<95%`), softens to a gentle one-time `YELLOW / FIRST_COMPACT_ADVISORY` notice instead of shouting `RED`; on `Compact >= 1` (preventing second-compaction drift), high-risk roles (`ops`/`critic`), verified media RED, high drift, next-step overflow, or `>=95%`, escalates to `RED / HANDOFF`.
   - Plain bilingual alerts via `notifications.locale` (`auto | zh | en`) with zero translationese.
2. **Target-Session Identity Binding & Scope-First `SessionStart`**:
   - Persistent `handoff_sessions` table maps `handoff_id <-> source_session <-> target_session <-> (scope, role, task_id)`.
   - Automatically bound by `handoff-mem spawn`, manually via `handoff-mem bind --handoff-id <id> --session <id>`, or automatically detected on Step-0 when pasting a `[handoff-mem]` pointer seed.
   - **Scope-First `SessionStart`**: in a multi-scope shared workspace, unbound windows stay strictly silent (`{}`) rather than injecting another studio's decisions or dead ends.
3. **`handoff-v2` Natural-Language Snapshots, Programmatic Artifact Trail & Browser State**:
   - Default `schema: handoff-v2` (`lang: auto|zh|en`, 100% backwards-compatible with `handoff-v1`) replaces bureaucratic ID walls with crisp natural sections:
     1. **User Goal & Acceptance Criteria** (`user_intent`, `acceptance_criteria`)
     2. **Progress & Programmatic `Artifact Trail`** (auto-extracts recently edited/read files, active directories, and commands via `--scan-path` / `scan_path`)
     3. **Optional 4-line `Browser State`** (`active_url`, `profile_auth_state`, `ui_step_and_side_effects`, `key_finding` — zero cookies/passwords/tokens, hard-blocked by G1)
     4. **Verbatim Quotes & Correction Traces** (`correction_traces[]` or explicit `no_corrections_recorded=true` — never fabricate preferences; G5 hard-blocks empty `{}` / blank / mistyped `preferences` across ALL roles; `preference_card` defaults `confirmed=False`)
     5. **Active Boundaries & Rejected Routes** (explicitly states **the summary does NOT grant new authorization** — verify original receipts or confirm live before privileged actions)
     6. **Next Step & `@receipt` Evidence** + programmatic `reconcile_constraints()` checking active `scope` dead ends & high-priority decisions.
   - **Unbound Takeover Seed & Bootstrap Prompt**: bounds the initial takeover step lifecycle (exit handoff mode once ready and collaborate naturally), reminds the new window NOT to re-read host-loaded global rules (`GEMINI.md` / `CLAUDE.md` / `AGENTS.md`) in full, and avoids exaggerated "zero-loss" promises.
4. **Freeze Zone (`F`), Media Evidence (`W5`), Honest Cache (`C`), 7-Class `CHECKPOINT` & Zero-LLM Drift**:
   - Never cut mid-atom or auto-retry `UNKNOWN` external ops; in `RED + Freeze`, enter `WAIT_SAFE`.
   - Directory-only `potential` media is advisory and never forces `RED`; pack screenshots with `handoff-mem slim`.
   - Cache `idle_sec` anchors strictly to the last model response; hard `WARM`/`COLD` countdowns appear only with server `expires_at` (`LIKELY_WARM`/`LIKELY_COLD` otherwise); `GREEN` never swaps solely for cold cache.
   - `CHECKPOINT_ONLY` savepoints never trigger `RED`; full compactions clear stale tokens (`COMPACT_PENDING -> UNKNOWN`) and recover via `--verify-compact`.
   - Zero-LLM Drift scores strictly mutating edits/commands (D1 active `dead_end` high-specificity specifiers 30, D2 repeated edits or failing commands >=3 in last 8 steps 25, D3 unverified compaction 20; never scans chat prose or read-only tools; `<35` silent, `35–64` 5-line `RESTORE` card, `>=65` `HANDOFF`).

## 8-Item `/compact` Guard

Never run `/compact` unless ALL 8 checks pass AND telemetry is complete AND `compact_observable == True`:
1. Pure-text work (`media_count == 0`).
2. Role permits compact (`coding` or `orchestrator` only).
3. Session is in `YELLOW` (never `RED`, `BLOCKED`, or `UNKNOWN`).
4. Zero unresolved drift, fact conflict, or stale dynamic state.
5. Not in Freeze Zone and safe checkpoint is ready.
6. Exact parameters and file locators are externalized.
7. Locked decisions, rejections, and red lines are externalized.
8. `unverified_compacts == 0` AND zero unconfirmed external operations.

## 6 Orthogonal MCP Tools (MCP `2024-11-05`)

1. `session_status` — Unified v0.3.1 evaluator returning `zone`, `action` (`KEEP`/`TRIM`/`RESTORE`/`COMPACT`/`HANDOFF`), `resolved_policy`, `window_source`, `remaining_tokens`, `tokens_to_red`, `cache_evidence`, `compaction`, `drift`, `notification_state`, `reason_codes`, `compact_guard`, and 1-line status bar. Returns `UNKNOWN` when called without telemetry.
2. `memory_search` — L1 progressive-disclosure search over `ledger_items` (defaults to `status='active'`, non-expired, non-superseded; optional `include_history=true`).
3. `memory_detail` — L2 full detail expansion (`body`, `receipt_refs`, `metadata`, `supersedes_id`/`superseded_by`, optional `include_lineage=true`).
4. `memory_record` — Atomically record or supersede (`supersedes_id`) a `decision`, `dead_end`, `preference`, `fact`, or `handoff`.
5. `receipt_search` — Zero-LLM live search across local JSONL transcripts returning `@receipt:<harness>:<session>:L<line>` citations with budget-capped output.
6. `handoff_create` — Validate G1–G5 gates (`<= 150` lines), run `reconcile_constraints()`, publish immutable `handoff-v2` snapshot + cold DB record + `CURRENT.md`, and emit the preference card (`confirmed=False`), unbound pointer seed, and ready-to-run `spawn_command`.

## Antigravity Takeover (`spawn`) & Manual Takeover Binding (`bind`)

```bash
# Antigravity loopback spawn (auto-binds target_session <-> role/scope in ColdDB)
handoff-mem spawn --snapshot <snapshot.md> --title "Task v2" --pin auto --retire mark

# Manual paste takeover binding (when pasting pointer seed into another harness)
handoff-mem bind --handoff-id <ho-id> --session <new-session-id>

# Setup, Config v2 & diagnostics
handoff-mem setup                          # Guided interactive wizard for humans
handoff-mem setup --yes                    # Non-blocking one-shot for AI agents / CI
handoff-mem doctor --test-hook             # Verify Python, SQLite FTS5, wiring & v0.3.1 hook self-test
handoff-mem config preset balanced         # strict | balanced | relaxed | silent
handoff-mem config set notifications.locale zh
handoff-mem config set compaction.first_compact_advisory true
```

## Hygiene Guarantees

- Pure Python 3.9+ stdlib core (`dependencies = []`) with no standalone background daemon; SQLite runs in WAL mode.
- Safe-merge installer always creates `.bak.<timestamp>` backups, writes atomically (`tmp + fsync + os.replace`), preserves all existing MCP servers/hooks/Codex `notify`, and never writes `CLAUDE.md` into project subdirectories or `mcpServers` into `~/.claude/settings.json`.
- Best-effort secret scanning blocks suspected API keys, passwords, Bearer tokens, and browser cookies, but **never place credentials or private tokens in handoffs, `browser_state`, or cold memory**.
