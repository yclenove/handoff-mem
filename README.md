<div align="center">

# handoff-mem

**English** | [简体中文](README.zh-CN.md)

[![License: MIT](https://img.shields.io/badge/license-MIT-2E8B7D?style=flat-square)](LICENSE)
[![CI](https://img.shields.io/github/actions/workflow/status/yclenove/handoff-mem/ci.yml?style=flat-square&label=CI)](https://github.com/yclenove/handoff-mem/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-527BB3?style=flat-square)](https://www.python.org/downloads/)
[![7 Harnesses](https://img.shields.io/badge/7%20Harnesses-MCP%20%2B%20Hooks%20%2B%20DSH-D96B43?style=flat-square)](#install-in-30-seconds)
[![LINUX DO](https://img.shields.io/badge/LINUX%20DO-Community-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/)

16 screenshots take 2.37% of a 1M context window — and still burned 2.5 TB of my proxy bandwidth in a month. `handoff-mem` gives 7 AI coding harnesses honest session limits, state-machine memory, 96%+ smaller screenshot sheets, and structured 1-line handoffs — pure Python stdlib + one SQLite file, zero background daemon.

<img src="assets/chat_handoff_demo.svg" alt="Dark dual-window chat demo: left window uses plain language to call session_status and handoff_create and emit a 1-line pointer seed; right window pastes it to read the snapshot, query cold memory, and resume unit tests" width="100%" />

[Install](#install-in-30-seconds) · [Why handoff-mem?](#why-handoff-mem) · [What it does](#what-it-does) · [Why I built this](#why-i-built-this) · [Docs & privacy](#docs-privacy-and-community)

</div>

---

## Install in 30 seconds

Core requires zero third-party packages (Python 3.9+ with SQLite FTS5); add `[media]` (`Pillow`) for local screenshot packing.

### Option A · Let your AI install it

Paste these 4 lines into **Claude Code, Antigravity, Cursor, or Codex** — your agent runs the non-blocking `--yes` flow end to end:

```text
Please install https://github.com/yclenove/handoff-mem on this machine and wire it into this repo:
1. Install handoff-mem[media] into an isolated venv (or run install.sh --yes / install.ps1 -Yes);
2. Run `handoff-mem setup --yes` here (creates .handoff-mem/, updates .gitignore, safely merges MCP/Hooks/Skill for detected tools, and runs `doctor --test-hook`);
3. Tell me which tools are active and whether to restart the client.
```

### Option B · One-line script

```bash
# macOS / Linux (isolated ~/.handoff-mem/venv + guided setup wizard; pass -s -- --yes for non-interactive)
curl -fsSL https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.sh | bash
```

```powershell
# Windows PowerShell 5.1+ (isolated %LOCALAPPDATA%\handoff-mem\venv; set $env:HANDOFF_MEM_YES='1' for non-interactive)
irm https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.ps1 | iex
```

The installer detects local harnesses, previews every edit, keeps `.bak.<timestamp>` backups, and never touches existing MCP servers, hooks, Codex `notify`/plugins, or `CLAUDE.md`. Useful flags:

```bash
handoff-mem setup                              # Re-run interactive wizard in another repo
handoff-mem install --target auto --no-hooks   # Install Skill + MCP only, skip reminder hooks
handoff-mem install --target auto --uninstall  # Remove only handoff-mem entries, keep everything else
```

### Option C · DeepSeek Harness (DSH) official plugin

Using DeepSeek Harness (DSH)? Install the companion plugin **[`dsh-plugin-handoff-mem`](https://github.com/yclenove/dsh-plugin-handoff-mem)** (zero-dependency Cordis v4 native plugin mounting all 6 tools and a system-prompt sentinel):

```bash
dsh plugin --profile web add "github:yclenove/dsh-plugin-handoff-mem#main"
# Once published on npm: dsh plugin --profile web add dsh-plugin-handoff-mem
```

> **3-second check:** restart your client and ask *"Check this session's status and search cold memory with handoff-mem."* Seeing `session_status` and `memory_search` respond confirms everything is live.

<details>
<summary><strong>Manual pip install &amp; 6-client config reference (Antigravity / Claude Code / Codex / Cursor / Cline / OpenCode)</strong></summary>

```bash
# macOS / Linux: install directly from GitHub (or editable clone)
pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"
# Same in PowerShell; then run `handoff-mem setup` in your project root
```

Run `handoff-mem install --target <harness> --print-only` for full snippets with your resolved `.venv` path; when editing by hand, replace `"handoff-mem-mcp"` with `command -v handoff-mem-mcp` (PowerShell: `(Get-Command handoff-mem-mcp).Source`).

| Client | Files safely merged | Key notes |
|---|---|---|
| **Antigravity** | `~/.agents/skills/handoff-mem/SKILL.md`, `~/.gemini/config/mcp_config.json`, `~/.gemini/config/hooks.json` | `SessionStart` + `PreInvocation` (`timeout: 10`) |
| **Claude Code** | `~/.claude/skills/handoff-mem/SKILL.md`, `~/.claude/settings.json` (hooks only), `.mcp.json` | `PreCompact` + `Stop` + `SessionStart`; never puts `mcpServers` in `settings.json` |
| **Codex CLI** | `~/.agents/skills/handoff-mem/SKILL.md`, `~/.codex/config.toml`, `~/.codex/hooks.json` | Fenced `[mcp_servers.handoff_mem]`, preserves `notify`/plugins; `SessionStart` + `Stop` |
| **Cursor** | `.cursor/rules/handoff-mem.mdc`, `.cursor/mcp.json`, `.cursor/hooks.json` | Official `version: 1` `hooks.stop` |
| **Cline** | `.clinerules/handoff-mem.md` (add `handoff-mem-mcp` in `cline_mcp_settings.json`) | Rule-guided 6 MCP tools |
| **OpenCode** | `opencode.json` (`mcp.handoff-mem`, `type: "local"`) | Direct local stdio |

Minimal MCP entry (Antigravity / Claude Code `.mcp.json` / Cursor / Cline) and Antigravity `hooks.json`:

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

```json
{
  "handoff-mem": {
    "SessionStart": [{ "type": "command", "command": "handoff-mem hook --harness antigravity --event SessionStart --role auto", "timeout": 10 }],
    "PreInvocation": [{ "type": "command", "command": "handoff-mem hook --harness antigravity --event PreInvocation --role auto", "timeout": 10 }]
  }
}
```

Codex `~/.codex/config.toml` and OpenCode `opencode.json`:

```toml
[mcp_servers.handoff_mem]
command = "handoff-mem-mcp"
args = []
```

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

## Why handoff-mem?

| Dimension | Typical single-client memory / compact plugins | `handoff-mem v0.3.1` |
|---|---|---|
| **Runtime** | Often need a background daemon, server, or vector DB | **Pure Python 3.9+ stdlib + one SQLite file (WAL + FTS5), zero daemon** |
| **Dead-end suppression** | Abandoned ideas have dense keywords and rank #1 again | **4-state ledger (`active / superseded / retracted / expired`) + `[DEAD_END]`, active-only by default** |
| **Limits & alerts** | Guess 1M windows, fake cache timers, nag every red turn | **Real `Harness × Model` windows (`512K` Neon), gentle first-compact advisory vs second-compact RED, SQLite transition dedup** |
| **Fresh-window IQ** | New windows forget active directories, lose tone, or mix projects | **`handoff-v2` natural briefs + programmatic Artifact Trail + `target_session` binding + Scope-First `SessionStart`** |
| **Image traffic** | Watch visual tokens, ignore Base64 wire amplification | **`slim` packs numbered WebP contact sheets locally (`-96.9%` measured)** |
| **Harness reach** | Usually tied to one client | **7 harnesses share one vault: Antigravity, Claude Code, Codex, Cursor, Cline, OpenCode + DSH plugin** |

---

## What it does

### 1. Talk normally, hand off in 1 line, tune with 1 command

Skip memorizing CLI flags — talk in plain language. Background hooks deduplicate on SQLite state transitions (staying silent across 100 red turns while skipping subagents and loops):

| What you say | Tool called automatically | Result |
|---|---|---|
| "How much real headroom is left? Should we switch?" | `session_status` | Evaluates window, cache, compaction, and drift → `KEEP / TRIM / RESTORE / COMPACT / HANDOFF` |
| "Lock in SQLite WAL and supersede the old JSON plan." | `memory_record` (`supersedes_id`) | Writes new decision and flips old item to `superseded` in one transaction |
| "That HTTP daemon route failed — log it as a dead end." | `memory_record` (`dead_end`) | Stores `[DEAD_END / 禁区]` warning and feeds local drift guard |
| "What was the exact migration error last week?" | `receipt_search` | Zero-LLM live scan over local JSONL returning `@receipt:...` with line numbers |
| "Let's move to a fresh window — write the handoff." | `handoff_create` | Runs G1–G5 gates + constraint reconciliation, writes natural `handoff-v2` (`<=150` lines, Artifact Trail & optional Browser State), prints unbound 1-line seed + `spawn_command` |

Open a blank window, paste this single line, and press Enter (the new window auto-binds its `target_session` role & scope on Step 0, skips re-reading host-loaded global rules, and exits handoff mode naturally once ready):

```text
[handoff-mem] Resume task=refactor-1 role=coding handoff_id=ho-refactor-1-1-79c1c0: read structured handoff .handoff-mem/hot/default/refactor-1/snapshots/ho-refactor-1-1-79c1c0.md (sha256:791afec56713) and verify live state before mutating; host-loaded global rules (GEMINI.md/CLAUDE.md/AGENTS.md) do not need full re-reading and detailed policy docs can be consulted on demand; do not revive rejected routes. Complete this initial takeover step first: Add unit tests for supersession lineage; once ready, exit handoff mode and collaborate naturally on the user's subsequent requests.
```

On **Antigravity**, run `handoff-mem spawn --snapshot <path> --title "Refactor v2" --pin auto --retire mark` (or `archive` / `unpin-only` / `none`): automatically binds `target_session` in SQLite, inherits pin status only from already-pinned windows, verifies the new window via loopback `GetConversation` before retiring the old one, and **never deletes the old chat**. For manual paste takeovers, run `handoff-mem bind --handoff-id <id> --session <id>`.

Control sensitivity, plain-spoken locale (`auto | zh | en`), and per-session isolation with Config v2 commands (all presets use 5% hysteresis recovery):

```bash
handoff-mem config preset balanced                                  # strict 60/75/90 · balanced 70/85/95 · relaxed 80/90/97 · silent
handoff-mem config set notifications.locale auto                    # auto | zh | en plain-spoken alerts
handoff-mem config set compaction.first_compact_advisory true       # Gentle advisory on Compact 0 @ 85%; strict RED on Compact >= 1 / ops / critic / 95%
handoff-mem config show --explain                                   # Show which layer set every threshold, window, and role
# Outside an Antigravity shell (Claude Code / Codex / Cursor or a plain terminal), pass --session <id> or set HANDOFF_MEM_SESSION_ID=<id>
handoff-mem config snooze 2h                                        # Pause alerts for this session (30m / 1d / 10t, or config mute on|off)
handoff-mem config set role orchestrator --session current
handoff-mem config set scope studio-a --session current             # Isolate multi-studio sessions sharing one repo
```

### 2. Pack screenshots with `slim` (-96.9% wire traffic)

<div align="center">

<img src="assets/slim_real_sheet.webp" alt="Real handoff-mem slim output: 4 local 1440×810 PNGs packed into one 1280×734 WebP Q80 contact sheet with anonymous #01–#04 corner badges" width="860" />

*Real output from `handoff-mem slim --cols 2 --max-width 1280 --quality 80`: 4 × 1440×810 PNGs (2.32 MiB) packed into one 1280×734 `#01`–`#04` numbered WebP at 74.0 KiB (3.12% of original, -96.9%, saving 74.91 MiB over 25 inline replay turns).*

</div>

```bash
handoff-mem slim shot*.png --cols 2 --max-width 1280 --quality 80 -o sheet.webp
handoff-mem slim --simulate --sim-images 16 --image-mib 1.5 --steps 25 --branches 5 --retries 0.04 --context-limit 1000000
```

Tiles use anonymous `#01`–`#04` badges by default (`--show-filenames` opts in), so you can drop `sheet.webp` in chat and say: *"Check the terminal output in `#04` and the margins in `#01`."*

### 3. Buried dead ends, `@receipt` logs, and action-level `RESTORE`

<div align="center">
<img src="assets/state_machine_strip.svg" alt="Compact four-node state flow: #1 superseded leaves default search, advances to #3 active with @receipt line verification, alongside an independent #2 [DEAD_END] warning" width="100%" />
</div>

```bash
handoff-mem record --kind decision --topic session.store --title "Prototype in JSON files" --body "Temporary layout."              # -> #1
handoff-mem record --kind dead_end --topic session.store --title "Always-on HTTP daemon" --body 'Rejected `http-mem-daemon`.'       # -> #2
handoff-mem record --kind decision --topic session.store --supersedes 1 --title "Use SQLite WAL + FTS5" --body "Zero daemon."       # -> #3
handoff-mem detail 3 --lineage
handoff-mem receipt "migration" --path ~/.claude/projects
```

Zero-LLM local drift detection inspects **only actual file edits and executed shell commands** (never chat prose or read-only lookups), plus repeated edits or failing commands. Moderate drift emits a 5-line `RESTORE` anchor card to re-align in place before recommending a window switch.

### 4. Real terminal output & full reference

<div align="center">
<img src="assets/cli_demo.svg" alt="handoff-mem v0.3.1 real CLI stdout for status (Neon 512K window at 71.3% YELLOW with honest Cache HIT/UNKNOWN), config show, and G1-G5 gated handoff with spawn command" width="100%" />
</div>

```bash
# Reproduce the Neon 512K evaluation above (365.2K / 512K -> 71.3% YELLOW, Cache HIT/UNKNOWN)
handoff-mem status --role coding --harness antigravity --model gemini-4-neon \
  --context-tokens 365200 --turns 19 --last-input-tokens 5200 --last-cache-read-tokens 360000 --idle-sec 42
# Clear unverified_compacts after verifying locked decisions (or pass --scan-path / --compact-id)
handoff-mem status --auto-scan --verify-compact
```

<details>
<summary><strong>Expand all 16 CLI subcommands &amp; 6 orthogonal MCP tools (protocol 2024-11-05)</strong></summary>

| CLI Command | Purpose |
|---|---|
| `setup` | Guided setup wizard (detect tools, toggle hooks, init repo, run `doctor --test-hook`); `--yes` non-interactive |
| `init` | Create `.handoff-mem/`, Config v2 `config.json`, `hot/`, and SQLite WAL + FTS5 `memory.sqlite3` |
| `status` | Unified v0.3.1 evaluation (window, honest cache, 7-class compaction, first-compact advisory, drift, `--auto-scan`, `--verify-compact`) |
| `config` | Config v2 controls: `show` (`--explain`/`--check`), `preset`, `set`, `unset`, `snooze`, `mute` |
| `handoff` | Run G1–G5 gates + constraint reconciliation, publish natural `handoff-v2` (`<=150` lines, `--scan-path` Artifact Trail, Browser State), print unbound Seed & `spawn_command` |
| `spawn` | Antigravity loopback takeover (`--pin auto\|always\|never`, `--retire mark\|archive\|unpin-only\|none`) with automatic `target_session` binding |
| `bind` | Bind a manual takeover `target_session` to a `handoff_id` / `--snapshot` so role & scope inherit automatically |
| `record` | Insert `decision / dead_end / preference / fact / handoff` (optional `--supersedes <ID>`) |
| `search` | L1 active-only search with half-life decay (`--include-history` for audits) |
| `detail` | L2 full detail expansion by ID with optional `--lineage` chain |
| `receipt` | Zero-LLM live JSONL scan emitting `@receipt:<harness>:<session>:L<line>`; `--zoom <path>:<line>` |
| `slim` | Pack `#01`-badged WebP Q80 / JPEG contact sheets locally, or run `--simulate` W5 estimator |
| `hook` | Cross-harness fail-open event-driven sentinel and `SessionStart` cold-memory wakeup |
| `install` | Auto-detect clients and safely merge configs (`.bak` backups + atomic writes); `--dry-run / --print-only / --no-hooks / --uninstall` |
| `mcp` | Start the MCP `2024-11-05` binary-stdio server (also available as `handoff-mem-mcp`) |
| `doctor` | Verify Python, SQLite FTS5, Pillow, vault integrity, 4-harness wiring, and `--test-hook` |

| MCP Tool (6) | Purpose & Key Returned Fields |
|---|---|
| `session_status` | Returns `zone`, `action` (incl. `RESTORE`), `window_source`, `remaining_tokens`, `cache_evidence`, `compaction`, `drift`, `notification_state`, `status_line` |
| `memory_search` | L1 search over `ledger_items` (strictly `status='active'`, unexpired, no successor by default) |
| `memory_detail` | Expands `id` / `ids[]` with `body`, `receipt_refs`, `metadata`, and optional `include_lineage=true` |
| `memory_record` | Writes 5 record kinds; `supersedes_id` atomically supersedes an older active record |
| `receipt_search` | Zero-LLM live scan over local JSONL `paths[]` returning budget-capped `@receipt:...` citations |
| `handoff_create` | Runs G1–G5, writes immutable snapshot + ColdDB + `CURRENT.md`, returns preference card, Pointer Seed, and `spawn_command` |

</details>

<details>
<summary><strong>Expand v0.3.1 governance engine, architecture diagram, Mermaid decision tree &amp; 7 role profiles</strong></summary>

- **Honest effective windows & first-compact advisory**: tracks host window `C`, auto-compact line `A`, and user budget `B` (`W = min_known(C, A, B)`) with `manual > runtime > host_config > preset > unknown` provenance. Under `balanced`/`relaxed`, ordinary non-high-risk sessions at `Compact 0` approaching `85%` receive a calm one-time `FIRST_COMPACT_ADVISORY` instead of shouting `RED`; `Compact >= 1`, high-risk `ops`/`critic`, verified media RED, high drift, next-step overflow, or `>=95%` trigger `RED / HANDOFF`.
- **Scope-First isolation & `handoff-v2` anti-dumbness**: `handoff_sessions` binds `target_session` to `(role, scope, task_id)` via `spawn`, `bind`, or Step-0 auto-detection; unbound windows in multi-scope workspaces stay silent on `SessionStart` (`{}`); `handoff-v2` carries user intent, programmatic Artifact Trail, safe 4-line Browser State (zero cookies/tokens), verbatim correction traces, and non-authorization guardrails.
- **Honest Cache**: splits factual `last_request` (`HIT / MISS / UNKNOWN`) from `forecast`; anchors `idle_sec` strictly to the last model response and emits hard `WARM` only with server `expires_at`; separates `inclusive` (OpenAI/Codex) vs `disjoint` (Anthropic/Antigravity); `cache_read == 0` is `MISS`; cold cache alone never pushes a `GREEN` session to switch.
- **7-class `CHECKPOINT` & media evidence**: `CHECKPOINT_ONLY` savepoints never trigger `RED`; full compactions clear stale tokens (`COMPACT_PENDING → UNKNOWN`) until next usage and reset via `--verify-compact`; `W5` splits `measured / estimated / potential`, and directory-only `potential` never forces `RED`.

<div align="center">
<img src="assets/architecture_4d.svg" alt="handoff-mem v0.3.1 policy engine, three-tier anti-drift memory, and 7-harness architecture" width="100%" />
</div>

```mermaid
flowchart TD
    S["Unified Evaluation (status / session_status)"] --> Q1{"role == critic?"}
    Q1 -- "Contaminated" --> CCONT["RED · HANDOFF_DUE · HANDOFF"]
    Q1 -- "Sealed" --> CSEAL["GREEN · CLOSE · HANDOFF"]
    Q1 -- "No" --> Q2{"Un-isolatable State Pollution / Critical Fact Conflict?"}
    Q2 -- "Pollution" --> RED["RED · Freeze? WAIT_SAFE : HANDOFF"]
    Q2 -- "Fact Conflict" --> BLK["BLOCKED · KEEP (Verify Live Authority)"]
    Q2 -- "No" --> Q3{"Missing Telemetry or COMPACT_PENDING?"}
    Q3 -- "Yes" --> UNK["UNKNOWN · WATCH · KEEP (Never Fabricate GREEN)"]
    Q3 -- "No" --> Q4{"Hard Red: Capacity>=red (5% hyst) / Next-Step Overflow / Verified Media Red / Drift>=65?"}
    Q4 -- "Yes" --> Q4A{"First-Compact Advisory Eligible? (Compact 0, non-ops/critic, <95%, no overflow/media/drift RED)"}
    Q4A -- "Yes (balanced/relaxed)" --> ADV["YELLOW · WATCH · KEEP (FIRST_COMPACT_ADVISORY)"]
    Q4A -- "No (Compact>=1 / ops / critic / 95%)" --> RED
    Q4 -- "No" --> Q5{"Yellow: Capacity>=yellow / Drift 35-64 / Unverified Compacts / Freshness / Media Yellow?"}
    Q5 -- "Drift 35-64" --> RST["YELLOW · WATCH · RESTORE (5-Line Anchor Card In-Place)"]
    Q5 -- "Other Yellow" --> YEL["YELLOW · KEEP / TRIM / 8-Gate COMPACT"]
    Q5 -- "Healthy" --> GRN["GREEN · WORKING · KEEP (Cold Cache Alone Never Forces Switch)"]
```

| Role Profile (`policy.py`) | Priority | Turns `N` (Y/R) | `W5` (Y/R) | State TTL | `/compact` | Key Guardrail |
|---|---|---:|---:|---:|---|---|
| `orchestrator` | `A > F > C` | 24 / 50 | 4 / 16 MiB | 8 h | 8-gate guarded | Keeps decisions & owners; offloads raw logs |
| `coding` | `F > A > C` | 32 / 75 | 8 / 32 MiB | 4 h | 8-gate guarded | Protects Freeze Zone; disables prose rerank |
| `visual` | `C > A > F` | 6 / 18 | 8 / 32 MiB | 2 h | **Strictly forbidden** | Governed by measured `W5` & `Me` |
| `writing` | `F > A > C` | 45 / 100 | 2 / 8 MiB | 24 h | **Strictly forbidden** | Preserves verbatim style anchors |
| `ops` | `A > F > C` | 10 / 25 | 4 / 16 MiB | **60 s** | **Strictly forbidden** | 60s TTL; never auto-retry `UNKNOWN` ops |
| `critic` | `A > C > F` | 1 / 2 | 4 / 16 MiB | 30 m | **Strictly forbidden** | Zero-history isolation; retire once sealed |
| `unresolved` | `A > F > C` | 30 / 75 | 8 / 32 MiB | 4 h | **Strictly forbidden** | Conservative fallback for unbound shared sessions |

</details>

---

## Why I built this

<div align="center">
<img src="assets/hero_sketch.jpg" alt="Graduated cylinder at 2.37% context capacity spilling into a swirling ribbon of screenshots, filmstrips, and audio waveforms" width="540" />
</div>

During a monthly check on my metered cross-border proxy gateway, one number stopped me cold: **2.5 TB**. That was one heavy developer's traffic in under a month — running parallel AI coding windows, Playwright UI checks, 3D renders, and video frame reviews.

Meanwhile, the AI client's 1M-token context bar looked calm: 16 crisp `1440×900` PNG screenshots (`1.50 MB` each) plus `6,000` text tokens came to **23,680 tokens — 2.37% of the context window** under classic `512×512` visual tiling, nowhere near compaction. Inspecting the 25th HTTP POST of an ordinary tool loop showed all 16 original PNGs still inline at the top of the JSON payload:

<div align="center">
<img src="assets/scale_sketch.jpg" alt="Brass balance scale comparing lightweight tiled visual tokens on the left against a heavy stack of full-size media and film reels on the right" width="500" />
</div>

- 16 PNGs (`24 MB`) inflate by `4/3` in Base64 to **`32 MB` per request**.
- Over **25 stateless turns**, one branch uploads **`800 MB`** (`O(n)` replay for fixed attachments; appending new media each turn grows quadratically `O(n²)`).
- Across **5 parallel branches** inheriting the same media history, one batch uploads **`4 GB`**.
- Under an illustrative heavy workload of `600` monthly batches (`20/day × 30 days`) plus `4%` equivalent full-request retries, media uploads alone reach **`~2.496 TB/month`** (decimal `MB/GB/TB`) while the context bar still reads **`2.37%`**.

*(Actual traffic depends on file-handle reuse, client compression, history trimming, and retries. The `23,680` token count reflects a specific classic tiling model, whereas `handoff-mem slim --simulate` uses a separate MiB/GiB rough formula.)*

Two different rulers are at work: the context bar counts **tokens per inference**, while the proxy gateway counts **every byte re-uploaded over the wire**. Lowering `detail: low` cuts visual tokens, not raw bytes leaving your machine. Prompt Caching lowers cloud prefill cost on hits while returning zero bytes to your network gateway.

---

## Docs, privacy, and community

<div align="center">
<img src="assets/workbench_sketch.jpg" alt="Editorial ink-and-watercolor flatlay of a filmstrip with scissors, four mini thumbnails, a bound notebook, and a brass key" width="460" />
</div>

- **Full investigation**: [`docs/why-1m-context-burns-2-5tb-bandwidth.md`](docs/why-1m-context-burns-2-5tb-bandwidth.md) · [Interactive hand-drawn web edition](https://study.pekingsurfskate.cn/articles/bandwidth-2-5tb/) (with four-modality calculators)
- **Governance spec & plugin**: [`docs/handoff-governance-v1.1.md`](docs/handoff-governance-v1.1.md) · DeepSeek Harness plugin [`yclenove/dsh-plugin-handoff-mem`](https://github.com/yclenove/dsh-plugin-handoff-mem)
- **Privacy & network boundary**:
  - Cold memory (`.handoff-mem/memory.sqlite3`, plus transient `-wal`/`-shm` sidecars) and snapshots stay local by default.
  - Zero cloud telemetry and no standalone background daemon; processes run only on CLI, MCP, or hook invocation.
  - `handoff-mem spawn` talks strictly to loopback, bypasses proxies, blocks redirects, and never calls `DeleteConversation`.
  - Best-effort secret scanning helps catch leaks, but never put passwords, API keys, or private tokens into handoffs or cold memory — review before sharing.
- **Community & credits**: [![LINUX DO](https://img.shields.io/badge/LINUX%20DO-Community-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/) thanks to [LINUX DO](https://linux.do/), and to [`claude-mem`](https://github.com/thedotmack/claude-mem), [`claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff), and [`memhole`](https://github.com/nanafy/memhole). Released under the [MIT License](LICENSE).
