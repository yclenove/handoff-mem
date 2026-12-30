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

- **Honest window governance & lossless handoffs**: evaluates real effective windows (`Harness × Model × Mode` — e.g. Antigravity Gemini 4 Neon `512K`, Codex runtime `model_context_window`, 70%/85%/95% with 5% hysteresis) and honest Cache telemetry. When it's time to switch, your agent writes a `<=150`-line `CURRENT.md` brief, prints a 1-line pointer seed, and gives you a ready-to-run `handoff-mem spawn` command.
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

### Automatic background sentinel (event-driven, zero nagging)

You don't even have to remember to ask. Once installed, the native `handoff-mem hook` sentinel watches quietly in the background:

- **Zero noise in GREEN or sustained states**: strictly fail-open (returns `{}` with exit code `0`), never interrupting your chat.
- **Event-driven SQLite deduplication (no 15m nagging)**: alerts strictly on state transitions (`GREEN → YELLOW`, `YELLOW → RED`, first crossing of `95%`, confirmed next-step overflow, new full compaction, or drift escalation) using a `BEGIN IMMEDIATE` SQLite transaction. Even if you stay in `RED` for 100 more turns or overnight, it will **never** repeat-nag; recover to `GREEN` and it resets cleanly. Control per-session silence anytime with `handoff-mem config snooze 2h` / `10t` or `handoff-mem config mute on|off`.
- **Automatic cold-memory wakeup**: `SessionStart` surfaces active locked decisions and `[DEAD_END / 禁区]` red lines from the project's `.handoff-mem/memory.sqlite3` as soon as a fresh window opens (and stays silent without creating a DB in uninitialized folders).

---

## 2-minute setup

Core governance, the SQLite WAL + FTS5 cold vault, G1–G5 handoff publishing, cross-harness sentinel hooks, and the stdio MCP server declare **zero mandatory third-party Python dependencies** (Python 3.9+ with SQLite FTS5 enabled). Add the optional `[media]` extra (`Pillow`) if you want local contact-sheet packing.

### Option A: Let your AI install it (fastest)

Paste this prompt directly into **Claude Code, Antigravity, Cursor, or Codex**. Your agent runs the non-blocking `--yes` flow end to end and reports back:

```text
Please install https://github.com/yclenove/handoff-mem on this machine and wire it into the current project:
1. Install handoff-mem[media] into an isolated virtual environment (or run install.sh --yes / install.ps1 -Yes);
2. Run `handoff-mem setup --yes` in this repo (initializes .handoff-mem/, updates .gitignore, safely merges MCP + auto-reminder hooks + Skill for detected AI tools, and runs `doctor --test-hook`);
3. Report which harnesses are active and whether I need to restart the client.
```

### Option B: Install yourself in one line (isolated venv + guided wizard)

**macOS / Linux (Bash / Zsh):**

```bash
curl -fsSL https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.sh | bash
```

**Windows (PowerShell 5.1+):**

```powershell
irm https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.ps1 | iex
```

What that single line does:

1. **Creates an isolated venv**: installs into `~/.handoff-mem/venv` on macOS/Linux (symlinking into `~/.local/bin`) or `%LOCALAPPDATA%\handoff-mem\venv` on Windows — never touches system Python or hits PEP 668 errors, and falls back cleanly to the pure-stdlib core if Pillow wheels/build tools aren't available.
2. **Launches the interactive `handoff-mem setup` wizard**: detects and pre-checks your installed AI clients, lets you toggle automatic reminder hooks, shows every file before touching disk, and creates `.bak.<timestamp>` backups (never altering your existing MCP servers, hooks, or Codex `notify`/plugins, and never injecting `CLAUDE.md`). Hit Enter through the defaults to finish in seconds and run `doctor --test-hook`.

For headless/CI runs, re-running in a new repo, skipping hooks, or clean removal:

```bash
# Non-interactive one-liner (headless / CI / AI subprocesses auto-fallback to --yes)
curl -fsSL https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.sh | bash -s -- --yes
# Windows PowerShell non-interactive: $env:HANDOFF_MEM_YES='1'; irm https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.ps1 | iex

# Re-run the wizard in any new repo, or preview / skip hooks / uninstall cleanly
handoff-mem setup                              # Interactive wizard (new repo or toggle clients/hooks)
handoff-mem install --target auto --dry-run    # Preview changes without writing
handoff-mem install --target auto --no-hooks   # Install Skill + MCP only (no auto-reminder hooks)
handoff-mem install --target auto --uninstall  # Remove only handoff-mem entries, keeping everything else intact
```

