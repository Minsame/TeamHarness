# TeamHarness 技术方案（个人金库版）

> 本文描述**当前代码实际实现**的架构与约定。设计推导、决策记录与验收标准见 `REDESIGN_PERSONAL_VAULT.md`；两者冲突时以代码与本轮的 `REDESIGN_PERSONAL_VAULT.md` §11 实施状态为准。

## 1. 定位与目标

把散落在各个编码软件与各台电脑里的开发经验（规则、踩坑、项目档案）收进一个由 Git 托管的**个人金库（vault）**，解决三件事：

1. **换账号 / 换电脑不用重建上下文**：vault 拉下来即带本体背景、项目续接简报与统一资产索引。
2. **经验可沉淀、可去重、可回测**：服务端夜间读取快照做确定性预筛与模型判定，第二天客户端合入。
3. **离线优先**：注入、编辑、开发全程只读本机文件，不依赖服务端在线。

范围边界（明确不做的事）：

- **不存对话原文**，只存从对话里提炼出的规则 / 踩坑 / 场景、项目决策与待办。
- **不做常驻同步守护**，同步只在换机 `bootstrap`、手动/收尾 `harness sync`、可选每日定时三个时刻发生。
- **服务端不回写仓库**，只往 `distilled/` 写分析产物，由客户端显式 `adopt` / `dossier --apply` 落地。
- **不做多人共仓的团队协作**：旧团队链路（team / comm / 影子通信 / A2A 发现）保留代码但默认停用。

## 2. 总体架构

```
编码软件（Trae / Claude Code / Cursor / Codex / Windsurf …）
        │ ①物化：读 harness/ 副本    ②每轮注入：inject / MCP get_context
        ▼
本机机关目录（%APPDATA%/harness，HARNESS_HOME 可覆盖）
  ├─ profiles/<account>/profile.json   # 账号、device_id、vault 路径
  ├─ active-account                    # 当前激活账号
  └─ profiles/<account>/context.md     # 上下文快照
        │
        ▼
vault 仓库（本机磁盘 = 写时权威）
  ├─ MEMORY.md / INDEX.md
  ├─ harness/{rules,memory,skills,tools,prompts}/
  ├─ projects/<项目>/{rules,gotchas,scenarios,docs}/
  ├─ secret/（永不入库）
  └─ distilled/（服务端产物，不入库）
        │
        │ harness sync（git fetch / merge 本机赢 / push）
        ▼
Git 远端（家里常开主机上的 Gitea；私有网 / 隧道访问）
        │
        │ 服务端只读快照：harness analyze / harness dossier
        ▼
distilled/manifest.json、distilled/<run_id>/run.json、distilled/pending/、
distilled/projects/<项目>/dossier/、distilled/backup/<ts>/
        │
        │ 客户端 harness adopt / harness dossier --apply
        ▼
写回本机 vault（提交与推送仍由客户端决定）
```

核心原则：**本机磁盘是唯一权威**；仓库文件即真相，不引入关系库承载金库数据；服务端产物全部是建议，不采纳就不生效。

## 3. 身份与本机目录

- `account`：账号名 → `paths.account_slug()` 生成目录名；折叠改变原名时追加短哈希，避免 `a/b` 与 `a-b` 合流。
- `device_id`：每个 profile 生成一次后固定；`bootstrap --device-id` 可显式迁移。
- 机关目录：Windows `%APPDATA%\harness`、macOS `~/Library/Application Support/harness`、Linux `$XDG_CONFIG_HOME/harness`（缺省 `~/.config/harness`）；环境变量 `HARNESS_HOME` 整体覆盖（测试与便携模式依赖它）。
- vault 与机关目录物理分离：vault 会 clone / push，身份与凭据不随仓库走。
- 本机默认 vault 落盘目录由 `bootstrap.default_local_root(account)` 决定，`login --local-root` / `bootstrap --local-root` 可显式指定。

## 4. vault 仓库布局与资产规范

```
<vault>/
├── MEMORY.md                      # 本体背景（身份、偏好、长期上下文）
├── INDEX.md
├── harness/{rules,memory,skills,tools,prompts}/   # 全局分区，物化到软件记忆目录；memory/ 为个人档案 M0xx（与规则同级）
├── projects/<项目>/
│   ├── rules/      R 编号：项目内规则（可加严抽象规则，不可放宽）
│   ├── gotchas/    G 编号：踩坑实例（带复现步骤）
│   ├── scenarios/  S 编号：可回测场景（trigger_context / expected_behavior）
│   ├── docs/       overview.md / decisions.md / todo.md（dossier 落地）
│   └── INDEX.md
├── secret/                         # 显式密钥目录，默认 .gitignore 排除
├── distilled/                      # 服务端分析产物与备份（不入库；memory-consolidate/ 为本机整理审计）
├── .harness-cache/                 # 本机派生缓存：injection.md、memory.sqlite3（图谱侧车，可重建，不入库）
└── .teamharness/
    ├── vault.yaml                  # vault 版本与归属账号
    └── sync.log                    # 本机同步日志（本地排除，不进提交）
```

