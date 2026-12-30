---
name: handoff-mem
description: Cache-aware, multimodal-diet session governance, state-machine cold memory, and gated handoff engine for AI coding harnesses (Antigravity, Claude Code, Codex CLI, Cursor, Cline, OpenCode). Trigger when evaluating whether to keep/trim/compact/handoff a session, balancing Prompt Cache thermal windows (0/300/360s TTL), packing screenshots into contact sheets, recording/superseding decisions or dead ends, searching verbatim JSONL receipts, or creating a <=150-line G1-G5 verified handoff brief.
---

# handoff-mem · Session Governance & Gated Handoff Skill

> **Core Principle**: A chat window is temporary working RAM, not long-term organizational memory. Never switch on arbitrary turn counts — decide with **Accuracy (`A`) × Flow Freeze Zone (`F`) × Avoidable Media Wire Bytes (`W5`) × Prompt Cache Thermal Window (`C`, built-in TTL 0 / 300 / 360s)**.

## When to Trigger

- The user asks to check session health, whether to `/compact`, or whether to open a fresh window (`handoff`, `换窗`, `交接`, `瘦身`, `context full`, `prompt cache`).
- The automatic `handoff-mem hook` sentinel injects a `[handoff-mem]` notice at `PreInvocation` / `Stop` / `PreCompact` when a session hits `RED` or cold-cache `HANDOFF`. Always finish answering the user's current request first, then add a concise 1–2 sentence notice offering `handoff_create`.
- Returning to an active task after an idle break (`idle_sec >= cache_ttl_sec`), where the prefix cache has likely expired and an opportunistic handoff minimizes extra cache-write cost.
- Reviewing multiple screenshots, video frames, or audio clips where inline Base64 replay drives `W5` wire bytes up even while Token% looks small.
- Recording a binding decision, marking a rejected `[DEAD_END / 禁区]`, superseding an outdated decision, or verifying verbatim quotes from past transcripts (`@receipt:<harness>:<session>:L<line>`).

## Four-Dimensional Governance Rules

1. **Accuracy Decay (`A`)**: Watch exact/estimated context utilization (`U`), effective post-compact turns (`N`), 3-step projected utilization (`U3`), consecutive compacts (`CHECKPOINT` / `compact_boundary`), unresolved fact drift (`D`), and dynamic state freshness.
2. **Freeze Zone (`F`)**: Never cut mid-refactor, mid-paragraph, or while an external production operation has `UNKNOWN` status. In `RED + Freeze`, enter `WAIT_SAFE`: stop starting new atoms, save a recoverable checkpoint, then hand off.
3. **Avoidable Wire Payload (`W5`)**: Distinguish Token% from network bytes. Exclude pre-CHECKPOINT archived media and `.system_generated/{steps,logs}` / `scratch/` caches from active `W5`. Apply verified Harness capability weights (`file_ref=0.125`, `preprocessed=0.5`, `raw_inline=1.0`). Pack multi-image reviews into one numbered lossy WebP Q80 / JPEG contact sheet via `handoff-mem slim` (anonymous `#01` labels by default to avoid filename leakage).
4. **Prompt Cache Thermal Window (`0 / 300 / 360s` built-in TTL, configurable)**:
   - **WARM (`idle_sec < TTL`) + YELLOW**: Hold the window while healthy to avoid breaking an active prefix cache.
   - **COLD (`idle_sec >= TTL`) + Context >= Soft Threshold**: Prefix cache has likely expired, making an opportunistic `HANDOFF` low-cost.
   - Cache warmth is a local idle-time heuristic; it does not guarantee provider-side cache hits or fixed billing discounts.

## 6 Role Profiles

| Role | Priority | Compact Policy | Built-in Cache TTL | Key Guardrail |
|---|---|---|---|---|
| `orchestrator` | A > F > C | Guarded (8 gates) | 360s | Keep decisions & ownership; offload raw execution logs |
| `coding` | F > A > C | Guarded (8 gates) | 300s | Protect multi-file refactor Freeze Zone; disable prose rerank for code search |
| `visual` | C > A > F | Forbidden | 300s | Govern by `W5` & `Me`; pack contact sheets with `handoff-mem slim` |
| `writing` | F > A > C | **Strictly forbidden** | 300s | Never `/compact` creative voice; carry verbatim style anchors in handoff |
| `ops` | A > F > C | Forbidden | 300s (`protect_warm_cache=False`) | **60s hard TTL** on live state; never auto-retry `UNKNOWN` external ops |
| `critic` | A > C > F | Forbidden | 0s | Mandatory **0-context isolation**; retire window after sealing audit |

## 8-Item `/compact` Guard

Never run `/compact` unless ALL 8 checks pass AND telemetry is complete (`required_signals_unknown == False`) AND the harness supports post-compact inspection (`compact_observable == True`):
1. Pure-text work (`media_count == 0`).
2. Role permits compact (`coding` or `orchestrator` only).
3. Session is in `YELLOW` (never `RED` or `BLOCKED`).
4. Zero unresolved drift, fact conflict, or stale dynamic state.
5. Not in Freeze Zone and safe checkpoint is ready.
6. Exact parameters and file locators are externalized.
7. Locked decisions, rejections, and red lines are externalized.
8. Zero unconfirmed external ops and consecutive compact count is `0` (at `>= 2` compacts, force structured `HANDOFF`).