*(Global hooks detect the active workspace dynamically from stdin, so switching repos needs no reinstall; pass `--pin-workspace` if you want to pin a single repo.)*

### Restart & 3-second sanity check

Restart your client, open a fresh chat, and ask:

```text
Use handoff-mem to check this session's status and search cold memory for any existing records.
```

Once you see the client call `session_status` and `memory_search` and return structured JSON (`count: 0` on a fresh repo is expected), setup is done.

### Option C: Manual `pip` install & 6-client config reference

> Prefer managing your own venv or wiring configs by hand? Expand the sections below (or run `handoff-mem install --target <harness> --print-only` to print snippets with your resolved paths). Inside a `.venv`, replace `"handoff-mem-mcp"` with the output of `command -v handoff-mem-mcp` (PowerShell: `(Get-Command handoff-mem-mcp).Source`).

<details>
<summary><strong>Manual pip / editable source install (Bash &amp; PowerShell)</strong></summary>

> PyPI release is planned next. Install directly from GitHub today:

**macOS / Linux (Bash / Zsh):**

```bash
# Option 1: one-line install into your active Python / venv
pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"

# Option 2: clone and install editable inside a dedicated venv
git clone https://github.com/yclenove/handoff-mem.git && cd handoff-mem
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[media]"

# Run the guided setup wizard in your project repo (or pass --yes for non-interactive)
cd /path/to/your-project
handoff-mem setup
```

**Windows (PowerShell):**

```powershell
# Option 1: one-line install into your active Python / venv
pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"

# Option 2: clone and install editable inside a dedicated venv
git clone https://github.com/yclenove/handoff-mem.git; Set-Location handoff-mem
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[media]"

# Run the guided setup wizard in your project repo (or pass --yes for non-interactive)
Set-Location D:\path\to\your-project
handoff-mem setup
```