- 资产一个文件一条：`rules/R0xx.md`、`gotchas/G0xx.md`、`scenarios/S0xx.md`，正文带 frontmatter（`id / type / owner / tags / version`，还可带统一元数据 `category / aliases / related`）；个人档案 `harness/memory/M0xx.md` 的 frontmatter 为 `title / category / tags / aliases / related / updated_at / source`（`category`：`preference` 偏好 / `profile` 个人信息 / `context` 近期关注 / `term` 常用语 / `entity` 描述对象），正文一句可执行陈述，`id` 只在文件名。M10 起所有资产还可带事实演化元数据：`status`（`confirmed / inferred / candidate / deprecated`，缺省按 `confirmed`）、`confidence`（0~1，夹取并容错非法值）、`scope`（适用范围列表，如 `coding`、`project:demo`）、`valid_from / valid_to`（YYYY-MM-DD）、`evidence`（观察 / 来源 ID 列表）、`supersedes`（被本条替代的资产 ID 列表）；这些字段参与 `merge_frontmatter` 并集合并（`scope / evidence / supersedes` 仅在有值时输出）。
- 每轮注入只带**索引与摘要**，不带规则正文；模型需要时按索引里的路径读本机文件。
- `.gitignore` 由 `layout.DEFAULT_GITIGNORE` 生成：`secret/`、`sync-conflicts/`、`distilled/`、`.harness-cache/`、`*.local.yaml`。
- 全仓库 LF（`.gitattributes` 的 `* text=auto eol=lf`），JSON 按二进制减少无意义 diff。

## 5. 客户端能力（`server/vault/`）

### 5.1 身份与骨架（M1）

- `harness login <账号> [--vault-url] [--local-root]`：登记或切换激活账号，不拉仓库。
- `harness bootstrap`：六步 — `profile`（创建/复用账号 profile）→ `workspace`（克隆或本地初始化 vault）→ `layout`（补缺骨架，不覆盖已有文件）→ `detect`（探测本机编码软件）→ `materialize`（物化 `harness/`）→ `context`（写上下文快照，含本体背景、项目续接简报、统一资产索引）。
- `harness materialize`：按 `coding_adapters` 探测到的记忆目录写入；默认不覆盖本机被手改过的同名文件（报 conflict），`--force` 覆盖前写 `.bak`；不会改写 `CLAUDE.md` / `.cursorrules`。
- `harness status`：输出账号、device_id、vault、探测到的软件。

### 5.2 同步（M2）

- `harness sync` 五步：预演（diff 统计与重叠数）→ 脏检查（工作区脏则拒绝，不自动 stash）→ fetch（只拉不合）→ 合入 → 提交推送。
- 冲突裁决只有两条：工作区脏不拉；同一文件两侧都改则**本机版本赢**，远端整份写到 `sync-conflicts/<时间戳>/<原路径>`，`sync.log` 记一行。不做文本三方合并。
- 远端删、本地改：保留本地并生成 `<路径>.remote-deleted` 记号。
- 历史合并用 `-s ours`（内容全取本地），合并后重算三点关系；合并提交可推送。
- 失败/冲突/摘要输出都在 `harness sync --json` 的结构化结果里；`sync-conflicts/`、`.teamharness/sync.log`、`.harness-cache/` 与 `distilled/*/` 通过 `.git/info/exclude` 本地排除，不进提交（保留 `distilled/manifest.json` 可随同步传给另一台机器）；同步成功后自动重建本机记忆图谱（失败只记入 `detail.graph`，不阻断同步）。
- 远端基线优先取 `origin/main`（其次 `origin/master`；显式 `--branch` 参数优先），不要求本地分支同名；合并/快进基于该基线，推送只更新 `requests/<device_id>` 或 Fork 请求分支且禁止强制推送。远端只有空提交（服务端空合并）时也按远端领先处理并快进；请求分支已含本地提交不跳过基线更新。

### 5.3 夜间批与合入（M3）

- `harness analyze`：扫描本机 vault 资产 → 确定性预筛（指纹相同判重、相似度低于阈值放过）→ 中间区间交模型判定 → 产出 `distilled/<run_id>/run.json`、`distilled/manifest.json` 与 `distilled/pending/`。
- 五条红线在代码里：枚举外决策、`confidence < 0.75`、`retest = partial`、`verdict = cross` 且要动手、跨项目合并——命中任一进 `pending/` 等人，模型无 `delete` 选项。
- 批次按 commit 冻结、可幂等重跑；无模型配置时降级为「只做确定性预筛，其余转人工」，不整批失败。
- `harness adopt`：读 `distilled/manifest.json`（内联待合入正文，离线可做），先按 `aliases` 识别被吞并的本地旧条目，再新增/替换/删除（删除前备份到 `distilled/backup/<ts>/`）；`--dry-run` 只报告。

### 5.3.1 独立后台同步服务（M7）

