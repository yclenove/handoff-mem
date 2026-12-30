---
name: handoff-mem
description: Honest capacity-aware, multimodal-diet session governance, state-machine cold memory, and gated handoff engine for AI coding harnesses (Antigravity, Claude Code, Codex CLI, Cursor, Cline, OpenCode). Trigger when evaluating whether to keep/trim/restore/compact/handoff a session, inspecting real effective working windows and honest cache evidence, packing screenshots into contact sheets, recording/superseding decisions or dead ends, searching verbatim JSONL receipts, creating a <=150-line G1-G5 verified handoff brief, or spawning a takeover window via `handoff-mem spawn`.
---

# handoff-mem · Session Governance & Gated Handoff Skill (v0.3.0)

> **Core Principle**: A chat window is temporary working RAM, not long-term organizational memory. Never switch on fixed turn counts — evaluate **Real Effective Window Capacity (70% YELLOW / 85% RED / 95% Critical with 5% hysteresis) × Flow Freeze Zone (`F`) × Verified Media Evidence (`W5`) × Honest Cache Evidence (`C`) × Recoverable Compaction State × Zero-LLM Local Drift**.

## When to Trigger

- The user asks to check session health, whether to `/compact`, or whether to open a fresh window (`handoff`, `换窗`, `交接`, `瘦身`, `context full`, `prompt cache`).
- The automatic event-driven `handoff-mem hook` sentinel injects a `[handoff-mem]` notice at `PreInvocation` / `Stop` / `PreCompact` on a state transition (`GREEN->YELLOW`, `YELLOW->RED`, first `>=95%`, new full compaction, or drift escalation). Always finish answering the user's current request first, then append a concise 1–2 sentence notice offering `handoff_create` (or applying the 5-line `RESTORE` anchor card for moderate drift).
- Reviewing multiple screenshots, video frames, or audio clips where inline Base64 replay drives `W5` wire bytes up even while Token% looks small.
- Recording a binding decision, marking a rejected `[DEAD_END / 禁区]`, superseding an outdated decision, or verifying verbatim quotes from past transcripts (`@receipt:<harness>:<session>:L<line>`).

## Core v0.3.0 Governance Model

1. **Unified `(Harness × Model × Mode)` Effective Window**:
   - Separates `context_window_tokens` (C), `auto_compact_tokens` (A), and `user_budget_tokens` (B): `W = min_known(C, A, B)` with 5-level provenance (`manual > runtime > host_config > preset > unknown`).
   - Verified presets only: Antigravity Gemini 4 Neon = **`512,000`**, Claude Code confirmed `400K`/`200K` tiers, Codex CLI runtime `model_context_window` (fallback `272,000`), Cursor Standard `200,000`. Unverified models report `UNKNOWN` instead of guessing 1M.
   - Balanced capacity baseline: **70% YELLOW / 85% RED / 95% Critical** (with **5% hysteresis** recovery at 65%/80%). Configurable via `handoff-mem config preset <strict|balanced|relaxed|silent>`.
2. **Freeze Zone (`F`)**: Never cut mid-refactor, mid-paragraph, or while an external production operation has `UNKNOWN` status. In `RED + Freeze`, enter `WAIT_SAFE`: stop starting new atoms, save a recoverable checkpoint, then hand off.
3. **Media Evidence Levels (`W5`)**:
   - Distinguishes `measured` (inline Base64 transcript media), `estimated`, and `potential` (local directory files not confirmed inline). Directory-only `potential` media is advisory and never forces `RED`.
   - Pack multi-image reviews into one numbered lossy WebP Q80 / JPEG contact sheet via `handoff-mem slim` (anonymous `#01` labels by default).