## 6 Orthogonal MCP Tools (MCP `2024-11-05`)

1. `session_status` — Compute 4D zone, action (`KEEP`/`TRIM`/`COMPACT`/`HANDOFF`), phase, cache state, compact guard, and 1-line status bar.
2. `memory_search` — L1 progressive-disclosure search over `ledger_items` (defaults to `status='active'`, non-expired, non-superseded; optional `include_history=true`).
3. `memory_detail` — L2 full detail expansion (`body`, `receipt_refs`, `metadata`, `supersedes_id`/`superseded_by`, optional `include_lineage=true`).
4. `memory_record` — Atomically record or supersede (`supersedes_id`) a `decision`, `dead_end`, `preference`, `fact`, or `handoff` in `ledger_items`.
5. `receipt_search` — Zero-LLM live search across local JSONL transcripts returning `@receipt:<harness>:<session>:L<line>` citations with budget-capped output.
6. `handoff_create` — Validate G1–G5 gates (`<= 150` lines, decisions, facts/state, file locators, unique next step, best-effort secret scan), publish immutable snapshot + cold DB record + `CURRENT.md`, and emit the 10s preference card + single-line pointer seed.

## Automatic Sentinel Hooks & One-Click Setup (v0.2.0)

- **Human Guided Setup & AI Non-Blocking One-Shot Setup**:
  ```bash
  handoff-mem setup                          # interactive guided wizard for humans (detects harnesses, init + .gitignore, optional hooks, preview)
  handoff-mem setup --yes                    # non-blocking one-shot for AI agents / CI (init + .gitignore + install + doctor --test-hook)
  handoff-mem install --target auto          # auto-detects local Antigravity / Claude Code / Codex / Cursor / Cline / OpenCode
  handoff-mem install --target auto --no-hooks
  handoff-mem install --target auto --dry-run
  handoff-mem install --target auto --uninstall
  ```
- **Fail-Open Cross-Harness Sentinel (`handoff-mem hook`)**:
  - `SessionStart`: wakes up top 5 active decisions & `[DEAD_END]` red lines (only if `.handoff-mem/memory.sqlite3` already exists).
  - `PreInvocation` / `Stop` / `PreCompact`: scans exact token usage (`PLANNER_RESPONSE`, `message.usage`, `token_usage_record`) and compact counts (`CHECKPOINT`, `compact_boundary`), stays silent in `GREEN` / warm `KEEP`, suppresses subagents & stop-hook loops, and applies cooldown deduplication (`900s` / `5` turns).
- **End-to-End Diagnostics**:
  ```bash
  handoff-mem doctor --test-hook
  ```

## CLI Quick Reference

All commands below pass exit code `0` on a fresh workspace:

```bash
handoff-mem init
handoff-mem status --role coding --harness claude-code --context-pct 62 --turns 34 --idle-sec 420 --b10-mib 36 --w5-mib 18
handoff-mem slim --simulate --sim-images 16 --image-mib 1.5 --steps 25 --branches 5 --retries 0.04 --context-limit 1000000
handoff-mem record --kind decision --topic ui.style --title "Airy layout" --body "Keep generous whitespace"
handoff-mem search "whitespace" --json
handoff-mem handoff --scope core --task-id refactor-1 --role coding --harness claude-code \
  --goal "Migrate session store to SQLite WAL" \
  --fact "pytest passed on local branch main" \
  --decision "Use SQLite WAL + FTS5 without a standalone daemon" \
  --locator "src/session/store.py" \
  --next-step "Add unit tests for supersession lineage" \
  --persist-decisions --clipboard-text
handoff-mem doctor --test-hook
```

Prerequisite-dependent examples:

```bash
# Replace 1 with an actual ID returned by `handoff-mem record` / `search`.
handoff-mem detail 1 --lineage

# Requires an existing local transcript directory; --zoom takes <file_path>:<line_number>.
handoff-mem receipt "migration" --path ~/.claude/projects
handoff-mem receipt --zoom "./session.jsonl:42"

# Requires optional Pillow (`pip install -e ".[media]"`) and local image files.
handoff-mem slim shot1.png shot2.png shot3.png shot4.png -o sheet.webp --cols 2 --max-width 1440 --quality 80

# Optional Antigravity window spawn (only triggers when local loopback LS env vars are set; degrades cleanly otherwise).
handoff-mem handoff ... --harness antigravity --spawn
```

## Hygiene Guarantees

- Pure Python 3.9+ stdlib core (`dependencies = []`) with no standalone background daemon; SQLite runs in WAL mode (`-wal`/`-shm` sidecars exist during active writes).
- Safe-merge installer always creates `.bak.<timestamp>` backups, writes atomically (`tmp + fsync + os.replace`), preserves all existing MCP servers/hooks/Codex `notify`, and never writes `CLAUDE.md` into user project subdirectories or `mcpServers` into `~/.claude/settings.json`.
- Best-effort credential pattern scanning helps block suspected secrets, but **never place credentials, API keys, or private tokens in handoffs or cold memory** — always review generated content before sharing it with a model or another person.