- 独立进程、不依赖任何编码软件：只操作 vault 这个 Git 仓库，用 `Windows 任务计划程序（schtasks）` 注册，解释器优先同目录 `pythonw.exe`，不弹控制台窗口。
- `harness service install --mode sync --account <账号> [--delay 60]`：`ONLOGON` 触发，每天开机登录后执行一次 `run_once(sync)`（先等 60 秒让网络就绪）。
- `harness service install --mode nightly --account <账号> --at 03:00 [--env-file <文件>]`：`DAILY` 定时触发，拉取 → 夜间批（有模型走模型，无模型降级预筛）→ 合入清单 → 记忆整理（`consolidate_memories`，消费短期观察为个人记忆 / 关系边）→ 重建图谱 → 回推；`--env-file` 以 `KEY=VALUE` 注入模型配置，已有环境变量不覆盖。
- `harness service run --mode sync|nightly [... --json]`：与计划任务同一个入口（`python -m server.vault.service run ...` 等价）；`status` 列出两个任务是否注册与上次结果，`uninstall` 删除。
- 每次运行追加日志 `%APPDATA%\harness\logs\service.log`、写最近结果 `%APPDATA%\harness\service\last-run.json`；本地未配置远端不算错误（夜间批照常分析并跳过回推），fetch 失败/清单损坏/账号未登录都以明确原因失败退出；记忆整理抛异常或报告 `ok=false` 时 nightly 结果为 `ok=false` 且错误写入 `detail.memory_consolidation`，已落盘变更仍尝试回推。

### 5.3.2 个人档案与个人本体层（M8 / M9）

不只是规则和踩坑，使用者的偏好、个人信息、近期关注、常用语与描述对象也作为结构化资产落库（`harness/memory/M0xx.md`），与规则同级、走同一条链路，并共用同一套元数据与统一资产索引：

- **分类**：`preference` 偏好 / `profile` 个人信息 / `context` 近期关注 / `term` 常用语（术语、缩写、口头禅、行话；标题是说法本身，正文是含义与用法）/ `entity` 描述对象（人物、项目、概念、组织）。
- **统一元数据（`asset_meta.py`）**：规则、踩坑、场景、个人档案的 frontmatter 共用 `title / category / tags / aliases / related`；`aliases` 是别名 / 常用说法，`related` 是关联资产 ID（如 `R010`、`M002`）；个人档案另有 `updated_at / source`。`merge_frontmatter` 统一做并集合并：正文自带 frontmatter 优先，title 依次取 正文 title → 正文一级标题 → 左 → 右 → 兜底，category 依次取 正文 → 左 → 右 → 默认，tags / aliases / related 三方并集去重保序，来源其他字段（id / owner / version 等）保留；三方都没有元数据时不凭空造空 frontmatter。frontmatter 损坏按无元数据处理，不抛异常。
- **写入**：对话中模型实时写文件，或 `harness memory add <陈述> [--title] [--category preference|profile|context|term|entity] [--tags] [--aliases] [--related] [--source] [--json]`；`harness memory list [--category] [--json]` 查看（展示标签 / 别名 / 关联）。内容完全相同的已有条目直接返回已有条目（`created=false`），不重复建文件、不占编号；ID 取现有最大 `M` 号 +1。
- **扫描与清单**：`scan_local` 收录顶层 `harness/memory/*.md`（`kind="memory"`、`project=""`），`ManifestEntry.resolved_path()` 对 memory 返回 `harness/memory/<ID>.md`；物化时随 `harness/memory/` 分区原样复制。
- **统一资产索引**：`resume` 仍把引用拆为 `memories`（kind=memory）与 `rules`（其余）以便分别限额（个人档案默认 20 条，规则默认 8 条，互不挤占），但渲染时合并成按分类分组的「资产（规则与个人档案同级，按分类）」段；分组顺序为个人分类（偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象）→ 自定义分类（字母序）→ 默认类型分组（规则 / 踩坑 / 场景 / 个人档案），组内个人档案在前、其余按类型与 ID。`RuleRef.to_dict()` 增加 `kind_label / category / category_label / tags / aliases / related`；BM25 检索文本纳入标题、别名、标签与正文，可按常用语别名搜到条目。
- **context / inject**：`context` payload 为 `vault-context-v2`，保留 `rule_index / memory_index` 兼容字段并新增 `index: [{category, items}]`，Markdown 顺序为 本体背景 → 续接简报（仅决策 / TODO）→ 统一资产索引（不再单独成「个人档案」段）；`inject` 顺序为 本体背景 → 当前项目（决策 / TODO）→ 统一资产索引，每行格式 `- [分组·类型] ID 标题：摘要（标签：..；别名：..；关联：..） → 路径`（分类名等于类型名时只显示 `[规则]`），超预算从尾部裁剪并注明省略条数，个人分类组优先保留。
- **夜间批升维**：只在同一类资产内部判重（个人档案不与规则/踩坑/场景互相比较，正文再像也不配对），同样按 exact 指纹直接合、相似度 ≥0.6 交模型判 merge/supersede/keep_both/reject；红线不变（置信度 <0.75、retest=partial、cross 且要动手、跨项目合并、缺合并正文 → `pending/`）。新 ID 前缀 `M`、3 位宽；模型只给合并正文时，`_build_entry` 对个人档案走 `ensure_memory_frontmatter`（默认分类 preference）、对规则 / 踩坑 / 场景走 `merge_frontmatter`，把左右两条的 `tags / aliases / related` 取并集并保留分类与来源字段。提示词版本升为 `nightly-v3`，说明常用语 / 描述对象口径与「不写 frontmatter、元数据由系统保留并取并集」。
- **存量口径**：`MEMORY.md` 仍是人工维护的简短常驻摘要（每轮注入的本体背景），`harness/memory/M0xx.md` 放可增删、可合并、可单独引用的结构化条目；跨项目 / 提到顶层仍走人工确认，不自动升维。