4. **Honest Cache Telemetry**:
   - Separates factual `last_request` (`HIT` / `MISS` / `UNKNOWN` + `read_ratio`) from `forecast` (`WARM` / `LIKELY_WARM` / `LIKELY_COLD` / `COLD` / `UNKNOWN` / `OFF`) and explicit server `expires_at`.
   - Anchors `idle_sec` strictly to the last completed model response timestamp (never `USER_INPUT`, directory `mtime`, hooks, or ordinary checkpoints). Missing timestamps report `UNKNOWN`.
   - Isolates `inclusive` (OpenAI/Codex) vs `disjoint` (Anthropic/Antigravity) token semantics and flags `TOKEN_SEMANTICS_CONFLICT` without clamping. `cache_read == 0` means `MISS`, never `OFF`.
   - `GREEN` sessions never suggest handoff solely because cache went cold; `subscription` plans disable API long-context price-tier surcharges by default.
5. **7-Class `CHECKPOINT` & Recoverable Compaction**:
   - Distinguishes `CHECKPOINT_ONLY` (ordinary savepoints — never trigger RED), `MICRO_COMPACT` (local tool output trimming — excluded from full compacts and media reset), and genuine full compactions (`COMPACT_AUTO` / `COMPACT_MANUAL`, e.g., Antigravity `# Resuming from a compaction`).
   - Full compactions immediately clear stale pre-compaction token snapshots (`COMPACT_PENDING` -> `UNKNOWN`) until the next model usage arrives.
   - Verifying locked decisions, prohibitions, and next step (`--verify-compact`) resets `unverified_compacts` to `0` and restores healthy status.
6. **Zero-LLM Local Drift (`RESTORE` / `HANDOFF`)**:
   - Scores strictly local verifiable mutation/execution signals: D1 active ColdDB `dead_end` relapse against high-specificity technical specifiers (30, mutating edits/commands only — never chat prose or read-only tools), D2 repeated file edit or failing shell command >=3 in last 8 steps (25), D3 unverified full compaction (20).
   - Strict score thresholds: `<35` stays silent (never short-circuited by keyword count alone); `35–64` recommends a compact 5-line `RESTORE` anchor card to re-align in-place; `>=65` recommends structured `HANDOFF`.

## Role Profiles & Per-Session Isolation

`role=auto` resolves across 6 levels (`call_arg > session_override > handoff_snapshot > host_profile > workspace/global default > unresolved`), preventing multi-session workspaces from forcing every window into `coding`.

| Role | Priority | Compact Policy | Key Guardrail |
|---|---|---|---|
| `orchestrator` | A > F > C | Guarded (8 gates) | Keep decisions & ownership; offload raw execution logs |
| `coding` | F > A > C | Guarded (8 gates) | Protect multi-file refactor Freeze Zone; disable prose rerank for code search |
| `visual` | C > A > F | Forbidden | Govern by measured `W5` & `Me`; pack contact sheets with `handoff-mem slim` |
| `writing` | F > A > C | **Strictly forbidden** | Never `/compact` creative voice; carry verbatim style anchors in handoff |
| `ops` | A > F > C | Forbidden | **60s hard TTL** on live state; never auto-retry `UNKNOWN` external ops |
| `critic` | A > C > F | Forbidden | Mandatory **0-context isolation**; retire window after sealing audit |
| `unresolved` | A > F > C | Forbidden | Conservative fallback when a session has no bound role |

## 8-Item `/compact` Guard

Never run `/compact` unless ALL 8 checks pass AND telemetry is complete AND the harness supports post-compact verification (`compact_observable == True`):
1. Pure-text work (`media_count == 0`).
2. Role permits compact (`coding` or `orchestrator` only).
3. Session is in `YELLOW` (never `RED`, `BLOCKED`, or `UNKNOWN`).
4. Zero unresolved drift, fact conflict, or stale dynamic state.
5. Not in Freeze Zone and safe checkpoint is ready.
6. Exact parameters and file locators are externalized.
7. Locked decisions, rejections, and red lines are externalized.
8. `unverified_compacts == 0` AND zero unconfirmed external operations.

## 6 Orthogonal MCP Tools (MCP `2024-11-05`)

