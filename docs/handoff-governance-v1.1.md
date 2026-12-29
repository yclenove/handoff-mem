# 分角色 × 分工作 × 缓存感知的会话交接与记忆治理标准 v1.1

> **适用范围**：多窗口 AI 编程代理、总控编排会话、视觉/多模态工作台、内容创作代理、线上运维排障代理、独立盲审质检代理。  
> **参考实现**：[`handoff-mem`](https://github.com/yclenove/handoff-mem)（纯 Python 3.9+ 标准库核心 CLI + MCP `2024-11-05` 6 工具 stdio 服务 + SQLite WAL/FTS5 状态机冷库）。  
> **版本演进（v1.0 → v1.1）**：在原「准确度 × 心流 × 多模态字节 `W5`」三维治理架构基础上，正式并入第四维 **Prompt Cache 热冷窗启发式（内置 TTL `0 / 300 / 360` 秒，可配置）**，将 6 类角色标识、冷库表结构（`ledger_items` / `ledger_fts` / `handoff_records` / `handoff_heads`）、指数衰减公式与 `handoff-mem` 实现逐项对齐。

---

## 0. 总纲：把会话窗口从「记忆仓库」降级为「工作台」

> **会话窗口是临时工作内存，不是永久记忆数据库。换窗的本质不是清空历史，而是以最低成本重建一个更准确、更干净的工作状态。**

六条架构铁律：

| 编号 | 强制原则 | 工程含义 |
|---|---|---|
| **P01** | 准确度有不可突破的底线 | 不得为了省 Token 或省流量而丢失拍板、红线与关键证据 |
| **P02** | 心流有明确保护期 | 不在原子工作单元（Freeze Zone）中途强行打断换窗 |
| **P03** | 流量按真实载荷治理 | 不用 Token 占比代替网络字节；用 `W5` 衡量未来可避免浪费 |
| **P04** | 缓存热窗尽量护，冷窗顺手换 | 热窗内不因软阈值主动打碎前缀缓存；超 TTL 后缓存已可能自然失效，顺手换窗几乎无额外缓存惩罚 |
| **P05** | 记忆必须有权威真相源 | 聊天记录和模型摘要不是最终真相；冷库默认只召回 `active` 状态机记录并辅以原文凭证 |
| **P06** | 所有阈值必须多信号联动 | 禁止仅凭固定轮次、固定 MB 或固定分钟机械换窗（硬容量溢出与独立性污染除外） |

### 三种动作的严格边界

| 动作 | 含义 | 是否丢失上下文 | 适用场景 |
|---|---|---|---|
| **局部瘦身 `TRIM`** | 外置长日志、缩图/拼接触表、摘除旧媒体重放 | 原则上不损关键事实（图片缩放/有损编码须满足当前任务可读性） | 黄区首选（优先于换窗） |
| **受控压缩 `COMPACT`** | 对低风险纯文本历史做可校验的摘要重编码 | 有损，必须通过 8 项门禁 + 遥测完整 + 可观测校验 | 仅限 `coding` / `orchestrator` 纯文本黄区且连续次数 `== 0` |
| **硬切交接 `HANDOFF`** | 过 G1–G5 门禁生成 ≤150 行热交接单，新窗从权威源恢复 | 有控舍弃旧噪声，锁定核心状态 | 红区、语义污染、盲审隔离、冷窗顺手换 |

> **优先级不是机械的 `TRIM → COMPACT → HANDOFF`。** 一旦发生决策污染、现网状态过期、盲审隔离失效或文学创作防抹平，直接跳过 `/compact` 进入受控交接。

---

## 1. 第一性原理：四维决策引擎（`A × F × W5 × C`）

任何一次“继续留窗”还是“现在换窗”的判断，本质上是在四维约束下比较预期损失：

```text
继续留窗损失 = 上下文衰减与漂移损失 + 历史/状态污染损失 + 未来无效媒体上行成本
换窗迁移成本 = 冷启动重建税 + 缓存失配风险(热窗高 / 冷窗低) + 心流断裂税 + 遗漏风险
```

只有当 **继续留窗损失 > 换窗迁移成本**，或触发准确度/容量/隔离硬红线时，才执行换窗。

### 四维定义

| 维度 | 符号与核心变量 | 衡量目标 |
|---|---|---|
| **准确度** | **`A` (`U, U3, N, D, K, Age, Changed`)** | 有效上下文占比、3 步预测占比、有效交互数、已确认事实漂移、连续压缩次数、动态状态新鲜度 |
| **心流保护** | **`F` (`Freeze`)** | 当前是否处于不可打断的原子工作单元（跨文件重构中途、逐字改稿、未获回执的外部变更） |
| **多模态网线字节** | **`W5` (`B10, M, Me, W5`)** | 最近 10 分钟上行、驻留媒体数、按传输方式折算的重传当量 `Me`、**未来 5 步可避免上行 `W5`** |
| **Prompt Cache 热冷窗** | **`C` (`idle_sec, cache_ttl_sec`)** | 按本地空闲时长对比角色缓存 TTL（内置 `0 / 300 / 360` 秒，可配置）估算缓存冷热态 |

> **关于缓存估算的边界**：缓存冷热状态由客户端空闲时长与角色配置阈值本地估算，用于给出换窗时机建议，并不代表供应商侧一定命中缓存，也不承诺固定折扣比例。  
> **为什么强调 `W5` 而不是累计流量？** 已经传出去的 500 MiB 是沉没成本；如果后续只需再跑 1 轮收尾，或者已通过可靠 `file_id` 复用，就不应机械换窗。`W5 = max(0, 保持现状未来5步上行 - 清理后未来5步上行 - 交接加载上行)`。

### 四维联合决策流（区分 `Zone` / `Action` / `Phase`）

实现中的三组枚举严格分离：
- **`Zone`**：`GREEN` / `YELLOW` / `RED` / `BLOCKED` / `UNKNOWN`
- **`Action`**：`KEEP` / `TRIM` / `COMPACT` / `HANDOFF`
- **`Phase`**：`WORKING` / `WATCH` / `HANDOFF_DUE` / `WAIT_SAFE` / `BLOCKED` / `CLOSE`

```text
评估当前会话 (handoff-mem status / MCP session_status)
│
├─ [1] 独立盲审 (role == critic)？
│      ├─ 已污染 (review_contaminated) → Zone=RED, Phase=HANDOFF_DUE, Action=HANDOFF（立即作废新开）
│      ├─ 已封存 (review_sealed)       → Zone=GREEN, Phase=CLOSE, Action=HANDOFF（正常退役，严禁复用）
│      └─ 未污染且未封存               → 进入下方常规评估（始终 0 历史隔离）
│
├─ [2] 确认版本/状态污染且无法隔离 (fresh_r)？
│      ├─ Freeze == true  → Zone=RED, Phase=WAIT_SAFE, Action=KEEP（保检查点/标 UNKNOWN 后交接）
│      └─ Freeze == false → Zone=RED, Phase=HANDOFF_DUE, Action=HANDOFF（跳过 /compact 直接切净窗）
│
├─ [3] 关键事实冲突未解决 (critical_fact_conflict)？
│      └─ 是 → Zone=BLOCKED, Phase=BLOCKED, Action=KEEP（暂停依赖执行，先回权威源核实）
│
├─ [4] 硬容量上限或硬红线？（U >= 100% / next_step_exceeds_capacity / compact >= 2 且有剩余工作 / text_r / payload_r）
│      ├─ Freeze == true  → Zone=RED, Phase=WAIT_SAFE, Action=KEEP（停开新原子，收尾留检查点后交接）
│      └─ Freeze == false → Zone=RED, Phase=HANDOFF_DUE, Action=HANDOFF（绝不降级返回 GREEN 或硬塞 TRIM）
│
├─ [5] 缓存冷窗顺手换 (cold_opportunistic：cache_state == cold 且 U >= u_y 且未锁)？
│      └─ 是 → Zone=YELLOW, Phase=WATCH, Action=HANDOFF
│             （reason_code: COLD_CACHE_OPPORTUNISTIC_HANDOFF，优先于黄区局部瘦身，趁冷窗直接重建净窗）
│
├─ [6] 黄区软压力（fresh_y / payload_y / text_y / compact == 1）？
│      ├─ Freeze == true        → Zone=YELLOW, Phase=WATCH, Action=KEEP（不打断心流）
│      ├─ payload_y 或 fresh_y  → Zone=YELLOW, Phase=WATCH, Action=TRIM（slim 接触表 / 外置日志 / 刷新实时态）
│      ├─ 缓存热窗 (warm < TTL) → Zone=YELLOW, Phase=WATCH, Action=KEEP（WARM_CACHE_PROTECTED，尽量保护前缀缓存）
│      ├─ 通过 8 项 Compact 门禁（纯文本 + 角色允许 + 遥测完整 + 可观测）→ Zone=YELLOW, Phase=WATCH, Action=COMPACT
│      └─ 否则 → Zone=YELLOW, Phase=WATCH, Action=KEEP（静默准备交接草稿）
│
├─ [7] 核心遥测缺失 (required_signals_unknown == true)？
│      └─ Zone=UNKNOWN, Phase=WATCH, Action=KEEP（保守治理，严禁虚报 GREEN 或批准有损 /compact）
│
└─ [8] 所有压力尺正常 → Zone=GREEN, Phase=WORKING, Action=KEEP
```

---

## 2. 六类角色差异化策略与统一阈值表

会话策略按**当前任务形态**选择，不按人员头衔写死。混合任务在切阶段时切换对应 Profile（代码同时兼容 `control / code / review` 等别名自动映射至标准名）。

### 2.1 六类角色统一阈值主表（与 `src/handoff_mem/policy.py` 逐项对齐）

表内 `黄 / 红` 均为多信号联动基准值，须代入下方联动公式计算，**不得凭单项数值（如单看 `U >= 78%`）孤立判定**。

| 角色 Profile | 优先级 | `N` 轮次黄/红 | `U` 上下文黄/红 | `B10` 黄/红 (MiB) | `Me` 媒体当量黄/红 | `W5` 黄/红 (MiB) | 动态状态 TTL | 内置缓存 TTL | `/compact` 策略 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| **`orchestrator`**（总控统筹） | `A>F>C` | 24 / 50 | 45% / 68% | 12 / 48 | 2 / 5 | 4 / 16 | 8 小时 | 360s（保护热窗） | 8 门禁受控最多 1 次 |
| **`coding`**（重代码工程） | `F>A>C` | 32 / 75 | 58% / 78% | 32 / 128 | 4 / 10 | 8 / 32 | 4 小时 | 300s（保护热窗） | 8 门禁受控最多 1 次 |
| **`visual`**（视觉/3D/视频） | `C>A>F` | 6 / 18 | 32% / 58% | 24 / 96 | 2 / 5 | 8 / 32 | 2 小时 | 300s（保护热窗） | **严格禁止** |
| **`writing`**（文学/文案/课程） | `F>A>C` | 45 / 100 | 62% / 82% | 8 / 32 | 2 / 5 | 2 / 8 | 24 小时 | 300s（保护热窗） | **严格禁止** |
| **`ops`**（线上运维与排障） | `A>F>C` | 10 / 25 | 35% / 55% | 12 / 48 | 1 / 3 | 4 / 16 | **60 秒** | 300s（**不保热窗**） | **严格禁止** |
| **`critic`**（独立盲审质检） | `A>C>F` | 1 / 2 | 35% / 60% | 16 / 64 | 2 / 5 | 4 / 16 | 30 分钟 | **0s（禁用）** | **严格禁止** |

### 2.2 多信号联动判定公式

- **文本黄区 `TY`**：`U >= u_y` 且 (`N >= n_y` 或 `U3 >= u_r` 或 `D >= 1`)
- **文本红区 `TR`**：`U >= u_r` 且 (`N >= n_r` 或 `U3 >= 95%` 或 `D >= 1`)
- **载荷黄区 `PY`**：(`B10 >= b_y` 或 `Me >= m_y`) 且 `W5 >= w_y`
- **载荷红区 `PR`**：(`B10 >= b_r` 或 `Me >= m_r`) 且 `W5 >= w_r` 且无法通过局部瘦身消除浪费
- **新鲜度黄区 `FY`**：依赖动态状态 且 (`Age >= ttl_s` 或 `Changed == true` 或未核实的跨日状态)
- **新鲜度红区 `FR`**：依赖动态状态 且 (确认版本污染 或 重验失败且旧历史无法隔离 或 重读权威源后仍漂移)
- **硬容量 / 完整性红区**：`U >= 100%` 或 `next_step_exceeds_capacity`（先于常规组合评分拦截）、关键红线经复核遗漏、连续 `compact >= 2` 且有剩余工作、盲审独立性被破坏。

### 2.3 六类角色专属护栏与 Freeze Zone

| 角色 | 原子工作单元（Freeze Zone） | 安全检查点闭环标准 | 专属记忆与检索约束 |
|---|---|---|---|
| **`orchestrator`** | 连续拍板、跨部门派单未确认接收 | 决策 ID + 负责人 + 接收状态明确 | 只留战略目标/拍板/依赖/阻塞；禁塞构建长日志与原图 |
| **`coding`** | 跨文件接口迁移、签名未同步、测试运行中 | 工作树/未提交改动、关键符号+哈希、测试状态落盘 | 代码检索配置 `code_search_disable_rerank=True`；路径+符号为主定位 |
| **`visual`** | 镜头 A/B 对比中、问题未绑定时间码 | 接触表路径 + 镜头时间码 + 素材版本与哈希已落盘 | 先文本索引→再视觉可辨的接触表代理图→最后局部原图；严禁用有损缩图验透明通道/像素细节 |
| **`writing`** | 逐字调句、节奏/押韵比较、候选稿未定 | 当前段落 + 锁定范围 + 逐字正反原文样本已保存 | **严格禁止 `/compact`**；换窗配置 `preserve_verbatim_anchors=True`，保留逐字正反样本 |
| **`ops`** | 外部变更已发出、等待回执/回滚状态 | 已获回执，或明确标 `UNKNOWN` 且**禁止自动重试** | 动态状态 60 秒硬 TTL；实时态优先于热缓存；生产写操作前强制重查现网 |
| **`critic`** | 独立判断未封存、证据未绑定条款 | 审核结论已封存（或污染事件已封存并废弃窗口） | 配置 `isolate_context=True`，不继承创作者对话、辩解与预期答案 |

---

## 3. 按 Harness 能力适配与 `/compact` 门禁

同一产品在不同版本或网关下传输行为可能大相径庭，策略应基于**已验证的能力档案（Harness Capability Profile）**，而非宣传文案。

### 3.1 媒体重传风险当量 `Me`（不叠乘优惠）

| 附件传输机制 | 单件 `Me` 权重 | 启用前提 |
|---|---:|---|
| 原始内联发送 / 行为未知 | `1.0` | 默认保守值 |
| 已验证本地预处理（实际字节显著下降） | `0.5` | 质量满足当前任务要求 |
| 已验证可靠服务端句柄（`file_id` / `file_uri`） | `0.125` | 实测后续请求不再内联重传原件 |
| 已从活跃历史中真实移除 | `0` | 不再进入后续请求体 |

> `Me` 是网线重传风险当量，不能替代对视觉 Token 费与多版本图片混淆的独立检查。真实 `B10` 和 `W5` 始终优先于折算值。

### 3.2 六大 Harness 零侵入适配矩阵

`handoff-mem install --target <harness>` 采用**零侵入策略**，绝不向用户项目子目录自动写入 `CLAUDE.md`，也不擅自覆写用户现有全局配置文件：

| Harness | `install` 实际行为 | 适配特性与配置要点 |
|---|---|---|
| **Antigravity** | 安装 `SKILL.md` 至 `~/.agents/skills/handoff-mem/SKILL.md`，并打印 `mcp_config.json` 片段 | 支持解析 `transcript_full.jsonl`；可选 `--spawn` 仅在显式配置本机回环 Language Server 环境变量时尝试创建新窗，否则退回输出 Single-Line Pointer Seed |
| **Claude Code** | 打印配置片段（不直接修改全局文件） | **拆成两步配置**：① MCP 通过 `claude mcp add handoff-mem -- handoff-mem-mcp`（或项目 `.mcp.json`）注册；② `~/.claude/settings.json` 仅放 `PreCompact` / `Stop` / `SessionStart` Hooks（SessionStart 检索默认 `--max-chars 9000` 防超限截断） |
| **Codex CLI** | 打印 `config.toml` 配置片段 | 注册 `[mcp_servers.handoff_mem]` 并提供可配置的 `model_auto_compact_token_limit = 272000` |
| **Cursor** | 在当前工作区写入 `.cursor/rules/handoff-mem.mdc`（若已存在默认跳过，加 `--force` 覆盖） | 配合 stdio MCP 配置与 `New Chat` 交接工作流 |
| **Cline** | 打印 `.clinerules/handoff-mem.md` 规则片段 | 6 个正交 MCP 工具保持轻量 Schema 占用 |
| **OpenCode** | 打印 `opencode.json` MCP 片段 | 直连 stdio MCP，无需独立常驻后台守护进程 |

### 3.3 `/compact` 的五大失真风险与 8+2 准入门禁

`/compact` 是**语义有损编码**，最易吞掉五类信息：① 精确路径/端口/数值；② 否定红线的“禁止”语义；③ 否决方案的排除理由；④ 逐字语气样本；⑤ 未确认外部操作的 `UNKNOWN` 状态。

**允许执行一次主动 `/compact` 必须同时满足以下 8 项检查（与 `evaluate_compact_guard()` 逐条一致）+ 2 项前提**：

**8 项核心检查：**
1. **`1_pure_text_work`**：当前为纯文本工作（`media_count == 0` 且无内联媒体）；
2. **`2_role_allows_compact`**：当前角色允许压缩（仅 `coding` 或 `orchestrator`；`visual` / `writing` / `ops` / `critic` 严格禁止）；
3. **`3_yellow_zone_not_red`**：当前处于 `YELLOW` 黄区（绝非 `RED` 或 `BLOCKED`）；
4. **`4_no_drift_conflict_or_stale_state`**：无未解决的事实漂移、关键冲突、版本污染或过期动态状态；
5. **`5_safe_checkpoint_not_frozen`**：不处于 Freeze Zone 且已具备安全检查点（`checkpoint_ready == True`）；
6. **`6_params_and_locators_externalized`**：精确参数、版本与文件定位已外置（`params_externalized == True`）；
7. **`7_decisions_and_redlines_externalized`**：锁定决策、否决项与禁止红线已外置（`facts_externalized == True`）；
8. **`8_fresh_compact_chain_and_confirmed_ops`**：连续压缩次数 `compact_count == 0` 且不存在未确认的外部操作（`unconfirmed_external_ops == False`；连续压缩 ≥ 2 次必须改用结构化 `HANDOFF`）。

**2 项硬前置条件：**
- **核心遥测完整**：`required_signals_unknown == False`（遥测缺失时严禁批准有损 `/compact`）；
- **压缩结果可观测**：当前 Harness 能力档案满足 `compact_observable == True`（无法核验压缩后内容的客户端优先改用结构化 `HANDOFF`）。

---

## 4. 「热—温—冷」三层防失真记忆协议

| 层级 | 载体 | 定位与规模约束 | 防失真核心机制 |
|---|---|---|---|
| **热记忆 Hot** | 活体交接单 `.handoff-mem/hot/<scope>/<task_id>/CURRENT.md` | 新窗默认加载；**硬上限 ≤150 行、≤12 KiB UTF-8** | 强制区分已确认/未确认、唯一 `Next Step`、对最终渲染正文过 G1–G5 门禁 |
| **温记忆 Warm** | 工作区权威文件（Spec / 锁稿 / 接触表 / Diff / 本地 JSONL） | 外置真相源，按文件定位符按需读取 | 路径 + SHA-256 + 符号/时间码定位，绝不整包灌进聊天 |
| **冷记忆 Cold** | 单个 SQLite 数据库（启用 WAL 模式与外部内容 FTS5）`.handoff-mem/memory.sqlite3` | 跨会话长期组织记忆（WAL 运行期间伴生 `-wal`/`-shm` 临时文件） | **4 态状态机 + 唯一单后继替代链 + 默认 `active` 硬过滤 + 指数半衰期衰减** |

### 4.1 外部真相源优先级（热/温/冷冲突裁决）

- 组织拍板 → 经批准的决策文档；
- 当前代码状态 → 实际 Git 工作树与磁盘文件；
- 生产环境状态 → 当前实时观测与执行回执；
- 当前锁稿 → 受控原文版本（绝非摘要）；
- 审片结论 → 绑定版本哈希与时间码的接触表。

冲突时永远回查该类型事实的第一权威源，不得简单以“聊天里最新一句”为准。

### 4.2 热交接单必填结构（≤150 行）

1. 元数据头（`handoff_id / scope / task_id / role / revision / source_session / authority_ref`）
2. 当前使命（`goal`）
3. **Verified Live Facts** 与当前进度（已完成 / 进行中 / 阻塞）
4. **Locked Decisions**（不可变拍板：ID + 结论 + 批准人 + 依据）
5. **Rejected Options & Why**（已否决死路 + 原因 + 重开条件）
6. **Prohibitions**（保留原始否定语义）
7. **External Operations**（标注 `SUCCESS / FAILED / UNKNOWN`，`UNKNOWN` 禁止自动重试）
8. **File Locators**（关键文件路径 + 用途/符号）
9. 口头偏好与逐字风格锚点（搭配换窗前 10 秒确认卡，未确认项单列，绝不自动升级为永久冷记忆）
10. **唯一 Next Step**

> 禁止使用“同上”“如前文所述”等旧窗依赖表达；对必保关键项（未确认操作、禁止事项、有效锁定决策、唯一 Next Step）严禁隐式截断；**严禁在交接单或冷库中写入密码、API Key、私钥或 Token**（工具内置最佳努力凭据扫描辅助拦截，用户仍须复核待分享内容）。

### 4.3 冷记忆防废方案复活状态机（与 `src/handoff_mem/cold_db.py` 逐项一致）

```text
                       原子替代 (supersedes_id，唯一单后继约束)
                ┌──────────────────────────────────────────┐
                │                                          ▼
           ┌────────┐ ─── 显式撤回 (retract) ───────▶ ┌────────────┐
           │ active │                                 │ superseded │
           └────┬───┘                                 └────────────┘
                │                                     ┌────────────┐
                └──────── 超过 expires_at ──────────▶ │ retracted  │
                                                      └────────────┘
                                                      ┌────────────┐
                                                      │  expired   │
                                                      └────────────┘
```

核心数据表与防复活约束（均落于 `.handoff-mem/memory.sqlite3`）：

1. **核心表结构**：
   - **`ledger_items`**：记录五类条目（`decision` / `dead_end` / `preference` / `fact` / `handoff`），状态枚举严格限定为 **`active` / `superseded` / `retracted` / `expired`**；
   - **`ledger_fts`**：基于 `content='ledger_items', content_rowid='id', tokenize='unicode61'` 的外部内容 FTS5 索引（仅在 `title / body / topic_key / scope` 变更时由列限定触发器同步，状态更新不放大写盘），检索时叠加 CJK 2-gram `LIKE` 混合召回避免中文短词漏召；
   - **`handoff_records`** 与 **`handoff_heads`**：持久化不可变快照元数据、SHA-256 摘要以及 `(scope, task_id)` 权威版本指针（防版本回退）。
2. **单后继线性替代链**：通过唯一部分索引 **`ux_ledger_one_successor`**（`UNIQUE ON ledger_items(supersedes_id) WHERE supersedes_id IS NOT NULL`）与 `WHERE id = ? AND status = 'active'` 原子 CAS 更新，在数据库层保证同一前驱最多被替代一次、历史链不分叉。
3. **默认检索硬过滤 + 显式历史追溯**：历史记录保留在 `ledger_fts` 中以便显式传入 `--include-history` / `include_history=true` 时审计溯源；**默认检索硬性附加过滤条件**：
   ```sql
   WHERE l.status = 'active'
     AND (l.expires_at IS NULL OR l.expires_at > :now)
     AND NOT EXISTS (SELECT 1 FROM ledger_items newer WHERE newer.supersedes_id = l.id)
   ```
   确保 `superseded` / `retracted` / `expired` 记录绝不会因篇幅更长或关键词更多而在默认召回中复活。
4. **指数半衰期时间衰减**：
   $$\text{decay} = 0.5^{\,\text{age\_days} / H}$$
   内置默认半衰期 `H`：`dead_end` 365 天、`decision` / `preference` 180 天、`fact` 30 天、`handoff` 14 天（均支持按条覆盖）。
5. **零 LLM 实时原文凭证（Live JSONL Receipts）**：由 `src/handoff_mem/receipts.py` 直接流式扫描本地 Antigravity、Claude Code、Codex CLI 及通用 JSONL 会话日志，不另建冗余 `receipts` 表，默认过滤宿主注入噪声（`kind='conversation'`），返回逐字引文坐标 **`@receipt:<harness>:<session>:L<line>`**（例如 `@receipt:claude-code:a1b2c3d4:L42`），并支持按 `<file_path>:<line_number>` 展开前后原文上下文。

---

## 5. 五项交接门禁（G1–G5）与发布一致性协议

任何一次正式交接必须对**最终渲染正文**全部通过五项门禁，缺一不可：

- **G1 身份与预算**：`scope / task_id / role` 合法；行数 `≤ 150`、字节 `≤ 12 KiB`；最佳努力凭据扫描 0 命中。
- **G2 决策与红线**：全部 `Locked Decisions` 完整；关键否决项附带理由；禁止事项保持原否定语义；无 `superseded` 事实混入有效集合。
- **G3 状态与回执**：至少包含一条已核实进度/实时事实（`live_facts` / `completed` / `in_progress` / `blockers`）；外部操作均有状态回执或明确标 `UNKNOWN` 且禁自动重试。
- **G4 证据可定位**：必读文件定位符与权威文档引用完整（开启 `--verify-paths` 时校验文件存在性），不依赖旧窗孤立聊天附件。
- **G5 偏好与下一步**：口头偏好已处理或生成 10 秒确认卡；风格敏感任务带原文锚点；**仅存在一个明确 `Next Step`**。

### 发布顺序与权威指针契约

文件系统与 SQLite 属于两套独立存储介质，不能夸大为单一跨介质原子事务；系统采用**“ColdDB 为权威版本源 + 历史快照不可覆写 + `CURRENT.md` 为可重建派生缓存”**的清晰契约：

1. 规范化输入并校验不可丢关键项 → 渲染最终 Markdown → 对最终文本跑 G1–G5 门禁；
2. 将不可变快照写入 `.handoff-mem/hot/<scope>/<task_id>/snapshots/<handoff_id>.md`（禁止普通重复发布覆写既有历史快照，内容一致视作幂等重试、内容冲突报错）；
3. 在 SQLite `BEGIN IMMEDIATE` 事务内写入冷库记录、`handoff_records` 并推进 `handoff_heads`（禁止版本回退）；
4. 事务提交后从已提交 HEAD 刷新派生入口 `.handoff-mem/hot/<scope>/<task_id>/CURRENT.md`（若 `CURRENT.md` 写入受瞬时占用失败，保持已提交状态并可通过 `repair_current` 重建）；
5. 输出 **Single-Line Pointer Seed** 与可选剪贴板接管提示词（Antigravity 环境传 `--spawn` 时尝试本机回环 RPC 创建新窗，环境不具备时自动降级输出指针）。

---

## 6. 验收场景、CLI/MCP 协议映射与 `AGENTS.md` 速贴条款

### 6.1 七项核心验收场景

1. **纯文本长窗不机械换窗**：`writing` 角色 110 轮、上下文 31%、`W5 = 0.2 MiB`、零漂移 → `GREEN / KEEP`；
2. **少量轮次视觉载荷失控**：`visual` 角色 5 轮、上下文 18%、内联原图 `B10 = 130 MiB`、`W5 = 210 MiB` 无法本地裁剪 → `RED / HANDOFF`；
3. **可靠 `file_id` 复用不误报**：`visual` 角色 20 张图走已验证句柄（`Me = 2.5`、`W5 = 0.5 MiB`）→ 网络压力尺不触发红区；
4. **代码重构中途触发 Freeze**：`coding` 角色红区且 `Freeze = true` → `Phase=WAIT_SAFE`，停开新原子任务，保检查点后再交接；
5. **热缓存期尽量护缓存 / 冷窗低成本切换**：`coding` 软压黄区且 `idle_sec < 300s` → `Action=KEEP`；当 `idle_sec >= 300s` 且 `Freeze = false` → `YELLOW / HANDOFF`（`COLD_CACHE_OPPORTUNISTIC_HANDOFF`）；
6. **运维旧状态污染**：`ops` 角色动态状态超 60s TTL 或版本变更 → 触发新鲜度预警/阻断，强制重查现网；
7. **冷库废方案永不复活**：`ledger_items` 中旧记录被原子替代为 `superseded` 后，默认检索仅返回 `active` 新记录；加 `--include-history` 才可追溯旧版本。

### 6.2 MCP 协议与 CLI ↔ MCP 参数对照

`handoff-mem-mcp`（或 `handoff-mem mcp`）遵循 **MCP 协议 `2024-11-05`**，通过二进制 stdio 同时兼容逐行 NDJSON 与 `Content-Length` 分帧，严格暴露 **6 个正交工具**：

| 治理环节 | CLI 子命令 | MCP 工具 | 常见参数名对照（CLI → MCP） |
|---|---|---|---|
| 初始化与环境检查 | `init` / `doctor` / `install` | — | `--workspace` / `--db` |
| 四维水位与热冷窗 | `status` | `session_status` | `--turns` → `effective_turns`、`--cache-ttl` → `cache_ttl_sec`、`--fact-conflict` → `critical_fact_conflict` |
| 多模态接触表 / 模拟 | `slim` | —（本地批处理后交路径） | `--simulate` / `--cols` / `--quality` / `-o` |
| L1 检索（默认 `active`） | `search` | `memory_search` | `--topic` → `topic_key`、`--kind` → `kinds[]`、`--include-history` → `include_history` |
| L2 详情与替代链 | `detail` | `memory_detail` | `ids` → `id`/`ids[]`、`--lineage` → `include_lineage`（返回 `body`、`receipt_refs`、`metadata`、`supersedes_id`/`superseded_by`） |
| 写入或原子替代 | `record` | `memory_record` | `--supersedes` → `supersedes_id`、`--topic` → `topic_key`（`kind`: `decision`/`dead_end`/`preference`/`fact`/`handoff`） |
| 零改写原文凭证 | `receipt` | `receipt_search` | `--path` → `paths[]`（输出 `@receipt:<harness>:<session>:L<line>`；CLI `--zoom` 接收 `<file_path>:<line_number>`） |
| 过 G1–G5 门禁交接 | `handoff` | `handoff_create` | `--decision` → `locked_decisions`、`--locator` → `file_locators`、`--fact` → `live_facts` |

### 6.3 可直接写入项目 `AGENTS.md` 的治理条款

```markdown
## Session & Memory Governance (v1.1)

1. Treat chat sessions as disposable workbenches, not long-term databases.
2. Declare the active role profile (`orchestrator | coding | visual | writing | ops | critic`).
3. Never switch windows on a fixed turn count alone; evaluate Accuracy (A), Flow (F),
   Avoidable Wire Payload (W5), and Prompt Cache Thermal Window (C, built-in TTL 0/300/360s).
4. Hold warm cache (<TTL) during soft yellow pressure when healthy; prefer opportunistic
   handoffs once idle exceeds cache TTL and Freeze Zone is clear.
5. Never interrupt an active Freeze Zone; checkpoint safely first.
6. Externalize heavy media and long logs; prefer `handoff-mem slim` WebP contact sheets,
   verified file handles, or isolated subagents over repeated inline Base64 uploads.
7. Treat `/compact` as lossy: require all 8 compact-guard checks, complete telemetry, and
   observable compaction; strictly forbid on `writing`, `visual`, `ops`, and `critic`.
8. Keep Hot Briefs <=150 lines / 12 KiB, pass G1–G5 on rendered output, and lock 1 Next Step.
9. Cold SQLite (`ledger_items`) defaults strictly to `status = 'active'`; superseded,
   retracted, and expired records never enter active recall unless `--include-history` is set.
10. Add `.handoff-mem/` to `.gitignore`; never place credentials or tokens in handoffs or cold memory.
```