### 5.3.3 记忆图谱、短期观察与夜间整理（M10）

在 Vault Markdown + Git 真相层之外增加一个本机派生 SQLite 侧车，不引入 Graphiti 运行时、图数据库、容器或独立查询服务：

- **侧车（`memory_graph.py`）**：数据库固定 `.harness-cache/memory.sqlite3`（可用 `HARNESS_MEMORY_DB` 或 `db_path` 覆盖），存 `nodes / edges / episodes / observations` 与重建元信息；节点由 vault 资产（规则 / 踩坑 / 场景 / 个人档案）和概念节点组成，边覆盖显式 `related / supersedes`、`applies_to / tagged_with` 与夜间模型推断关系。`rebuild_index` 从 vault 全量重建且幂等；`ensure_index` 按 vault 文件签名自动判断是否需要重建。SQLite 打开 / 建表异常时自动隔离为 `memory.sqlite3.corrupt-<时间戳>`（重名追加 `-1` 等后缀）再重建；图谱不可用时 `search_memory / entity_lookup / profile_view` 捕获异常回退到扫描 + BM25（`backend="fallback"` 并带 warning）。
- **元数据与注入**：`meta_fields` 解析 `status / confidence / scope / valid_from / valid_to / evidence / supersedes`；`resume._is_current_asset` 在注入与检索中排除 `deprecated`、已过 `valid_to`、未到 `valid_from` 的条目；`RuleRef.to_dict()` 与 `render_index_line` 输出状态 / 置信度 / 范围 / 有效期，旧条目仍可从文件与时间线查询。`memory.add_memory` 去重时跳过 `deprecated`；`update_memory_fields` 的 `scope` 与已有值取并集。
- **短期观察**：`add_observation / list_observations / consume_observation` 只写本机侧车（不进 Git），默认 TTL 14 天，分类校验沿用个人档案五类；`consume_observation` 支持 `pending / needs_review / consolidated / discarded` 状态与结果 ID 记录；过期观察默认不进入整理批次，但可按 `--include-expired` 查询。
- **夜间整理（`memory_consolidate.py`）**：`consolidate_memories(root, llm, now, write, max_observations)` 读取 pending 观察；无模型时确定性去重（仅写入与已有高相似记忆强匹配的结果；无匹配观察保持 pending，不误标待确认）；有模型时把当前图谱目录与本批观察送模型（schema 覆盖 `create / update / supersede / relate / discard / noop`）。置信度阈值 `confidence >= 0.75` 才写 vault 为 `harness/memory/M0xx.md`（`status=inferred`，保留 `evidence / scope`）；低置信、缺证据、非法分类、非法 target、schema / 模型异常等进入 `needs_review` 并保留观察，错误落报告；冲突时旧条目 `status=deprecated` + `valid_to` + `superseded_by`，新条目写 `supersedes` 并建立 `supersedes` / 推断边；模型关系边只写图谱，不反向改规则正文。写入后自动重建图谱，审计报告写 `distilled/memory-consolidate/last.json` 与 `pending.json`。
- **CLI / MCP**：CLI `harness memory search / entity / timeline / remember / observations / consolidate / profile` 与 `harness graph rebuild / status`；`memory add / list` 支持新元数据与状态输出。MCP 新增 5 个离线工具：`memory_search`（BM25 + 1~2 跳图扩展，支持 kind / project / entity / scope / as_of / depth / limit / include_inactive）、`memory_entity`（实体关系网）、`memory_timeline`（节点 / 边 / 观察时间线）、`memory_remember`（写短期观察）、`memory_profile`（按主题画像，默认排除 candidate），工具总数 6 → 11。
- **服务钩子**：`service.run_sync` 成功后 `_refresh_graph` 重建图谱；`service.run_nightly` 在 `run_batch + adopt` 之后执行 `consolidate_memories`，再重建图谱并回推；整理失败 `ok=false` 但已落盘变更仍尝试回推，单条观察在模型失败时保持 pending 以便重试。

### 5.3.4 规则事件、效果审计、通用写入与轻量桌面端（M11）

在 M10 图谱基础上补齐「规则被触发 → 是否有效 → 是否孤岛」的反馈闭环，并把服务端夜间整理做成可直接安装的 Windows 桌面程序：