1. `session_status` — Unified v0.3.0 evaluator returning `zone`, `action` (`KEEP`/`TRIM`/`RESTORE`/`COMPACT`/`HANDOFF`), `resolved_policy`, `window_source`, `remaining_tokens`, `tokens_to_red`, `cache_evidence`, `compaction`, `drift`, `notification_state`, `reason_codes`, `compact_guard`, and 1-line status bar. Returns `UNKNOWN` when called without telemetry.
2. `memory_search` — L1 progressive-disclosure search over `ledger_items` (defaults to `status='active'`, non-expired, non-superseded; optional `include_history=true`).
3. `memory_detail` — L2 full detail expansion (`body`, `receipt_refs`, `metadata`, `supersedes_id`/`superseded_by`, optional `include_lineage=true`).
4. `memory_record` — Atomically record or supersede (`supersedes_id`) a `decision`, `dead_end`, `preference`, `fact`, or `handoff`.
5. `receipt_search` — Zero-LLM live search across local JSONL transcripts returning `@receipt:<harness>:<session>:L<line>` citations with budget-capped output.
6. `handoff_create` — Validate G1–G5 gates (`<= 150` lines), publish immutable snapshot + cold DB record + `CURRENT.md`, and emit the 10s preference card, single-line pointer seed, and ready-to-run `spawn_command`.

## Antigravity One-Click Takeover (`handoff-mem spawn`)

Because persistent MCP servers do not inherit the 4 agent-shell `ANTIGRAVITY_*` environment variables, execute `handoff-mem spawn` directly in the shell after `handoff_create`:

```bash
handoff-mem spawn --snapshot <snapshot.md> --title "Task v2" --pin auto --retire mark
```

- Uses `product.v1.ConversationService/{GetConversation,CreateConversation,UpdateConversation}` with `x-antigravity-csrf-token`, `prompt: [{"text": ...}]`, and `annotations: {...}` (loopback-only, no proxy, no redirects, **never calls `DeleteConversation`**).
- **`--pin auto` (default)**: inherits `pinned=true` and `conversationGroupId` ONLY if the source conversation was pinned; unpinned scratch chats stay unpinned.
- **Atomic order**: creates and verifies the new window via `GetConversation` FIRST; retires the old window (`mark` | `archive` | `unpin-only`, preserving existing `tags` and deduplicating `[已交接]` / `handed-off`) ONLY after new-window verification succeeds.

## Event-Driven Sentinel, Config v2 & One-Click Setup

```bash
# Setup & diagnostics
handoff-mem setup                          # Guided interactive wizard for humans
handoff-mem setup --yes                    # Non-blocking one-shot for AI agents / CI
handoff-mem doctor --test-hook             # Verify Python, SQLite FTS5, wiring & v0.3.0 hook self-test

# Config v2 (6 commands: show, preset, set, unset, snooze, mute)
handoff-mem config preset balanced         # strict | balanced | relaxed | silent
handoff-mem config show --explain          # Inspect effective thresholds, role & provenance
handoff-mem config show --check            # Validate syntax & detect rule conflicts
handoff-mem config set role orchestrator --session current
handoff-mem config snooze 2h --session current
handoff-mem config mute on --session current
```

- **Event-Driven SQLite Deduplication**: alerts emit strictly on state transitions (`GREEN->YELLOW`, `YELLOW->RED`, first `>=95%`, new full compaction, new fact conflict, Freeze release, drift escalation) inside a `BEGIN IMMEDIATE` SQLite transaction. Sustained `RED` stays silent across unlimited turns; `RED->GREEN` recovery persists cleanly so future escalations alert again.

## Hygiene Guarantees

- Pure Python 3.9+ stdlib core (`dependencies = []`) with no standalone background daemon; SQLite runs in WAL mode.
- Safe-merge installer always creates `.bak.<timestamp>` backups, writes atomically (`tmp + fsync + os.replace`), preserves all existing MCP servers/hooks/Codex `notify`, does not self-plant Codex `model_auto_compact_token_limit`, and never writes `CLAUDE.md` into project subdirectories or `mcpServers` into `~/.claude/settings.json`.
- Best-effort credential pattern scanning helps block suspected secrets, but **never place credentials, API keys, or private tokens in handoffs or cold memory**.
