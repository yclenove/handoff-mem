<div align="center">

# handoff-mem

**English** | [简体中文](README.zh-CN.md)

[![License: MIT](https://img.shields.io/badge/license-MIT-2E8B7D?style=flat-square)](LICENSE)
[![CI](https://img.shields.io/github/actions/workflow/status/yclenove/handoff-mem/ci.yml?style=flat-square&label=CI)](https://github.com/yclenove/handoff-mem/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-527BB3?style=flat-square)](https://www.python.org/downloads/)
[![Multi-Harness MCP](https://img.shields.io/badge/MCP%202024--11--05-6%20Harnesses-D96B43?style=flat-square)](#6-orthogonal-mcp-tools)
[![LINUX DO](https://img.shields.io/badge/LINUX%20DO-Community-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/)

Local-first session handoff and state-machine memory for AI coding agents. Pure Python stdlib + a single SQLite file (WAL + FTS5), zero background daemon, working across Claude Code, Cursor, Antigravity, Codex CLI, Cline, and OpenCode.

<img src="assets/hero_sketch.jpg" alt="Graduated cylinder at 2.37% context capacity spilling into a swirling ribbon of screenshots, filmstrips, and audio waveforms" width="600" />

[Daily workflow](#how-you-use-it-daily) · [2-minute setup](#2-minute-setup) · [4 workflows](#4-practical-workflows) · [Why I built this](#why-i-built-this) · [Architecture & profiles](#architecture-and-role-profiles) · [Docs & privacy](#further-reading-and-privacy)

</div>

- **Lossless window handoffs**: when a chat drags on or goes cold past the cache window, your agent writes a `<=150`-line `CURRENT.md` brief and emits a 1-line pointer seed. Paste it into a fresh chat and keep moving while leaving stale turns and old screenshots behind.
- **Dead ends stay buried**: cold memory lives in a local SQLite 4-state ledger. Superseded decisions are flipped to `superseded` in one transaction and hidden from default search, while failed approaches stay tagged `[DEAD_END / 禁区]`.
- **95%+ less image upload traffic**: `handoff-mem slim` packs a batch of local screenshots into one `#01`-numbered WebP contact sheet before you attach them, stopping stateless tool loops from re-uploading tens of megabytes on every turn.

---

## How you use it daily

One thing up front: **you do not type long CLI flags in daily work.** The CLI flags exist for your AI agent to invoke through MCP (or for hooks and scripts). Once MCP is wired up, you talk to your agent normally and copy-paste a single line whenever you want a fresh window.

<div align="center">
<img src="assets/chat_handoff_demo.svg" alt="Dark dual-window chat demo: left window uses plain language to invoke session_status and handoff_create and emit a 1-line pointer seed; right window pastes that line to read the snapshot, search cold memory, and resume running unit tests" width="100%" />
</div>

### What you say in chat

| What you say to your agent | MCP tool called automatically | What happens |
|---|---|---|
| "We've been at this a while / I just came back from a break — should we hand off?" | `session_status` | Scores context, avoidable image wire bytes (`W5`), and cache warmth; recommends `KEEP`, `TRIM`, `COMPACT`, or `HANDOFF` |
| "We locked in SQLite WAL — record that and supersede the old JSON plan." | `memory_record` (`supersedes_id`) | Inserts the new active decision and flips the older one to `superseded` in one transaction so it drops out of default search |
| "The background HTTP daemon approach failed — log it as a dead end." | `memory_record` (`kind="dead_end"`) | Stores an active `[DEAD_END / 禁区]` warning so fresh windows do not pitch the same idea again |
| "What was the exact error message from last week? Check the raw logs." | `receipt_search` | Scans local JSONL transcripts live with zero LLM rewriting and returns `@receipt:<harness>:<session>:L<line>` citations |
| "Let's move to a fresh window — generate the handoff brief." | `handoff_create` | Runs G1–G5 integrity gates, publishes an immutable `<=150`-line snapshot + `CURRENT.md`, and prints a 1-line pointer seed |

### The only line you copy into a fresh window

When `handoff_create` finishes, your agent outputs a Single-Line Pointer Seed in this exact format:

```text
[handoff-mem] Resume task=refactor-1 role=coding: read .handoff-mem/hot/default/refactor-1/snapshots/ho-refactor-1-1-79c1c0.md (sha256:791afec56713), verify live repo/state before mutating, do not re-propose dead ends, and execute ONLY Next Step: Add unit tests for supersession lineage
```

That's the whole handoff: **open a blank window → paste that line → press Enter.** The new agent reads the brief, checks the `sha256` digest and live repo state, pulls active cold memory on demand via `memory_search`, and executes the single next step.

---

## 2-minute setup

Core governance, the SQLite WAL + FTS5 cold vault, G1–G5 handoff publishing, and the stdio MCP server declare **zero mandatory third-party Python dependencies** (Python 3.9+ with SQLite FTS5 enabled). Add the optional `[media]` extra (`Pillow`) if you want local contact-sheet packing.

### Step 1: Install, verify, and initialize a repo

> PyPI release is planned next. Install directly from GitHub today:

**macOS / Linux (Bash / Zsh):**

```bash
# Option A: one-line install into your active Python / venv
pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"

# Option B: clone and install editable inside a dedicated venv
git clone https://github.com/yclenove/handoff-mem.git && cd handoff-mem
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[media]"

# Verify Python, SQLite FTS5, and optional Pillow
handoff-mem doctor

# Initialize local state inside your project repo (and ignore .handoff-mem/)
cd /path/to/your-project
handoff-mem init
echo ".handoff-mem/" >> .gitignore
```

**Windows (PowerShell):**

```powershell
# Option A: one-line install into your active Python / venv
pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"

# Option B: clone and install editable inside a dedicated venv
git clone https://github.com/yclenove/handoff-mem.git; Set-Location handoff-mem
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[media]"

# Verify environment, then initialize inside your project repo
handoff-mem doctor
Set-Location D:\path\to\your-project
handoff-mem init
Add-Content .gitignore ".handoff-mem/"
```

### Step 2: Grab the full path to `handoff-mem-mcp` (venv users)

GUI clients (Cursor, Antigravity, Cline, etc.) rarely inherit your shell's `.venv` `PATH`. With your venv active, grab the full executable path and paste it into `command` in Step 3:

```bash
# macOS / Linux
command -v handoff-mem-mcp
```

```powershell
# Windows PowerShell
(Get-Command handoff-mem-mcp).Source
```

*(If installed globally on `PATH`, `"handoff-mem-mcp"` works directly. If a GUI client launches MCP outside your project directory, you can also pin the repo via `"args": ["--workspace", "/path/to/your-project"]` or `"args": ["--db", "/path/to/memory.sqlite3"]`.)*

### Step 3: Copy the config for your client

> **Zero-intrusion guarantee:** `handoff-mem install --target <harness>` only installs `SKILL.md` for Antigravity and `.cursor/rules/handoff-mem.mdc` for Cursor; for all other clients it prints copy-paste snippets and **never modifies your existing global config files or writes `CLAUDE.md` into project subdirectories**. If you cloned the repo, `./install.sh` (macOS/Linux) and `.\install.ps1` (Windows) also copy `SKILL.md` into `~/.claude/skills/handoff-mem/` and `~/.agents/skills/handoff-mem/`, skipping existing files unless `--force` / `-Force` is passed.

<details open>
<summary><strong>Claude Code (split MCP registration + Hooks)</strong></summary>

1. Register the stdio MCP server via CLI or project `.mcp.json` (keep `mcpServers` **out** of `~/.claude/settings.json`):
   ```bash
   claude mcp add handoff-mem -- handoff-mem-mcp
   ```
   *(Replace `handoff-mem-mcp` with the absolute path from Step 2 if installed in a `.venv`.)*

2. *(Optional)* Merge this hooks-only block into `~/.claude/settings.json` for automatic `PreCompact`, `Stop`, and `SessionStart` hooks (also printable via `handoff-mem install --target claude-code`):
   ```json
   {
     "hooks": {
       "PreCompact": [
         {
           "matcher": "auto",
           "hooks": [
             {
               "type": "command",
               "command": "handoff-mem status --harness claude-code --role coding --auto-scan --compact-guard"
             }
           ]
         }
       ],
       "Stop": [
         {
           "hooks": [
             {
               "type": "command",
               "command": "handoff-mem status --harness claude-code --role coding --auto-scan --status-line"
             }
           ]
         }
       ],
       "SessionStart": [
         {
           "hooks": [
             {
               "type": "command",
               "command": "handoff-mem search --limit 5 --max-chars 9000"
             }
           ]
         }
       ]
     }
   }
   ```

3. *(Optional)* If you cloned the repo, run `./install.sh --target claude-code` (Windows: `.\install.ps1 -Target claude-code`) to install `~/.claude/skills/handoff-mem/SKILL.md`.

</details>

<details open>
<summary><strong>Cursor (workspace rule + MCP config)</strong></summary>

1. Write `.cursor/rules/handoff-mem.mdc` in your project root (skips if present unless `--force` is passed):
   ```bash
   handoff-mem install --target cursor
   ```
2. Add the stdio MCP server to `.cursor/mcp.json` (workspace) or `~/.cursor/mcp.json` (global), using the absolute path from Step 2 if inside a `.venv`:
   ```json
   {
     "mcpServers": {
       "handoff-mem": {
         "command": "handoff-mem-mcp",
         "args": []
       }
     }
   }
   ```

</details>

<details>
<summary><strong>Antigravity (Skill + mcp_config.json)</strong></summary>

1. Install `~/.agents/skills/handoff-mem/SKILL.md` and print the config snippet:
   ```bash
   handoff-mem install --target antigravity
   ```
2. Merge into `~/.gemini/antigravity/mcp_config.json` (use the absolute path from Step 2 if inside a `.venv`):
   ```json
   {
     "mcpServers": {
       "handoff-mem": {
         "command": "handoff-mem-mcp",
         "args": []
       }
     }
   }
   ```
   *(Supports scanning `transcript_full.jsonl` and optional `--spawn` loopback window creation when `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` are set locally; degrades safely to the 1-line pointer seed otherwise.)*

</details>

<details>
<summary><strong>Codex CLI (config.toml + 272K tier guard)</strong></summary>

1. Merge into `~/.codex/config.toml` (or project `.codex/config.toml`, also printed by `handoff-mem install --target codex`):
   ```toml
   # handoff-mem: Codex CLI 272K tier protection & MCP server
   model_auto_compact_token_limit = 272000

   [mcp_servers.handoff_mem]
   command = "handoff-mem-mcp"
   args = []
   ```
2. *(Optional)* If you cloned the repo, run `./install.sh --target codex` (Windows: `.\install.ps1 -Target codex`) to install `~/.agents/skills/handoff-mem/SKILL.md`.

</details>

<details>
<summary><strong>Cline (custom rules + MCP config)</strong></summary>

1. Print the 5-point rule snippet and save it to `.clinerules/handoff-mem.md` (or paste into Cline Custom Instructions):
   ```bash
   handoff-mem install --target cline
   ```
2. In Cline's MCP Servers settings (`cline_mcp_settings.json`), add the local stdio server:
   ```json
   {
     "mcpServers": {
       "handoff-mem": {
         "command": "handoff-mem-mcp",
         "args": []
       }
     }
   }
   ```

</details>

<details>
<summary><strong>OpenCode (opencode.json local stdio)</strong></summary>

1. Merge into `opencode.json` (also printed by `handoff-mem install --target opencode`; replace `"handoff-mem-mcp"` with the absolute path from Step 2 if inside a `.venv`):
   ```json
   {
     "mcp": {
       "handoff-mem": {
         "type": "local",
         "command": ["handoff-mem-mcp"],
         "enabled": true
       }
     }
   }
   ```
2. *(Optional)* Run `handoff-mem install --target cline` to reuse the 5-point rule prompt.

</details>

### Step 4: 3-second sanity check

Restart your client, open a fresh chat, and ask:

```text
Use handoff-mem to check this session's status and search cold memory for any existing records.
```

Once you see the client call `session_status` and `memory_search` and return structured JSON (`count: 0` on a fresh repo is expected), setup is done.

---

## 4 practical workflows

### 1. Pack screenshots with `slim` (95%+ less upload traffic)

Dropping 16 crisp PNG screenshots into a 1M-token chat only fills 2.37% of the context bar, yet every stateless tool turn re-uploads ~32 MB of Base64 JSON over the wire. Pack them locally with `slim` first (requires the `[media]` optional extra `Pillow`):

<div align="center">

<img src="assets/slim_real_sheet.webp" alt="Real handoff-mem slim output: 4 local 1440×810 PNGs packed into one 2×2 WebP Q80 contact sheet with anonymous #01–#04 corner badges" width="860" />

*Real output from `handoff-mem slim --cols 2 --max-width 1280 --quality 80`: 4 × 1440×810 PNGs (2.17 MiB) packed into one `#01`–`#04` numbered WebP at 86.5 KiB (3.89% of original, -96.1%, saving 69.61 MiB over 25 inline replay turns).*

</div>

```bash
# Pack matching screenshots into one WebP Q80 sheet (globs work on Bash and PowerShell; use --cols 4 for larger batches)
handoff-mem slim shot*.png --cols 2 --max-width 1280 --quality 80 -o sheet.webp
```

Each tile gets an anonymous `#01`–`#04`… badge by default so local filenames never leak into prompts (pass `--show-filenames` if you want them). Attach `sheet.webp` and point to tiles directly:

```text
Look at sheet.webp: check the terminal output in #04, and verify whether #01 has enough margin.
```

No local images handy? Forecast four-modality wire amplification without any files:

```bash
handoff-mem slim --simulate --sim-images 16 --image-mib 1.5 --steps 25 --branches 5 \
  --retries 0.04 --context-limit 1000000
```

### 2. Lock decisions and bury dead ends

Rejected ideas usually carry the longest debate and the densest keywords, so naive similarity search pulls them straight back to rank #1 in a fresh chat. `handoff-mem` tracks every record through a 4-state SQLite ledger (`active`, `superseded`, `retracted`, `expired`) enforced by a single-successor unique index (`ux_ledger_one_successor`):

<div align="center">
<img src="assets/state_machine_strip.svg" alt="Compact four-node state flow: #1 superseded is hidden from default search, advances via supersedes_id=1 to #3 active with @receipt line verification, alongside an independent #2 [DEAD_END] warning" width="100%" />
</div>

In daily chats, let your agent call `memory_record`. From a terminal or script, the commands are just as direct:

```bash
# 1. Record Old Plan A (returns #1)
handoff-mem record --kind decision --topic session.store \
  --title "Prototype state in local JSON files" --body "Temporary layout for initial spike."

# 2. Record a dead end (returns #2): future hits automatically carry the [DEAD_END / 禁区] warning prefix
handoff-mem record --kind dead_end --topic session.store \
  --title "Always-on local HTTP memory daemon" --body "Rejected due to port conflicts and cross-host maintenance."

# 3. Lock the active decision and supersede #1 atomically (returns #3): #1 flips to superseded and hides from default search
handoff-mem record --kind decision --topic session.store --supersedes 1 \
  --title "Use SQLite WAL + FTS5 without a standalone daemon" \
  --body "Keep cold memory in .handoff-mem/memory.sqlite3 with explicit supersession lineage."

# 4. Default search returns only active items; inspect #3 -> #1 lineage (or pass --include-history to search)
handoff-mem search "SQLite"
handoff-mem detail 3 --lineage
```

### 3. Search raw transcripts with zero LLM guessing

When you need an exact error string or past command, don't ask the model to reconstruct it from memory. Ask your agent to call `receipt_search`, or run `handoff-mem receipt` directly to scan Antigravity, Claude Code, Codex CLI, and generic JSONL transcripts live (filtering injected noise by default) and emit exact `@receipt:<harness>:<session>:L<line>` pointers:

```bash
# Search local transcripts (omit --path to auto-detect known client log directories)
handoff-mem receipt "migration" --path ~/.claude/projects

# Zoom surrounding verbatim lines by <file_path>:<line_number>
handoff-mem receipt --zoom "./session.jsonl:42" --before 3 --after 3
```

### 4. Full local CLI loop and reference

In everyday work, let MCP call the tools for you. To evaluate session pressure and publish a gated handoff directly from your terminal (or inside hooks and scripts), run `status` and `handoff`:

<div align="center">
<img src="assets/cli_demo.svg" alt="Terminal demo showing handoff-mem status returning YELLOW / HANDOFF (zero-loss cold cache swap), followed by handoff-mem handoff passing G1-G5 gates and emitting the Single-Line Pointer Seed" width="100%" />
</div>

```bash
# Evaluate 4D health (pass --auto-scan --harness claude-code to scan live logs)
handoff-mem status --role coding --harness claude-code \
  --context-pct 62 --turns 34 --idle-sec 420 --b10-mib 36 --w5-mib 18

# Validate G1-G5 gates, publish <=150-line Hot Brief, and print Single-Line Pointer Seed
handoff-mem handoff --scope default --task-id refactor-1 --role coding --harness claude-code \
  --goal "Migrate session store to SQLite WAL" \
  --fact "pytest passed on local branch main" \
  --decision "Use SQLite WAL + FTS5 without standalone daemon" \
  --locator "src/session/store.py" \
  --next-step "Add unit tests for supersession lineage" \
  --persist-decisions --clipboard-text
```

<details>
<summary><strong>Expand full 7-step local smoke script (every command exits 0)</strong></summary>

```bash
# 1. Initialize local state dir (.handoff-mem/: config.json, hot/, memory.sqlite3)
handoff-mem init

# 2. Print or install zero-intrusion harness configs (never overwrites existing global configs)
handoff-mem install --target claude-code
# Targets: all | antigravity | claude-code | codex | cursor | cline | opencode

# 3. Zero-asset four-modality wire simulator (16 screenshots x 25 turns x 5 branches)
handoff-mem slim --simulate --sim-images 16 --image-mib 1.5 --steps 25 --branches 5 \
  --retries 0.04 --context-limit 1000000

# 4. Evaluate 4D health
handoff-mem status --role coding --harness claude-code \
  --context-pct 62 --turns 34 --idle-sec 420 --b10-mib 36 --w5-mib 18

# 5. Record an active decision in ledger_items
handoff-mem record --kind decision --topic session.store \
  --title "Use SQLite WAL + FTS5 without standalone daemon" \
  --body "Keep cold memory in .handoff-mem/memory.sqlite3 with explicit supersession lineage."

# 6. Validate G1-G5 gates, publish <=150-line Hot Brief, and print Single-Line Pointer Seed
handoff-mem handoff --scope default --task-id refactor-1 --role coding --harness claude-code \
  --goal "Migrate session store to SQLite WAL" \
  --fact "pytest passed on local branch main" \
  --decision "Use SQLite WAL + FTS5 without standalone daemon" \
  --locator "src/session/store.py" \
  --next-step "Add unit tests for supersession lineage" \
  --persist-decisions --clipboard-text

# 7. Check Python/SQLite FTS5 support, optional Pillow, DB integrity, and known client dirs
handoff-mem doctor
```

</details>

#### 11 CLI subcommands

| Command | Purpose |
|---|---|
| `handoff-mem init` | Create `.handoff-mem/` with `config.json`, `hot/`, and SQLite WAL + FTS5 `memory.sqlite3` |
| `handoff-mem status` | Evaluate 4D policy (`A × F × W5 × Cache TTL`) and return Zone / Action / Phase + status line |
| `handoff-mem handoff` | Validate G1–G5 on rendered Markdown (`<=150` lines), publish immutable snapshot + ColdDB record + `CURRENT.md`, and emit Pointer Seed (plus optional Antigravity `--spawn`) |
| `handoff-mem record` | Insert `decision`, `dead_end`, `preference`, `fact`, or `handoff` into `ledger_items` (optional `--supersedes <ID>`) |
| `handoff-mem search` | L1 search over `ledger_items` (defaults to `status = 'active'` with `0.5^(age/H)` decay; pass `--include-history` to audit history) |
| `handoff-mem detail` | L2 full expansion by ID (`body`, `receipt_refs`, `metadata`, `supersedes_id`/`superseded_by`, optional `--lineage`) |
| `handoff-mem receipt` | Live zero-LLM search over local JSONL transcripts emitting `@receipt:<harness>:<session>:L<line>`; `--zoom` takes `<file_path>:<line_number>` |
| `handoff-mem slim` | Run `--simulate` W5 estimator, or pack local images into one visually readable lossy WebP Q80 / JPEG contact sheet with anonymous `#01` labels |
| `handoff-mem install` | Zero-intrusion harness setup: installs Antigravity `SKILL.md` / Cursor `.mdc` rule and prints ready-to-copy snippets for all other harnesses |
| `handoff-mem mcp` | Start the MCP `2024-11-05` stdio server exposing the 6 orthogonal tools (also available as `handoff-mem-mcp`) |
| `handoff-mem doctor` | Check Python, SQLite FTS5, optional Pillow, existing DB integrity (`ledger_fts` + lineage), and known local client directories |

#### 6 orthogonal MCP tools

`handoff-mem-mcp` (or `handoff-mem mcp`) speaks **MCP `2024-11-05`** over binary stdio with both NDJSON and `Content-Length` framing, strictly capped at 6 tools to keep tool-schema overhead small:

| MCP Tool | Layer | Inputs & Output Contract |
|---|---|---|
| `session_status` | 4D Sentinel | Evaluates telemetry (`role`, `harness`, `context_pct`, `effective_turns`, `w5_mib`, `idle_sec`, etc.) → returns `zone`, `action`, `phase`, `cache_state`, `cache_remaining_sec`, `media_equiv`, `effective_context_pct`, `reasons`, `compact_guard`, `status_line` |
| `memory_search` | L1 Index | Queries `ledger_items` (`query`, `scope`, `kinds`, `topic_key`, `include_history=false`, `limit=10`); defaults strictly to `status = 'active'` + unexpired + no successor |
| `memory_detail` | L2 Expand | Expands selected `id` / `ids[]` with full `body`, `receipt_refs`, `metadata`, `supersedes_id`/`superseded_by`, and optional `include_lineage=true` |
| `memory_record` | State Write | Inserts `decision`, `dead_end`, `preference`, `fact`, or `handoff` into `ledger_items`; pass `supersedes_id` to atomically supersede an active item |
| `receipt_search` | Verbatim Proof | Scans local JSONL `paths[]` live with zero LLM rewriting → returns budget-capped `@receipt:<harness>:<session>:L<line>` citations |
| `handoff_create` | Gated Switch | Validates G1–G5 gates, writes immutable snapshot + `handoff_records` / `handoff_heads` + `CURRENT.md`, and emits 10s preference card + Single-Line Pointer Seed |

---

## Why I built this

<div align="center">
<img src="assets/scale_sketch.jpg" alt="Brass balance scale comparing lightweight tiled visual tokens on the left against a heavy stack of full-size media and film reels on the right" width="560" />
</div>

During a personal monthly billing review on a metered cross-border proxy gateway, one number stopped me cold: **2.5 TB**.

That was not an entire engineering organization. That was **one heavy developer** running multiple concurrent multimodal coding and review sessions — pasting UI screenshots, inspecting 3D renders, checking video frames, and iterating across parallel agent windows.

The disconnect showed up the moment I glanced at the AI client's context meter. On a 1M-token window, even 16 crisp `1440×900` PNG screenshots (`1.50 MB` each) plus `6,000` text tokens came to **23,680 tokens — 2.37% of the context window** under classic `512×512` visual tiling, nowhere near auto-compaction. Yet inside the 25th HTTP POST of a normal tool-calling loop, all 16 original PNGs were still sitting inline at the top of the JSON history:

- 16 PNGs (`24 MB`) inflate by `4/3` in Base64 to **`32 MB` per request**.
- Across **25 stateless turns**, one branch uploads **`800 MB`** (linear `O(n)` replay for fixed attachments; appending new media each turn grows quadratically `O(n²)`).
- Across **5 parallel branches** inheriting the same media history, one batch uploads **`4 GB`**.
- Under an illustrative heavy workload of `600` monthly batches (`20/day × 30 days`) plus `4%` equivalent full-request retries, media uploads alone reach **`~2.496 TB/month`** (decimal `MB/GB/TB`) while the context bar still reads **`2.37%`**.

*(Actual traffic depends on each client's file-handle reuse, media compression, history trimming, and retry behavior. Note also that the `23,680` token count above reflects a specific classic tiling model, whereas the built-in `handoff-mem slim --simulate` estimator uses a separate MiB/GiB rough formula.)*

Two completely different rulers are at work: the context meter counts **tokens per inference**, while the proxy gateway counts **every byte re-uploaded over the wire**. Lowering `detail: low` cuts visual tokens, not the raw image bytes leaving your machine. Prompt Caching lowers cloud prefill cost when prefixes hit, while returning zero bytes to your network gateway.

Before writing code, I studied three open-source projects in this space — [`claude-mem`](https://github.com/thedotmack/claude-mem), [`claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff), and [`memhole`](https://github.com/nanafy/memhole). Daily work across six coding harnesses kept exposing three practical gaps:

1. **Operational footprint**: I wanted a standard-library Python core with zero standalone HTTP daemons, zero port conflicts, and zero mandatory heavy vector runtimes.
2. **Dead-end resurrection**: when an earlier rejected idea has longer prose and more keywords than the final decision, naive similarity retrieval pulls stale ideas right back into a fresh session.
3. **Multimodal wire bytes (`W5`) and Prompt Cache thermal windows**: switching windows mid-refactor while the prefix cache is still warm risks unnecessary re-prefill, while sitting on stale inline screenshots after an idle break wastes wire bandwidth and degrades attention for little cache benefit.

So I built `handoff-mem`: **a pure Python 3.9+ standard-library core (`dependencies = []`), a single local SQLite database in WAL mode with FTS5, zero cloud telemetry, and MIT-licensed code**.

---

## Architecture and role profiles

Instead of switching windows on a fixed turn count, `handoff-mem` evaluates four coupled signals — **Accuracy (`A`)**, **Flow Integrity (`F`)**, **Avoidable 5-Call Wire Payload (`W5`)**, and **Prompt Cache Thermal Window (`C`)** — and returns separate **`Zone`**, **`Action`**, and **`Phase`** states.

> **Cache estimation note:** Cache warmth is estimated locally from idle time and role-specific TTL thresholds (`0`, `300`, or `360` seconds by default, configurable). These heuristics guide handoff timing; they do not guarantee provider-side cache hits, specific billing discounts, or zero-cost switches.

<details>
<summary><strong>Expand system architecture diagram &amp; 4D decision tree (SVG + Mermaid)</strong></summary>

<div align="center">
<img src="assets/architecture_4d.svg" alt="handoff-mem 4D Policy Engine, Three-Tier Anti-Drift Memory, and 6 Harnesses + 6 MCP Tools Architecture" width="100%" />
</div>

```mermaid
flowchart TD
    S["Evaluate Session (status / session_status)"] --> Q1{"role == critic?"}
    Q1 -- "Contaminated" --> CCONT["Zone=RED · Phase=HANDOFF_DUE · Action=HANDOFF"]
    Q1 -- "Sealed" --> CSEAL["Zone=GREEN · Phase=CLOSE · Action=HANDOFF"]
    Q1 -- "Clean Audit" --> Q2{"Confirmed Version / State Pollution (fresh_r)?"}
    Q2 -- "Yes & Freeze Locked" --> WAIT["Zone=RED · Phase=WAIT_SAFE · Action=KEEP (Finish Atom & Checkpoint)"]
    Q2 -- "Yes & Unlocked" --> RED["Zone=RED · Phase=HANDOFF_DUE · Action=HANDOFF"]
    Q2 -- "No" --> Q3{"Critical Fact Conflict?"}
    Q3 -- "Yes" --> BLOCK["Zone=BLOCKED · Phase=BLOCKED · Action=KEEP"]
    Q3 -- "No" --> Q4{"Hard Capacity (U>=100% / Next Exceeds) or Hard Red-Line (text_r / payload_r / compact>=2)?"}
    Q4 -- "Yes & Freeze Locked" --> WAIT
    Q4 -- "Yes & Unlocked" --> RED
    Q4 -- "No" --> Q5{"Cold Cache Opportunistic (cache=cold & U>=u_y & Unlocked)?"}
    Q5 -- "Yes" --> COLD["Zone=YELLOW · Phase=WATCH · Action=HANDOFF (COLD_CACHE_OPPORTUNISTIC)"]
    Q5 -- "No" --> Q6{"Yellow Pressure (fresh_y / payload_y / text_y / compact==1)?"}
    Q6 -- "No & Telemetry Incomplete" --> UNK["Zone=UNKNOWN · Phase=WATCH · Action=KEEP (No Lossy Compact)"]
    Q6 -- "No & Healthy" --> GREEN["Zone=GREEN · Phase=WORKING · Action=KEEP"]
    Q6 -- "Yes & Freeze Locked" --> YHOLD["Zone=YELLOW · Phase=WATCH · Action=KEEP"]
    Q6 -- "Yes & payload_y / fresh_y" --> TRIM["Zone=YELLOW · Phase=WATCH · Action=TRIM"]
    Q6 -- "Yes & Warm Cache (<TTL)" --> YHOLD
    Q6 -- "Yes & 8-Gate Compact OK" --> CMP["Zone=YELLOW · Phase=WATCH · Action=COMPACT (1x Max, Observable Only)"]
    Q6 -- "Yes & Guard Denied" --> YHOLD
```

</details>

### 6 role profiles

Built-in thresholds in `src/handoff_mem/policy.py` are evaluated jointly via multi-signal rules (no single metric forces a switch alone except hard capacity and isolation rules):

| Role Profile | Priority | Turns `N` (Y/R) | Context `U` (Y/R) | Avoidable `W5` (Y/R) | State TTL | Built-in Cache TTL | `/compact` Policy | Key Design Guardrail |
|---|---|---:|---:|---:|---:|---:|---|---|
| `orchestrator` | `A > F > C` | 24 / 50 | 45% / 68% | 4 / 16 MiB | 8 h | 360 s (warm held) | 8-gate guarded (1× max) | Keeps decisions & owners; offloads raw execution logs |
| `coding` | `F > A > C` | 32 / 75 | 58% / 78% | 8 / 32 MiB | 4 h | 300 s (warm held) | 8-gate guarded (1× max) | Protects refactor Freeze Zone; configures `code_search_disable_rerank=True` |
| `visual` | `C > A > F` | 6 / 18 | 32% / 58% | 8 / 32 MiB | 2 h | 300 s (warm held) | **Strictly forbidden** | `W5` & `Me` govern media pressure; use `slim` contact sheets |
| `writing` | `F > A > C` | 45 / 100 | 62% / 82% | 2 / 8 MiB | 24 h | 300 s (warm held) | **Strictly forbidden** | Preserves verbatim approved/rejected style anchors |
| `ops` | `A > F > C` | 10 / 25 | 35% / 55% | 4 / 16 MiB | **60 s** | 300 s (`protect_warm_cache=False`) | **Strictly forbidden** | 60s dynamic-state TTL; never auto-retry `UNKNOWN` ops |
| `critic` | `A > C > F` | 1 / 2 | 35% / 60% | 4 / 16 MiB | 30 m | **0 s (disabled)** | **Strictly forbidden** | Zero-history isolation (`isolate_context=True`); retire once sealed |

### Related projects and design tradeoffs

Three open-source projects shaped how `handoff-mem` was designed:

- **[`thedotmack/claude-mem`](https://github.com/thedotmack/claude-mem)** — progressive-disclosure memory retrieval (cheap L1 indexes before L2 expansion) and practical hook-budget governance.
- **[`alexknowshtml/claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff)** — structured handoff briefs with deterministic fact extraction instead of blind lossy compaction.
- **[`nanafy/memhole`](https://github.com/nanafy/memhole)** — zero-LLM verbatim transcript search and evidence citations.

| Area | Design Choice in `handoff-mem` |
|---|---|
| **Runtime footprint** | Pure Python 3.9+ stdlib core (`dependencies = []`; requires SQLite FTS5); optional `Pillow` for `slim`; no standalone background daemon |
| **Cold memory state machine** | `ledger_items` enforces `active` / `superseded` / `retracted` / `expired` with a single-successor unique index (`ux_ledger_one_successor`); default search hard-filters `status = 'active'` with `0.5^(age_days / H)` decay, while `--include-history` preserves audit trails via `ledger_fts` |
| **Verbatim receipts** | `receipts.py` scans local Antigravity, Claude Code, Codex CLI, and generic JSONL transcripts live (zero LLM rewriting) and emits `@receipt:<harness>:<session>:L<line>` citations |
| **4D handoff policy** | Combines Accuracy (`A`), Freeze Zone (`F`), Avoidable Wire Bytes (`W5`), and idle-time Prompt Cache TTL (`0 / 300 / 360s`) across 6 role profiles |
| **Media packing (`slim`)** | Includes a zero-asset `--simulate` four-modality estimator plus local lossy WebP Q80 / JPEG contact-sheet packing with anonymous `#01` labels by default |
| **MCP surface** | MCP `2024-11-05` stdio server (NDJSON & `Content-Length` framing) capped at 6 orthogonal tools |

---

## Further reading and privacy

<div align="center">
<img src="assets/workbench_sketch.jpg" alt="Editorial ink-and-watercolor flatlay of a filmstrip with scissors, four mini thumbnails, a bound notebook, and a brass key" width="520" />
</div>

### Deep-dive docs

- **Full Technical Investigation (in repo)**: [`docs/why-1m-context-burns-2-5tb-bandwidth.md`](docs/why-1m-context-burns-2-5tb-bandwidth.md) — text/image/video/audio token and wire formulas, major harness default behaviors, the 2.5 TB four-multiplier breakdown and `O(n²)` derivation, the Prompt Cache thermal window rule, and 6 practical fixes.
- **Illustrated Interactive Web Edition**: [Read the hand-drawn interactive edition online](https://study.pekingsurfskate.cn/articles/bandwidth-2-5tb/) (interactive calculators & watercolor sketches for the same investigation).
- **Session & Memory Governance Standard v1.1**: [`docs/handoff-governance-v1.1.md`](docs/handoff-governance-v1.1.md) — complete 4D specification, Freeze Zone rules, 8+2 `/compact` guard, `ledger_items` / `ledger_fts` / `handoff_heads` SQLite state machine, G1–G5 gates, CLI ↔ MCP parameter table, 7 acceptance scenarios, and copy-pasteable `AGENTS.md` clauses.

### Privacy and network boundary

- **Local-first storage**: cold memory (`memory.sqlite3`, plus transient `-wal`/`-shm` sidecars during WAL writes) and handoff snapshots live locally in `.handoff-mem/` by default. Core features do not depend on any remote memory service.
- **Zero cloud telemetry**: no built-in analytics, usage pings, or crash uploads.
- **Explicit network boundary**: the optional Antigravity `--spawn` integration only makes local loopback requests when explicitly invoked with local Antigravity Language Server environment variables. Data returned through MCP tools follows your host client's own privacy and network policies.
- **No standalone daemon**: the stdio MCP server is spawned and managed on demand by your host client.
- **Credential hygiene**: best-effort secret pattern scanning helps flag suspected credentials, but never put passwords, API keys, or private tokens into handoffs or cold memory — review generated content before sharing it with a model or another person.

### Acknowledgments and license

- **Community Friend Link**: [![LINUX DO](https://img.shields.io/badge/LINUX%20DO-Community-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/) — thanks to the [LINUX DO](https://linux.do/) community (`https://linux.do/`) for its technical discussions and open-source knowledge sharing.
- Inspired by [`thedotmack/claude-mem`](https://github.com/thedotmack/claude-mem), [`alexknowshtml/claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff), and [`nanafy/memhole`](https://github.com/nanafy/memhole).
- Released under the [MIT License](LICENSE). Issues, pull requests, and new harness adapters are welcome.