- **通用资产写入（`assets.py`）**：`add_asset(root, kind, body, ...)` 支持 `rule / gotcha / scenario / memory`；全局规则 `harness/rules/Rxxx.md`，项目规则 / 踩坑 / 场景 `projects/<project>/rules|gotchas|scenarios/`，个人档案委托 `memory.add_memory`；自动编号（R/G 3 位、S 4 位、M 3 位），同目录正文相同判重复返回 `created=false`；踩坑强制指定已存在的同项目场景编号并写入 frontmatter `scenario` 与 `related`；场景支持 `trigger_context / expected_behavior`；写后刷新记忆图谱，刷新失败不阻断并返回 `graph_refreshed=false` + `warning`。CLI `harness asset add` 与 MCP `asset_add` 共用此入口。
- **本地明细 + 跨设备紧凑事件（`rule_events.py`）**：事件类型 `surfaced / applied / success / failed / misleading / not_applicable / corrected / conflict / trigger_miss / scenario_pass / scenario_fail`。本机 `.harness-cache/usage/events.jsonl` 可含 `note / task_id` 与对话相关明细；跨设备 `usage/<device_id>.jsonl` 只保留 `eid / ts / asset_id / event / project / source`（不含备注 / 任务号 / 原文），随 `harness sync` 提交；`device_id` 优先与当前 vault 匹配的 profile，否则生成稳定的 `local-<hex>`。读取时合并本地与 `usage/*.jsonl`，按 `eid` 去重、坏行容错、按时间升序，支持 `asset_id / event / source / since / limit` 过滤；`record_surfaced` 批量去重。`context / inject`、CLI `memory search` 与 MCP `get_context / memory_search` 在返回索引 / 命中时记录实际暴露资产；纯库函数调用默认不记事件，避免内部构造产生副作用。
- **证据摘要持久化**：元数据层 `asset_meta`、`memory`、`memory_consolidate` 全链路支持 `evidence_notes`（列表字段，合并取并集）；整理个人档案时把 `"<obs_id>: <观察摘要>"` 写入 `evidence_notes`，防止 `evidence` 只剩无法回查的 ID。
- **只读健康审计（`rule_health.py`）**：`audit_vault(root, ...)` 结合扫描、事件与图谱边输出 `ok / review / orphan / stale`，原因覆盖 `structural_orphan`（无标签 / 别名 / 关联且无非 tagged_with / applies_to 边）、`unused_orphan`（超过 `orphan_days` 无任何事件，低频不直接判死）、`effect_failing`（尝试 ≥2 且失败数 > 成功数、占比 > 阈值）、`trigger_miss`、`effect_misleading`（误导 / 纠正）、`conflict_reported`、`missing_scenario`（踩坑未关联场景）、`evidence_ids_only`（有 `evidence` 但无 `evidence_notes`）、`possible_duplicate`（同 kind + 同小写标题）、`expired / valid_to_soon / review_overdue`；`deprecated` 跳过。审计只给复核 / 合并 / 归档建议，不自动改删；事件短 ID 带项目时优先归到 `projects/<project>` 同名资产。CLI `harness audit`、MCP `rule_audit` 输出结构化或文本报告。
- **规则触发与反馈工具**：CLI `harness rule feedback <id> <event>` 与 MCP `rule_feedback` 写入 `applied / success / failed / misleading / ...` 事件，支持 `note`（本地明细保留，最长 240 字，汇总脱敏）与 `task_id`；`--source` 区分 `model / cli / mcp` 等来源，便于统计。
- **通用规则提炼 Skill**：`layout.py` 新增 `harness/skills/rule-curation.md` 模板（首次骨架写入、不覆盖用户修改），说明开场读 context、vault 规则 / 档案位置、提炼时机、kind / category 选择、先查重、证据摘要、调用 `asset_add / rule_feedback / rule_audit`、不要改物化副本；`materialize` 的 `harness/*/*.md` glob 自动把它带到各编码软件记忆目录。
- **轻量 Windows 桌面程序（`desktop.py` / `desktop_ui.py`）**：单程序双模式，配置存 `%APPDATA%\harness\desktop.yaml`（`HARNESS_HOME` 可覆盖）；首次进入模式后账号默认取当前电脑名（本机 profile 名称，非 Git 账号 / 密码）。客户端模式只做账号 / vault / 物化目标、bootstrap、立即同步、物化、状态 / 日志 / 冲突 / 审计，保存时剥离 `env_file / nightly` 配置，`save_model_config` / `nightly_now` 明确拒绝；服务端模式额外管理 `nightly_at`（默认 03:00）、模型配置（`LLM_PROVIDER / LLM_BASE_URL / LLM_API_KEY / LLM_MODEL` 写入 `llm.env`，界面不回显密钥、留空沿用已有密钥）与登录 sync + 每日 nightly 任务。立即操作统一走 `service.run_once`（写 `service.log` 与 `last-run.json`）；`summarize_result` 把 bootstrap / sync / nightly / 物化 / 计划任务的失败结果提取为具体原因，界面失败弹窗与结果区展示摘要和完整明细（异常带类型与 traceback）；SSH 仓库地址首次保存时自动检查 / 生成 `~/.ssh/id_ed25519`（无密钥时生成，已有 `id_ed25519 / id_ecdsa / id_rsa` 复用），弹窗展示公钥与复制按钮，`basic config → SSH 公钥` 可随时再查看，遇到 `Permission denied (publickey)` 错误附加中文指引并自动打开公钥弹窗（`HARNESS_SSH_DIR` 可覆盖密钥目录）；`git_ops.git_env` 为所有 git 子进程设置 `GIT_TERMINAL_PROMPT=0 / GCM_INTERACTIVE=never` 与默认 `GIT_SSH_COMMAND=ssh -o StrictHostKeyChecking=accept-new`，避免后台任务卡在账号 / 主机指纹提示，fetch / push 超时和 stderr 会带回具体失败原因；任务执行期间 GUI 动作按钮禁用，状态概览显示 SSH 公钥就绪情况；GUI 用 tkinter，首次启动选择模式，主页顶部有「返回模式选择」与右上角问号说明，多类信息用 Notebook 标签页（基本配置 / 同步与计划 / 模型配置（仅服务端）/ 状态与日志，后者再分概览 / 服务日志 / 冲突留档 / 资产审计）。打包配置 `deploy/vault_desktop.spec`（PyInstaller one-folder，`console=False`，约 35 MB）；打包后的 `personal-vault.exe --run-service ...` 由计划任务无窗口调用，入口对 stdout/stderr 为 None 做兜底，失败不弹窗卡死。

