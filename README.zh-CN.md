<div align="center">

# handoff-mem

[English](README.md) | **简体中文**

[![License: MIT](https://img.shields.io/badge/license-MIT-2E8B7D?style=flat-square)](LICENSE)
[![CI](https://img.shields.io/github/actions/workflow/status/yclenove/handoff-mem/ci.yml?style=flat-square&label=CI)](https://github.com/yclenove/handoff-mem/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-527BB3?style=flat-square)](https://www.python.org/downloads/)
[![Multi-Harness MCP](https://img.shields.io/badge/MCP%202024--11--05-6%20Harnesses-D96B43?style=flat-square)](#mcp-6-个正交工具)
[![LINUX DO](https://img.shields.io/badge/LINUX%20DO-%E5%BC%80%E6%BA%90%E7%A4%BE%E5%8C%BA-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/)

AI 编程 Agent 的本地会话交接与状态机记忆工具。纯 Python 标准库 + 单文件 SQLite（WAL + FTS5），无独立后台进程，支持 Claude Code、Cursor、Antigravity、Codex CLI、Cline 和 OpenCode。

<img src="assets/hero_sketch.jpg" alt="量筒水位仅 2.37% 却涌出截图、胶片与音频波形的水彩手绘插图" width="600" />

[日常怎么用](#日常怎么用) · [2 分钟装好](#2-分钟装好) · [4 个高频玩法](#4-个高频玩法) · [为什么造它](#为什么造它) · [架构与角色 Profile](#架构与角色-profile) · [深度文档与隐私边界](#深度文档与隐私边界)

</div>

- **无损换窗**：聊天太长或离开超过缓存时间后，AI 自动生成 ≤150 行的 `CURRENT.md` 热交接卡和 1 行接棒口令；新窗口贴过去就能接着干，旧废话和历史截图全留在旧窗。
- **废方案不复活**：冷记忆用本地 SQLite 四态状态机管理；旧结论被替代后标成 `superseded`，默认检索只捞现行有效决策，并给走不通的路线打上 `[DEAD_END / 禁区]` 标记。
- **多图瘦身省 95%+ 流量**：`handoff-mem slim` 把十几张截图在本地拼成 1 张带 `#01` 编号的 WebP 接触表，避免无状态 API 每轮工具调用反复重传几十 MB 原图。

---

## 日常怎么用

先说最容易误解的一点：**后面看到的长参数 CLI 是给 AI 通过 MCP 自动调用的，平时不需要你手敲。** 装好 MCP 后，日常只需要在聊天框里正常说人话；真要开新窗口时，复制 AI 输出的 1 行接棒口令贴过去就行。

<div align="center">
<img src="assets/chat_handoff_demo.zh.svg" alt="暗色双窗口真实聊天切片：左窗用自然语言触发 session_status 与 handoff_create 输出 1 行接棒口令，右窗粘贴这一行后自动读快照、查冷记忆并继续运行单测" width="100%" />
</div>

### 平时直接跟 AI 怎么说

| 你在对话里说的话 | AI 自动调的 MCP 工具 | 实际效果 |
|---|---|---|
| “聊挺久了 / 刚离开回来，帮我看看该不该换窗” | `session_status` | 综合上下文、多图流量（`W5`）和缓存冷热窗，给出 `KEEP / TRIM / COMPACT / HANDOFF` 建议 |
| “这套存储方案拍板了，记进冷库，把之前的方案替掉” | `memory_record`（带 `supersedes_id`） | 写入新有效决策，并在同一事务把旧记录标为 `superseded`，以后默认搜不出来 |
| “刚才试的那条路走不通，记成禁区，别让新窗口再踩” | `memory_record`（`kind="dead_end"`） | 写入 `[DEAD_END / 禁区]` 记录，后续搜索自动标出禁区提醒 |
| “上周那个报错原话是什么？去日志里帮我翻一下” | `receipt_search` | 零 LLM 实时扫描本地 JSONL 日志，返回带精确行号的 `@receipt:...` 原文凭证 |
| “准备开新窗口继续，把交接单打出来” | `handoff_create` | 跑完 G1–G5 校验，落盘 ≤150 行快照与 `CURRENT.md`，并输出 1 行接棒口令 |

### 换窗时只需要复制粘贴这 1 行

`handoff_create` 跑完后，AI 会吐出一条单行接棒口令（Single-Line Pointer Seed），格式如下：

```text
[handoff-mem] Resume task=refactor-1 role=coding: read .handoff-mem/hot/default/refactor-1/snapshots/ho-refactor-1-1-79c1c0.md (sha256:791afec56713), verify live repo/state before mutating, do not re-propose dead ends, and execute ONLY Next Step: Add unit tests for supersession lineage
```

操作只有三步：**新开空白窗口 → 粘贴这一行 → 回车**。新窗口里的 AI 会自己读这份交接快照、校验 `sha256` 和代码库现状、按需调 `memory_search` 查冷记忆，然后直接执行唯一的下一步。

---

## 2 分钟装好

核心引擎、SQLite WAL + FTS5 冷库、G1–G5 交接门禁和 stdio MCP 服务端**不声明任何强制第三方依赖**（要求 Python 3.9+ 且内置 SQLite 支持 FTS5）；加上可选依赖 `[media]`（`Pillow`）即可本地拼接触表。

### 第 1 步：装包、自检、初始化项目

> PyPI 发行版稍后发布，目前直接从 GitHub 安装：

**macOS / Linux（Bash / Zsh）：**

```bash
# 方式 A：一行直接装进当前 Python / venv
pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"

# 方式 B：克隆源码并在独立 venv 中以开发模式安装
git clone https://github.com/yclenove/handoff-mem.git && cd handoff-mem
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[media]"

# 检查 Python / SQLite FTS5 / Pillow 是否就绪
handoff-mem doctor

# 切到你的业务项目根目录初始化本地状态目录（建议把 .handoff-mem/ 加入 .gitignore）
cd /path/to/your-project
handoff-mem init
echo ".handoff-mem/" >> .gitignore
```

**Windows（PowerShell）：**

```powershell
# 方式 A：一行直接装进当前 Python / venv
pip install "handoff-mem[media] @ git+https://github.com/yclenove/handoff-mem.git"

# 方式 B：克隆源码并在独立 venv 中以开发模式安装
git clone https://github.com/yclenove/handoff-mem.git; Set-Location handoff-mem
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[media]"

# 检查环境，然后切到你的项目根目录初始化
handoff-mem doctor
Set-Location D:\path\to\your-project
handoff-mem init
Add-Content .gitignore ".handoff-mem/"
```

### 第 2 步：拿 `handoff-mem-mcp` 绝对路径（虚拟环境必看）

如果你装在 `.venv` 里，图形客户端（Cursor、Antigravity、Cline 等）往往找不到终端里的 `PATH`。激活虚拟环境后跑下面这行，把输出出来的**完整路径**填进第 3 步的 `command` 里最稳：

```bash
# macOS / Linux
command -v handoff-mem-mcp
```

```powershell
# Windows PowerShell
(Get-Command handoff-mem-mcp).Source
```

*(如果全局安装且已在系统 `PATH` 里，直接写 `"handoff-mem-mcp"` 即可。若客户端启动 MCP 时默认工作目录不在项目根目录，也可以在 `args` 里显式传 `["--workspace", "/path/to/your-project"]` 或 `["--db", "/path/to/memory.sqlite3"]`。)*

### 第 3 步：按你的客户端照抄配置

> **零侵入约定**：`handoff-mem install --target <harness>` 只会为 Antigravity 装 `SKILL.md`、为 Cursor 写项目级 `.cursor/rules/handoff-mem.mdc`，其余客户端只打印可复制片段——**绝不擅自改动你现有的全局配置文件，也绝不往代码子目录里塞 `CLAUDE.md`**。如果你克隆了本仓库，也可以直接跑 `./install.sh`（macOS/Linux）或 `.\install.ps1`（Windows），它们额外会把 `SKILL.md` 复制到 `~/.claude/skills/handoff-mem/` 和 `~/.agents/skills/handoff-mem/`，且遇到已有文件默认跳过（加 `--force` / `-Force` 才覆盖）。

<details open>
<summary><strong>Claude Code（MCP 注册 + Hooks 拆分配置）</strong></summary>

1. 注册 stdio MCP（通过 CLI 或项目根目录 `.mcp.json`，**不要**把 `mcpServers` 写进 `~/.claude/settings.json`）：
   ```bash
   claude mcp add handoff-mem -- handoff-mem-mcp
   ```
   *(若在 `.venv` 中，把末尾的 `handoff-mem-mcp` 换成第 2 步拿到的绝对路径。)*

2. （可选）将以下 Hooks 片段合并进 `~/.claude/settings.json`，让 Claude Code 自动在 `PreCompact` / `Stop` / `SessionStart` 挂载守护（也可运行 `handoff-mem install --target claude-code` 实时打印）：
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

3. （可选）若克隆了本仓库，运行 `./install.sh --target claude-code`（Windows：`.\install.ps1 -Target claude-code`）安装 `~/.claude/skills/handoff-mem/SKILL.md`。

</details>

<details open>
<summary><strong>Cursor（项目规则 + MCP 配置）</strong></summary>

1. 在项目根目录写入 Cursor 规则 `.cursor/rules/handoff-mem.mdc`（已存在默认跳过，加 `--force` 覆盖）：
   ```bash
   handoff-mem install --target cursor
   ```
2. 在项目的 `.cursor/mcp.json`（或用户全局 `~/.cursor/mcp.json`）里加入 MCP 服务（`.venv` 用户把 `command` 换成绝对路径）：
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
<summary><strong>Antigravity（Skill + mcp_config.json）</strong></summary>

1. 安装 `~/.agents/skills/handoff-mem/SKILL.md` 并打印配置片段：
   ```bash
   handoff-mem install --target antigravity
   ```
2. 将下面片段合并进 `~/.gemini/antigravity/mcp_config.json`（`.venv` 用户把 `command` 换成绝对路径）：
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
   *(Antigravity 适配器支持扫描 `transcript_full.jsonl`；仅当本机显式配置了回环环境变量 `ANTIGRAVITY_LS_ADDRESS` 与 `ANTIGRAVITY_CSRF_TOKEN` 且传入 `--spawn` 时才会尝试自动拉起新窗，否则自动退回输出 1 行接棒口令。)*

</details>

<details>
<summary><strong>Codex CLI（config.toml + 272K 档位保护）</strong></summary>

1. 将下面片段合并进 `~/.codex/config.toml`（或项目内 `.codex/config.toml`，也可由 `handoff-mem install --target codex` 打印）：
   ```toml
   # handoff-mem: Codex CLI 272K tier protection & MCP server
   model_auto_compact_token_limit = 272000

   [mcp_servers.handoff_mem]
   command = "handoff-mem-mcp"
   args = []
   ```
2. （可选）若克隆了本仓库，运行 `./install.sh --target codex`（Windows：`.\install.ps1 -Target codex`）安装 `~/.agents/skills/handoff-mem/SKILL.md`。

</details>

<details>
<summary><strong>Cline（自定义规则 + MCP 配置）</strong></summary>

1. 打印规则内容并存为项目里的 `.clinerules/handoff-mem.md`（或贴进 Cline Custom Instructions）：
   ```bash
   handoff-mem install --target cline
   ```
2. 在 Cline 的 MCP Servers 设置（`cline_mcp_settings.json`）里加入本地 stdio 服务：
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
<summary><strong>OpenCode（opencode.json 本地 stdio 直连）</strong></summary>

1. 将下面片段合并进 `opencode.json`（也可由 `handoff-mem install --target opencode` 打印；`.venv` 用户把 `command` 数组第一项换成绝对路径）：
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
2. （可选）运行 `handoff-mem install --target cline` 复用那份 5 条治理规则提示词。

</details>

### 第 4 步：3 秒验收

重启你的客户端，新开一个对话，发这一句：

```text
帮我用 handoff-mem 检查一下当前会话状态，并搜一下冷库里有没有历史记录。
```

只要看到 AI 自动调起了 `session_status` 和 `memory_search` 并返回结构化结果（刚初始化完冷库为空时返回 `count: 0` 也正常），就说明已经完全接通。

---

## 4 个高频玩法

### 1. 多图贴对话前先 `slim`：省 95%+ 网线流量

16 张高清 PNG 截图直接拖进聊天框，在 1M 上下文里只占 2.37% 的 Token，但每跑一轮工具调用都会把 32 MB 的 Base64 数据重新传一遍。贴图前先在本地跑一行 `slim`（需要安装 `[media]` 可选依赖 `Pillow`）：

<div align="center">

<img src="assets/slim_real_sheet.webp" alt="handoff-mem slim 实测产物：4 张 1440×810 PNG 拼成的单张 2×2 WebP Q80 接触表，左上角带匿名 #01–#04 角标" width="860" />

*实测产物：4 张 1440×810 PNG（共 2.17 MiB）经 `handoff-mem slim --cols 2 --max-width 1280 --quality 80` 拼成单张带 `#01`–`#04` 匿名角标的 WebP，仅 86.5 KiB（体积降至 3.89%，降幅 96.1%，25 轮工具循环省 69.61 MiB）。*

</div>

```bash
# 把多张截图拼成 1 张 WebP Q80 接触表（macOS/Linux/Windows PowerShell 均支持通配符；图多时可改 --cols 4）
handoff-mem slim shot*.png --cols 2 --max-width 1280 --quality 80 -o sheet.webp
```

每格左上角默认只印匿名编号 `#01`–`#04`…，不泄露本地原文件名（需要文件名时加 `--show-filenames`）。把生成的 `sheet.webp` 拖进对话，就能直接指着编号让 AI 定位问题：

```text
看这张 sheet.webp：帮我核对 #04 里的终端输出，并检查 #01 的构图留白够不够。
```

手头没有图片也可以先算一笔账，用零素材四模态模拟器看流量怎么被放大：

```bash
handoff-mem slim --simulate --sim-images 16 --image-mib 1.5 --steps 25 --branches 5 \
  --retries 0.04 --context-limit 1000000
```

### 2. 记拍板与封禁区：废方案不再“诈尸”

早期否决的路线往往来回拉扯了最多字数、关键词密度最高。如果只按语义或关键词相似度检索，新窗口经常把已经作废的方案排在第 1 位捞回来。`handoff-mem` 在本地 SQLite 里维护了四态状态机（`active` / `superseded` / `retracted` / `expired`）和单后继唯一索引（`ux_ledger_one_successor`）：

<div align="center">
<img src="assets/state_machine_strip.zh.svg" alt="极简四节点状态流：#1 旧方案 superseded 被默认检索屏蔽，经 supersedes_id=1 演进至 #3 现行拍板 active 并溯源 @receipt 原文行号，右侧独立保留 #2 [DEAD_END] 警示" width="100%" />
</div>

平时在对话里直接让 AI 调 `memory_record` 就行；在终端手动记录或写脚本也很短：

```bash
# 1. 记录旧方案 A（返回 #1）
handoff-mem record --kind decision --topic session.store \
  --title "先用本地 JSON 文件存状态" --body "初版原型临时方案。"

# 2. 记录踩坑死胡同（返回 #2）：搜到时自动带 [DEAD_END / 禁区] 前缀提醒
handoff-mem record --kind dead_end --topic session.store \
  --title "常驻 HTTP 记忆守护进程" --body "端口冲突与跨端运维成本过高，已否决。"

# 3. 拍板新方案并用 --supersedes 1 原子替代（返回 #3）：#1 自动标为 superseded，默认搜索不再出现
handoff-mem record --kind decision --topic session.store --supersedes 1 \
  --title "改用本地 SQLite WAL + FTS5，不设独立守护进程" \
  --body "冷记忆统一存放在 .handoff-mem/memory.sqlite3，按单后继替代链演进。"

# 4. 默认只搜 active 记录；查完整替代链 #3 -> #1 用 detail 3 --lineage（或 search --include-history）
handoff-mem search "SQLite"
handoff-mem detail 3 --lineage
```

### 3. 零 LLM 查历史日志：`@receipt` 原文溯源

不确定“上周某个报错原话是什么”或“当初哪条迁移命令跑通了”时，不要让模型靠印象总结。对话里让 AI 调 `receipt_search`，或在终端直接跑 `handoff-mem receipt`，零 LLM 实时扫描本地 Antigravity / Claude Code / Codex CLI / 通用 JSONL 日志（默认过滤系统注入噪音），返回带精确行号的 `@receipt:<harness>:<session>:L<line>` 凭证：

```bash
# 按关键词检索（不传 --path 时自动探测已知客户端默认日志目录）
handoff-mem receipt "migration" --path ~/.claude/projects

# 按 <文件路径>:<行号> 展开前后原文上下文
handoff-mem receipt --zoom "./session.jsonl:42" --before 3 --after 3
```

### 4. 终端手动跑通闭环与速查表

平时开发通过 MCP 让 AI 调就行；如果你想在终端直接评估会话状态并签发交接单（或写进 Hooks / 自动化脚本），直接跑 `status` 和 `handoff` 两条核心命令即可：

<div align="center">
<img src="assets/cli_demo.svg" alt="终端演示 handoff-mem status 返回 YELLOW / HANDOFF (zero-loss cold cache swap)，以及 handoff-mem handoff 通过 G1-G5 门禁发布快照并输出 Single-Line Pointer Seed" width="100%" />
</div>

```bash
# 评估四维水位（扫描本机真实日志可加 --auto-scan --harness claude-code）
handoff-mem status --role coding --harness claude-code \
  --context-pct 62 --turns 34 --idle-sec 420 --b10-mib 36 --w5-mib 18

# 过 G1–G5 门禁，发布 ≤150 行热交接单并输出 Single-Line Pointer Seed
handoff-mem handoff --scope default --task-id refactor-1 --role coding --harness claude-code \
  --goal "将会话状态存储迁移到 SQLite WAL" \
  --fact "本地 main 分支 pytest 全绿通过" \
  --decision "使用本地 SQLite WAL + FTS5，不设独立守护进程" \
  --locator "src/session/store.py" \
  --next-step "补齐替代链单测并校验 FTS5 完整性" \
  --persist-decisions --clipboard-text
```

<details>
<summary><strong>展开查看完整 7 步本地闭环脚本（每条退出码 0）</strong></summary>

```bash
# 1. 初始化本地状态目录（.handoff-mem/：config.json、hot/、memory.sqlite3）
handoff-mem init

# 2. 零侵入打印或安装指定 Harness 配置
handoff-mem install --target claude-code
# 支持：all | antigravity | claude-code | codex | cursor | cline | opencode

# 3. 零素材跑四模态网线模拟器
handoff-mem slim --simulate --sim-images 16 --image-mib 1.5 --steps 25 --branches 5 \
  --retries 0.04 --context-limit 1000000

# 4. 评估四维水位
handoff-mem status --role coding --harness claude-code \
  --context-pct 62 --turns 34 --idle-sec 420 --b10-mib 36 --w5-mib 18

# 5. 向 ledger_items 写入一条正式决策
handoff-mem record --kind decision --topic session.store \
  --title "使用本地 SQLite WAL + FTS5，不设独立守护进程" \
  --body "冷记忆统一存放在 .handoff-mem/memory.sqlite3，按单后继替代链演进。"

# 6. 过 G1–G5 门禁，发布 ≤150 行热交接单并输出 Single-Line Pointer Seed
handoff-mem handoff --scope default --task-id refactor-1 --role coding --harness claude-code \
  --goal "将会话状态存储迁移到 SQLite WAL" \
  --fact "本地 main 分支 pytest 全绿通过" \
  --decision "使用本地 SQLite WAL + FTS5，不设独立守护进程" \
  --locator "src/session/store.py" \
  --next-step "补齐替代链单测并校验 FTS5 完整性" \
  --persist-decisions --clipboard-text

# 7. 检查 Python / SQLite FTS5、可选 Pillow、已有冷库完整性与客户端目录
handoff-mem doctor
```

</details>

#### CLI 11 个子命令

| 子命令 | 作用 |
|---|---|
| `handoff-mem init` | 初始化 `.handoff-mem/` 目录、`config.json`、`hot/` 目录与 SQLite WAL + FTS5 冷库 `memory.sqlite3` |
| `handoff-mem status` | 联合评估四维策略（`A × F × W5 × Cache TTL`），输出 `Zone` / `Action` / `Phase` 与单行状态栏 |
| `handoff-mem handoff` | 对渲染后的 ≤150 行交接单执行 G1–G5 门禁，发布不可变快照、写 ColdDB 与 `CURRENT.md`，并输出 Pointer Seed（可选 `--spawn`） |
| `handoff-mem record` | 向 `ledger_items` 写入 `decision`、`dead_end`、`preference`、`fact` 或 `handoff`（支持 `--supersedes <ID>` 原子替代） |
| `handoff-mem search` | L1 检索 `ledger_items`（默认硬过滤 `status = 'active'` + `0.5^(age/H)` 衰减；加 `--include-history` 可追溯历史） |
| `handoff-mem detail` | 按 ID 展开 L2 详情（`body`、`receipt_refs`、`metadata`、`supersedes_id`/`superseded_by`，加 `--lineage` 查完整替代链） |
| `handoff-mem receipt` | 零 LLM 实时检索本地 JSONL 会话日志并返回 `@receipt:<harness>:<session>:L<line>`；`--zoom` 接收 `<file_path>:<line_number>` |
| `handoff-mem slim` | 运行 `--simulate` 四模态估算器，或将多张本地图片缩放拼成单张有损 WebP Q80 / JPEG 接触表（默认匿名编号 `#01`） |
| `handoff-mem install` | 零侵入配置助手：为 Antigravity / Cursor 安装 Skill 或规则文件，为其余 Harness 打印可直接复制的配置片段 |
| `handoff-mem mcp` | 启动 MCP `2024-11-05` stdio 服务暴露 6 个正交工具（亦可通过 `handoff-mem-mcp` 启动） |
| `handoff-mem doctor` | 检查 Python、SQLite FTS5、可选 Pillow、已有冷库完整性及已知客户端默认目录 |

#### MCP 6 个正交工具

`handoff-mem-mcp`（或 `handoff-mem mcp`）遵循 **MCP `2024-11-05`**，在二进制 stdio 上同时兼容逐行 NDJSON 与 `Content-Length` 分帧，严格收敛为 6 个正交工具以节省工具 Schema 预算：

| MCP 工具名 | 层级 | 入参与返回契约 |
|---|---|---|
| `session_status` | 四维哨兵 | 接收遥测参数（`role`、`harness`、`context_pct`、`effective_turns`、`w5_mib`、`idle_sec` 等）→ 返回 `zone`、`action`、`phase`、`cache_state`、`cache_remaining_sec`、`media_equiv`、`effective_context_pct`、`reasons`、`compact_guard`、`status_line` |
| `memory_search` | L1 索引 | 查询 `ledger_items`（`query`、`scope`、`kinds`、`topic_key`、`include_history=false`、`limit=10`）；默认硬过滤 `status = 'active'` 且未过期、无后继 |
| `memory_detail` | L2 展开 | 按 `id` / `ids[]` 展开完整 `body`、`receipt_refs`、`metadata`、`supersedes_id`/`superseded_by` 及可选 `include_lineage=true` 替代链 |
| `memory_record` | 状态写入 | 写入 `decision`、`dead_end`、`preference`、`fact` 或 `handoff`；传入 `supersedes_id` 在单事务内原子替代旧有效记录 |
| `receipt_search` | 原文凭证 | 零 LLM 实时扫描本地 JSONL `paths[]`，返回按预算裁剪的 `@receipt:<harness>:<session>:L<line>` 引文 |
| `handoff_create` | 门禁交接 | 校验 G1–G5 门禁，发布不可变快照、写入 `handoff_records`/`handoff_heads` 与 `CURRENT.md`，并返回 10 秒偏好确认卡与 Single-Line Pointer Seed |

---

## 为什么造它

<div align="center">
<img src="assets/scale_sketch.jpg" alt="黄铜天平左侧轻放网格视觉切片、右侧压满厚重原图与胶片卷的水彩手绘插图" width="560" />
</div>

一次核对跨境代理网关月度账单时，一个数字让我停了下来：**2.5 TB**。

这并非几十人公司的全员账单，而是**单个重度开发者**在不到一个月里，多窗口并发跑 AI 编程、Playwright 截图验收、看 3D 渲染图和视频切片跑出来的双向流量。

回头看客户端里的 1M 上下文进度条却很平静：一口气贴进 16 张 `1440×900` 高清 PNG 截图（均重 `1.50 MB`），加上 `6,000` 文本 Token，按经典 `512×512` 视觉切块规则只占 **23,680 Token——1M 窗口的 2.37%**，离自动压缩线还远得很。抓出普通工具循环里的第 25 个 HTTP POST 拆开，根因才露出来：

- 16 张 PNG（`24 MB`）编成 Base64 塞进 JSON，单次请求膨胀到 **`32 MB`**；
- 无状态 API 每跑一轮工具调用都把历史原图重传一遍，单分支 25 轮就是 **`800 MB`**（固定附件反复重传呈线性 `O(n)` 增长；如果每轮继续追加新图且不清理，则呈二次 `O(n²)` 增长）；
- 5 个并行分支继承同一批原图，单批就是 **`4 GB`**；
- 在重度工作负载估算假设下（每天 20 批 × 30 天 = `600` 批，加 `4%` 等效完整重试），仅媒体上行就达到 **`~2.496 TB/月`**（十进制 `MB/GB/TB`），而上下文进度条依然停在 **`2.37%`**。

*(实际流量取决于客户端的文件句柄复用、本地预处理、历史裁剪与重试策略；另注：上文 `23,680` Token 为特定视觉切块模型观察值，而内置 `handoff-mem slim --simulate` 采用独立的 MiB/GiB 粗略估算公式，不保证复现单一厂商的精确计数。)*

两把尺子量的是不同的东西：**上下文进度条量的是单次推理的 Token，代理网关算的是网线上反复搬运的字节。** 调低 `detail: low` 省的是视觉 Token，减不了发出去的原始图片字节；Prompt Caching 命中时省的是云端 Prefill 算力费，退不回穿过网关的一个字节。

动手写代码前，我认真研究了开源社区里三条路线：[`claude-mem`](https://github.com/thedotmack/claude-mem)、[`claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff) 和 [`memhole`](https://github.com/nanafy/memhole)。在每天跨 6 套 AI 编程工具切换的实际使用里，还有三块痛点没补齐：

1. **轻量运行形态**：核心只靠 Python 标准库和本地 SQLite 就能跑，不单独维护常驻后台 HTTP 守护进程或重型外置向量库。
2. **防废方案复活**：早期试错被否决的路线往往讨论更长、关键词更密，单纯按相关度检索，新窗口容易把已作废的旧方案捞回来当现行结论。
3. **把多模态字节（`W5`）与 Prompt Cache 热冷窗放进同一套判断**：热窗内机械换窗会打断前缀缓存；反过来，离开工位超过缓存窗口后还抱着旧截图硬撑，既没省到缓存费，又继续烧网线字节和注意力。

于是有了 `handoff-mem`：**纯 Python 3.9+ 标准库核心（`dependencies = []`）、单个 SQLite 数据库（WAL + FTS5）、零云端遥测、MIT 开源**。

---

## 架构与角色 Profile

引擎不再按“固定轮次”一刀切，而是联合评估 **准确度（`A`）× 心流保护（`F`）× 未来 5 步可避免载荷（`W5`）× Prompt Cache 热冷窗（`C`）**，并把区色（`Zone`）、动作（`Action`）和生命周期阶段（`Phase`）拆开输出。

> **缓存估算口径说明**：缓存冷热状态由客户端空闲时长与角色配置阈值（内置 `0 / 300 / 360` 秒，可按需覆盖）在本地估算，用于辅助判断换窗时机，不代表供应商侧一定命中缓存，也不保证固定折扣或绝对零成本换窗。

<details>
<summary><strong>展开查看系统架构全景图与四维决策树（SVG + Mermaid）</strong></summary>

<div align="center">
<img src="assets/architecture_4d.svg" alt="handoff-mem 四维决策引擎、热温冷三层防失真记忆、6 大 Harness 与 6 工具 MCP 架构图" width="100%" />
</div>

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

</details>

### 6 类角色 Profile 矩阵

以下阈值为 `src/handoff_mem/policy.py` 内置默认值，通过多信号规则联合评估（除硬容量与独立性红线外，单项超标不单独强制换窗）：

| 角色 Profile | 优先级 | 轮次 `N`（黄/红） | 上下文 `U`（黄/红） | 未来 5 步 `W5`（黄/红） | 状态 TTL | 内置缓存 TTL | `/compact` 策略 | 专属护栏 |
|---|---|---:|---:|---:|---:|---:|---|---|
| `orchestrator`（总控） | `A > F > C` | 24 / 50 | 45% / 68% | 4 / 16 MiB | 8 小时 | 360 秒（保护热窗） | 8 门禁受控（最多 1 次） | 保拍板与职责归属，外置原始执行日志 |
| `coding`（重代码） | `F > A > C` | 32 / 75 | 58% / 78% | 8 / 32 MiB | 4 小时 | 300 秒（保护热窗） | 8 门禁受控（最多 1 次） | 保护重构 Freeze Zone；配置 `code_search_disable_rerank=True` |
| `visual`（视觉/多模态） | `C > A > F` | 6 / 18 | 32% / 58% | 8 / 32 MiB | 2 小时 | 300 秒（保护热窗） | **严格禁止** | 以 `W5` 与 `Me` 为主控指标，配合 `slim` 接触表 |
| `writing`（文学/课程） | `F > A > C` | 45 / 100 | 62% / 82% | 2 / 8 MiB | 24 小时 | 300 秒（保护热窗） | **严格禁止** | 保留逐字批准/否决的风格原文锚点 |
| `ops`（线上运维） | `A > F > C` | 10 / 25 | 35% / 55% | 4 / 16 MiB | **60 秒** | 300 秒（`protect_warm_cache=False`） | **严格禁止** | 60 秒动态状态 TTL；`UNKNOWN` 操作严禁自动重试 |
| `critic`（独立盲审） | `A > C > F` | 1 / 2 | 35% / 60% | 4 / 16 MiB | 30 分钟 | **0 秒（禁用）** | **严格禁止** | 0 历史隔离（`isolate_context=True`），审结即退役 |

### 与同类开源项目的设计取舍

以下三个开源项目在各自方向上给了 `handoff-mem` 很大启发：

- **[`thedotmack/claude-mem`](https://github.com/thedotmack/claude-mem)**：渐进式披露检索（先廉价目录索引、再按需展开详情）与 Hook 字符预算治理。
- **[`alexknowshtml/claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff)**：用结构化交接简报加确定性事实抽取替代盲目有损压缩。
- **[`nanafy/memhole`](https://github.com/nanafy/memhole)**：零 LLM 改写的逐字会话检索与原文凭证。

| 关注维度 | `handoff-mem` 的设计取舍 |
|---|---|
| **运行形态** | 纯 Python 3.9+ 标准库核心（`dependencies = []`，要求 Python 内置 SQLite 支持 FTS5）；可选 `Pillow` 支持 `slim`；无需单独运行后台守护进程 |
| **冷库状态机** | `ledger_items` 使用 `active` / `superseded` / `retracted` / `expired` 四态与单后继唯一索引（`ux_ledger_one_successor`）；旧记录留在 `ledger_fts` 供 `--include-history` 审计，默认查询硬过滤 `status = 'active'` 并叠加 `0.5^(age_days / H)` 指数半衰期衰减 |
| **原文凭证** | `receipts.py` 零 LLM 实时扫描本地 Antigravity / Claude Code / Codex CLI 及通用 JSONL 日志，输出 `@receipt:<harness>:<session>:L<line>` 坐标 |
| **四维策略引擎** | 按 6 类角色 Profile 联合评估准确度（`A`）、心流（`F`）、可避免载荷（`W5`）与空闲热冷窗（`0 / 300 / 360` 秒） |
| **多模态瘦身（`slim`）** | 内置零素材 `--simulate` 四模态估算器，以及将多张本地截图缩放拼为单张视觉可辨的有损 WebP Q80 / JPEG 接触表（默认只印匿名编号 `#01` 防泄露原文件名） |
| **MCP 契约** | 遵循 MCP `2024-11-05`（二进制 stdio 同时支持 NDJSON 与 `Content-Length` 分帧），收敛为 6 个正交工具 |

---

## 深度文档与隐私边界

<div align="center">
<img src="assets/workbench_sketch.jpg" alt="钢笔水彩工作台俯视图：胶片与剪刀、四宫格缩略图、牛皮纸笔记本与黄铜钥匙" width="520" />
</div>

### 深入阅读

- **完整技术复算长文**：[`docs/why-1m-context-burns-2-5tb-bandwidth.md`](docs/why-1m-context-burns-2-5tb-bandwidth.md) — 四大模态（文字/图片/视频/音频）Token 与字节公式、主流 Harness 默认设定、单人 2.5 TB 四重乘法复算与 `O(n²)` 推导、Prompt Cache 热冷窗法则，以及 6 条可落地的止血方案。
- **在线手绘互动阅读版**：[打开插画互动版长文](https://study.pekingsurfskate.cn/articles/bandwidth-2-5tb/)（含手绘水彩插画与四模态交互计算器）。
- **团队级会话交接与记忆治理标准 v1.1**：[`docs/handoff-governance-v1.1.md`](docs/handoff-governance-v1.1.md) — 完整四维判定流、六类角色 Freeze Zone、8+2 项 `/compact` 门禁、`ledger_items` / `ledger_fts` / `handoff_heads` 状态机细节、G1–G5 门禁、CLI ↔ MCP 参数对照表、七项验收场景与可直接贴进 `AGENTS.md` 的治理条款。

### 隐私与网络边界

- **本地优先存储**：核心记忆库（`.handoff-mem/memory.sqlite3`，WAL 写入期间伴生 `-wal`/`-shm` 临时文件）与交接快照默认保存在本地工作区，核心功能不依赖任何远程记忆服务。
- **零云端遥测**：不采集或上传使用统计、分析事件与崩溃报告。
- **显式网络边界**：仅在 Antigravity 环境下显式使用 `--spawn`（且配置了本机回环 Language Server 环境变量）时，才会向本机回环地址发起建窗请求；通过 MCP 工具返回给宿主客户端的数据，其后续网络传输遵循宿主客户端自身的隐私与网络策略。
- **无需独立守护进程**：stdio MCP 进程由宿主客户端按需拉起与托管。
- **凭据安全提醒**：工具内置最佳努力凭据模式扫描用于辅助拦截，但**切勿将密码、API Key 或私密 Token 写入交接单或冷记忆**，分享给模型或他人前请人工复核内容。

### 社区致谢与开源协议

- **友情链接**：[![LINUX DO](https://img.shields.io/badge/LINUX%20DO-%E5%BC%80%E6%BA%90%E7%A4%BE%E5%8C%BA-1F2328?style=flat-square&logo=linux&logoColor=white)](https://linux.do/) — 感谢 [LINUX DO](https://linux.do/) 社区（`https://linux.do/`）的技术分享与开源交流氛围。
- 感谢 [`thedotmack/claude-mem`](https://github.com/thedotmack/claude-mem)、[`alexknowshtml/claude-auto-handoff`](https://github.com/alexknowshtml/claude-auto-handoff) 和 [`nanafy/memhole`](https://github.com/nanafy/memhole) 在 Agent 记忆与交接方向上的开源实践。
- 本仓库全部公开源码基于 [MIT License](LICENSE) 发布，欢迎提交 Issue、PR 与新的 Harness 适配器。
