<div align="center">

# handoff-mem

**English** | [简体中文](README.zh-CN.md)

[![License: MIT](https://img.shields.io/badge/license-MIT-2E8B7D?style=flat-square)](LICENSE)
[![CI](https://img.shields.io/github/actions/workflow/status/yclenove/handoff-mem/ci.yml?style=flat-square&label=CI)](https://github.com/yclenove/handoff-mem/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-527BB3?style=flat-square)](https://www.python.org/downloads/)
[![Multi-Harness MCP](https://img.shields.io/badge/MCP%202024--11--05-6%20Harnesses-D96B43?style=flat-square)](#6-harnesses--6-orthogonal-mcp-tools)
[![LINUX DO](https://img.shields.io/badge/LINUX%20DO-Community-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/)

*Local-first, zero-standalone-daemon session handoff & state-machine memory for AI coding agents — balancing Accuracy, Flow, Multimodal Wire Bytes (W5), and Prompt Cache TTL across 6 harnesses.*

<br />

<img src="assets/hero_sketch.jpg" alt="Graduated cylinder at 2.37% context capacity spilling into a swirling ribbon of screenshots, filmstrips, and audio waveforms" width="760" />

</div>

---

## Why I Built This

<div align="center">
<img src="assets/scale_sketch.jpg" alt="Brass balance scale comparing lightweight tiled visual tokens on the left against a heavy stack of full-size media and film reels on the right" width="680" />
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

Before building anything new, I studied three well-known open-source approaches to agent memory and session handoffs — [`claude-mem`](https://github.com/thedotmack/claude-mem), [`claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff), and [`memhole`](https://github.com/nanafy/memhole). Each contributed a core idea I respected, yet daily work across six different coding harnesses kept exposing three practical gaps:

1. **Operational footprint**: I wanted a standard-library Python core with zero standalone HTTP daemons, zero port conflicts, and zero mandatory heavy vector runtimes.
2. **Dead-end resurrection**: when an earlier rejected idea has longer prose and more keywords than the final decision, naive similarity retrieval pulls stale ideas right back into a fresh session.
3. **Multimodal wire bytes (`W5`) and Prompt Cache thermal windows**: switching windows mid-refactor while the prefix cache is still warm risks unnecessary re-prefill, while sitting on stale inline screenshots after an idle break wastes wire bandwidth and degrades attention for little cache benefit.

So I built `handoff-mem`: **a pure Python 3.9+ standard-library core (`dependencies = []`), a single local SQLite database in WAL mode with FTS5, zero cloud telemetry, and MIT-licensed code** working cleanly across all 6 harnesses I use.

---

## Architecture & 4D Decision Flow

<div align="center">
<img src="assets/architecture_4d.svg" alt="handoff-mem 4D Policy Engine, Three-Tier Anti-Drift Memory, and 6 Harnesses + 6 MCP Tools Architecture" width="100%" />
</div>

### 4D Policy Decision Tree

Instead of switching windows on an arbitrary turn count, `handoff-mem` evaluates four coupled signals — **Accuracy (`A`)**, **Flow Integrity (`F`)**, **Avoidable 5-Call Wire Payload (`W5`)**, and **Prompt Cache Thermal Window (`C`)** — and outputs separate **`Zone`**, **`Action`**, and **`Phase`** states:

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

> **Note on cache estimation:** Cache warmth is estimated locally from idle time and role-specific TTL thresholds (`0`, `300`, or `360` seconds by default, configurable). These heuristics guide handoff timing; they do not guarantee provider-side cache hits, specific billing discounts, or zero-cost switches.

### Real CLI Workflow Preview

<div align="center">
<img src="assets/cli_demo.svg" alt="Terminal demo showing real handoff-mem status output (YELLOW COLD_CACHE_OPPORTUNISTIC_HANDOFF) followed by a G1-G5 passing handoff-mem handoff publish" width="100%" />
</div>

---

## Related Projects & Design Tradeoffs

Several open-source projects shaped how I think about agent memory and session continuity:

- **[`thedotmack/claude-mem`](https://github.com/thedotmack/claude-mem)** — popularized progressive-disclosure memory retrieval (cheap L1 indexes before full L2 expansion) and practical hook-budget engineering.
- **[`alexknowshtml/claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff)** — demonstrated structured handoff briefs with deterministic fact extraction as an alternative to blind lossy compaction.
- **[`nanafy/memhole`](https://github.com/nanafy/memhole)** — proved the value of zero-LLM verbatim transcript search and evidence citations so agents stop guessing from paraphrased summaries.

### Where `handoff-mem` Focuses Its Design

| Area | Design Choice in `handoff-mem` |
|---|---|
| **Runtime footprint** | Pure Python 3.9+ stdlib core (`dependencies = []`; requires SQLite FTS5); optional `Pillow` for `slim`; no standalone background daemon |
| **Cold memory state machine** | `ledger_items` enforces `active` / `superseded` / `retracted` / `expired` with a single-successor unique index (`ux_ledger_one_successor`); default search hard-filters `status = 'active'` with `0.5^(age_days / H)` decay, while `--include-history` preserves audit trails via `ledger_fts` |
| **Verbatim receipts** | `receipts.py` scans local Antigravity, Claude Code, Codex CLI, and generic JSONL transcripts live (zero LLM rewriting) and emits `@receipt:<harness>:<session>:L<line>` citations |
| **4D handoff policy** | Combines Accuracy (`A`), Freeze Zone (`F`), Avoidable Wire Bytes (`W5`), and idle-time Prompt Cache TTL (`0 / 300 / 360s`) across 6 role profiles |
| **Media packing (`slim`)** | Includes a zero-asset `--simulate` four-modality estimator plus local lossy WebP Q80 / JPEG contact-sheet packing with anonymous `#01` labels by default |
| **MCP surface** | MCP `2024-11-05` stdio server (NDJSON & `Content-Length` framing) capped at 6 orthogonal tools |

---

## 30-Second Quickstart

Core governance, SQLite WAL + FTS5 cold vault, G1–G5 handoff engine, and the stdio MCP server declare **no mandatory third-party Python dependencies** (requires Python 3.9+ with SQLite FTS5). Add the optional `[media]` extra (`Pillow`) for local contact-sheet packing.

### 1. Install from GitHub (Day-1 Runnable)

> PyPI release is coming soon. Install directly from GitHub today:

**Bash (macOS / Linux / Git Bash):**

```bash
git clone https://github.com/yclenove/handoff-mem.git && cd handoff-mem
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[media]"

# Or one-line direct install:
# pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"
```

**Windows PowerShell:**

```powershell
git clone https://github.com/yclenove/handoff-mem.git; Set-Location handoff-mem
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[media]"

# Or one-line direct install:
# pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"
```

### 2. Run the Full Local Loop (Every Command Exits `0`)

```bash
# 1. Initialize local state dir (.handoff-mem/: config.json, hot/, memory.sqlite3)
handoff-mem init

# 2. Print or install zero-intrusion harness configs (never overwrites existing global configs)
handoff-mem install --target claude-code
# Targets: all | antigravity | claude-code | codex | cursor | cline | opencode

# 3. Zero-asset four-modality wire simulator (16 screenshots x 25 turns x 5 branches)
handoff-mem slim --simulate --sim-images 16 --image-mib 1.5 --steps 25 --branches 5 \
  --retries 0.04 --context-limit 1000000

#    When you have real local screenshots, pack them into one numbered WebP Q80 sheet (#01..):
# handoff-mem slim shot1.png shot2.png shot3.png shot4.png --cols 2 --quality 80 -o sheet.webp

# 4. Evaluate 4D health (reproducible cold-cache coding demo; pass --auto-scan for live logs)
handoff-mem status --role coding --harness claude-code \
  --context-pct 62 --turns 34 --idle-sec 420 --b10-mib 36 --w5-mib 18

# 5. Record an active decision in ledger_items (add --supersedes <ID> to atomically supersede)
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
# Optional: pass --spawn on Antigravity to attempt spawning a new window via local loopback RPC
# (degrades safely to the Single-Line Pointer Seed whenever the local Antigravity env is absent).

# 7. Check Python/SQLite FTS5 support, optional Pillow, DB integrity, and known client dirs
handoff-mem doctor
```

> **Tip:** Add `.handoff-mem/` to your project's `.gitignore` so local task briefs, paths, and SQLite WAL files (`memory.sqlite3`, `-wal`, `-shm`) are never accidentally committed.

### CLI Subcommands (11 Commands)

| Command | Purpose |
|---|---|
| `handoff-mem init` | Create `.handoff-mem/` with `config.json`, `hot/`, and SQLite WAL + FTS5 `memory.sqlite3` |
| `handoff-mem status` | Evaluate 4D policy (`A × F × W5 × Cache TTL`) and return Zone / Action / Phase + status line |
| `handoff-mem handoff` | Validate G1–G5 on rendered Markdown (`≤150` lines), publish immutable snapshot + ColdDB record + `CURRENT.md`, and emit Pointer Seed (plus optional Antigravity `--spawn`) |
| `handoff-mem record` | Insert `decision`, `dead_end`, `preference`, `fact`, or `handoff` into `ledger_items` (optional `--supersedes <ID>`) |
| `handoff-mem search` | L1 search over `ledger_items` (defaults to `status = 'active'` with `0.5^(age/H)` decay; pass `--include-history` to audit history) |
| `handoff-mem detail` | L2 full expansion by ID (`body`, `receipt_refs`, `metadata`, `supersedes_id`/`superseded_by`, optional `--lineage`) |
| `handoff-mem receipt` | Live zero-LLM search over local JSONL transcripts emitting `@receipt:<harness>:<session>:L<line>`; `--zoom` takes `<file_path>:<line_number>` |
| `handoff-mem slim` | Run `--simulate` W5 estimator, or pack local images into one visually readable lossy WebP Q80 / JPEG contact sheet with anonymous `#01` labels |
| `handoff-mem install` | Zero-intrusion harness setup: installs Antigravity `SKILL.md` / Cursor `.mdc` rule and prints ready-to-copy snippets for all other harnesses |
| `handoff-mem mcp` | Start the MCP `2024-11-05` stdio server exposing the 6 orthogonal tools (also available as `handoff-mem-mcp`) |
| `handoff-mem doctor` | Check Python, SQLite FTS5, optional Pillow, existing DB integrity (`ledger_fts` + lineage), and known local client directories |

---

## 6 Harnesses & 6 Orthogonal MCP Tools

### Multi-Harness Zero-Intrusion Setup

`handoff-mem install --target <harness>` never writes `CLAUDE.md` into project subdirectories and never overwrites your existing global harness config files:

| Harness | Command | What `install` Actually Does |
|---|---|---|
| **Antigravity** | `handoff-mem install --target antigravity` | Installs `SKILL.md` to `~/.agents/skills/handoff-mem/SKILL.md` and prints the `mcp_config.json` snippet; supports `transcript_full.jsonl` scanning and optional loopback `--spawn` |
| **Claude Code** | `handoff-mem install --target claude-code` | Prints copyable snippets without touching global files (split setup below); `SessionStart` search caps output at `--max-chars 9000` |
| **Codex CLI** | `handoff-mem install --target codex` | Prints a `config.toml` snippet defining `[mcp_servers.handoff_mem]` and configurable `model_auto_compact_token_limit = 272000` |
| **Cursor** | `handoff-mem install --target cursor` | Writes `.cursor/rules/handoff-mem.mdc` in the workspace (skips if present unless `--force`) |
| **Cline** | `handoff-mem install --target cline` | Prints the `.clinerules/handoff-mem.md` rule snippet for Cline custom instructions |
| **OpenCode** | `handoff-mem install --target opencode` | Prints the `opencode.json` MCP snippet for direct stdio integration |

#### Split Claude Code Setup (Recommended)

Keep MCP registration and Hooks in their proper config locations:

1. **Register the stdio MCP server** via Claude Code CLI (or project `.mcp.json`):
   ```bash
   claude mcp add handoff-mem -- handoff-mem-mcp
   ```
   *(If you installed inside a virtualenv and a GUI harness cannot see it on `PATH`, pass the absolute path from `command -v handoff-mem-mcp` on macOS/Linux or `(Get-Command handoff-mem-mcp).Source` on PowerShell.)*
2. **Add only `PreCompact`, `Stop`, and `SessionStart` Hooks** to `~/.claude/settings.json` using the hook snippet printed by `handoff-mem install --target claude-code`.

### 6 Orthogonal MCP Tools (Protocol `2024-11-05`)

The stdio server (`handoff-mem-mcp` / `handoff-mem mcp`) supports both standard NDJSON and `Content-Length` binary framing, strictly capped at **6 orthogonal tools**:

| MCP Tool | Layer | Inputs & Real Output Contract |
|---|---|---|
| `session_status` | 4D Sentinel | Evaluates passed telemetry (`role`, `harness`, `context_pct`, `effective_turns`, `w5_mib`, `idle_sec`, etc.) → returns `zone`, `action`, `phase`, `cache_state`, `cache_remaining_sec`, `media_equiv`, `effective_context_pct`, `reasons`, `compact_guard`, `status_line` |
| `memory_search` | L1 Index | Queries `ledger_items` (`query`, `scope`, `kinds`, `topic_key`, `include_history=false`, `limit=10`); defaults strictly to `status = 'active'` + unexpired + no successor |
| `memory_detail` | L2 Expand | Expands selected `id` / `ids[]` with full `body`, `receipt_refs`, `metadata`, `supersedes_id`/`superseded_by`, and optional `include_lineage=true` |
| `memory_record` | State Write | Inserts `decision`, `dead_end`, `preference`, `fact`, or `handoff` into `ledger_items`; pass `supersedes_id` to atomically supersede an active item |
| `receipt_search` | Verbatim Proof | Scans local JSONL `paths[]` live with zero LLM rewriting → returns budget-capped `@receipt:<harness>:<session>:L<line>` citations |
| `handoff_create` | Gated Switch | Validates G1–G5 gates, writes immutable snapshot + `handoff_records` / `handoff_heads` + `CURRENT.md`, and emits 10s preference card + Single-Line Pointer Seed |

---

## 6 Role Profiles Matrix

Built-in thresholds in `src/handoff_mem/policy.py` are evaluated jointly via multi-signal rules (no single metric forces a switch alone except hard capacity/isolation rules):

| Role Profile | Priority | Turns `N` (Y/R) | Context `U` (Y/R) | Avoidable `W5` (Y/R) | State TTL | Built-in Cache TTL | `/compact` Policy | Key Design Guardrail |
|---|---|---:|---:|---:|---:|---:|---|---|
| `orchestrator` | `A > F > C` | 24 / 50 | 45% / 68% | 4 / 16 MiB | 8 h | 360 s (warm held) | 8-gate guarded (1× max) | Keeps decisions & owners; offloads raw execution logs |
| `coding` | `F > A > C` | 32 / 75 | 58% / 78% | 8 / 32 MiB | 4 h | 300 s (warm held) | 8-gate guarded (1× max) | Protects refactor Freeze Zone; configures `code_search_disable_rerank=True` |
| `visual` | `C > A > F` | 6 / 18 | 32% / 58% | 8 / 32 MiB | 2 h | 300 s (warm held) | **Strictly forbidden** | `W5` & `Me` govern media pressure; use `slim` contact sheets |
| `writing` | `F > A > C` | 45 / 100 | 62% / 82% | 2 / 8 MiB | 24 h | 300 s (warm held) | **Strictly forbidden** | Preserves verbatim approved/rejected style anchors |
| `ops` | `A > F > C` | 10 / 25 | 35% / 55% | 4 / 16 MiB | **60 s** | 300 s (`protect_warm_cache=False`) | **Strictly forbidden** | 60s dynamic-state TTL; never auto-retry `UNKNOWN` ops |
| `critic` | `A > C > F` | 1 / 2 | 35% / 60% | 4 / 16 MiB | 30 m | **0 s (disabled)** | **Strictly forbidden** | Zero-history isolation (`isolate_context=True`); retire once sealed |

---

## Deep-Dive Reading & Governance Standard

<div align="center">
<img src="assets/workbench_sketch.jpg" alt="Editorial ink-and-watercolor flatlay of a filmstrip with scissors, four mini thumbnails, a bound notebook, and a brass key" width="680" />
</div>

All deep-dive engineering docs and visual assets live right inside this repository:

- **Full Technical Investigation (in repo)**: [`docs/why-1m-context-burns-2-5tb-bandwidth.md`](docs/why-1m-context-burns-2-5tb-bandwidth.md) — 2026 text/image/video/audio token formulas, major harness default behaviors, the 2.5 TB four-multiplier breakdown and $O(n^2)$ derivation, the Prompt Cache thermal window rule, and 6 practical fixes.
- **Illustrated Interactive Web Edition**: [Read the hand-drawn interactive edition online](https://study.pekingsurfskate.cn/articles/bandwidth-2-5tb/) (interactive calculators & watercolor sketches for the same investigation).
- **Session & Memory Governance Standard v1.1**: [`docs/handoff-governance-v1.1.md`](docs/handoff-governance-v1.1.md) — Complete 4D specification, Freeze Zone rules, 8+2 `/compact` guard, `ledger_items` / `ledger_fts` / `handoff_heads` SQLite state machine, G1–G5 gates, CLI ↔ MCP parameter table, 7 acceptance scenarios, and copy-pasteable `AGENTS.md` clauses.

---

## Privacy, Network Boundary & Acknowledgments

### Privacy & Network Boundary

- **Local-first storage**: Cold memory (`memory.sqlite3`, plus transient `-wal`/`-shm` sidecars during WAL writes) and handoff snapshots are stored locally in `.handoff-mem/` by default. Core features do not depend on any remote memory service.
- **Zero cloud telemetry**: No built-in analytics, usage pings, or crash uploads.
- **Explicit network boundary**: The optional Antigravity `--spawn` integration only makes local loopback requests when explicitly invoked with local Antigravity Language Server environment variables. Data returned through MCP tools is governed by your host client's own privacy and network policies.
- **No standalone daemon**: The stdio MCP server is spawned and managed on demand by your host client.
- **Credential hygiene**: Best-effort secret pattern scanning helps flag suspected credentials, but never put passwords, API keys, or private tokens into handoffs or cold memory — review generated content before sharing it with a model or another person.

### Community, Friend Link & Acknowledgments

- **Community Friend Link**: [![LINUX DO](https://img.shields.io/badge/LINUX%20DO-Community-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/) — Thanks to the [LINUX DO](https://linux.do/) community (`https://linux.do/`) for its technical discussions and open-source knowledge sharing.

Design ideas were also inspired by [`thedotmack/claude-mem`](https://github.com/thedotmack/claude-mem), [`alexknowshtml/claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff), and [`nanafy/memhole`](https://github.com/nanafy/memhole).

All public source code in this repository is released under the [MIT License](LICENSE). Issues, pull requests, and new harness adapters are welcome.
