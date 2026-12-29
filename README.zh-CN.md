<div align="center">

# handoff-mem

[English](README.md) | **简体中文**

[![License: MIT](https://img.shields.io/badge/license-MIT-2E8B7D?style=flat-square)](LICENSE)
[![CI](https://img.shields.io/github/actions/workflow/status/yclenove/handoff-mem/ci.yml?style=flat-square&label=CI)](https://github.com/yclenove/handoff-mem/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-527BB3?style=flat-square)](https://www.python.org/downloads/)
[![Multi-Harness MCP](https://img.shields.io/badge/MCP%202024--11--05-6%20Harnesses-D96B43?style=flat-square)](#六大-harness-零侵入适配与-6-个正交-mcp-工具)
[![LINUX DO](https://img.shields.io/badge/LINUX%20DO-%E5%BC%80%E6%BA%90%E7%A4%BE%E5%8C%BA-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/)

*本地优先、无需独立守护进程的 AI 编程 Agent 会话交接与状态机记忆引擎——跨 6 大 Harness 平衡准确度、心流、多模态网线流量（W5）与 Prompt Cache 热冷窗。*

<br />

<img src="assets/hero_sketch.jpg" alt="量筒水位仅 2.37% 却涌出漫天截图、胶片与音频波形的水彩手绘插图" width="760" />

</div>

---

## 心路历程：我为什么要造这个轮子？

<div align="center">
<img src="assets/scale_sketch.jpg" alt="黄铜天平左侧轻放网格视觉切片、右侧压满厚重原图与胶片卷的水彩手绘插图" width="680" />
</div>

在一次核对跨境代理网关月度账单时，一个数字让我停了下来：**2.5 TB**。

这并不是一家几十人公司的全员账单，而是**单个重度开发者**在不到一个月里，多窗口并发跑 AI 编程、Playwright 截图验收、看 3D 渲染图和视频切片跑出来的双向流量。

更让人意外的是回头看客户端里的 1M 上下文进度条：一口气贴进 16 张 `1440×900` 高清 PNG 截图（均重 `1.50 MB`），加上 `6,000` 文本 Token，按经典 `512×512` 视觉切块规则只占 **23,680 Token——1M 窗口的 2.37%**，离自动压缩线还差着一大截。抓出普通工具循环里的第 25 个 HTTP POST 拆开，才看清根因：

- 16 张 PNG（`24 MB`）编成 Base64 塞进 JSON，单次请求膨胀到 **`32 MB`**；
- 无状态 API 每跑一轮工具调用都把历史原图重传一遍，单分支 25 轮就是 **`800 MB`**（固定附件反复重传呈线性 `O(n)` 增长；若每轮继续追加新图且不清理，则呈二次 `O(n²)` 增长）；
- 5 个并行分支继承同一批原图，单批就是 **`4 GB`**；
- 在重度工作负载估算假设下（每天 20 批 × 30 天 = `600` 批，加 `4%` 等效完整重试），仅媒体上行就达到 **`~2.496 TB/月`**（十进制 `MB/GB/TB`），而上下文进度条依然停在 **`2.37%`**。

*(实际流量取决于客户端的文件句柄复用、本地预处理、历史裁剪与重试策略；另注：上文 `23,680` Token 为特定视觉切块模型观察值，而内置 `handoff-mem slim --simulate` 采用独立的 MiB/GiB 粗略估算公式，不保证复现单一厂商的精确计数。)*

两把尺子根本不在一个维度上：**上下文进度条量的是单次推理的 Token，代理网关算的是网线上反复搬运的字节。** 只调低 `detail: low` 省的是视觉 Token，不减少本地发出去的原始图片字节；Prompt Caching 命中时省的是云端 Prefill 算力费，退不回穿过网关的一个字节。

动手写代码前，我认真研究了开源社区里三条很有启发性的路线：[`claude-mem`](https://github.com/thedotmack/claude-mem)、[`claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff) 和 [`memhole`](https://github.com/nanafy/memhole)。前辈项目在渐进式披露、确定性事实交接和零 LLM 原文凭证上都给了我很大启发；但在每天跨 6 套 AI 编程工具切换的实际使用中，我还是希望补齐三块痛点：

1. **轻量运行形态**：我希望核心只靠 Python 标准库和本地 SQLite 就能跑起来，不需要单独维护常驻后台 HTTP 守护进程或重型外置向量库。
2. **防废方案复活**：早期试错被否决的路线往往讨论更长、关键词更密，单纯按相关度检索，新窗口容易把已经作废的旧方案重新捞出来当现行结论。
3. **把多模态字节（`W5`）与 Prompt Cache 热冷窗放进同一套判断**：热窗内机械换窗会白白打断前缀缓存；反过来，离开工位超过缓存窗口后还抱着旧截图硬撑，既没省到缓存费，又继续消耗网线字节和注意力。

于是我做了 `handoff-mem`：**纯 Python 3.9+ 标准库核心（零强制第三方运行依赖）、单个 SQLite 数据库（启用 WAL 模式 + FTS5）、零云端遥测、MIT 开源**，服务于我日常切换的 6 个 AI 编程 Harness。

---

## 核心架构与四维决策流

<div align="center">
<img src="assets/architecture_4d.svg" alt="handoff-mem 四维决策引擎、热温冷三层防失真记忆、6 大 Harness 与 6 工具 MCP 架构图" width="100%" />
</div>

### 四维决策流（严格区分 `Zone` / `Action` / `Phase`）

告别拍脑袋的“固定轮次换窗”，引擎联合评估 **准确度（`A`）× 心流保护（`F`）× 未来 5 步可避免载荷（`W5`）× Prompt Cache 热冷窗（`C`）**，输出独立的区色（`Zone`）、动作（`Action`）与生命周期阶段（`Phase`）：

```mermaid
flowchart TD
    S["会话评估 (status / session_status)"] --> Q1{"当前角色为 critic (独立盲审)?"}
    Q1 -- "已污染" --> CCONT["Zone=RED · Phase=HANDOFF_DUE · Action=HANDOFF"]
    Q1 -- "已封存" --> CSEAL["Zone=GREEN · Phase=CLOSE · Action=HANDOFF"]
    Q1 -- "干净审核" --> Q2{"确认版本/状态污染且无法隔离 (fresh_r)?"}
    Q2 -- "是且 Freeze 锁住" --> WAIT["Zone=RED · Phase=WAIT_SAFE · Action=KEEP (完成当前原子留检查点)"]
    Q2 -- "是且未锁" --> RED["Zone=RED · Phase=HANDOFF_DUE · Action=HANDOFF"]
    Q2 -- "否" --> Q3{"存在未解决的关键事实冲突?"}
    Q3 -- "是" --> BLOCK["Zone=BLOCKED · Phase=BLOCKED · Action=KEEP"]
    Q3 -- "否" --> Q4{"硬容量触顶 (U>=100% / 下步超限) 或硬红线 (text_r / payload_r / compact>=2)?"}
    Q4 -- "是且 Freeze 锁住" --> WAIT
    Q4 -- "是且未锁" --> RED
    Q4 -- "否" --> Q5{"缓存冷窗顺手换 (cache=cold 且 U>=u_y 且未锁)?"}
    Q5 -- "是" --> COLD["Zone=YELLOW · Phase=WATCH · Action=HANDOFF (COLD_CACHE_OPPORTUNISTIC)"]
    Q5 -- "否" --> Q6{"黄区软压力 (fresh_y / payload_y / text_y / compact==1)?"}
    Q6 -- "否且遥测不完整" --> UNK["Zone=UNKNOWN · Phase=WATCH · Action=KEEP (严禁有损 /compact)"]
    Q6 -- "否且健康" --> GREEN["Zone=GREEN · Phase=WORKING · Action=KEEP"]
    Q6 -- "是且 Freeze 锁住" --> YHOLD["Zone=YELLOW · Phase=WATCH · Action=KEEP"]
    Q6 -- "是且载荷/新鲜度黄区 (payload_y / fresh_y)" --> TRIM["Zone=YELLOW · Phase=WATCH · Action=TRIM"]
    Q6 -- "是且缓存热窗 (<TTL)" --> YHOLD
    Q6 -- "是且通过 8 项 Compact 门禁" --> CMP["Zone=YELLOW · Phase=WATCH · Action=COMPACT (最多 1 次且需可观测)"]
    Q6 -- "是且未通过门禁" --> YHOLD
```

> **缓存估算口径说明**：缓存冷热状态由客户端空闲时长与角色配置阈值（内置 `0 / 300 / 360` 秒，可按需覆盖）在本地估算，用于辅助给出换窗时机建议，并不代表供应商侧一定命中缓存，也不保证固定折扣或绝对零成本换窗。

### 真实终端执行效果

<div align="center">
<img src="assets/cli_demo.svg" alt="macOS 终端演示真实 handoff-mem status 返回 YELLOW COLD_CACHE_OPPORTUNISTIC_HANDOFF，以及执行带完整必填参数的 handoff-mem handoff 通过 G1-G5 门禁" width="100%" />
</div>

---

## 相关开源项目与设计取舍

以下几个开源项目在各自聚焦的方向上给了 `handoff-mem` 很大启发：

- **[`thedotmack/claude-mem`](https://github.com/thedotmack/claude-mem)**：在渐进式披露检索（先廉价目录索引、再按需展开详情）与 Hook 字符预算治理上沉淀了大量一线实践。
- **[`alexknowshtml/claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff)**：展示了用结构化交接简报加确定性事实抽取替代盲目有损压缩的清晰工作流。
- **[`nanafy/memhole`](https://github.com/nanafy/memhole)**：证明了零 LLM 改写的逐字会话检索与原文凭证在减少记忆幻觉上的价值。

### `handoff-mem` 的差异化取舍

| 关注维度 | `handoff-mem` 的设计取舍 |
|---|---|
| **运行形态** | 纯 Python 3.9+ 标准库核心（`dependencies = []`，要求 Python 内置 SQLite 支持 FTS5）；可选 `Pillow` 支持 `slim`；无需单独运行后台守护进程 |
| **冷库状态机** | `ledger_items` 使用 `active` / `superseded` / `retracted` / `expired` 四态与单后继唯一索引（`ux_ledger_one_successor`）；旧记录留在 `ledger_fts` 供 `--include-history` 审计，默认查询硬过滤 `status = 'active'` 并叠加 `0.5^(age_days / H)` 指数半衰期衰减 |
| **原文凭证** | `receipts.py` 零 LLM 实时扫描本地 Antigravity / Claude Code / Codex CLI 及通用 JSONL 日志，输出 `@receipt:<harness>:<session>:L<line>` 坐标 |
| **四维策略引擎** | 按 6 类角色 Profile 联合评估准确度（`A`）、心流（`F`）、可避免载荷（`W5`）与空闲热冷窗（`0 / 300 / 360` 秒） |
| **多模态瘦身（`slim`）** | 内置零素材 `--simulate` 四模态估算器，以及将多张本地截图缩放拼为单张视觉可辨的有损 WebP Q80 / JPEG 接触表（默认只印匿名编号 `#01` 防泄露原文件名） |
| **MCP 契约** | 遵循 MCP `2024-11-05`（二进制 stdio 同时支持 NDJSON 与 `Content-Length` 分帧），收敛为 6 个正交工具 |

---

## 30 秒极速上手

核心治理引擎、SQLite WAL + FTS5 状态机冷库、G1–G5 门禁交接与 stdio MCP 服务端**不声明强制第三方 Python 运行依赖**（要求 Python 3.9+ 且 SQLite 启用 FTS5）；如需本地拼接触表，附加可选依赖 `[media]`（`Pillow`）即可。

### 1. 从 GitHub 源码安装（首发直接跑通）

> PyPI 发行版计划后续发布，当前推荐直接从 GitHub 安装：

**Bash（macOS / Linux / Git Bash）：**

```bash
git clone https://github.com/yclenove/handoff-mem.git && cd handoff-mem
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[media]"

# 或一行直装：
# pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"
```

**Windows PowerShell：**

```powershell
git clone https://github.com/yclenove/handoff-mem.git; Set-Location handoff-mem
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[media]"

# 或一行直装：
# pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"
```

### 2. 跑通完整本地闭环（每条命令均可直接执行且返回退出码 `0`）

```bash
# 1. 初始化本地状态目录（.handoff-mem/：config.json、hot/、memory.sqlite3）
handoff-mem init

# 2. 零侵入生成或安装 Harness 配置（不擅自修改用户现有全局配置文件）
handoff-mem install --target claude-code
# 支持：all | antigravity | claude-code | codex | cursor | cline | opencode

# 3. 零素材跑四模态网线模拟器（估算 16 图 × 25 轮 × 5 分支的流量放大）
handoff-mem slim --simulate --sim-images 16 --image-mib 1.5 --steps 25 --branches 5 \
  --retries 0.04 --context-limit 1000000

#    准备好本地截图后，把多张图缩放拼为单张带匿名编号（#01..）的有损 WebP Q80 接触表：
# handoff-mem slim shot1.png shot2.png shot3.png shot4.png --cols 2 --quality 80 -o sheet.webp

# 4. 评估四维水位（可复现的编码冷窗示例；扫描本机真实日志可加 --auto-scan --harness claude-code）
handoff-mem status --role coding --harness claude-code \
  --context-pct 62 --turns 34 --idle-sec 420 --b10-mib 36 --w5-mib 18

# 5. 向 ledger_items 写入一条正式决策（加 --supersedes <旧ID> 即可在单事务内原子替代）
handoff-mem record --kind decision --topic session.store \
  --title "使用本地 SQLite WAL + FTS5，不设独立守护进程" \
  --body "冷记忆统一存放在 .handoff-mem/memory.sqlite3，按单后继替代链演进。"

# 6. 过 G1–G5 五项完整性门禁、发布 ≤150 行热交接单并输出 Single-Line Pointer Seed
handoff-mem handoff --scope default --task-id refactor-1 --role coding --harness claude-code \
  --goal "将会话状态存储迁移到 SQLite WAL" \
  --fact "本地 main 分支 pytest 全绿通过" \
  --decision "使用本地 SQLite WAL + FTS5，不设独立守护进程" \
  --locator "src/session/store.py" \
  --next-step "补齐替代链单测并校验 FTS5 完整性" \
  --persist-decisions --clipboard-text
# 可选：在 Antigravity 环境下加 --spawn，检测到本机回环 Language Server 时尝试拉起新窗，
# 未检测到环境时自动安全跳过并输出 Single-Line Pointer Seed。

# 7. 检查 Python / SQLite FTS5、可选 Pillow、已有冷库完整性与已知客户端默认目录
handoff-mem doctor
```

> **提示**：建议将 `.handoff-mem/` 加入项目的 `.gitignore`，避免本地交接快照、工作区路径与 SQLite WAL 文件（`memory.sqlite3`、`-wal`、`-shm`）被误提交到远程仓库。

### 全量 11 个 CLI 子命令速查

| 子命令 | 核心作用 |
|---|---|
| `handoff-mem init` | 初始化 `.handoff-mem/` 目录、`config.json`、`hot/` 目录与 SQLite WAL + FTS5 冷库 `memory.sqlite3` |
| `handoff-mem status` | 联合评估四维策略（`A × F × W5 × Cache TTL`），输出 `Zone` / `Action` / `Phase` 与单行状态栏 |
| `handoff-mem handoff` | 对渲染后的 ≤150 行交接单执行 G1–G5 门禁，发布不可变快照、写 ColdDB 与 `CURRENT.md`，并输出 Pointer Seed（可选 `--spawn`） |
| `handoff-mem record` | 向 `ledger_items` 写入 `decision`、`dead_end`、`preference`、`fact` 或 `handoff`（支持 `--supersedes <ID>` 原子替代） |
| `handoff-mem search` | L1 检索 `ledger_items`（默认硬过滤 `status = 'active'` + `0.5^(age/H)` 衰减；加 `--include-history` 可追溯历史） |
| `handoff-mem detail` | 按 ID 展开 L2 详情（`body`、`receipt_refs`、`metadata`、`supersedes_id`/`superseded_by`，加 `--lineage` 查完整替代链） |
| `handoff-mem receipt` | 零 LLM 实时检索本地 JSONL 会话日志并返回 `@receipt:<harness>:<session>:L<line>`；`--zoom` 接收 `<file_path>:<line_number>` |
| `handoff-mem slim` | 运行 `--simulate` 四模态估算器，或将多张本地图片缩放拼成单张有损 WebP Q80 / JPEG 接触表（默认匿名编号 `#01`） |
| `handoff-mem install` | 零侵入配置助手：为 Antigravity / Cursor 安装 Skill/规则文件，为其余 Harness 打印可直接复制的配置片段 |
| `handoff-mem mcp` | 启动 MCP `2024-11-05` stdio 服务暴露 6 个正交工具（亦可通过 `handoff-mem-mcp` 启动） |
| `handoff-mem doctor` | 检查 Python、SQLite FTS5、可选 Pillow、已有冷库完整性及部分已知客户端默认目录 |

---

## 六大 Harness 零侵入适配与 6 个正交 MCP 工具

### 6 大 Harness 零侵入适配矩阵

`handoff-mem install --target <harness>` 严禁往用户代码子目录自动写入 `CLAUDE.md`，也不会擅自改写用户现有全局配置文件：

| Harness | 命令 | `install` 实际行为与配置要点 |
|---|---|---|
| **Antigravity** | `handoff-mem install --target antigravity` | 安装 `SKILL.md` 到 `~/.agents/skills/handoff-mem/SKILL.md` 并打印 `mcp_config.json` 片段；支持扫描 `transcript_full.jsonl` 与可选回环 `--spawn` |
| **Claude Code** | `handoff-mem install --target claude-code` | 打印配置片段（不改动现有全局文件，推荐按下方两步拆分配置）；`SessionStart` 检索输出默认限制为 `--max-chars 9000` |
| **Codex CLI** | `handoff-mem install --target codex` | 打印 `config.toml` 片段，注册 `[mcp_servers.handoff_mem]` 并提供可配置的 `model_auto_compact_token_limit = 272000` |
| **Cursor** | `handoff-mem install --target cursor` | 在当前工作区写入 `.cursor/rules/handoff-mem.mdc`（已存在默认跳过，加 `--force` 覆盖） |
| **Cline** | `handoff-mem install --target cline` | 打印 `.clinerules/handoff-mem.md` 规则片段，便于复制到 Cline 自定义指令 |
| **OpenCode** | `handoff-mem install --target opencode` | 打印 `opencode.json` MCP 配置片段，直接挂载 stdio MCP |

#### Claude Code 推荐两步拆分配置

将 MCP 服务注册与 Hooks 配置分开放置，避免混写到同一配置文件：

1. **注册 stdio MCP 服务**（通过 Claude Code CLI 或项目级 `.mcp.json`）：
   ```bash
   claude mcp add handoff-mem -- handoff-mem-mcp
   ```
   *(若装在虚拟环境中且图形客户端找不到 `handoff-mem-mcp`，请填入可执行文件绝对路径：macOS/Linux 用 `command -v handoff-mem-mcp`，Windows PowerShell 用 `(Get-Command handoff-mem-mcp).Source`。)*
2. **仅将 `PreCompact` / `Stop` / `SessionStart` Hooks** 合并进 `~/.claude/settings.json`（使用 `handoff-mem install --target claude-code` 打印的 Hooks 片段）。

### 6 个正交 MCP 工具（协议 `2024-11-05`）

`handoff-mem-mcp`（或 `handoff-mem mcp`）遵循 **MCP `2024-11-05`**，在二进制 stdio 上同时兼容逐行 NDJSON 与 `Content-Length` 分帧，严格收敛为 **6 个正交工具**：

| MCP 工具名 | 所属层级 | 入参与真实返回契约 |
|---|---|---|
| `session_status` | 四维哨兵 | 接收遥测参数（`role`、`harness`、`context_pct`、`effective_turns`、`w5_mib`、`idle_sec` 等）→ 返回 `zone`、`action`、`phase`、`cache_state`、`cache_remaining_sec`、`media_equiv`、`effective_context_pct`、`reasons`、`compact_guard`、`status_line` |
| `memory_search` | L1 索引 | 查询 `ledger_items`（`query`、`scope`、`kinds`、`topic_key`、`include_history=false`、`limit=10`）；默认硬过滤 `status = 'active'` 且未过期、无后继 |
| `memory_detail` | L2 展开 | 按 `id` / `ids[]` 展开完整 `body`、`receipt_refs`、`metadata`、`supersedes_id`/`superseded_by` 及可选 `include_lineage=true` 替代链 |
| `memory_record` | 状态写入 | 写入 `decision`、`dead_end`、`preference`、`fact` 或 `handoff`；传入 `supersedes_id` 在单事务内原子替代旧有效记录 |
| `receipt_search` | 原文凭证 | 零 LLM 实时扫描本地 JSONL `paths[]`，返回按预算裁剪的 `@receipt:<harness>:<session>:L<line>` 引文 |
| `handoff_create` | 门禁交接 | 校验 G1–G5 门禁，发布不可变快照、写入 `handoff_records`/`handoff_heads` 与 `CURRENT.md`，并返回 10 秒偏好确认卡与 Single-Line Pointer Seed |

---

## 6 类角色 Profile 矩阵

以下阈值为 `src/handoff_mem/policy.py` 内置默认值，通过多信号规则联合评估（除硬容量与独立性红线外，单项超标不单独强制换窗）：

| 角色 Profile | 优先级 | 轮次 `N`（黄/红） | 上下文 `U`（黄/红） | 未来 5 步 `W5`（黄/红） | 状态 TTL | 内置缓存 TTL | `/compact` 策略 | 专属护栏 |
|---|---|---:|---:|---:|---:|---:|---|---|
| `orchestrator`（总控） | `A > F > C` | 24 / 50 | 45% / 68% | 4 / 16 MiB | 8 小时 | 360 秒（保护热窗） | 8 门禁受控（最多 1 次） | 保拍板与职责归属，外置原始执行日志 |
| `coding`（重代码） | `F > A > C` | 32 / 75 | 58% / 78% | 8 / 32 MiB | 4 小时 | 300 秒（保护热窗） | 8 门禁受控（最多 1 次） | 保护重构 Freeze Zone；配置 `code_search_disable_rerank=True` |
| `visual`（视觉/多模态） | `C > A > F` | 6 / 18 | 32% / 58% | 8 / 32 MiB | 2 小时 | 300 秒（保护热窗） | **严格禁止** | 以 `W5` 与 `Me` 为主控指标，配合 `slim` 接触表 |
| `writing`（文学/课程） | `F > A > C` | 45 / 100 | 62% / 82% | 2 / 8 MiB | 24 小时 | 300 秒（保护热窗） | **严格禁止** | 保留逐字批准/否决的风格原文锚点 |
| `ops`（线上运维） | `A > F > C` | 10 / 25 | 35% / 55% | 4 / 16 MiB | **60 秒** | 300 秒（`protect_warm_cache=False`） | **严格禁止** | 60 秒动态状态 TTL；`UNKNOWN` 操作严禁自动重试 |
| `critic`（独立盲审） | `A > C > F` | 1 / 2 | 35% / 60% | 4 / 16 MiB | 30 分钟 | **0 秒（禁用）** | **严格禁止** | 0 历史隔离（`isolate_context=True`），审结即退役 |

---

## 深度原理解读与治理标准

<div align="center">
<img src="assets/workbench_sketch.jpg" alt="钢笔水彩工作台俯视图：胶片与剪刀、四宫格缩略图、牛皮纸笔记本与黄铜钥匙" width="680" />
</div>

完整的技术复算长文与团队治理标准均已直接收录在本仓库内：

- **仓库内完整技术长文**：[`docs/why-1m-context-burns-2-5tb-bandwidth.md`](docs/why-1m-context-burns-2-5tb-bandwidth.md) — 2026 年底四大模态（文字/图片/视频/音频）Token 与字节公式、主流 Harness 默认设定、单人 2.5 TB 四重乘法复算与 $O(n^2)$ 推导、Prompt Cache 热冷窗法则，以及 6 条一个下午可落地的止血方案。
- **在线手绘互动阅读版**：[打开插画互动版长文](https://study.pekingsurfskate.cn/articles/bandwidth-2-5tb/)（含手绘水彩插画与四模态交互计算器）。
- **团队级会话交接与记忆治理标准 v1.1**：[`docs/handoff-governance-v1.1.md`](docs/handoff-governance-v1.1.md) — 完整四维判定流、六类角色 Freeze Zone、8+2 项 `/compact` 门禁、`ledger_items` / `ledger_fts` / `handoff_heads` 状态机细节、G1–G5 门禁、CLI ↔ MCP 参数对照表、七项验收场景与可直接贴进 `AGENTS.md` 的治理条款。

---

## 隐私边界与社区致谢

### 隐私与网络边界说明

- **本地优先存储**：核心记忆库（`.handoff-mem/memory.sqlite3`，WAL 写入期间伴生 `-wal`/`-shm` 临时文件）与交接快照均默认保存在本地工作区，核心功能不依赖任何远程记忆服务。
- **零云端遥测**：项目不主动采集或上传使用统计、分析事件与崩溃报告。
- **显式网络边界**：仅在 Antigravity 环境下显式使用 `--spawn`（且配置了本机回环 Language Server 环境变量）时，才会向本机回环地址发起建窗请求；通过 MCP 工具返回给宿主客户端的数据，其后续网络传输遵循宿主客户端自身的隐私与网络策略。
- **无需独立守护进程**：stdio MCP 进程由宿主客户端按需拉起与托管。
- **凭据安全提醒**：工具内置最佳努力凭据模式扫描用于辅助拦截，但请**切勿将密码、API Key 或私密 Token 写入交接单或冷记忆**，分享给模型或他人前请人工复核内容。

### 友情链接与社区致谢

- **友情链接**：[![LINUX DO](https://img.shields.io/badge/LINUX%20DO-%E5%BC%80%E6%BA%90%E7%A4%BE%E5%8C%BA-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/) — 感谢 [LINUX DO](https://linux.do/) 社区（`https://linux.do/`）的技术分享与开源交流氛围。

本项目的设计也受到 [`thedotmack/claude-mem`](https://github.com/thedotmack/claude-mem)、[`alexknowshtml/claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff) 和 [`nanafy/memhole`](https://github.com/nanafy/memhole) 等开源项目的启发。

本仓库全部公开源码基于 [MIT License](LICENSE) 发布，欢迎提交 Issue、PR 与新的 Harness 适配器。
