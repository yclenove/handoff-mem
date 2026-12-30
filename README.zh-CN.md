<div align="center">

# handoff-mem

[English](README.md) | **简体中文**

[![License: MIT](https://img.shields.io/badge/license-MIT-2E8B7D?style=flat-square)](LICENSE)
[![CI](https://img.shields.io/github/actions/workflow/status/yclenove/handoff-mem/ci.yml?style=flat-square&label=CI)](https://github.com/yclenove/handoff-mem/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-527BB3?style=flat-square)](https://www.python.org/downloads/)
[![7 Harnesses](https://img.shields.io/badge/7%20Harnesses-MCP%20%2B%20Hooks%20%2B%20DSH-D96B43?style=flat-square)](#30-秒装好)
[![LINUX DO](https://img.shields.io/badge/LINUX%20DO-%E5%BC%80%E6%BA%90%E7%A4%BE%E5%8C%BA-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/)

16 张截图只占 1M 上下文的 2.37%，却在一个月里烧掉了我 2.5 TB 代理流量。`handoff-mem` 不装后台服务、只用纯 Python 标准库和 1 个 SQLite 文件，让 7 款 AI 编程工具诚实控水位、废方案不诈尸、省 96%+ 图片流量、1 行结构化换窗。

<img src="assets/chat_handoff_demo.zh.svg" alt="暗色双窗口真实聊天切片：左窗自然语言调用 session_status 与 handoff_create 输出 1 行接棒口令，右窗粘贴后自动读快照、查冷库并续跑单测" width="100%" />

[30 秒装好](#30-秒装好) · [为什么选它](#为什么选它) · [4 个核心能力](#4-个核心能力) · [为什么造它](#为什么造它) · [文档与隐私](#深入文档隐私与社区)

</div>

---

## 30 秒装好

核心零第三方依赖（Python 3.9+ 且 SQLite 支持 FTS5），装可选 `[media]`（`Pillow`）解锁本地拼图。

### 方式 A · 让 AI 自己装

把下面 4 行发给 **Claude Code / Antigravity / Cursor / Codex**，它会走 `--yes` 非阻塞链路装完并汇报：

```text
请帮我把 https://github.com/yclenove/handoff-mem 安装到本机和当前项目：
1. 在独立虚拟环境中安装 handoff-mem[media]（或运行仓库的 install.sh --yes / install.ps1 -Yes）；
2. 在当前项目运行 handoff-mem setup --yes（初始化 .handoff-mem/、写 .gitignore、安全合并已装工具的 MCP/Hooks/Skill，并跑 doctor --test-hook）；
3. 告诉我哪些工具已接通、是否需要重启客户端。
```

### 方式 B · 1 行脚本装

```bash
# macOS / Linux（自动建独立 venv ~/.handoff-mem/venv 并启动交互向导；无人值守加 -s -- --yes）
curl -fsSL https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.sh | bash
```

```powershell
# Windows PowerShell 5.1+（自动建 %LOCALAPPDATA%\handoff-mem\venv；无人值守先设 $env:HANDOFF_MEM_YES='1'）
irm https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.ps1 | iex
```

脚本自动探测本机客户端、写前展示清单并保留 `.bak.<时间戳>` 备份，不动你原有的 MCP、Hooks、Codex `notify`/plugins，也不写 `CLAUDE.md`。常用开关：

```bash
handoff-mem setup                              # 换新项目复跑交互向导
handoff-mem install --target auto --no-hooks   # 只装 Skill + MCP，不挂后台提醒 Hook
handoff-mem install --target auto --uninstall  # 仅摘除 handoff-mem 条目，保留原有配置
```

### 方式 C · DeepSeek Harness (DSH) 官方插件

用 DeepSeek Harness（DSH）直接装官方配套插件 **[`dsh-plugin-handoff-mem`](https://github.com/yclenove/dsh-plugin-handoff-mem)**（零依赖 Cordis v4 原生接入 6 工具与系统提示哨兵）：

```bash
dsh plugin --profile web add "github:yclenove/dsh-plugin-handoff-mem#main"
# npm 发布后亦可用：dsh plugin --profile web add dsh-plugin-handoff-mem
```

> **3 秒验收**：重启客户端后发一句「用 handoff-mem 查一下当前会话状态并搜冷库」，看到 AI 调用 `session_status` 与 `memory_search` 即接通。

<details>
<summary><strong>手动 pip 安装与 6 大客户端配置参考（Antigravity / Claude Code / Codex / Cursor / Cline / OpenCode）</strong></summary>

```bash
# macOS / Linux：GitHub 直装或源码 editable 装
pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"
# PowerShell 同上；随后在项目根目录运行 handoff-mem setup
```

`handoff-mem install --target <工具名> --print-only` 可打印带当前 `.venv` 绝对路径的完整片段；手填时请把 `"handoff-mem-mcp"` 换成 `command -v handoff-mem-mcp`（PowerShell：`(Get-Command handoff-mem-mcp).Source`）。

| 客户端 | 自动安全合并路径 | 关键说明 |
|---|---|---|
| **Antigravity** | `~/.agents/skills/handoff-mem/SKILL.md`、`~/.gemini/config/mcp_config.json`、`~/.gemini/config/hooks.json` | `SessionStart` + `PreInvocation`（`timeout: 10`） |
| **Claude Code** | `~/.claude/skills/handoff-mem/SKILL.md`、`~/.claude/settings.json`（仅 Hooks）、`.mcp.json` | `PreCompact` + `Stop` + `SessionStart`；绝不往 `settings.json` 写 `mcpServers` |
| **Codex CLI** | `~/.agents/skills/handoff-mem/SKILL.md`、`~/.codex/config.toml`、`~/.codex/hooks.json` | 围栏写 `[mcp_servers.handoff_mem]`，不动 `notify`/plugins；`SessionStart` + `Stop` |
| **Cursor** | `.cursor/rules/handoff-mem.mdc`、`.cursor/mcp.json`、`.cursor/hooks.json` | 官方 `version: 1` `hooks.stop` |
| **Cline** | `.clinerules/handoff-mem.md`（在 `cline_mcp_settings.json` 填 `handoff-mem-mcp`） | 规则驱动 6 工具 |
| **OpenCode** | `opencode.json`（`mcp.handoff-mem`，`type: "local"`） | 本地 stdio 直连 |

最小 MCP 片段（Antigravity / Claude Code `.mcp.json` / Cursor / Cline）与 Antigravity `hooks.json`：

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

Codex `~/.codex/config.toml` 与 OpenCode `opencode.json`：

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

## 为什么选它

| 维度 | 常见单客户端记忆 / 压缩插件 | `handoff-mem v0.3.1` |
|---|---|---|
| **运行形态** | 常需后台守护进程、独立服务或向量库 | **纯 Python 3.9+ 标准库 + 单文件 SQLite（WAL + FTS5），零守护进程** |
| **废方案防复活** | 旧方案讨论最长、词频高，相似度检索容易捞回 | **四态状态机（`active / superseded / retracted / expired`）+ `[DEAD_END]`，默认只搜现行决策** |
| **窗口与提醒** | 盲猜 1M 上限、靠固定秒数估缓存、红区每轮复读 | **真实 `Harness × Model` 窗口（Neon `512K`）、首压温和告知 vs 二压红灯、地道中文提醒、SQLite 跃迁去重** |
| **防开新窗变笨** | 新窗忘目录、丢纠偏默契、满屏公文或跨部门串台 | **`handoff-v2` 自然语言交接 + 自动 `Artifact Trail` + `target_session` 绑定 + 多部门 Scope-First 零串台** |
| **多图流量** | 只盯视觉 Token 进度条，不管 Base64 原图重传 | **`slim` 本地拼编号 WebP 接触表，实测省 `96.9%` 流量** |
| **客户端覆盖** | 多绑定单个客户端 | **7 款工具共用一套冷库：Antigravity / Claude Code / Codex / Cursor / Cline / OpenCode + DSH 插件** |

---

## 4 个核心能力

### 1. 正常聊天、1 行接棒，1 条命令调灵敏度

平时不用记 CLI 参数，直接跟 AI 说人话；后台哨兵按 SQLite 状态跃迁去重（持续红区跑 100 轮也只提醒一次，自动跳过子代理与死循环）：

| 你说的话 | AI 自动调什么 | 结果 |
|---|---|---|
| “当前窗口还剩多少余量，该换窗了吗？” | `session_status` | 按真实有效窗口、缓存、压缩与漂移给出 `KEEP / TRIM / RESTORE / COMPACT / HANDOFF` |
| “拍板用 SQLite WAL，把旧的 JSON 方案替掉” | `memory_record`（`supersedes_id`） | 写新决策并单事务把旧记录标为 `superseded`，退出默认检索 |
| “后台 HTTP 守护进程走不通，记成禁区” | `memory_record`（`dead_end`） | 写 `[DEAD_END / 禁区]` 警示，同步喂给本地防漂移检查 |
| “上周那个迁移报错原话是什么？” | `receipt_search` | 零 LLM 扫描本地 JSONL，返回精确行号 `@receipt:...` |
| “开个新窗口继续干，出交接单” | `handoff_create` | 过 G1–G5 与硬约束对账，落盘自然语言 `handoff-v2`（≤150 行、含活跃目录轨迹与可选浏览器现场），输出解绑版 1 行口令与 `spawn_command` |

新开空白窗口，粘贴这一行回车即可接棒（Step 0 自动绑定 `target_session` 角色与部门作用域、不重复全文重读宿主已加载的全局规则，接班确认后自然退出交接流程正常协作）：

```text
[handoff-mem] Resume task=refactor-1 role=coding handoff_id=ho-refactor-1-1-79c1c0：请先读取结构化交接单 .handoff-mem/hot/default/refactor-1/snapshots/ho-refactor-1-1-79c1c0.md（sha256:791afec56713）并核实实时现场，宿主已自动加载的全局规则（如 GEMINI.md/CLAUDE.md/AGENTS.md）无需重复全文重读，详细制度按需再查；切勿重走已否决路线。先完成本次接班确认并推进起步动作：补齐替代链单测；就绪后即结束交接流程，随后按用户当前要求自然协作。
```

在 **Antigravity** 中可直接跑 `handoff-mem spawn --snapshot <快照路径> --title "Refactor v2" --pin auto --retire mark`（或 `archive` / `unpin-only` / `none`）：自动将新窗 ID 绑定进 SQLite `handoff_sessions` 继承角色与作用域、只继承原已置顶窗口的置顶状态、先经回环 `GetConversation` 确认新窗成功再退位旧窗，**永不删旧窗**。手工粘贴换窗可执行 `handoff-mem bind --handoff-id <id> --session <id>`。

所有阈值、提醒语种与隔离用 Config v2 命令掌控（4 档预设统一 5% 迟滞恢复）：

```bash
handoff-mem config preset balanced                                  # strict 60/75/90 · balanced 70/85/95 · relaxed 80/90/97 · silent
handoff-mem config set notifications.locale auto                    # auto | zh | en（中文对话自动说地道平实中国话）
handoff-mem config set compaction.first_compact_advisory true       # 首压逼近 85% 温和告知；二压 / ops / critic / 95% 正式亮红灯
handoff-mem config show --explain                                   # 逐行显示每个阈值、窗口、角色来自哪一层
# 非 Antigravity 终端（Claude Code / Codex / Cursor 或普通终端）需显式传 --session <id> 或设 HANDOFF_MEM_SESSION_ID=<id>
handoff-mem config snooze 2h                                        # 单会话暂停提醒（也支持 30m / 1d / 10t，或 config mute on|off）
handoff-mem config set role orchestrator --session current
handoff-mem config set scope studio-a --session current             # 多工作室共享工作区隔离，防串台
```

### 2. 贴图前跑一行 `slim`，省 96.9% 流量

<div align="center">

<img src="assets/slim_real_sheet.webp" alt="handoff-mem slim 实测产物：4 张 1440×810 PNG 拼成的 1280×734 WebP Q80 接触表，带匿名 #01–#04 角标" width="860" />

*实测产物：4 张 1440×810 PNG（共 2.32 MiB）经 `handoff-mem slim --cols 2 --max-width 1280 --quality 80` 拼成单张带 `#01`–`#04` 匿名角标的 WebP（1280×734），仅 74.0 KiB（体积降至 3.12%，降幅 96.9%，25 轮工具循环省 74.91 MiB）。*

</div>

```bash
handoff-mem slim shot*.png --cols 2 --max-width 1280 --quality 80 -o sheet.webp
handoff-mem slim --simulate --sim-images 16 --image-mib 1.5 --steps 25 --branches 5 --retries 0.04 --context-limit 1000000
```

角标默认匿名 `#01`–`#04` 不泄露本地文件名（`--show-filenames` 可开启），拖进聊天直接说「核对 `#04` 里的终端输出，看看 `#01` 留白够不够」。

### 3. 废方案不诈尸 + `@receipt` 原文溯源 + 动作级 `RESTORE`

<div align="center">
<img src="assets/state_machine_strip.zh.svg" alt="四节点状态流：#1 superseded 退出默认搜索，演进至 #3 active 并溯源 @receipt 原文行号，旁路独立保留 #2 [DEAD_END] 警示" width="100%" />
</div>

```bash
handoff-mem record --kind decision --topic session.store --title "先用 JSON 文件存状态" --body "初版临时方案。"             # -> #1
handoff-mem record --kind dead_end --topic session.store --title "常驻 HTTP 守护进程" --body '拒绝 `http-mem-daemon`。'      # -> #2
handoff-mem record --kind decision --topic session.store --supersedes 1 --title "改用本地 SQLite WAL + FTS5" --body "零守护进程。" # -> #3
handoff-mem detail 3 --lineage
handoff-mem receipt "migration" --path ~/.claude/projects
```

本地零 LLM 动作级漂移检查只盯**实际写文件与执行的 Shell 命令**（不扫聊天正文，也不看只读查代码）：如果写入或命令命中冷库 `dead_end` 标识，或近 8 步反复改同一文件/重复失败命令，中度漂移会先推一张 5 行 `RESTORE` 锚点卡原地拉回，没必要急着切窗；重度漂移再建议换窗。

### 4. 真实终端输出与完整参考

<div align="center">
<img src="assets/cli_demo.svg" alt="handoff-mem v0.3.1 真实终端输出：status（Neon 512K 窗口 71.3% YELLOW 与诚实 Cache HIT/UNKNOWN）、config show 与 G1-G5 交接及 spawn 命令" width="100%" />
</div>

```bash
# 复现上图 Neon 512K 窗口真实评估（365.2K / 512K -> 71.3% YELLOW，Cache HIT/UNKNOWN）
handoff-mem status --role coding --harness antigravity --model gemini-4-neon \
  --context-tokens 365200 --turns 19 --last-input-tokens 5200 --last-cache-read-tokens 360000 --idle-sec 42
# 全量压缩核对拍板与禁区后，清零 unverified_compacts（亦可指定 --scan-path 或 --compact-id）
handoff-mem status --auto-scan --verify-compact
```

<details>
<summary><strong>展开查看全量 16 个 CLI 子命令与 6 个正交 MCP 工具（协议 2024-11-05）</strong></summary>

| CLI 子命令 | 作用 |
|---|---|
| `setup` | 交互式安装向导（探测客户端、勾选 Hook、初始化并跑 `doctor --test-hook`）；`--yes` 非交互 |
| `init` | 初始化 `.handoff-mem/`、Config v2 `config.json`、`hot/` 与 SQLite WAL + FTS5 `memory.sqlite3` |
| `status` | 统一 v0.3.1 评估（有效窗口 / 首压温和 vs 二压红灯 / 诚实 Cache / 7 类压缩 / 漂移 / `--auto-scan` / `--verify-compact`） |
| `config` | Config v2 管理：`show`（`--explain`/`--check`）、`preset`、`set`、`unset`、`snooze`、`mute` |
| `handoff` | 过 G1–G5 与硬约束对账，落盘自然语言 `handoff-v2`（≤150 行、`--scan-path` 自动提目录轨迹、可选 4 行浏览器现场），输出解绑口令与 `spawn_command` |
| `spawn` | Antigravity 回环一键接棒（`--pin auto\|always\|never`、`--retire mark\|archive\|unpin-only\|none`），自动绑定 `target_session` |
| `bind` | 手工粘贴换窗后绑定 `target_session` 与 `handoff_id` / `--snapshot`，自动继承角色与部门作用域 |
| `record` | 写入 `decision / dead_end / preference / fact / handoff`（支持 `--supersedes <ID>`） |
| `search` | L1 现行活跃检索（半衰期衰减，`--include-history` 查历史） |
| `detail` | 按 ID 展开 L2 完整内容与 `--lineage` 替代链 |
| `receipt` | 零 LLM 实时扫描本地 JSONL 返回 `@receipt:<harness>:<session>:L<line>`；`--zoom <path>:<line>` |
| `slim` | 本地拼 `#01` 编号 WebP Q80 / JPEG 接触表，或运行 `--simulate` 四模态流量估算 |
| `hook` | 跨 Harness fail-open 事件驱动哨兵与 `SessionStart` 冷记忆唤醒 |
| `install` | 自动安全合并配置（`.bak` 备份 + 原子写）；支持 `--dry-run / --print-only / --no-hooks / --uninstall` |
| `mcp` | 启动 MCP `2024-11-05` 二进制 stdio 服务（同 `handoff-mem-mcp`） |
| `doctor` | 巡检 Python、FTS5、Pillow、冷库完整性、4 端挂载与 `--test-hook` 自测 |

| MCP 工具（6 个） | 作用与核心返回 |
|---|---|
| `session_status` | 返回 `zone`、`action`（含 `RESTORE`）、`window_source`、`remaining_tokens`、`cache_evidence`、`compaction`、`drift`、`notification_state`、`status_line` |
| `memory_search` | L1 检索 `ledger_items`（默认硬过滤 `status='active'`、未过期、无后继） |
| `memory_detail` | 按 `id` / `ids[]` 展开 `body`、`receipt_refs`、`metadata` 与可选 `include_lineage=true` |
| `memory_record` | 写入 5 类记录；传 `supersedes_id` 单事务原子替代旧条目 |
| `receipt_search` | 零 LLM 扫描本地 JSONL `paths[]`，返回预算裁剪的 `@receipt:...` 引文 |
| `handoff_create` | 校验 G1–G5 落盘快照、写 ColdDB 与 `CURRENT.md`，返回偏好确认卡、Pointer Seed 与 `spawn_command` |

</details>

<details>
<summary><strong>展开查看 v0.3.1 治理引擎、架构图、Mermaid 决策流与 7 类角色 Profile</strong></summary>

- **诚实有效窗口与首压温和策略**：独立跟踪宿主窗口 `C`、自动压缩线 `A` 与用户预算 `B`（`W = min_known(C, A, B)`），来源按 `manual > runtime > host_config > preset > unknown` 标注；`balanced`/`relaxed` 下普通非高危会话首次逼近 85%（`Compact 0`）仅发一次温和告知（`FIRST_COMPACT_ADVISORY`），二压逼近 85%、`ops`/`critic` 高危角色、实测重图、重度漂移、下步溢出或跨过 95% 时正式亮红灯。
- **Scope-First 零串台与 `handoff-v2` 抗笨快照**：`handoff_sessions` 通过 `spawn` / `bind` / Step-0 自动识别持久化绑定新窗 `target_session` 的角色与部门；多部门共享库中未绑定窗口 `SessionStart` 严格静默不串台；`handoff-v2` 聚焦用户真实诉求、程序化 `Artifact Trail`、无凭据 4 行浏览器现场、纠偏原话对与“摘要不自造授权”边界。
- **诚实 Cache**：严格分离上次事实 `last_request`（`HIT / MISS / UNKNOWN`）与下次预测 `forecast`；`idle_sec` 只锚定最近一次模型回复，有服务端 `expires_at` 才报硬 `WARM`；区分 `inclusive`（OpenAI/Codex）与 `disjoint`（Anthropic/Antigravity）；`cache_read == 0` 记 `MISS`；`GREEN` 永不因缓存变冷催换窗。
- **7 类 `CHECKPOINT` 与媒体证据**：普通保存点 `CHECKPOINT_ONLY` 永不拉红；全量压缩先清旧 Token 进入 `COMPACT_PENDING → UNKNOWN`，核对后 `--verify-compact` 清零恢复；`W5` 区分 `measured / estimated / potential`，目录态 `potential` 绝不强推 `RED`。

<div align="center">
<img src="assets/architecture_4d.svg" alt="handoff-mem v0.3.1 策略引擎、热温冷三层本地记忆与 7 端架构图" width="100%" />
</div>

```mermaid
flowchart TD
    S["统一评估 (status / session_status)"] --> Q1{"critic 独立盲审?"}
    Q1 -- "已污染" --> CCONT["RED · HANDOFF_DUE · HANDOFF"]
    Q1 -- "已封存" --> CSEAL["GREEN · CLOSE · HANDOFF"]
    Q1 -- "否" --> Q2{"不可隔离的状态污染 / 关键事实冲突?"}
    Q2 -- "污染" --> RED["RED · Freeze? WAIT_SAFE : HANDOFF"]
    Q2 -- "事实冲突" --> BLK["BLOCKED · KEEP (先核实实时权威源)"]
    Q2 -- "否" --> Q3{"遥测缺失或 COMPACT_PENDING?"}
    Q3 -- "是" --> UNK["UNKNOWN · WATCH · KEEP (不伪造 GREEN)"]
    Q3 -- "否" --> Q4{"硬红线: 容量>=red(5%迟滞) / 下步超限 / 已核实媒体红线 / 漂移>=65?"}
    Q4 -- "是" --> Q4A{"符合首压温和告知? (Compact 0, 非 ops/critic, <95%, 无下步溢出/媒体/漂移红线)"}
    Q4A -- "是 (balanced/relaxed)" --> ADV["YELLOW · WATCH · KEEP (FIRST_COMPACT_ADVISORY 温和告知)"]
    Q4A -- "否 (Compact>=1 / ops / critic / 95%)" --> RED
    Q4 -- "否" --> Q5{"黄区压力: 容量>=yellow / 漂移35-64 / 未复核压缩 / 新鲜度 / 媒体黄区?"}
    Q5 -- "漂移 35-64" --> RST["YELLOW · WATCH · RESTORE (推 5 行锚点卡原地拉回)"]
    Q5 -- "其他黄区" --> YEL["YELLOW · KEEP / TRIM / 8-Gate COMPACT"]
    Q5 -- "无压力" --> GRN["GREEN · WORKING · KEEP (不因缓存变冷催换窗)"]
```

| 角色 Profile（`policy.py`） | 优先级 | 轮次 `N`（黄/红） | `W5`（黄/红） | 状态 TTL | `/compact` | 专属护栏 |
|---|---|---:|---:|---:|---|---|
| `orchestrator`（总控） | `A > F > C` | 24 / 50 | 4 / 16 MiB | 8 小时 | 8 门禁受控 | 保拍板与归属，外置原始日志 |
| `coding`（重代码） | `F > A > C` | 32 / 75 | 8 / 32 MiB | 4 小时 | 8 门禁受控 | 保护 Freeze Zone；关代码正文重排 |
| `visual`（视觉/多模态） | `C > A > F` | 6 / 18 | 8 / 32 MiB | 2 小时 | **严格禁止** | 以已核实 `W5` 与 `Me` 主控 |
| `writing`（文学/课程） | `F > A > C` | 45 / 100 | 2 / 8 MiB | 24 小时 | **严格禁止** | 保留逐字风格原文锚点 |
| `ops`（线上运维） | `A > F > C` | 10 / 25 | 4 / 16 MiB | **60 秒** | **严格禁止** | 60 秒 TTL；`UNKNOWN` 禁自动重试 |
| `critic`（独立盲审） | `A > C > F` | 1 / 2 | 4 / 16 MiB | 30 分钟 | **严格禁止** | 0 历史隔离，审结即退役 |
| `unresolved`（未绑定回落） | `A > F > C` | 30 / 75 | 8 / 32 MiB | 4 小时 | **严格禁止** | 共享工作区未绑定时的保守默认档 |

</details>

---

## 为什么造它

<div align="center">
<img src="assets/hero_sketch.jpg" alt="量筒水位仅 2.37% 却涌出截图、胶片与音频波形的水彩手绘插图" width="540" />
</div>

一次对跨境代理网关月度账单时，一个数字让我停了下来：**2.5 TB**。那是**我一个人**不到一个月多窗口跑 AI 编程、Playwright 截图验收、看 3D 渲染和视频切片跑出来的双向流量。

回头看客户端 1M 上下文进度条却风平浪静：贴进 16 张 `1440×900` 高清 PNG（均重 `1.50 MB`）加 `6,000` 文本 Token，按经典 `512×512` 视觉切块规则只占 **23,680 Token——1M 窗口的 2.37%**，离压缩线远得很。拆开普通工具循环里的第 25 个 HTTP POST，根因才露出来：

<div align="center">
<img src="assets/scale_sketch.jpg" alt="黄铜天平左侧轻放网格视觉切片、右侧压满厚重原图与胶片卷的水彩手绘插图" width="500" />
</div>

- 16 张 PNG（`24 MB`）编成 Base64 塞进 JSON，单次请求涨到 **`32 MB`**；
- 无状态 API 每轮工具调用都把历史原图重传一遍，单分支 25 轮就是 **`800 MB`**（固定附件反复重传呈 `O(n)`；每轮继续追加新图则呈 `O(n²)`）；
- 5 个并行分支继承同一批历史原图，单批就是 **`4 GB`**；
- 按重度工作负载估算（每天 20 批 × 30 天 = `600` 批，加 `4%` 等效重试），仅媒体上行就达到 **`~2.496 TB/月`**（十进制 `MB/GB/TB`），而进度条依然停在 **`2.37%`**。

*(实际流量取决于客户端的文件句柄复用、本地预处理、历史裁剪与重试策略；`23,680` Token 为特定视觉切块模型观察值，`handoff-mem slim --simulate` 采用独立的 MiB/GiB 估算公式。)*

两把尺子量的是不同的东西：**上下文进度条量的是单次推理的 Token，代理网关算的是网线上反复搬运的字节。** `detail: low` 省的是视觉 Token，减不了发出去的原图字节；Prompt Caching 命中时省的是云端 Prefill 算力费，退不回穿过网关的一个字节。

---

## 深入文档、隐私与社区

<div align="center">
<img src="assets/workbench_sketch.jpg" alt="钢笔水彩工作台俯视图：胶片与剪刀、四宫格缩略图、牛皮纸笔记本与黄铜钥匙" width="460" />
</div>

- **技术复算长文**：[`docs/why-1m-context-burns-2-5tb-bandwidth.md`](docs/why-1m-context-burns-2-5tb-bandwidth.md) · [在线手绘互动版](https://study.pekingsurfskate.cn/articles/bandwidth-2-5tb/)（含四模态计算器）
- **治理标准与插件**：[`docs/handoff-governance-v1.1.md`](docs/handoff-governance-v1.1.md) · DeepSeek Harness 官方插件 [`yclenove/dsh-plugin-handoff-mem`](https://github.com/yclenove/dsh-plugin-handoff-mem)
- **隐私与网络边界**：
  - 冷记忆（`.handoff-mem/memory.sqlite3` 及 WAL 期间的 `-wal`/`-shm`）与交接快照默认纯本地存储；
  - 零云端遥测、无独立后台守护进程，只在被调用或 Hook 触发时短暂运行；
  - `handoff-mem spawn` 仅访问本机回环地址，绕过代理、禁止重定向、永不删旧窗；
  - 内置最佳努力凭据模式扫描，但请勿将密码、API Key 或私密 Token 写入交接单或冷库，分享前务必人工复核。
- **社区与致谢**：[![LINUX DO](https://img.shields.io/badge/LINUX%20DO-%E5%BC%80%E6%BA%90%E7%A4%BE%E5%8C%BA-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/) 感谢 [LINUX DO](https://linux.do/) 社区，以及 [`claude-mem`](https://github.com/thedotmack/claude-mem)、[`claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff) 和 [`memhole`](https://github.com/nanafy/memhole) 的开源启发。基于 [MIT License](LICENSE) 发布。