### 5.4 续接、注入与上下文（M4 / M9 / M10）

- `harness resume`：项目续接简报——本体背景摘录、最近决策（`docs/decisions.md`）、未完成 TODO（`docs/todo.md`）、按分类分组的统一资产索引（个人档案与规则同级）；`--since` 支持 `7d / 2w / YYYY-MM-DD`；只有显式 `--query` 才用 BM25 排序（标题 / 别名 / 标签 / 正文），否则按「本项目优先 → 个人档案 → 规则/踩坑/场景 → ID」稳定排序；M10 起只输出当前有效资产（排除 `deprecated` / 过期 / 未生效），索引行按需显示 `状态：推断 0.86；范围：coding；有效期至：…`。
- `harness context`：结构化 payload `vault-context-v2`（project、projects、identity_excerpt、resume、rule_index、memory_index、index、counts、markdown），统一索引中个人档案与规则同级按分类分组；多项目未指定时不自动选、单项目自动选中；失效过滤与 `resume` 同源。
- `harness inject`：默认 4000 字符预算，顺序为 本体背景 → 当前项目（决策 / TODO）→ 统一资产索引（个人档案与规则同级，按分类分组）；只在索引尾部裁剪并强制写省略说明；`--write` 原子写入 `<vault>/.harness-cache/injection.md`；失效资产不注入。
- 三者与 MCP `get_context` 全部纯离线读取本机 vault，不访问网络、不调模型。
- vault 路径解析优先级：显式参数 → 环境变量 `HARNESS_VAULT_ROOT` → 激活账号 profile。

### 5.5 项目档案（M4）

- `harness dossier <项目>`：草稿写到 `distilled/projects/<项目>/dossier/`（`overview.md / decisions.md / todo.md` 与 `dossier.json`），不碰 `projects/<项目>/docs/`、不 commit。
- 有模型时走 `chat_with_schema` 起草（schema 缺字段或调用异常降级确定性并写 notes）；确定性模式：overview 是资产索引，decisions 保留现有记录，todo 保留未完成项并列出没有被任何场景正文引用的踩坑。
- `harness dossier <项目> --apply`：`distilled/dossier-state/<项目>.json` 记录托管哈希；docs 缺失或一致时写入/跳过；只有托管且未被手改的文件才备份后覆盖，手写或手改过的进 `pending`，`--force` 才覆盖（仍先备份到 `distilled/backup/<ts>/projects/<项目>/docs/`）。

### 5.6 旧布局迁移（M5）

- `harness migrate [source] [--target DIR] [--account NAME] [--dry-run] [--json]`：
  - 根 `rules/ memory/ skills/ tools/ prompts/` → `harness/<分区>/`；
  - `modules/<m>/…` → `projects/<m>/…`，`submodules/<s>/…` 逐层压平为 `projects/<m>-<s>/…`（避免嵌套目录漏扫）；
  - `.teamharness/private/` 的资产按同一规则纳入 vault，无法归类的进 `secret/private/`；
  - 只移动不改写；目标已存在时同内容记 `skipped`、不同内容记 `conflict` 且双方保留；冲突或错误时退出码 1；
  - 目标目录补齐 vault 骨架；已有 `.gitignore` 时只追加缺失的必需忽略项；
  - 幂等：重复执行不再产生移动。

## 6. 服务端分析

服务端没有独立的新服务进程：它是对同一份 vault 仓库目录运行 `harness analyze` / `harness dossier`，或由 `harness service install --mode nightly` 注册的 Windows 计划任务每天自动执行「拉取 → 夜间批 → 合入清单 → 回推」（详见 5.x `service` 一节）：

- 输入：Git 仓库当前 commit 快照（只读）。
- 输出：全部写到 `distilled/`（不入库，不 commit）：
  - `distilled/manifest.json`：次日下发的合入清单（含 `aliases` 与内联正文）；
  - `distilled/<run_id>/run.json`：批次审计（输入 commit、模型调用数、每条决策与理由）；
  - `distilled/pending/`：待人工确认队列（红线命中或模型拿不准）；
  - `distilled/memory-consolidate/last.json`、`pending.json`：M10 短期观察整理报告与待确认项（本机审计，不入库）；
  - `distilled/projects/<项目>/dossier/`：项目档案草稿；
  - `distilled/dossier-state/<项目>.json`：托管文档哈希状态；
  - `distilled/backup/<ts>/…`：覆盖前的备份。
- 模型调用统一走 `server/distill_personal/llm_provider.py`（`LLM_PROVIDER / LLM_BASE_URL / LLM_API_KEY / LLM_MODEL`），`chat_with_schema` 做 schema 校验；记忆整理复用同一入口。

## 7. 安全模型

面向「家里常开主机 + 异地笔记本 + 公网通信」的落地安全姿态：