*(You can also run `handoff-mem init` + `handoff-mem install --target auto` + `handoff-mem doctor --test-hook`, or invoke the repo's `./install.sh` / `.\install.ps1` directly.)*

</details>

<details>
<summary><strong>Antigravity (~/.gemini/config/mcp_config.json + hooks.json + Skill)</strong></summary>

Auto-install writes: `~/.agents/skills/handoff-mem/SKILL.md`, `~/.gemini/config/mcp_config.json`, `~/.gemini/config/hooks.json`.

1. Merge into `~/.gemini/config/mcp_config.json`:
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
2. Merge into `~/.gemini/config/hooks.json` (`SessionStart` memory wakeup + `PreInvocation` 4D sentinel):
   ```json
   {
     "handoff-mem": {
       "SessionStart": [
         {
           "type": "command",
           "command": "handoff-mem hook --harness antigravity --event SessionStart --role auto",
           "timeout": 10
         }
       ],
       "PreInvocation": [
         {
           "type": "command",
           "command": "handoff-mem hook --harness antigravity --event PreInvocation --role auto",
           "timeout": 10
         }
       ]
     }
   }
   ```
   *(Reads exact `PLANNER_RESPONSE` token counts and `CHECKPOINT` compactions; optional `--spawn` loopback window creation only activates when `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` are set locally, degrading safely to the 1-line pointer seed otherwise.)*

</details>

<details>
<summary><strong>Claude Code (~/.claude/settings.json Hooks + .mcp.json + Skill)</strong></summary>

Auto-install writes: `~/.claude/skills/handoff-mem/SKILL.md`, `~/.claude/settings.json` (hooks only), and project `.mcp.json` (pass `--no-project-mcp` to skip `.mcp.json` and register globally via CLI).

1. Register stdio MCP via `.mcp.json` or CLI (keep `mcpServers` **out** of `~/.claude/settings.json`):
   ```bash
   claude mcp add handoff-mem -- handoff-mem-mcp
   ```
2. Merge into `~/.claude/settings.json` (`PreCompact` / `Stop` sentinel + `SessionStart` wakeup):
   ```json
   {
     "hooks": {
       "PreCompact": [
         {
           "matcher": "auto",
           "hooks": [
             {
               "type": "command",
               "command": "handoff-mem hook --harness claude-code --event PreCompact --role auto"
             }
           ]
         }
       ],
       "Stop": [
         {
           "hooks": [
             {
               "type": "command",
               "command": "handoff-mem hook --harness claude-code --event Stop --role auto"
             }
           ]
         }
       ],
       "SessionStart": [
         {
           "hooks": [
             {
               "type": "command",
               "command": "handoff-mem hook --harness claude-code --event SessionStart --role auto --max-chars 9000"
             }
           ]
         }
       ]
     }
   }
   ```

</details>

<details>
<summary><strong>Codex CLI (~/.codex/config.toml + hooks.json + Skill)</strong></summary>

Auto-install writes: `~/.agents/skills/handoff-mem/SKILL.md`, `~/.codex/config.toml` (preserving existing `notify` and plugins), and `~/.codex/hooks.json`.

1. Merge into `~/.codex/config.toml` (preserves your own `model_auto_compact_token_limit`, `notify`, and plugins; `handoff-mem` adopts Codex's live `model_context_window` directly from session logs):
   ```toml
   # handoff-mem: Codex CLI MCP server
   [mcp_servers.handoff_mem]
   command = "handoff-mem-mcp"
   args = []
   ```
2. Merge into `~/.codex/hooks.json`:
   ```json
   {
     "hooks": {
       "SessionStart": [
         {
           "hooks": [
             {
               "type": "command",
               "command": "handoff-mem hook --harness codex --event SessionStart --role auto"
             }
           ]
         }
       ],
       "Stop": [
         {
           "hooks": [
             {
               "type": "command",
               "command": "handoff-mem hook --harness codex --event Stop --role auto"
             }
           ]
         }
       ]
     }
   }
   ```

</details>

<details>
<summary><strong>Cursor (.cursor/rules + mcp.json + hooks.json)</strong></summary>

Auto-install writes: `.cursor/rules/handoff-mem.mdc`, `.cursor/mcp.json`, `.cursor/hooks.json`.

1. Add stdio MCP to `.cursor/mcp.json`:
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
2. Merge into `.cursor/hooks.json` (official `version: 1` `stop` hook):
   ```json
   {
     "version": 1,
     "hooks": {
       "stop": [
         {
           "command": "handoff-mem hook --harness cursor --event stop --role auto"
         }
       ]
     }
   }
   ```

</details>

<details>
<summary><strong>Cline (.clinerules/handoff-mem.md + MCP settings)</strong></summary>

Auto-install writes: `.clinerules/handoff-mem.md` (or run `handoff-mem install --target cline --print-only` to paste into Cline Custom Instructions).

Add the local stdio server in Cline's MCP Servers settings (`cline_mcp_settings.json`):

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

Auto-install writes: `opencode.json`. Or merge manually:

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

</details>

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

In everyday work, MCP tools and background `hook` sentinels handle things automatically. To evaluate session pressure and publish a gated handoff from your terminal or scripts, run `status` and `handoff`. With `--auto-scan`, the scanner reads **exact official token usage and compaction counts (`exact`)** across all three major harnesses rather than relying on byte-size heuristics alone:

- **Antigravity**: parses `PLANNER_RESPONSE` (`input_tokens + cache_read_tokens`) and `CHECKPOINT` compactions, excluding archived pre-checkpoint media and internal cache folders;
- **Claude Code**: parses `message.usage` (including `cache_creation` / `cache_read`) and `compact_boundary` compactions;
- **Codex CLI**: parses `token_usage_record` / `last_token_usage` and compact events.

<div align="center">
<img src="assets/cli_demo.svg" alt="Terminal demo showing handoff-mem status evaluating session capacity and handoff-mem handoff passing G1-G5 gates and emitting the Single-Line Pointer Seed" width="100%" />
</div>

```bash
# Evaluate unified v0.3.0 health (pass --auto-scan --harness claude-code|antigravity|codex to scan live logs)
handoff-mem status --role coding --harness claude-code --model claude-sonnet-4-5 \
  --context-tokens 296000 --turns 34 --idle-sec 420

# Switch policy preset or inspect provenance
handoff-mem config preset balanced   # strict | balanced | relaxed | silent
handoff-mem config show --explain

# Validate G1-G5 gates, publish <=150-line Hot Brief, and print Single-Line Pointer Seed + spawn command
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

# 2. Preview auto-detected harness safe merge (--dry-run writes nothing; omit to apply with .bak backups)
handoff-mem install --target auto --dry-run
# Targets: auto | all | antigravity | claude-code | codex | cursor | cline | opencode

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

# 7. Check Python/SQLite FTS5, optional Pillow, DB integrity, 4-harness wiring, and hook self-test
handoff-mem doctor --test-hook
```

</details>

#### 15 CLI subcommands

| Command | Purpose |
|---|---|
| `handoff-mem setup` | Guided interactive setup wizard: detects installed AI clients, lets you pick targets and hooks, initializes `.handoff-mem/`, and runs `doctor --test-hook`; pass `--yes` / `-y` for non-interactive one-shot setup |
| `handoff-mem init` | Create `.handoff-mem/` with `config.json` (v2), `hot/`, and SQLite WAL + FTS5 `memory.sqlite3` |
| `handoff-mem status` | Evaluate unified v0.3.0 policy (effective window, honest cache, 7-class compaction, zero-LLM drift); `--auto-scan` reads exact official tokens & compactions across Antigravity, Claude Code, and Codex CLI; `--verify-compact` recovers verified compactions |
| `handoff-mem hook` | Cross-harness fail-open event-driven sentinel & `SessionStart` cold-memory wakeup entrypoint with SQLite transactional deduplication |
| `handoff-mem handoff` | Validate G1–G5 on rendered Markdown (`<=150` lines), publish immutable snapshot + ColdDB record + `CURRENT.md`, and emit Pointer Seed + ready-to-run `handoff-mem spawn` command |
| `handoff-mem spawn` | Spawn an Antigravity takeover window via `product.v1.ConversationService` with `pin_mode=auto|always|never` (inherits source pin/project/group + read-back verify) and safe source retirement (`mark|archive|unpin-only`, never deletes) |
| `handoff-mem config` | Manage v2 presets (`strict|balanced|relaxed|silent`), scoped rules/overrides, and per-session silence via 6 subcommands: `show [--explain|--check]`, `preset`, `set`, `unset`, `snooze`, `mute` |
| `handoff-mem record` | Insert `decision`, `dead_end`, `preference`, `fact`, or `handoff` into `ledger_items` (optional `--supersedes <ID>`) |
| `handoff-mem search` | L1 search over `ledger_items` (defaults to `status = 'active'` with `0.5^(age/H)` decay; pass `--include-history` to audit history) |
| `handoff-mem detail` | L2 full expansion by ID (`body`, `receipt_refs`, `metadata`, `supersedes_id`/`superseded_by`, optional `--lineage`) |
| `handoff-mem receipt` | Live zero-LLM search over local JSONL transcripts emitting `@receipt:<harness>:<session>:L<line>`; `--zoom` takes `<file_path>:<line_number>` |
| `handoff-mem slim` | Run `--simulate` W5 estimator, or pack local images into one visually readable lossy WebP Q80 / JPEG contact sheet with anonymous `#01` labels |
| `handoff-mem install` | Auto-detect installed harnesses (`--target auto`), resolve absolute paths, and safely merge configs with `.bak` backups; supports `--interactive`, `--yes`, `--no-hooks`, `--dry-run`, `--print-only`, `--pin-workspace`, `--uninstall` |
| `handoff-mem mcp` | Start the MCP `2024-11-05` stdio server exposing the 6 orthogonal tools (also available as `handoff-mem-mcp`) |
| `handoff-mem doctor` | Check Python, SQLite FTS5, optional Pillow, DB integrity, and 4-harness Skill/Rule + MCP + Hooks wiring; pass `--test-hook` for end-to-end hook self-test |

#### 6 orthogonal MCP tools

`handoff-mem-mcp` (or `handoff-mem mcp`) speaks **MCP `2024-11-05`** over binary stdio with both NDJSON and `Content-Length` framing, strictly capped at 6 tools to keep tool-schema overhead small:

| MCP Tool | Layer | Inputs & Output Contract |
|---|---|---|
| `session_status` | Unified Sentinel | Evaluates telemetry (`role`, `harness`, `model_name`, `context_tokens`, `scan_path`, etc.) → returns `zone` (`UNKNOWN` when called without telemetry), `action` (`KEEP`/`TRIM`/`RESTORE`/`COMPACT`/`HANDOFF`), `resolved_policy`, `window_source`, `remaining_tokens`, `tokens_to_red`, `cache_evidence`, `compaction`, `drift`, `notification_state`, `reason_codes`, `compact_guard`, `status_line` |
| `memory_search` | L1 Index | Queries `ledger_items` (`query`, `scope`, `kinds`, `topic_key`, `include_history=false`, `limit=10`); defaults strictly to `status = 'active'` + unexpired + no successor |
| `memory_detail` | L2 Expand | Expands selected `id` / `ids[]` with full `body`, `receipt_refs`, `metadata`, `supersedes_id`/`superseded_by`, and optional `include_lineage=true` |
| `memory_record` | State Write | Inserts `decision`, `dead_end`, `preference`, `fact`, or `handoff` into `ledger_items`; pass `supersedes_id` to atomically supersede an active item |
| `receipt_search` | Verbatim Proof | Scans local JSONL `paths[]` live with zero LLM rewriting → returns budget-capped `@receipt:<harness>:<session>:L<line>` citations |
| `handoff_create` | Gated Switch | Validates G1–G5 gates, writes immutable snapshot + `handoff_records` / `handoff_heads` + `CURRENT.md`, and emits 10s preference card + Single-Line Pointer Seed + `spawn_command` |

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

Instead of switching windows on a fixed turn count, `handoff-mem v0.3.0` evaluates **Real Effective Working Windows (`Harness × Model × Mode` — 70% YELLOW / 85% RED / 95% Critical with 5% hysteresis)**, **Flow Integrity (`F`)**, **Verified Media Evidence (`W5`: `measured` / `estimated` / `potential`)**, **Honest Cache Telemetry**, **7-Class Recoverable Compaction**, and **Zero-LLM Local Drift** — returning separate **`Zone`**, **`Action`** (`KEEP` / `TRIM` / `RESTORE` / `COMPACT` / `HANDOFF`), and **`Phase`** states.

> **Honest Cache & Window Note:** Effective working window `W = min_known(C, A, B)` follows strict 5-level provenance (`manual > runtime > host_config > preset > unknown`), never extrapolating unverified models to 1M. Cache `idle_sec` anchors strictly to the last completed model response (never `USER_INPUT` or directory `mtime`); hard `WARM`/`COLD` + exact countdown are emitted **only** when a server-authoritative `expires_at` is provided, while reference TTLs emit `LIKELY_WARM`/`LIKELY_COLD` and implicit-cache hosts report `UNKNOWN`.

<details>
<summary><strong>Expand system architecture diagram &amp; v0.3.0 decision tree (SVG + Mermaid)</strong></summary>

<div align="center">
<img src="assets/architecture_4d.svg" alt="handoff-mem Governance Engine, Three-Tier Anti-Drift Memory, and 6 Harnesses + 6 MCP Tools Architecture" width="100%" />
</div>

```mermaid
flowchart TD
    S["Evaluate Session (CLI status / Hook / MCP session_status)"] --> Q1{"role == critic?"}
    Q1 -- "Contaminated" --> CCONT["Zone=RED · Phase=HANDOFF_DUE · Action=HANDOFF"]
    Q1 -- "Sealed" --> CSEAL["Zone=GREEN · Phase=CLOSE · Action=HANDOFF"]
    Q1 -- "Clean Audit" --> Q2{"Confirmed Version / State Pollution?"}
    Q2 -- "Yes & Freeze Locked" --> WAIT["Zone=RED · Phase=WAIT_SAFE · Action=KEEP (Finish Atom & Checkpoint)"]
    Q2 -- "Yes & Unlocked" --> RED["Zone=RED · Phase=HANDOFF_DUE · Action=HANDOFF"]
    Q2 -- "No" --> Q3{"Critical Fact Conflict?"}
    Q3 -- "Yes" --> BLOCK["Zone=BLOCKED · Phase=BLOCKED · Action=KEEP"]
    Q3 -- "No" --> Q4{"Missing Telemetry or COMPACT_PENDING?"}
    Q4 -- "Yes" --> UNK["Zone=UNKNOWN · Phase=WATCH · Action=KEEP (Honest Unknown)"]
    Q4 -- "No" --> Q5{"Capacity >= RED (85% balanced) / NEXT_STEP_OVERFLOW / Verified Media RED / High Drift (>=65)?"}
    Q5 -- "Yes & Freeze Locked" --> WAIT
    Q5 -- "Yes & Unlocked" --> RED
    Q5 -- "No" --> Q6{"YELLOW (Capacity >=70% / Moderate Drift 35-64 / Unverified Compacts >=2 / Freshness / API Price Tier)?"}
    Q6 -- "No & Window Unknown" --> UNK
    Q6 -- "No & Healthy" --> GREEN["Zone=GREEN · Phase=WORKING · Action=KEEP"]
    Q6 -- "Yes & Freeze Locked" --> YHOLD["Zone=YELLOW · Phase=WATCH · Action=KEEP"]
    Q6 -- "Yes & Moderate Drift (35-64)" --> REST["Zone=YELLOW · Phase=WATCH · Action=RESTORE (5-Line Anchor Card)"]
    Q6 -- "Yes & Verified Media / Freshness" --> TRIM["Zone=YELLOW · Phase=WATCH · Action=TRIM"]
    Q6 -- "Yes & API Billing + Cold Cache" --> CHAND["Zone=YELLOW · Phase=WATCH · Action=HANDOFF (COLD_CACHE_YELLOW_SWAP)"]
    Q6 -- "Yes & Cache OFF + 8/8 Compact Guard" --> CMP["Zone=YELLOW · Phase=WATCH · Action=COMPACT (Observable Only)"]
    Q6 -- "Yes (Hold Smoothly)" --> YHOLD
```

</details>

### Role profiles & per-session `role=auto` isolation

Capacity thresholds follow your chosen `config.json v2` preset (`strict` 60/75/90%, default **`balanced` 70/85/95%**, `relaxed` 80/90/97%, `silent`, all with **5% hysteresis**). `role=auto` resolves across 6 levels (`call_arg > session_override > handoff_snapshot > host_profile > workspace/global default > unresolved`), preventing multi-session workspaces from collapsing into one role:

| Role Profile | Priority | Balanced Capacity (Y/R/Crit) | Avoidable `W5` (Y/R) | State TTL | `/compact` Policy | Key Design Guardrail |
|---|---|---:|---:|---:|---|---|
| `orchestrator` | `A > F > C` | 70% / 85% / 95% | 4 / 16 MiB | 8 h | 8-gate guarded (`unverified_compacts == 0`) | Keeps decisions & owners; offloads raw execution logs |
| `coding` | `F > A > C` | 70% / 85% / 95% | 8 / 32 MiB | 4 h | 8-gate guarded (`unverified_compacts == 0`) | Protects refactor Freeze Zone; configures `code_search_disable_rerank=True` |
| `visual` | `C > A > F` | 70% / 85% / 95% | 8 / 32 MiB | 2 h | **Strictly forbidden** | Measured `W5` & `Me` govern media pressure; directory-only `potential` never forces RED |
| `writing` | `F > A > C` | 70% / 85% / 95% | 2 / 8 MiB | 24 h | **Strictly forbidden** | Preserves verbatim approved/rejected style anchors |
| `ops` | `A > F > C` | 70% / 85% / 95% | 4 / 16 MiB | **60 s** | **Strictly forbidden** | 60s dynamic-state TTL; never auto-retry `UNKNOWN` ops |
| `critic` | `A > C > F` | 70% / 85% / 95% | 4 / 16 MiB | 30 m | **Strictly forbidden** | Zero-history isolation (`isolate_context=True`); retire once sealed |
| `unresolved` | `A > F > C` | 70% / 85% / 95% | 8 / 32 MiB | 4 h | **Strictly forbidden** | Conservative fallback when a session has no bound role |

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
| **Governance engine** | Evaluates unified `(Harness × Model × Mode)` windows (`70%/85%/95%` balanced + 5% hysteresis), Freeze Zone, measured vs potential media evidence, honest Cache telemetry, 7-class recoverable compaction, and zero-LLM local drift (`RESTORE` / `HANDOFF`) |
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