1. **不要开公网入站**：所有 compose 端口只绑回环，对外访问走 WireGuard / Tailscale / Cloudflare Tunnel 等出口隧道；Gitea 通过 `GITEA_BIND_ADDR`（默认 `127.0.0.1`）只绑私有网地址，客户端推送推荐走 SSH（`ssh://git@<私网地址>:2222/...`），不走 HTTP token。
2. **入口层（nginx）**：`/v1/comm/`、`/v1/team/`、`/.well-known/agent-card.json` 直接 `return 404`；`/v1/webhook/git` 仅允许容器与内网网段（`allow 172.16.0.0/12` 等 + `deny all`）并配合 HMAC；`client_max_body_size 200m`。
3. **应用层（`server/app.py`）**：
   - team / comm / well-known 路由默认不注册，也不注入对应服务；回退开关 `TEAMHARNESS_ENABLE_LEGACY_ROUTES=1`；
   - CORS 默认只放行 `http://127.0.0.1:8080` / `http://localhost:8080`，可用 `TEAMHARNESS_CORS_ORIGINS` 逗号分隔追加，`*` 被忽略，禁止与 credentials 并存。
4. **密钥与凭据**：`secret/` 强制排除；compose 的 `POSTGRES_PASSWORD / GITEA_SECRET_KEY / WEBHOOK_SECRET / GITEA_ADMIN_PASS` 用 `${VAR:?…}` 必填；`gitea-init` 的 token 只取 `write:repository` 最小 scope 且不写共享卷；账号 profile / device_id 只在本机机关目录。
5. **凭据管理基线**：`AgentApiKey` 为 sha256 存储 + rotate/revoke；本轮已落地设备绑定（`device_id`）、有效期（默认 90 天）、最小 scope（`admin / member / read`）与失败限流（5 次失败锁 15 分钟，按 IP+key 前缀分桶）；旧 key 无设备/有效期记录按 member 兜底放行。待办：签发/轮换端点的 admin 守卫（见第 10 节）。
6. **运营**：deploy/.env 不入库（`.gitignore` 仅放行 `!.env.example`）；主机防火墙默认 deny inbound；备份加密并定期做恢复演练。

## 8. 部署

### 8.1 docker-compose（服务端）

- 服务：`postgres`(pgvector)、`qdrant`（可选）、`gitea`、`gitea-init`、`asset-service`、`recall-service`、`distill-service`、`nginx`。
- 环境变量经 `deploy/.env` 注入，模板见 `deploy/.env.example`；密钥类变量缺失时 compose 直接报错。
- nginx 路由与 FastAPI 路由一致性由 `tests/deploy/test_nginx_routing.py` 守护；安全姿态由 `tests/deploy/test_app_security.py` 与 `tests/deploy/test_deploy_hardening.py` 守护（静态检查，不起容器）。
- 健康检查齐全，nginx 依赖各服务 healthy。

### 8.2 客户端形态

- CLI：`harness`（`pyproject.toml` `[project.scripts] harness = "server.vault.cli:main"`）。
- MCP：`python -m server.mcp_server`，14 个工具：`get_context`、`memory_search / memory_entity / memory_timeline / memory_remember / memory_profile`、`asset_add / rule_feedback / rule_audit` 本地读写（不访问网络），其余 5 个为旧团队链路工具。环境变量：`HARNESS_VAULT_ROOT`（可选）、`HARNESS_MEMORY_DB`（可选图谱库路径）；旧工具还需 `TEAMHARNESS_SERVER_URL / TEAMHARNESS_API_KEY / TEAMHARNESS_REPO_ROOT` 等。DSH overlay 见 `deploy/dsh-teamharness.cordis.yml`。
- 个人金库桌面端：`server/vault/desktop.py`（控制器）+ `server/vault/desktop_ui.py`（tkinter，首次启动选客户端 / 服务端），打包入口 `deploy/vault_desktop_entry.py` 与 spec `deploy/vault_desktop.spec`，产物 `dist/personal-vault/personal-vault.exe`（约 35 MB，无控制台窗口，按目录分发）。`--run-service run ...` 复用 `server.vault.service`，`--headless-status` 输出 JSON 快照。客户端无模型配置、只同步 / 物化 / 状态审计；服务端才配置 `llm.env` 并注册 nightly 计划任务。
- 旧通用桌面端：`deploy/desktop_entry.py`（托盘 + 内嵌 FastAPI + 可选自动接入），打包配置 `deploy/desktop.spec`；单机 All-in-One 入口 `deploy/all_in_one_entry.py`；与个人金库桌面端并存，互不替代。

## 9. 旧团队链路现状（保留代码，默认停用）

| 模块 / 能力 | 现状 |
|---|---|
| `server/team/`、`server/comm/`、`server/async_comm/`、`server/transport/` | 代码保留；路由默认不注册、服务默认不注入、nginx 层直接 404 |
| `/v1/comm/*`、`/v1/team/*`、`/.well-known/agent-card.json` | 默认不可用；`TEAMHARNESS_ENABLE_LEGACY_ROUTES=1` 可整体开回 |
| MCP `ask_peer` / `list_peers` / `share_asset` / `search_team_assets` / `resume_conversation` | 定义保留在 `server/mcp_server/tools.py`，依赖的服务端路由默认关闭 |
| 影子通信 / 邮箱 / A2A 发现 / 团队二级提炼 | 不参与个人金库主链路，不再新增功能 |

## 10. 已知限制与后续

- **DSH 每轮注入的插件配置格式**尚未在本机确认；当前出口是 `harness inject --write`（写 `.harness-cache/injection.md`）与 MCP `get_context`，未直接改 DSH profile。
- **API Key 加固**（设备绑定 / 有效期 / scope / 失败限流）与**按项目上传开关**（`projects/<p>/sync.yaml: upload: false`，只挡出站、入站拉取照常）已落地。遗留：`/v1/auth/apikey` 签发/轮换端点尚未加 admin 守卫，部署时该端点应只在 tailnet 内可达。
- **对话采集器按 8MB 分卷**：当前为「本机采集 + Git 间歇同步」，尚无 REST 会话上传通道，分卷约束是未来上传器的要求；现有日志经全量排查未发现 token / 会话正文 / 绝对路径落日志，未新增未使用的脱敏工具。
- 服务端备份的 3-2-1 与恢复演练属于部署运营项，代码不代劳。
- **Gitee 个人 vault 远端**：本机 SSH 公钥尚未加入 Gitee 账号前无法完成真实跨设备同步；本地裸仓库与打包 exe 的同步 / 夜间链路已验证通过。桌面程序「基本配置 → SSH 公钥」可复制本机公钥，加入 Gitee 账号后只需 `harness bootstrap --vault-url git@gitee.com:minsame/th_-rep.git` 或点「初始化 / 拉取仓库」即可。

## 11. 代码索引

| 关注点 | 位置 |
|---|---|
| CLI 入口与子命令 | `server/vault/cli.py` |
| 本机目录 / 账号 profile | `server/vault/paths.py`、`profile.py` |
| 仓库骨架与默认文件 | `server/vault/layout.py` |
| Git 原语与同步 | `server/vault/git_ops.py`、`sync.py`、`manifest.py`、`sync_config.py` |
| Key 鉴权 / 限流 | `server/binding/auth_service.py`、`limiter.py`、`server/assets/api.py` |
| 物化与 bootstrap | `server/vault/materialize.py`、`bootstrap.py` |
| 夜间批 / 合入 | `server/vault/nightly.py`、`cli.py`（`analyze` / `adopt`） |
| 续接 / 上下文 / 注入 | `server/vault/resume.py`、`context.py` |
| 记忆图谱侧车 / 夜间整理 | `server/vault/memory_graph.py`、`memory_consolidate.py` |
| 规则事件 / 健康审计 / 通用资产写入 | `server/vault/rule_events.py`、`rule_health.py`、`assets.py` |
| 个人金库桌面程序 / 打包 | `server/vault/desktop.py`、`desktop_ui.py`、`deploy/vault_desktop_entry.py`、`deploy/vault_desktop.spec` |
| 项目档案 | `server/vault/dossier.py` |
| 旧布局迁移 | `server/vault/migrate.py` |
| MCP 工具 | `server/mcp_server/tools.py`、`server.py` |
| 路由与 CORS | `server/app.py` |
| 部署与安全配置 | `deploy/docker-compose.yaml`、`deploy/nginx.conf`、`deploy/.env.example` |
| 部署 / 安全测试 | `tests/deploy/test_nginx_routing.py`、`test_app_security.py`、`test_deploy_hardening.py` |

## 12. 测试与验收

```bash
uv run --frozen pytest -q server/vault server/mcp_server
uv run --frozen pytest -q tests/deploy
uv run --frozen pytest -q
```

- `server/vault/tests/`：路径/身份/骨架、物化、bootstrap、同步（本地裸仓库，不依赖网络）、夜间批、续接、上下文、档案、迁移、CLI、M10 记忆图谱 / 整理 / CLI / service 集成（`test_memory_graph.py`、`test_memory_consolidate.py`、`test_m10_cli.py`、`test_m10_resume.py`、`test_m10_service.py`）；M11 规则事件 / 健康审计 / 通用资产写入（`test_m11_assets_events.py`）与桌面控制器 / GUI 冒烟 / 本地裸仓库 bootstrap→写入→sync×2→materialize×2 链路（`test_m11_desktop.py`）。
- `server/mcp_server/tests/`：工具定义数量（14）、`get_context` 本地读取与预算模式、5 个记忆工具离线全链路 / 校验 / 损坏自愈、M11 新增 `asset_add / rule_feedback / rule_audit` 与自动 `surfaced` 记录、CLI 子进程全链路（`test_m11_tools.py`）、异常转 `error`。
- 打包冒烟：`uv run --extra tray pyinstaller deploy/vault_desktop.spec --noconfirm --clean` 产物在隔离 `HARNESS_HOME` 下跑通 `--headless-status`、真实本地裸仓库上 `--run-service run --mode sync` 两次（含新增规则提交推送）并落 `service.log` / `last-run.json`。
- 桌面 GUI 冒烟：tkinter 可创建窗口时验证首次模式选择、客户端标签（无模型配置）与服务端标签（含模型配置）、顶部「返回模式选择」入口与标签选中切换；无显示环境自动跳过。
- `tests/deploy/`：nginx location ↔ FastAPI 路由一致性、旧团队链路 404 与默认不注册、CORS 白名单、compose 必填密钥与回环绑定、`.env.example` 完整性。