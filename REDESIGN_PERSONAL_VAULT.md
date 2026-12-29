# 改造方案：从「团队共享」到「个人金库」

> 一句话：这不是给 TeamHarness 加一个同步功能，而是把它三条设计前提反过来用。
> 能复用的部分比预想多（git 同步、工作区、目录映射、会话适配、召回索引都是现成的），
> 真正要动的是 team 语义层，以及「用 Git 装对话日志」带来的膨胀与冲突。

---

## 0. 现状定位（读代码后的事实）

| 层 | 现状 | 文件 |
|---|---|---|
| 仓库模型 | 一个团队仓库 `teamharness-shared`，`INDEX.md` 分层登记，PR + Review 合入 main | `server/infra_git/`、`server/governance/pr_review_dedup.py` |
| 身份 | `member_id`（人）+ 团队/子团队树 | `server/infra_db/models.py: Member/Team/TeamMember` |
| 同步 | `git pull --rebase` + 推**个人分支** + 发 PR | `server/client/git_sync.py:254 sync()` |
| 隐私 | 明文规定「对话记录不离开本机」「private 资产不入中央仓库、不进 DB」 | `TECH_PROPOSAL.md` §8.2、`server/client/private_isolation.py` |
| 提炼 | 一级（对话→资产，客户端）、二级（资产池→泛化 Prompt，服务端，要求 ≥3 名成员） | `server/distill_personal/`、`server/distill_team/promotion/` |
| 通信 | peer 实时 + 离线影子 + 邮箱 + A2A 发现 | `server/comm/`、`server/async_comm/`、`server/transport/` |
| 适配 | 6 款 coding 软件的探测与会话读取 | `server/coding_adapters/`、`server/distill_personal/session_provider.py` |

这三条前提（私有不上传 / 仓库是团队的 / PR 是协作闸门）与你的目标全部相反，所以是重构而非扩展。

---

## 1. 前提翻转清单

| 维度 | 原设计 | 新目标 | 需要改的地方 |
|---|---|---|---|
| 私有资产 | 不入库、不上传 | **必须上传**，否则换机丢上下文 | `private_isolation.py` 反转：改为「显式 `secret/` 排除」 |
| 对话 | 只在本机读、只上传提炼结果 | **对话原样入库**并服务端分析 | `session_provider` 从「读取器」升级为「采集+上传管线」 |
| 协作 | PR + Review + 语义去重 | 单人单 main，直接推；去重只做**重复记忆告警** | `git_sync` 去掉 PR 主路径；`pr_review_dedup` 改语义 |
| 共享范围 | 多人资产池、跨成员多样性阈值 | 一个账号一个仓库，跨**项目**晋升 | `distill_team/promotion/cross_project.py` 正好复用，改输入源 |
| 权限 | member / team / restricted / ACL | account / device / vault 三级即可 | `binding/` 的 ACL 大幅简化 |
| 实时协作 | ask_peer / 影子通信 / 邮箱 | 与个人目标无关 | `comm/`、`async_comm/`、`transport/` 默认不注册路由 |

---

## 2. 身份模型：account / device / vault

原设计的轴是「人 × 团队」，新轴是「账号 × 机器」，多一个 vault 作为落点：

- **account**：你登录的身份。换账号不是换 token，是换一整套 vault 与配置。
- **device**：一台机器一个稳定 ID（首次 `bootstrap` 生成，写在本地 profile，入 git 的 `.teamharness/device.yaml` 只写 ID 不写主机名）。
- **vault**：一个 account 对应**一个** Git 仓库。

为什么是一人一仓而不是多人共仓：会话正文互相可见是硬伤，权限模型也没必要为此复杂化。真要共享，用「导出某个 project 到另一个仓库」的显式动作，而不是默认同居。

本地配置必须分身，否则换账号会串数据：

```
%APPDATA%/harness/profiles/<account>/
├── profile.yaml      # 本机路径、device_id、同步策略
└── 凭据 → OS keychain（不进仓库、不进 profile.yaml）
仓库内 .teamharness/config.yaml 只放本机相对路径，不放任何密钥
```

现状 `server/client/config.py` 是单例式 `.teamharness/`，要加一层 profile 目录。

---

## 3. 仓库布局（vault）

```
vault/
├── profile.yaml                 # 身份 + 固定上下文清单（哪些文件每次必注入）
├── MEMORY.md                    # 本体背景信息，人可读，始终注入
├── harness/                     # rules / memory / skills / tools / prompts
├── harness/rules/               # 跨项目抽象规则（R0xx），顶层，不再升维
│   └── R041.md
├── harness/memory/              # 个人档案（M0xx，与规则同级）：偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象（M8 新增，M9 扩展本体层）
├── projects/<project>/
│   ├── INDEX.md                 # 沿用现有分层登记规范
│   ├── rules/                   # 规则在本项目内的断言版，自动加载
│   ├── gotchas/                 # 踩坑实例（G0xx），必带复现步骤
│   │   └── G001.md
│   ├── scenarios/               # 回归用例（S0xxx），挂在 R/G 之下
│   └── docs/{overview,decisions,todo}.md   # 夜间分析产出，次日拉取落地
├── distilled/                   # 不进仓库：服务端产物 + 待确认队列（在 .gitignore）
│   ├── manifest.json            # 次日增量清单（指纹 + aliases + supersedes）
│   ├── pending/                 # 模型拿不准的条目，等人确认
│   ├── memory-consolidate/      # M10 短期观察整理报告与待确认项（本机审计）
│   └── backup/<时间戳>/          # 被合并/覆盖前的旧文件
├── .harness-cache/              # 不进仓库：本机派生缓存
│   ├── injection.md             # 每轮注入快照
│   └── memory.sqlite3           # M10 记忆图谱侧车（节点 / 边 / 观察 / 情节，可重建、损坏自动隔离）
├── sync-conflicts/<时间戳>/      # 不进仓库：两侧都改时对远端版本的整份留档
└── .teamharness/{mapping.yaml,categories.yaml,vault.yaml}
```

最关键的一步是**把 `modules/` 改名成 `projects/`**：现有 `module_path` 的层级语义、`INDEX.md` 登记、召回下钻全部原样可用，零迁移成本。

### 3.1 资产只有三类，没有第四类

不存对话原文。踩坑本身就是对犯错场景的复现——它既是规则的项目实例，也是回归测试用例。所以仓库里只有：

| 资产 | 前缀 | 层级 | 作用 |
|---|---|---|---|
| 抽象规则 | `R0xx` | `global_top` | 跨项目通用，直接遵守 |
| 踩坑实例 | `G0xx` | `project` | 本项目踩过，附带复现步骤 |
| 场景用例 | `S0xxx` | 挂 R/G 之下 | 回测证据，随父规则继承 |

`E0xx`（归档经验）沿用原设计，只读追溯。这样切分的好处：注入清单里一眼能分清「这是硬规则」还是「这是这个项目的坑」，模型用法不同——R 直接遵守，G 先判断复现条件是否命中。

> M8 起了第四类资产：**个人档案 `M0xx`**（`harness/memory/`），放使用者的偏好（`preference`）、个人信息（`profile`）与近期关注（`context`）。它和 R/G/S 同级、走同一条扫描 / 注入 / 夜间批 / adopt / 同步链路，区别只在语义——规则是「该怎么做」，个人档案是「我是谁、我偏好什么」；`MEMORY.md` 仍是常驻的本体背景摘要。
>
> M9 把个人档案扩成**个人本体层**：新增 `term` 常用语（术语、缩写、口头禅、行话）与 `entity` 描述对象（人物、项目、概念、组织），并给个人档案与规则共用一套 frontmatter（`title / category / tags / aliases / related`）。两者在统一资产索引里按分类成组、相邻展示（组内个人档案在前），AI 按分类既能找规则也能看到旁边的个人信息，也能用别名 / 常用语检索到条目。
>
> M10 在不改变 Vault Markdown + Git 真相层的前提下增加**本机 SQLite 记忆图谱侧车**（`.harness-cache/memory.sqlite3`，可重建、不进 Git、损坏自动隔离重建），并扩展事实元数据 `status / confidence / scope / valid_from / valid_to / evidence / supersedes`：规则与个人档案统一入图，支持按主题混合检索 + 1~2 跳图扩展、实体关系网、时间线、个人画像与短期观察（TTL 14 天）。夜间整理消费观察，高置信（≥0.75）生成 `status=inferred` 的个人档案，冲突旧事实自动 `deprecated` 并保留时间线，推断关系只写图谱不改规则正文。明确不引入 Graphiti 运行时、图数据库、额外容器或独立 LLM 查询服务；真相与最终解释权仍留在 Markdown 文件。

原设计里 `.trae/rules/gotchas.md` 那批 R036、R041–R050 全部是踩坑实例却挂了 R 编号，抽象规则和项目实例混在一层。这次借前缀拆分把语义对齐，不改文件内容，只改编号与归档位置。

### 3.2 双层互相补充

```
抽象层 rules/R0xx  ──cascade 下发──▶  项目内 rules/ 断言
        ▲                                    │
        └──── cross_project 升维（2+ 项目复现）─┘  项目 gotchas/G0xx
```

- **踩坑向上**：同一模式在 2 个以上项目复现 → 升维成 R 规则
- **规则向下**：抽象规则派生成项目内断言，项目可加严不可放宽
- **踩坑即用例**：`ScenarioEntry.trigger_context` = 复现步骤，`expected_behavior` = 禁令，`source_type = error_case`

---

## 4. 同步协议（Git）

### 4.1 谁是真话

**本机磁盘是唯一权威（写时）**。注入、编辑、开发全过程只读本机，零网络、断网可用、结果由本机当前状态唯一决定。服务端只承担两件事：存放 Git 远端、读快照做夜间分析。

这条前提决定了后面所有设计：不存在"两份都被注入的东西"，所以不存在跨机漂移；同步也就不是实时一致性协议，而是**间歇的批量搬运**。

### 4.2 同步只在三个时刻发生

| 时刻 | 方向 | 内容 |
|---|---|---|
| 换机 / 换账号首次 `bootstrap` | 拉全量 | 整个 vault |
| 一次开发收尾，或手动 `harness sync` | 双向 | 本地规则/踩坑 + 远端 manifest |
| 每日一次定时（Windows 计划任务：`harness service install --mode sync`，登录时 sync；`--mode nightly` 服务端定时跑夜间批） | 双向 | 本地规则/踩坑 + 远端 manifest |

其余时间不碰远端。同步不是守护进程，不需要常驻。

### 4.3 `sync` 五步

```
1 预演   → diff 统计：本地 N 条已改、远端 M 条已改、重叠 K 条
2 脏检查 → 工作区不干净则拒绝继续（先提交或暂存）
3 fetch  → 只拉不合并
4 合入   → 按 4.4 的裁决规则
5 提交推送 → commit + push
```

第 1 步的意义在于**提前暴露分叉**：三天没同步、两边各改一堆，直接合会大面积撞车。预演先把重叠数量报出来，人看到 K 很大就知道该先看一眼。

### 4.4 冲突裁决只有两条

1. **工作区脏 → 不拉**。不自动 stash，不让拉取打乱正在做的工作。
2. **同一文件两侧都改 → 本机版本赢**。远端版本整份存进 `sync-conflicts/<时间戳>/<原相对路径>`，`sync.log` 记一行。不丢东西，也不让算法猜。

**明令不做文本自动合并。** 规则文件是断言式的短句，git 的三方合并能在语法上"成功"、语义上产生一条谁都没写过的规则——这比冲突更危险。本机赢 + 留档，人工看需要时再说。

### 4.5 膨胀控制

- 提交粒度按「一次同步」而不是每改一条，避免 reflog 被刷爆。
- 客户端每 50 次 sync 触发一次 `git gc`。
- 不存对话原文，仓库体量天然有界：规则/踩坑都是 KB 级文本，一年也就几 MB。原方案里"按 device 分片 + 8MB 滚动 + 超 1GB 迁 LFS"这一整套**全部作废**。
- 服务端绝不回写仓库：它只往 `distilled/` 出 API 产物，由客户端拉取后自行落地并提交。

---

## 5. 服务端：从「团队提炼」改为「个人分析」

### 5.1 直接复用

- `infra_db/`：索引派生、outbox、同步水位——整套保留，只是索引对象多一类（对话轮次）。
- `recall/`：`/v1/recall/list` + `/read` 语义不变，候选集来源从「模块 + 全局」扩为「项目 + 全局 + 对话」。
- `distill_personal/`：一级提炼（Light/REM/Deep）原样可用，输入从「今天读到的会话」变成「vault 里新增的会话」。
- `distill_team/promotion/cross_project.py`：**这个文件是新架构里最有价值的复用**——把「跨成员重复才晋升」改成「跨项目重复才晋升为全局规则」，阈值从「≥3 个成员」改成「≥2 个项目」，就能把项目经验沉淀成个人通用规则。
- `coding_adapters/` + `session_provider`：采集入口现成。

### 5.2 改语义

| 模块 | 改法 |
|---|---|
| `governance/pr_review_dedup.py` | 去掉 PR 闸门，保留相似度检测，输出「这条记忆和 X 重复」告警 |
| `governance/metrics.py` + 收敛看板 | 换成个人仪表盘：记忆总数 / 召回命中 / 未消化会话 / 各项目活跃度 |
| `binding/` | agent ACL 降级为 vault 级：一个 vault 内所有 agent 同权，只保留 `fixed`/`on-demand` 装配 |
| `distill_team/service.py` 六维评分 | 「来源多样性」维度换成「跨项目复现度」，其余五维保留 |

### 5.3 停用（保留代码，默认不注册路由）

`server/comm/`、`server/async_comm/`、`server/transport/`、`server/team/` 的多成员部分，以及 `ask_peer` / 影子通信 / 邮箱 / A2A 发现。在 `server/app.py:26 _register_asset_routers()` 里摘掉即可，回退成本为零。

### 5.4 夜间批闭环

这是整个改造的主循环，白天夜间各干一件事：

```
白天  客户端本地干活，规则/踩坑落在 projects/<p>/
  ↓ 间歇 push（收尾 / 手动 / 定时）
服务端  收进 Git 仓库，只追加不覆盖
  ↓ 夜间 03:00 批处理（先冻结快照）
服务端  提炼 → 跨设备去重 → 合并升维 → 生成 manifest
  ↓ 次日客户端 pull
客户端  按 manifest 增量合入，拿不准的进 pending/
```

**批次边界钉在 commit 上。** 夜间分析不跑在活仓库上，否则分析到一半又来新推送就错位。批次记录先冻结 `as_of_commit` 再分析，任务幂等可重跑，失败不阻塞白天使用。落地形态是 `distilled/<run_id>/run.json`，不建表（理由见第 7 节）。

**跨设备去重的判据是「2+ 台独立复现」。** `cross_member` 改为 `cross_device`：同一模式在家用机和笔记本各自踩过才算稳定，才够升维；只有一台机器产生的先在项目内待着。

**合并必须留别名和贡献者。** 服务端把 G001（家用机）+ G007（笔记本）合并成 R055，本机 G001 得能认出「我被并进去了」。所以条目必带 `aliases: [G001, G007]` 与 `contributors: [device-a, device-b]`。没有这层，次日合入时本机会当成两条陌生新规则，重复入库。

**下发走 manifest，不走全量。** `distilled/manifest.json` 每条给 `id / version / content_hash / aliases / supersedes / scope / priority / source_commit`，客户端比对本地指纹只拉变化项。指纹的用途在这里，不在每轮注入。

### 5.5 合入决策交给模型

不做硬编码的三档人工确认。模型每次判定输出结构化结果，路由由可计算的阈值决定：

```json
{"decision":"merge|keep_both|supersede|reject",
 "confidence":0.0-1.0,
 "verdict":"same|cross|different",
 "retest":"pass|fail|partial|skipped",
 "reason":"一句话",
 "evidence":["R001 说立即归还","R002 补充了不能拖到请求结束"],
 "merged_content":"合并后的完整正文，仅 merge / supersede 时给"}
```

`confidence < 0.75` 或 `retest = partial` 或（`verdict = cross` 且要动手改内容）→ 落 `pending`；其余自动执行。模型有把握就让它定，不必每条都问人。

`verdict` 用 `same / cross / different` 而不是原来那套 `exact / subset / cross / none`：判定对象是「两条资产是不是在讲同一件事」，`subset` 那一档在个人金库场景下由模型自己表述更准，没必要逼它选一个边界模糊的枚举。`retest` 保留四态，`skipped` 用来表示「这次没有可回测的场景用例」。

现有枚举够用，无需新造：`DedupVerdict` 四判、`RetestResult` 三态、`PromotionStatus.PENDING_CONFIRMATION`（注释就是「熔断，待人工确认」）、`circuit_breaker_reason` 字段——这套状态机原本就是为这个场景准备的。

**五条红线，模型碰不到**（判断错误不可逆，conf=1.0 也不放行）：

1. 不物理删除——`decision` 枚举里根本没有 `delete`，模型无法表达删除意图；
2. 不覆盖未提交改动——服务端本就只读仓库；
3. 覆盖前必留 `.bak`（沿用 `materialize.py` 现有行为）；
4. 跨项目合并必须人定——合并升维是结构变更，不是内容变更；
5. 要动手的语义交叉必须人看——`verdict = cross` 说明适用范围可能变了。

**两条可复现性要求**：`prompt_version` 随清单落盘，同一份输入重放必须得同一结论；`reason` + `evidence` + `blockers` 落 `run.json`，否则一周后看到待确认里躺着一条，没人知道模型当时在纠结什么、又是因为哪条红线卡住的。

**成本现实**：夜间批不能逐条调模型，两千条规则就是两千次调用，`BudgetManager` 当天打爆。先做确定性预筛——`content_hash` 相同直接判 `exact` 跳过，`difflib` 相似度 <0.6 直接判 `none`，只把 0.6–0.9 区间和需要抽象合并的批次送模型。`dedup.py` 本来就是先算相似度再分档，把「中间档交模型」接上去即可，能筛掉八成。

### 5.6 分析与续接

1. **项目档案 job**：输入某项目的规则 + 踩坑 + 决策 → 产出 `docs/{overview,decisions,todo}.md` 草稿。**服务端不直接 commit**，也不进数据库（理由同第 7 节）：草稿落 `distilled/projects/<项目>/dossier/`（含 `dossier.json` 带全文与指纹），客户端 `harness dossier <项目> --apply` 落地到 `projects/<项目>/docs/`。`apply` 复用物化的托管思路——只有「上次 dossier 写的、之后没被改过」的文档会被覆盖，覆盖前备份到 `distilled/backup/<时间戳>/`，用户手改或手写的文档进 `pending` 等人定（`--force` 才覆盖）。
2. **续接简报（resume）**：`harness resume [--project P] [--since 7d|2w|YYYY-MM-DD] [--query Q] [--top-k N]` → 最近决策、未完成 TODO、按分类分组的统一资产索引（个人档案与规则同级，见 3.1 注记与 M9）。**纯本机离线**读取（第 5 节前提：注入只读本机磁盘，不校验服务端），输入是 `projects/<项目>/docs/{decisions,todo}.md` 与项目资产；有 `--query` 时用 `recall.bm25` 打分排序（标题 / 别名 / 标签 / 正文），没有查询词时按「本项目优先 → 个人档案 → 规则/踩坑/场景 → ID」稳定排序。`since` 只过滤带日期的条目，无日期条目一律保留（宁可多给，不静默吞掉一条决策）。
3. **上下文装配（context / inject）**：`harness context` 输出完整上下文（本体背景 + 续接简报 + 统一资产索引），`harness inject` 输出受字数预算约束的**每轮注入文本**（超预算时从统一资产索引尾部裁剪并注明省略条数；个人分类分组排在自定义分类与默认规则组之前，优先保留个人档案）。`harness inject --write` 落到 `<vault>/.harness-cache/injection.md`（已在 `.gitignore`），供只支持文件注入的客户端每轮读取。
4. **MCP `get_context` 与记忆工具**：`get_context` 只读本机金库（`HARNESS_VAULT_ROOT` 或激活账号 profile），不经过 `TransportBridge`、不访问网络，断网可注入。`bootstrap` 第 6 步的 `context.md` 快照同样带上各项目续接简报，与 MCP 读的是同一份本地数据。M10 起 MCP 另提供 5 个离线记忆工具：`memory_search`（混合检索 + 1~2 跳图扩展）、`memory_entity`（实体关系网）、`memory_timeline`（节点 / 边 / 观察时间线）、`memory_remember`（写短期观察到本机侧车，不进 Git）、`memory_profile`（按主题画像）；CLI 对应 `harness memory search / entity / timeline / remember / observations / consolidate / profile` 与 `harness graph rebuild / status`。

---

## 6. 换机 / 换账号的实际路径

```
harness login <account>          # 切 profile；首次输入仓库地址 + token（进 keychain）
harness bootstrap                # 一条命令恢复全部上下文
```

`bootstrap` 六步，全部有现成积木：

1. `profile`：登记账号并激活（换账号即切目录）
2. `workspace`：`git clone`（有远端）或本地 `init`（无远端），已存在则复用
3. `layout`：补齐仓库骨架，已有正文不覆盖
4. `coding_adapters/registry` 探测本机装了哪些 agent 软件
5. `materialize` 把 `harness/` 物化到各软件的记忆目录（默认不覆盖本机手改）
6. `context`：把 `MEMORY.md` + 各项目续接简报写成 profile 目录下的 `context.md` 快照；`resume` / `context` / `inject` / MCP `get_context` 读同一份本地数据

**验收标准**：新机器一条命令后，开 Trae / Claude Code / DSH 第一句话就带着项目背景和上次进度，不需要人复述；断网时 `harness inject` 与 MCP `get_context` 照常工作。

---

## 7. 数据模型：个人金库不引入关系库

M3 落地时改了原计划，这里如实记录原因。

原方案打算加 `analysis_run` + `pending_candidate` 两张表。实际做下来发现**个人金库不需要数据库**：

夜间批的输入是仓库里的 md 文件，输出是「次日下发的清单」，两者都在仓库目录内。批次记录塞进关系库，反而多一个要备份、要迁移、会在换机时丢的东西——而换机正是这个项目的核心场景。

所以改成**文件即真相**：

```
distilled/<run_id>/run.json      批次审计：as_of_commit / status / stats / 判定明细
distilled/manifest.json          下发清单：entries（合并产出的新条目）+ pending（待确认判定）
```

两者都在 `distilled/` 下，被 `.gitignore` 排除，不进仓库、不随客户端同步；由服务端产出、客户端取走。批次号是 `<日期>-<commit 前 12 位>`，同一 commit 同一天重跑命中幂等分支，直接复用上一份结果；没有 commit 锚点时退成 `<日期>-nogit-<时分秒>`，避免同一天多次运行互相顶掉。

数据库只在「多租户服务化」时才需要——那时才会有跨账号查询、权限、审计的诉求。个人单账号场景下，`grep` 一下 `run.json` 比建表快。

> M10 补充：仍然不为金库数据引入关系库 / 真相数据库。新增的 `.harness-cache/memory.sqlite3` 是**本机派生侧车**——所有节点与边都能从 vault Markdown 全量重建（`harness graph rebuild` 幂等），删库不影响任何事实，损坏会自动隔离重建；规则与个人档案的最终真相、版本历史和冲突留档仍全部在 Git 仓库的 Markdown 文件里。短期观察（TTL 14 天）只存在本机侧车，不回写 Git；夜间整理把高置信结果写回 `harness/memory/M0xx.md` 后，下一台机器同步即可从文件重建同一视图。

`asset_index` 的 `aliases` / `contributors` 仍然重要，只是它们活在清单条目里而不是表里：次日客户端靠 `aliases` 认出「这条规则吞并了我本地哪几条」。`owner` 字段保留兼容，`member × team` 在 vault 模型下恒等于「本人 × 空团队」。

---

## 8. 里程碑（每步可独立验证）

| 阶段 | 内容 | 验收 |
|---|---|---|
| M0 | 基线：uv + Python **3.12**（3.13 上 pygit2/pydantic 生态不稳），跑通现有测试子集 | 现有测试通过，知道哪些是红的 |
| M1 | 身份与骨架：profile 分身、`login`、vault 布局、`bootstrap` 物化 | 新目录 clone 后 harness 自动落盘到软件记忆目录 |
| M2 | 同步：`git_ops` 补 fetch/push/脏检查 + `sync` 编排 + `manifest` 下发与 adopt 合入 | 两机并行改规则 24h，`sync` 零数据丢失，冲突全部留档可查 |
| M3 | 夜间批：确定性预筛 + 模型判定 + 待确认队列；批次按 commit 冻结、幂等可重跑 | 同一 `as_of_commit` 重跑两次结论一致；产出能原样过一遭 `adopt` |
| M4 | 分析与续接：项目档案 job + resume + MCP `get_context` + DSH 每轮注入接本地 | 开箱带背景，无需复述；断网可注入 |
| M5 | 瘦身：摘 team/comm 路由、迁移脚本、重写 README/TECH_PROPOSAL | 文档与代码一致，无死代码路径 |
| M6–M9 | 加固 / 后台服务 / 个人档案与个人本体层 / 统一资产索引 | 见第 11 节实施状态；个人单账号、独立后台、无 DSH 插件绑定 |
| M10 | 个人记忆图谱：SQLite 侧车（节点/边/观察/情节）、事实元数据扩展、短期观察与夜间整理/画像推演、规则入图双向检索、CLI/MCP 工具 | 全量测试（每链路≥2 次、复杂与异常场景）通过、文档同步、推送到远端 main |

M2 的验收额外加一条：**远端整份留档且本地零丢失**。两侧改同一文件后同步，本机内容逐字节不变、远端版本能在 `sync-conflicts/` 里找到原文，且 `sync.log` 与服务端产物不被提交进仓库。

---

## 9. 风险与对策

| 风险 | 后果 | 对策 |
|---|---|---|
| 仓库膨胀 | clone 从秒级变分钟级 | 不存原文，只有 KB 级文本；按次提交 + 每 50 次 gc。原「分片 + 8MB 滚动 + LFS」整套作废 |
| 规则资产上服务端 | 泄露面从「本机」扩到「服务器 + 备份」 | 自托管 + 全盘加密 + 备份加密；规则本身不含业务数据，泄露面远小于对话原文 |
| 凭据误入库 | 密钥进 git 历史，无法彻底清除 | pre-commit 扫 `.env/.pem/token` 正则 + `secret/` 强制排除（替换原 `private_isolation`） |
| 服务端回写仓库 | 与客户端 rebase 双写冲突 | 服务端严格只读，产出走 API，客户端拉取后自行落地 |
| 两机长期不同步后分叉 | 一次合入大面积撞车 | `sync` 预演先报重叠数；本机赢 + 远端整份留档，不丢数据 |
| 单机是唯一副本 | 本地盘坏即丢 | vault 本身在远端，这恰好是新架构比现状强的地方 |

---

## 10. 默认假设（如无异议按此执行）

1. **不存对话原文**——只存规则 / 踩坑 / 场景三类资产。踩坑本身就是犯错场景的复现，带复现步骤即等价于留住了关键上下文。
2. **本机磁盘是写时权威**，服务端只存放与夜间分析，永不回写仓库。
3. **同步只在三个时刻发生**（换机 bootstrap / 手动或收尾 / 可选每日定时），不做常驻守护。
4. **一账号一 vault**，不做多人共仓。
5. **合入决策交给模型**，只有 confidence < 0.75 或语义变更才进 `pending/` 等人。
6. **team/comm 链路保留代码但默认关闭**，不删。

---

## 11. 实施状态

| 阶段 | 状态 | 说明 |
|---|---|---|
| M0 基线 | 完成 | Python 3.12 + uv 环境；全量 2747 passed / 3 failed（3 个均为既有红，与改造无关） |
| M1 身份与骨架 | 完成 | 新增 `server/vault/`（约 1150 行实现 + 700 行测试），命令 `harness login / bootstrap / status / materialize` |
| M2 同步 | 完成 | 新增 `sync.py` / `manifest.py`，`git_ops` 补 fetch/push/脏检查/merge 原语；命令 `harness sync / adopt` |
| M3 夜间批 | 完成 | 新增 `nightly.py`（约 620 行实现 + 470 行测试）；命令 `harness analyze`；产出走 `distilled/`，不引入数据库 |
| M4 分析与续接 | 完成 | 新增 `resume.py` / `context.py` / `dossier.py`；命令 `harness resume / context / inject / dossier`；MCP 新增 `get_context`；`bootstrap` 快照带续接简报 |
| M5 瘦身 | 完成 | 新增 `migrate.py`（约 340 行实现 + 230 行测试）；命令 `harness migrate`；`app.py` 摘 team/comm/well-known 路由并收敛 CORS；nginx / docker-compose 安全收口；重写 README / TECH_PROPOSAL |
| M6 加固与测试补强 | 完成 | Key 设备绑定 / 有效期 / scope / 进程内限流；按项目上传开关（`sync_config.py`）；补 sync 裁决全分支、assets 鉴权 401/429、迁移链静态校验与 dossier/context/CLI 异常用例 |
| M7 后台同步服务 | 完成 | 新增 `service.py`（约 640 行实现 + 900 行测试）；命令 `harness service run / install / uninstall / status`；Windows 计划任务（登录时 sync + 每日定时 nightly），pythonw 无控制台，日志与 last-run 落机关目录 |
| M8 个人档案层 | 完成 | 新增 `memory.py`（个人档案 `harness/memory/M0xx.md`，偏好 / 个人信息 / 近期关注）与 `test_memory.py` 23 条；命令 `harness memory add / list`；接入 `scan_local` / nightly（`nightly-v2`）/ resume / context / inject / adopt / 同步回推 |
| M9 个人本体层与统一索引 | 完成 | 新增 `asset_meta.py`（规则与个人档案统一 frontmatter 解析 / 并集合并）；`memory.py` 新增 `term` 常用语 / `entity` 描述对象与 `aliases / related`；resume / context / inject 改为统一资产索引（按分类分组、个人档案与同分类规则相邻、别名参与 BM25），`context` 升 `vault-context-v2`；夜间批保留并取并集元数据（`nightly-v3`）；新增 `test_ontology.py` 26 条 |
| M10 个人记忆图谱 | 完成 | 新增 `memory_graph.py`（SQLite 侧车：节点/边/观察/情节、可重建、损坏隔离自愈、混合检索与图扩展、实体/画像/时间线、扫描+BM25 回退）与 `memory_consolidate.py`（观察整理、置信度门槛、supersede 失效、关系边、needs_review、无模型确定性模式）；`asset_meta / memory / resume` 扩展事实元数据与注入过滤；`service` 在 sync/nightly 后刷新图谱并整理观察；CLI `memory search/entity/timeline/remember/observations/consolidate/profile` 与 `graph rebuild/status`；MCP 新增 5 个离线记忆工具（总 11） |
| M11 反馈闭环、通用写入与轻量桌面端 | 完成（Gitee 真实远端待公钥） | 新增 `rule_events.py`（本地明细 + 按设备紧凑汇总事件，自动 recorded surfaced）、`rule_health.py`（只读健康审计）、`assets.py`（rule/gotcha/scenario/memory 通用写入 + 自动编号 + 图刷新）、`desktop.py / desktop_ui.py`（客户端 / 服务端双模式 tkinter 桌面程序）与 PyInstaller spec（约 35 MB）；`evidence_notes` 证据摘要持久化；`harness asset add / rule feedback / audit`、MCP 新增 3 工具（总 14）；`layout.py` 内置通用提炼 Skill `rule-curation.md` 并随物化下发 |
| M12 环节拆分、开发端预升维与服务端验收 | 完成 | 新增 `pipeline.py`（trigger/record/sync/distill/validate/use 六环节，`.teamharness/pipeline.yaml` 可替换 handler 与 options）、`prompts.py`（三份提示词外置，vault 可覆盖并记录版本）、`pre_distill.py`（`rule_submit` 写候选，带 `scope_hypothesis / evidence_notes / origin_device / review_status`）、`validation.py`（确定性查重 + 模型判定 confirm/narrow/reject + 高置信行为对照测试，夜间自动处置）；候选跨设备默认过滤；CLI `rule submit`、MCP 新增 `rule_submit`（总 15）；`service.run_nightly` 接入验收；新增 `test_m12_pipeline_validation.py` 30 条 |
| M13 初始规则种子包 | 完成（本地入库；远端待公钥） | 新增 `seed_assets/baseline/rules/` 33 条清洗后的通用规则与 `seeds.py` 幂等导入器；CLI `seed import`；本机真实 vault 已初始化并导入 33 条，重复导入新增 0；新增 `test_seed_import.py` 6 条 |

全量回归（M3 交付时）：**2779 passed / 3 failed / 16 skipped**，三个红与 M0 基线完全一致（`test_llm_provider` 两条、`test_dashboard_visual` 一条），无新增失败。`server/vault` 自身 81 条全绿。

M5 之后 `server/vault` 200 条（原 172 + `test_migrate` 23 + CLI 5）+ `server/mcp_server` 54 条 = **254 条全绿**；`tests/deploy/test_nginx_routing.py`（26）、`test_app_security.py`（22）、`test_deploy_hardening.py`（24）共 **72 条全绿**。

M6 全量回归：**2996 passed / 1 failed / 16 skipped**，唯一红仍是 M0 基线就有的 `test_dashboard_data_field_order_stable`（DashboardData 多出 `convergence` 字段致字段顺序错位，与本次改造无关），无新增失败。新增覆盖：sync 无共同历史 / 本地空取远端 / 远端删除跟随 / 推送关闭 / fetch 失败 / 私有项目排除；assets 鉴权缺 key、无效 key、设备不符、锁定 429、成功清零；Key principal 设备 / 过期 / scope / 轮换继承 / 旧行兜底；限流器阈值、分桶、窗口、成功清零；迁移链线性连通与 ORM 列对齐。

M7 全量回归：**3037 passed / 1 failed / 16 skipped**，唯一红仍是 M0 基线就有的 `test_dashboard_data_field_order_stable`，无新增失败。

M7 后台同步服务（`server/vault/service.py` + `harness service`）：`server/vault` 264 条 + `server/mcp_server` 54 条 = **318 条全绿**，其中 `test_service.py` 41 条。M7 的行为边界：

- **独立进程，不做 DSH 插件、不做编码软件适配**：只操作 vault 这个 Git 仓库，同步/夜间批都复用既有 `sync` / `run_batch` / `adopt`，不引入新存储。
- **触发方式**：`schtasks` 注册，`sync` 走 `ONLOGON`（登录后默认等 60 秒再跑），`nightly` 走 `DAILY HH:MM`；解释器优先同目录 `pythonw.exe`，避免弹控制台窗口；`pythonw` 下 stdout/stderr 为 None，`cli.main` 入口先兜底到 devnull 再配 UTF-8。
- **路径在注册时固化**：`--env-file` 与 `--local-root` 在 install 时校验存在并转成绝对路径（计划任务的工作目录是系统目录，相对路径会失效）；环境文件按 `KEY=VALUE` 读入且不覆盖已有环境变量。
- **失败口径**：账号未登录 / vault 目录不存在 / fetch 失败 / 清单损坏 / 夜间批抛异常都返回 ok=False 并写明原因；本地没配远端不算错误（sync 如实记录「没有配置远端」，夜间批照常分析并跳过回推）；每次运行写 `logs/service.log` 与 `service/last-run.json`，日志写入失败不影响主流程。
- **实测**：真实 schtasks 用临时任务名做「注册 → 查询 → 删除 → 再查询」往返通过；真实 `pythonw.exe -m server.vault.service run` 在隔离 `HARNESS_HOME` 下跑通 sync（提交并推送到裸仓库）与 nightly（产出清单并回推），`service status --json` 读到同一份 last-run。

M8 全量回归：**3060 passed / 1 failed / 16 skipped**，唯一红仍是 M0 基线就有的 `test_dashboard_data_field_order_stable`，无新增失败。

M8 个人档案层（`server/vault/memory.py` + `harness memory`）：`server/vault` 287 条 + `server/mcp_server` 54 条 = **341 条全绿**，其中 `test_memory.py` 23 条。

- **资产形态**：使用者的偏好 / 个人信息 / 近期关注落为 `harness/memory/M0xx.md`（一条一个文件、文件名即 ID、前缀 `M` 3 位宽）；frontmatter 记 `title / category（preference|profile|context）/ tags / updated_at / source`，正文是一句可执行陈述；`MEMORY.md` 保留为人工维护的常驻本体背景摘要。
- **写入**：对话中模型实时写文件，或 `harness memory add <陈述> [--title] [--category] [--tags] [--source] [--json]`；`harness memory list [--category] [--json]` 查看。正文完全相同的已有条目直接返回（`created=false`），不重复建文件、不占编号；空内容 / 未知分类 / 非法 ID / ID 已存在均以 `MemoryError` 明确报错，CLI 返回 1 并写 stderr。
- **扫描与清单**：`scan_local` 收录顶层 `harness/memory/*.md`（`kind="memory"`、`project=""`），`ManifestEntry.resolved_path()` 支持 `memory`（顶层 `harness/memory/<ID>.md`、项目级 `projects/<p>/memory/<ID>.md`），物化随 `harness/memory/` 分区原样复制。
- **注入**：`resume` 与 `context` 把个人档案拆成独立列（`memories` / `memory_index`，`counts.memories`），与规则各自独立取 top-k（个人档案默认 20 条，不占规则 8 条名额）；`context` Markdown 在「本体背景」后单独成段且续接简报段内不再重复渲染；`inject` 顺序为 本体背景 → 个人档案 → 当前项目 → 规则索引。无个人档案时输出与 M7 一致（个人档案段仅在非空时渲染）。
- **夜间批升维**：只在 `memory` 之间配对（按 kind 分组，正文再像也不与规则互相比较）；exact 指纹直接合、相似度 ≥0.6 交模型判断，红线不变（置信度 <0.75 / retest=partial / cross 要动手 / 跨项目 / 缺合并正文 → `pending/`）；新 ID 为下一个 `M` 号；模型只给正文时用 `ensure_memory_frontmatter` 从原条目补回 `title / category / tags` 再算指纹，避免合并一次丢分类；提示词版本升 `nightly-v2`。
- **实测链路**：单测覆盖条目读写 / 去重 / 校验、扫描收录与清单路径、物化清单、resume 拆分与 Markdown、context payload 与 Markdown、inject 顺序与无档案兼容、夜间批完全重复合并 → `adopt` 写盘删旧文件且分类保留、模型合并无 frontmatter 仍保留分类、个人档案不与规则配对；CLI `memory add/list`（文本 / `--json` / 退出码 / 未登录报错）；端到端跨设备（A 写入 → `sync` 推送 → B 拉取可读可注入 → B 重复记录不新建 → B 新增推回 → A 拉取可见）。

M9 全量回归：**3086 passed / 1 failed / 16 skipped**，唯一红仍是 M0 基线就有的 `test_dashboard_data_field_order_stable`，无新增失败。

M10 全量回归：**3131 passed / 1 failed / 16 skipped**，唯一红仍是 M0 基线就有的 `test_dashboard_data_field_order_stable`，无新增失败（较 M9 新增 45 条测试：`test_memory_graph.py` 14、`test_memory_consolidate.py` 11、`test_m10_cli.py` 5、`test_m10_resume.py` 4、`test_m10_service.py` 6、`server/mcp_server/tests/test_memory_tools.py` 5）。`server/vault/tests` + `server/mcp_server/tests` 合计 **412 passed**。

M10 个人记忆图谱（`memory_graph.py` / `memory_consolidate.py` / `asset_meta.py` / `memory.py` / `resume.py` / `service.py` / `cli.py` / `mcp_server/tools.py`）行为边界：

- **真相层与派生层**：vault Markdown + Git 仍是唯一真相；`.harness-cache/memory.sqlite3` 只存可重建的节点 / 边 / 情节与短期观察，`rebuild_index` 全量重建幂等并保留概念节点与推断边；损坏库自动隔离 `memory.sqlite3.corrupt-<时间戳>`（重名加 `-1` 后缀）后重建，回退路径为扫描 + BM25；`scope` 同时参与过滤与检索文本，`memory profile writing` / `memory search writing` 可命中带该范围的条目（含 fallback）。
- **元数据与过滤**：`status / confidence / scope / valid_from / valid_to / evidence / supersedes` 解析容错并进入合并 / 检索；`resume / context / inject` 排除 `deprecated`、已过期、未生效资产，索引行展示状态 / 置信度 / 范围 / 有效期；旧条目留在文件与时间线可查；`memory add` 去重跳过 `deprecated`，`scope` 更新取并集。
- **观察与整理**：观察只进本机侧车（TTL 14 天），不进 Git；`consolidate_memories` 高置信（≥0.75）才生成 `status=inferred` 的个人档案，低置信 / 缺证据 / 非法输入 / 模型异常转 `needs_review` 或保留观察；冲突旧条目 `deprecated + valid_to + superseded_by`，新条目写 `supersedes`；模型关系只写图谱不改规则正文；无模型模式仅确定性去重且无匹配观察保持 pending，确定性更新后同步重建图谱（`graph status` 不残留 stale）；单批证据只认本批观察，避免张冠李戴；部分关系失败时对应观察优先转 `needs_review`。
- **服务与同步**：`run_sync` 成功后自动重建图谱（失败只记 `detail.graph` 不阻断同步）；`run_nightly` 在 `adopt` 后整理观察、刷新图谱并回推，整理异常使 `ok=false` 但已落盘变更仍回推；`.harness-cache/` 与 `distilled/*/` 经 `.git/info/exclude` 本地排除（保留 `distilled/manifest.json` 可随同步下发），SQLite 侧车与整理审计不会进 Git 导致二次同步脏提交。
- **工具与跨设备**：CLI `memory search / entity / timeline / remember / observations / consolidate / profile`、`graph rebuild / status` 与 5 个 MCP 工具（总 11）全离线；测试覆盖每链路至少两轮（含 CLI 行为与 MCP 离线调用）、损坏库自愈、图谱不可用回退、模型失败保留观察、跨设备 A→B→A 同步后图谱与检索一致，并另做真实 CLI 子进程冒烟。
- **测试判定说明**：`scan_local` 对非 UTF-8 文件按既有约定跳过（不崩溃、不影响其余资产）；`resume` 对损坏 YAML frontmatter 按无元数据兜底；日期边界以 `date.today()` 相对计算，`valid_to == today` 仍有效、`valid_from == today` 已生效。

M11 全量回归：**3171 passed / 1 failed / 4 skipped**，唯一红仍是 M0 基线就有的 `test_dashboard_data_field_order_stable`（DashboardData 多出 `convergence` 字段致字段顺序错位），无新增失败。`server/vault/tests` + `server/mcp_server/tests` 合计 **440 passed**（较 M10 的 412 新增 28 条：`test_m11_assets_events.py` 11、`test_m11_tools.py` 8、`test_m11_desktop.py` 9；既有 `test_layout / test_ontology / test_materialize / test_mcp_server` 按新行为同步调整）。

M11 反馈闭环、通用写入与轻量桌面端（`rule_events.py` / `rule_health.py` / `assets.py` / `desktop.py` / `desktop_ui.py` / `asset_meta.py` / `memory.py` / `memory_consolidate.py` / `context.py` / `cli.py` / `layout.py` / `service.py` / `mcp_server/tools.py`）行为边界：

- **事件分两级存储**：本机明细 `.harness-cache/usage/events.jsonl` 可保留备注 / 任务号（最长 240 字）；跨设备汇总 `usage/<device_id>.jsonl` 只写 `eid / ts / asset_id / event / project / source` 脱敏字段，随 sync 提交；读取合并本地与 `usage/*.jsonl` 按 `eid` 去重、坏行跳过、时间升序，支持按资产 / 事件 / 来源 / 时间 / 条数过滤；短 ID 事件带项目时优先归到 `projects/<project>` 同名资产，避免误算到全局同名规则。`surfaced` 仅在 `context / inject / memory search` 与 MCP `get_context / memory_search` 返回时自动记录，纯库函数默认静默。
- **审计只建议不自动改删**：`audit_vault` 输出 `ok / review / orphan / stale` 及原因、指标；结构孤岛、超期未用、失败占比高、漏触发、误导 / 纠正、冲突、踩坑缺场景、证据只有 ID 无摘要、重名、过期 / 待复核分别给出复核 / 合并 / 归档建议；`deprecated` 不审计。阈值可配，低频未用不直接判死。
- **证据摘要持久化**：`evidence_notes` 作为列表字段进入元数据并集与个人档案读写，`memory consolidate` 在有模型创建 / 更新和无模型确定性更新时都写入 `"<obs_id>: <摘要>"`，旧资产有 `evidence` 无摘要会被审计提示补全。
- **通用资产写入**：`add_asset` 自动编号、正文重复不新建、踩坑强制绑定已存在同项目场景；写入后刷新图谱，刷新失败返回 `graph_refreshed=false` 与 warning 而不丢已写文件；场景支持触发上下文 / 期望行为；项目名做了路径穿越校验。
- **Skill 与工具**：`harness/skills/rule-curation.md` 随骨架创建（不覆盖修改）并进入物化清单；CLI 新增 `asset add / rule feedback / audit` 与 `memory add --evidence-notes`；MCP 工具 11 → 14（`asset_add / rule_feedback / rule_audit`），`get_context` 与 `memory_search` 自动记录 `surfaced`。
- **桌面双模式**：客户端保存配置时剥离 `env_file / nightly`，禁止保存模型配置与夜间整理；服务端额外校验夜间时间、写入 `llm.env`（API Key 留空沿用已有，界面不回显密钥）并允许夜间整理。两种模式的立即操作都走 `service.run_once`，与计划任务共享日志与 `last-run.json`；计划任务客户端只装登录 sync，服务端装 sync + nightly。
- **首次启动引导**：缺少配置或旧配置缺少 `onboarding_completed: true` 时进入四步向导（使用方式 → 档案 / 仓库 / 本机目录 → 初始化或跳过 → 完成），旧配置字段自动回填；完成后持久化标记，主界面顶部「使用引导」可随时重开并返回主界面不丢原配置。
- **SSH 公钥辅助**：填写 `git@` / `ssh://` 仓库地址首次保存或拉取失败于 `Permission denied (publickey)` 时，自动检查 / 生成 `~/.ssh/id_ed25519` 并弹出公钥与复制按钮；「基本配置 → SSH 公钥」可随时查看或复制，`HARNESS_SSH_DIR` 可覆盖密钥目录。
- **打包验证**：PyInstaller one-folder 产物 `dist/personal-vault/personal-vault.exe` 约 35 MB；`console=False` 下入口对 stdout/stderr 为 None 兜底；构建排除重依赖后通过 `server.recall` 包懒加载（只引 bm25 时不再带出 FastAPI / SQLAlchemy），避免「开发机能跑、打包缺模块」。打包 exe 实测 `--headless-status`、真实本地裸仓库上两次 `--run-service run --mode sync`（含新增规则提交并推送、写 `service.log` / `last-run.json`）通过；GUI 冒烟验证空配置首次分步引导（回填、真实初始化、完成写标记）、旧配置进入引导、完成后重启直达主界面、主界面重开引导并返回保留配置，以及客户端无模型页 / 服务端有模型页与标签切换。
- **遗留**：Gitee 个人 vault 远端仍因本机 SSH 公钥未在账号生效而无法做真实跨设备验证；其余链路已用本地裸仓库和真实打包 exe 验证。桌面端目前仅支持 Windows 计划任务，非 Windows 需自行用 cron 调用 `harness service run`。

M12 资源全链路拆分、开发端预升维与服务端候选验收（`pipeline.py` / `prompts.py` / `pre_distill.py` / `validation.py` / `layout.py` / `assets.py` / `rule_events.py` / `resume.py` / `materialize.py` / `memory_graph.py` / `service.py` / `cli.py` / `mcp_server/tools.py`）行为边界：

- **环节可替换**：六环节 `trigger / record / sync / distill / validate / use` 的顺序与默认实现写死在 `pipeline.py`，`.teamharness/pipeline.yaml` 按环节覆盖 `handler: 包.模块:函数` 与 `options`；`StageContext.overrides` 优先于配置，配置优先于内置；未知环节、格式非法、包/模块/函数无法导入均抛 `PipelineError` 并说明是哪一项。`run_sync` 与 `run_nightly` 的同步 / 提炼 / 验收已走 `run_stage`，测试仍可 monkeypatch `service.sync` / `service.run_batch`（内置 handler 运行时查属性）。
- **提示词外置**：`prompts.py` 内置 `dev-pre-distill / rule-validate / behavior-judge / subagent-behavior`，vault `.teamharness/prompts/<name>.md` 存在且可解析时覆盖默认稿；`ensure_layout` 只写缺失文件，不覆盖用户修改；验收报告记录本轮实际 `prompt_version`。`subagent-behavior` 是无引导版本，只说明让子 agent 自行查代码与资料作答，不包含规则原文或期望结论。
- **开发端预升维与同轮自检**：`harness rule submit` 与 MCP `rule_submit` 先走 `trigger` 环节（默认成功事件跳过），再走 `record` 环节 `action=pre_distill`；`pre_distill` 支持规则与踩坑（踩坑必须带触发上下文 / 期望行为，可自动建候选场景并关联），写入 `status=candidate`、`pre_distill=true`、`origin_device`、`scope_hypothesis`、`review_status=pending`；支持可选 `self_check` 与 `behavior_test` 参数并严格校验（自检枚举/布尔/置信度、对照 probe 必填字段/verdict/最多 5 条/4000 字截断），非法参数抛 `PreDistillError`；`rule-curation.md` 约定同轮完成自检并派生两个隔离上下文子 agent 跑无提示行为对照，结果以 `local_behavior_test` 落盘；正文完全重复不新建；提供 `raw_context` 且带模型时按 `dev-pre-distill` 提示词结构化，模型返回不合规重试 3 次后报 `PreDistillError`。
- **候选跨端过滤**：`candidate_visible_locally` 以 `origin_device` 对比本机 device_id；`resume / context / inject / materialize / memory_graph.search_memory`（含 fallback、画像 all-active）都会隐藏其它设备的候选；旧候选没有 `origin_device` 时保持可见兼容。`read_device_id_for_vault` 只读不创建文件，避免读操作产生缓存目录副作用。
- **验收与自动处置**：`validate_candidates` 只处理 `status=candidate` 且 `pre_distill` 的条目；确定性正文重复直接驳回（不调模型）；`use_local_evidence`（默认 true，`pipeline.yaml` 可关）优先使用本地证据：本地对照任一 `misleading` 直接 `deprecated/rejected_behavior`（零模型调用）；本地对照全 `helpful` 且同轮自检 `generalizable=true / scope_fit=fit / misleading_risk=low / verdict=confirm / confidence≥阈值` 且为项目级规则时直接晋级 `confirmed`（零模型调用，`behavior_test=local_pass`、`validation_source=local_evidence`）；本地对照不充分时保持候选 `needs_review`（不跑服务端行为对照）；否则走模型判定 `narrow` 写入 `suggested_scope` 收紧范围（候选保留，`validation_rounds+1`）、`reject` 直接 `deprecated`、`confirm` 但低置信或高误导风险保持候选；服务端高置信 `confirm` 若本地对照已通过则直接采用 `local_pass` 不再调模型跑行为对照，无本地证据时仍按服务端行为对照（每 probe 4 次调用，裁判 `misleading` 驳回、`neutral`/异常保持候选、全 `helpful` 晋级）；无模型且无可用本地证据时 `skipped` 并标 `unverified`；每轮最大验收到 2 轮后不再跑服务端行为对照；`write=False` 不改文件也不写报告；报告写 `distilled/validation/<时间戳>.json`，统计新增 `local_evidence_used`，结果摘要写入夜间 `detail.validation` 与消息。
- **服务与工具**：`service.run_nightly` 在 adopt 之后调用验收、随后整理观察 / 重建图谱 / 回推；验收异常使 `ok=false` 并记入 detail 但不回滚已落盘变更。MCP 工具 14 → 15（`rule_submit` 增加 `self_check / behavior_test` 参数），CLI 新增 `rule submit --self-check / --behavior-test`（JSON，解析失败返回 1）；`rule-curation.md` 模板补充同轮自检与隔离子 agent 无提示对照说明。
- **测试**：`test_m12_pipeline_validation.py` 30 条，覆盖环节配置与替换、trigger/record、提示词兜底/覆盖/渲染（含 `subagent-behavior`）、预升维确定性/模型/异常路径、本地自检与对照证据落盘及非法参数、验收全分支（本地快路径/本地误导零模型驳回/本地通过跳过服务端对照/本地不充分保留/关闭本地证据回退服务端/确认/收紧后再确认/驳回/重复/无模型/低置信/高误导/行为误导/行为中性/模型异常/`write=False`/自定义提示词）、跨设备候选过滤（resume/context/materialize/图谱）、MCP `rule_submit` 参数与触发门禁、CLI `rule submit` JSON 参数与非法 JSON、夜间服务接入；`server/vault/tests + server/mcp_server/tests` 合计 **477 passed**。本地证据增强后全量回归：**3208 passed / 1 failed / 4 skipped**，唯一红仍是历史基线 `test_dashboard_data_field_order_stable`，无新增失败。

M13 初始规则种子包（`seeds.py` / `seed_assets/baseline/rules/` / `cli.py`）：

- **种子格式与来源**：33 条清洗后的通用规则以单个 Markdown 存放在 `seed_assets/baseline/rules/R001.md`～`R033.md`，每条带完整 frontmatter（`seed_id / title / category / tags / aliases / scope / status / confidence / evidence_notes / source / updated_at`）；保留旧编号在 `aliases`，内容去除项目名、旧软件名与机器路径。
- **导入语义**：`import_seed_pack` 先校验包名和 vault 骨架，再按 `seed_id` 扫描 `harness/rules` 跳过已导入项；新规则走 `assets.add_asset`，不强行占用固定编号（已有 `R001` 时自动顺延到 `R002`），导入后自动刷新记忆图谱；单条失败记入 `errors` 且 CLI 返回 1，不吞掉其余结果。
- **真实入库**：本机 `C:\Users\lt111\Desktop\personal-vault\vault` 已本地初始化并导入 33 条（`R001`～`R033`），重复导入结果 `created=0 / skipped=33`；远端 Gitee 因 SSH 公钥未授权尚未推送。

M9 个人本体层与统一索引（`asset_meta.py` / `memory.py` / `resume.py` / `context.py` / `nightly.py`）：`server/vault` 313 条 + `server/mcp_server` 54 条 = **367 条全绿**，其中新增 `test_ontology.py` 26 条、`test_memory.py` 23 条。

- **统一元数据**：`asset_meta.py` 提供 `split_frontmatter / meta_fields / string_list / merge_frontmatter`，规则 / 踩坑 / 场景 / 个人档案共用 `title / category / tags / aliases / related`；损坏 frontmatter 按无元数据容错；`merge_frontmatter` 三方列表并集去重保序、保留来源其他字段、title 顺序为 正文 frontmatter → 正文一级标题 → 左 → 右 → 兜底、category 为 正文 → 左 → 右 → 默认；三方都无元数据时不造空 frontmatter。
- **个人本体分类**：`memory.py` 新增 `term` 常用语 / `entity` 描述对象；`MemoryItem` / `render_memory` / `add_memory` / `list_memories` 支持 `aliases / related`，`memory add` 增 `--aliases / --related`，`memory list` 展示标签 / 别名 / 关联。
- **统一资产索引**：`resume.py` 新增 `category_label_of / ref_group / group_refs / ordered_refs / render_index_line`；`RuleRef` 扩展 `category / tags / aliases / related` 与 `to_dict` 的 `kind_label / category_label`；BM25 检索纳入标题、别名、标签与正文；`render_resume` 输出按分类分组的资产段（组顺序：偏好 → 个人信息 → 近期关注 → 常用语 → 描述对象 → 自定义分类（字母序）→ 规则 → 踩坑 → 场景 → 个人档案；组内个人档案在前），支持 `show_assets=False` 供 context 去重。
- **context / inject**：`vault_context` 新增 `index: [{category, items}]`、`CONTEXT_VERSION = "vault-context-v2"`，保留 `rule_index / memory_index` 兼容字段；`render_context` 顺序为 本体背景 → 续接简报（仅决策 / TODO）→ 统一资产索引；`build_injection` 输出行内分组标签 `[偏好·个人档案]` / `[偏好·规则]`（分类等于类型时只写 `[规则]`），超预算从尾部裁剪并注明省略条数，个人分类组优先保留。
- **夜间批**：`_build_entry` 对个人档案走 `ensure_memory_frontmatter(extra_raw=右)`、对规则 / 踩坑 / 场景走 `merge_frontmatter`，左右 `tags / aliases / related` 取并集并保留 `category` 与来源字段；`PROMPT_VERSION = "nightly-v3"`，提示词补充常用语 / 描述对象口径与「不写 frontmatter、元数据由系统保留并取并集」。
- **实测链路（各至少两遍）**：`test_ontology.py` 覆盖元数据解析 / 并集 / 容错、term / entity 往返与校验、统一分组顺序与同分类相邻（个人档案在前）、别名 BM25 命中、context payload / Markdown 去重、inject 分组标签与预算截断、规则与个人档案夜间批合并元数据并集（含无元数据不造 frontmatter）、损坏 frontmatter 与未知分类 / 空库边界、CLI 参数与重复 / 非法分类报错、跨设备两轮推拉（A → B → A 与幂等复同步）后统一索引一致；MCP `get_context` 既有测试同步全绿。

M5 的行为边界（与第 5.3 节、第 12.6 节一致）：

- **摘路由不删代码**：`_register_asset_routers` 默认只注册 webhook / binding / governance / assets；team / comm / well-known 由 `TEAMHARNESS_ENABLE_LEGACY_ROUTES`（1/true/yes/on）控制，未注册时 `_configure_asset_services` 也跳过 team/comm 服务注入。
- **CORS 白名单**：默认 `http://127.0.0.1:8080`、`http://localhost:8080`；`TEAMHARNESS_CORS_ORIGINS` 逗号分隔追加并去重；显式写 `*` 会被忽略（即使只写 `*` 结果也是空列表），不与 `allow_credentials` 并存。
- **nginx 入口层 404**：`location ^~ /v1/comm/`、`location ^~ /v1/team/`、`location = /.well-known/agent-card.json` 直接 `return 404`，不转发上游；路由一致性测试同时识别「代理到 upstream」与「显式 404 阻断」两类 location。
- **webhook 与上传**：`/v1/webhook/git` 只放行 `172.16.0.0/12`、`10.0.0.0/8`、`192.168.0.0/16`、`127.0.0.1` 后 `deny all`；`client_max_body_size 200m`。
- **compose 安全默认**：nginx 端口 `127.0.0.1:${NGINX_PORT:-8080}:80`；Gitea 端口绑 `${GITEA_BIND_ADDR:-127.0.0.1}`（3000 与 2222 各一条）；`POSTGRES_PASSWORD` / `GITEA_SECRET_KEY` / `WEBHOOK_SECRET` / `GITEA_ADMIN_PASS` 用 `${VAR:?…}` 必填，不再保留 `change-me-in-prod` 一类弱默认；`gitea-init` token scope 收至 `["write:repository"]` 且不再写入共享卷；新增 `deploy/.env.example`（`.gitignore` 加 `!.env.example` 放行）。
- **迁移只改名不覆盖**：根级五分区 → `harness/*`；`modules/<m>/…` → `projects/<m>/…`；`submodules/<s>/…` 逐层压平成 `projects/<m>-<s>/…`（嵌套目录会被 `scan_local` 漏扫）；项目下非 R/G/S 旧分区原样保留并在 notes 里说明；`.teamharness/private/` 资产按同一规则纳入 vault、无法归类的进 `secret/private/`；已有 `.gitignore` 只追加缺失的必需忽略项；同名同内容记 `skipped`、不同内容记 `conflict` 且双方保留；有冲突或错误时退出码 1；重复执行幂等；`--dry-run` 不创建骨架、不移动文件。
- **文档与代码一致**：README 与 TECH_PROPOSAL 重写为当前实现的个人金库架构；旧团队链路在文档中明确标注「保留代码、默认停用」，不再作为现状描述。

M3 之后 `server/vault` 是 **115 条全绿**（原 81 + 夜间批 30 + CLI 与扫描新增 4）。同时修掉了那两个 `test_llm_provider` 红——它们不是环境噪音：本机若配了 `LLM_BASE_URL` / `LLM_API_KEY`，构造函数里的 `or` 会把显式传入的空字符串当成「没传」，静默捡起真实凭据发网络请求。改成只有 `None` 才回落环境变量后，缺配置重新有了明确报错路径。

M4 之后 `server/vault` 172 条 + `server/mcp_server` 54 条 = **226 条全绿**（vault 新增 `test_resume` 20、`test_context` 12、`test_dossier` 18、CLI 4；`test_mcp_server` 新增 `get_context` 4 条并把工具计数 5→6）。全量回归：**2874 passed / 1 failed / 16 skipped**，唯一红是 M0 基线就有的 `tests/integration/test_dashboard_visual.py::TestDashboardDataBaseline::test_dashboard_data_field_order_stable`，无新增失败。真实模型冒烟：`harness dossier demo` 一次调用产出三份草稿，decisions 保留原有决策条目、todo 保留已完成项并补出由踩坑推导的待办。

M3 的行为边界（与第 5.4 / 5.5 节设计一致）：

- **服务端只产建议，不改资产**。判定「该合并」也只生成带 `aliases` 的新条目交给客户端，绝不回写推上来的文件。判错的最坏结果是客户端不采纳，而不是把规则改坏。
- **确定性先跑**：指纹相同直接判重、相似度低于 0.6 直接放过，只有中间区间的才花模型调用；无模型时降级为「全部转人工」而不是整批失败。
- **五条红线在代码里**：枚举外决策、`confidence < 0.75`、`retest = partial`、`verdict = cross` 且要动手、跨项目合并——任一命中就进待确认，模型说了不算。模型连 `delete` 这个选项都没有。
- **判定要落地还得有料**：模型说该合并却没给 `merged_content` 时，不拿左的原文凑数（那会丢掉右的增量），转人工并写明原因。
- **指纹按最终写入的文本算**。这是实测踩到的坑：对着去尾换行的字符串算哈希、却把带换行的正文写进文件，客户端 `adopt` 重算后永远不相等，每次合入都被判成「版本不同」。
- **同项目才自动合并**。两个项目各自有 `R001` 是常态；跨项目内容相同只作「各自保留」，升维到顶层属于结构变更，必须人定。
- **待确认项必须说明卡在哪**。`blockers` 里区分「模型不敢下结论」和「结论有了但落不了地」，降级原因排最前。

M4 的行为边界（与第 5.6 / 6 节一致）：

- **档案服务端只出草稿**：`harness dossier <项目>` 只写 `distilled/projects/<项目>/dossier/`，不碰 `projects/<项目>/docs/`、不 commit；落地分两步，由客户端 `--apply` 显式执行。
- **`apply` 不静默覆盖用户文档**：`distilled/dossier-state/<项目>.json` 记录上次 dossier 写入的哈希；只有「是 dossier 写的且之后没被改过」才会备份后覆盖，手写或手改过的文档进 `pending`（`--force` 才覆盖，覆盖前仍备份到 `distilled/backup/<时间戳>/`）。
- **模型起草可降级**：有模型时起草 `overview / decisions / todo` 三份全文（schema 校验缺字段或调用异常一律降级为确定性草稿并写明原因）；无模型时确定性版本仍然可用：overview 是资产索引，decisions 原样保留现有记录，todo 保留未完成项并列出「没有可回测场景的踩坑」（场景正文里引用了该踩坑编号才算有回测）。
- **续接简报纯离线**：`resume` / `context` / `inject` / MCP `get_context` 只读本机文件，不访问网络、不调模型；`since` 只过滤带日期的条目，无日期条目保留（宁可多给，不静默吞掉一条决策）。
- **规则排序可解释**：显式 `--query` 才用 BM25 打分（标题 / 别名 / 标签 / 正文）；没给查询词时按「本项目优先 → 个人档案 → 规则、踩坑、场景 → ID」稳定排序，不靠自动推断的查询词制造假相关性（BM25 的中文单字 token 会把「建表」和「构建」算成相关）。
- **注入受预算约束**：`inject` 默认 4000 字符，顺序即优先级（本体背景 → 决策 / TODO → 统一资产索引；索引内个人分类分组在自定义分类与默认规则组之前），只在统一资产索引尾部裁剪**并强制写一行省略说明**（省略说明不计入预算，否则被截断了没人知道）。
- **每轮注入只带索引与摘要**，不带规则正文全文；模型需要正文时按索引里的路径读本机文件。`inject --write` 落 `.harness-cache/injection.md`（已在 `.gitignore`），供只支持文件注入的客户端读取。
- **MCP `get_context` 不走 bridge**：它只读本机 vault，与团队通信链路（`ask_peer` 等，默认关闭）解耦；vault 路径按「显式参数 → `HARNESS_VAULT_ROOT` → 激活账号 profile」解析，找不到目录返回明确 error 而不是空上下文。
- **待办保持文档顺序、决策按日期倒序**：决策的新旧顺序有意义；待办清单的先后本身就是人排的优先级，不按日期重排。
- **占位词整行匹配**：`（暂无）` / `无` / `TODO` 这类占位必须整行就是占位词，否则「无日期待办」会被误当占位吞掉。
- **`apply` 与无模型草稿一致**：确定性草稿的 decisions / todo 会原样带回现有文档内容，所以首次 `--apply` 时这两份往往与本地逐字一致，走 `skipped` 而不是覆盖或冲突。
- **上下文装配的出口是 `inject` 与 MCP `get_context`**，不改写 `CLAUDE.md` / `.cursorrules` 这类用户规则文件（避免污染）；`mapping.yaml` 仍不生成——物化直接按 `coding_adapters` 的 `memory` 模板解析路径，旧映射表已被 `materialize.py` 取代。

M2 的行为边界（实现层面的取舍，与第 4 节设计一致）：

- **本机赢 + 远端留档**：同一文件两侧都改时，本机内容一个字节不动，远端整份写进 `sync-conflicts/<时间戳>/<原路径>`。明确不做三方文本合并——规则是断言式短句，行级合并能「成功」却产出谁都没写过的规则。
- **远端删、本地改**：保留本地文件，另存一个 `<路径>.remote-deleted` 记号，远端删除意图可查。
- **`-s ours` 合并历史**：只记录远端为第二父提交、内容全取本地。不做这一步，`push` 会被 non-fast-forward 拒掉（文件合了、历史没合）。
- **提交后必须重算三点关系**：`build_plan` 在两侧一致时会提前返回、不设 `base_sha`；提交改变 HEAD 后若不重算，会掉进「无共同历史」分支，把远端整棵树误当成历史分叉留档。
- **本机产物走 `.git/info/exclude`**：`sync-conflicts/` 与 `.teamharness/sync.log` 不写进仓库根的 `.gitignore`（那是仓库资产、要跟着同步走），改用本地排除，避免 `git add -A` 把它们带进提交传给对方机器。
- **`manifest` 内联正文**：夜间合并出的新规则在服务端不提交、客户端本地也没有，只能随清单下来。按 500 条 × 1KB 约 500KB，换来客户端 adopt 全程离线可做、可重放。
- **别名识别优先于「本地有无」**：合并产出的新 ID（如 R055）在本机必然不存在，若先判「本地没有就新增」，旧条目（G001）会留着，注入时同一条规则出现两次。所以先查 `aliases` 里哪些在本地真存在。
- **删除旧文件前必备份**：备份走 `distilled/backup/<时间戳>/`，不用同目录 `.bak`——同目录多出的 `.md.bak` 会被注入器误扫成一条资产。

M1 已落地的行为边界（实现层面的取舍，与第 2–3 节设计一致）：

- 机关目录 `%APPDATA%/harness`，可被 `HARNESS_HOME` 整体覆盖；账号按 slug 分目录，
  slug 折叠改变原名时自动追加哈希，避免 `a/b` 与 `a-b` 合流。
- `device_id` 一经生成不再变；重复 bootstrap 复用，只有显式 `--device-id` 才改。
- 骨架只创建缺的，已存在的 `MEMORY.md` / `INDEX.md` / `harness/README.md` 一律跳过。
- 物化默认不覆盖本机文件；本机被手改过 → 报 conflict 并保留；`--force` 覆盖前写 `.bak`。
- 目标目录已有内容且不是 Git 仓库 → 拒绝执行，不删任何文件。
- 暂不生成 `mapping.yaml`：旧映射假设「仓库根 = 记忆目录根」，新模型二者分离，M4 重写。
- 暂不 hook 到 `CLAUDE.md` / `.cursorrules`：属于「上下文装配」，放在 M4，避免现在污染用户规则文件。

---

## 12. 安全模型：家用常开主机 + 异地笔记本

### 12.1 先认清暴露面（按当前 `deploy/` 的事实）

| 事实 | 位置 | 风险 |
|---|---|---|
| nginx 监听 80 明文，且端口映射为 `"${NGINX_PORT}:80"`（绑 0.0.0.0） | `docker-compose.yaml:327` | 一旦做了端口映射，同网段与公网都能明文访问 |
| 全部 `/v1/*` 无统一前置鉴权，靠各端点自校验 | `nginx.conf:126` 兜底 | 漏一个端点就是一个洞 |
| CORS 为 `allow_origins=["*"]` + `allow_credentials=True` | `server/app.py:539` | 任何网页都能发起带凭据请求 |
| `.well-known/agent-card.json` 匿名可读 | `server/app.py:50` | 对外暴露服务存在性与端点结构 |
| Gitea 未映射端口 | `docker-compose.yaml:119` | 安全，但**客户端根本推不上 Git**（功能缺口） |
| `GITEA_TOKEN` 写在共享卷文件里 | `docker-compose.yaml:185` | 同网络内任一容器可读 |
| 默认口令 `change-me-in-prod` / `teamharness` | `.env` 默认值 | 忘改即失守 |
| API Key 已是 sha256 存储 + rotate/revoke；本轮补设备绑定 / 有效期 / scope / 限流 | `binding/auth_service.py`、`binding/limiter.py` | 遗留：签发/轮换端点 admin 守卫 |

威胁模型按「后果 × 概率」排序，最该防的不是黑客，而是**凭据泄漏**和**备份丢失**：

1. 笔记本丢失 / 磁盘被取 → 本地 vault 全量会话泄漏。
2. 凭据误提交（dotfile、CI 变量、截图）→ 直接读全库。
3. 服务端被入侵（弱口令、容器逃逸、依赖漏洞）→ 全部对话 + 代码。
4. 传输被中间人（明文 HTTP）→ 会话与 token 裸奔。
5. 端口暴露被扫描 → 自动化撞库、0day 打点。

### 12.2 结论：不要开公网入站

推荐拓扑（**零公网入站**）：

```
笔记本 A ─┐
          ├─ WireGuard/Tailscale 私有网（10.x.x.x）─→ 家用主机（只监听 wg0 + 127.0.0.1）
笔记本 B ─┘                                         └─ nginx / Gitea / MCP 全在内网
```

理由，按现实条件排：

- 国内家宽普遍**封禁 80/443 入站**，且大量是 CGNAT（没有独立公网 IPv4）。直接端口映射大概率根本不通，能通的也会在几分钟内被全球扫描器发现。
- 隧道方案下服务器**不需要任何公网监听**，攻击面从「整个互联网」缩到「你自己的几台设备」。
- 换 IP、换城市、酒店网络都不影响，客户端连的是私有网地址。

三种可选实现，按适用条件选：

| 方案 | 适用 | 代价 |
|---|---|---|
| WireGuard 自建（推荐） | 有公网 VPS 或能拿到公网 IP | 需要维护一台小 VPS 做入口，数据仍留家里 |
| Tailscale / ZeroTier | 无公网 IP、想零维护 | 依赖第三方协调服务，国内链路质量不稳定 |
| Cloudflare Tunnel + Access | 无公网 IP、需要浏览器访问 | TLS 在 Cloudflare 终止，等于把明文交给第三方 |

`frp` 单独用不行：它只是把端口搬到 VPS 上，公网照样扫得到，必须再叠一层 mTLS 或 WireGuard。

### 12.3 入口与 TLS

- 所有容器端口改成只绑回环：`- "127.0.0.1:${NGINX_PORT}:80"`，让隧道成为唯一入口。这一行改动最小、收益最大。
- 隧道内侧仍建议 `nginx` 加 443 + 内部 CA 自签证书，避免「内网所以无所谓」的惯性；`HSTS` 只能在 HTTPS 终端下发（现配置第 70 行已注明这点）。
- 若确实要开 443：证书用 DNS-01 签发（HTTP-01 需要 80 端口），只放行 443，`TLSv1.2+`，关掉 `server_tokens`。

### 12.4 身份与凭据

现有 `AgentApiKey`（sha256 存储 + rotate + revoke）本轮已补：

1. **一设备一 key**：key 绑定 `device_id`，入库记录签发设备；服务端拒绝「A 设备的 key 从 B 设备用」（`X-Device-Id` 不匹配返回 401）。
2. **有效期**：默认 90 天（`expires_at`），过期拒绝；轮换继承旧 key 的设备与 scope 并重算有效期。CLI 到期提示属后续体验项。
3. **最小 scope**：`admin / member / read` 三档，admin 满足任意要求；laptop 拿 member/read，管理 key 只放服务器本地或 tailnet 管理机。旧 key 无设备/有效期记录按 member 兜底放行（向后兼容）。

凭据存放：钥匙串（Windows Credential Manager / macOS Keychain），**不写进 profile.yaml、不进仓库**——`config.py:461` 已有「api_key 不落盘」的先例，沿用它。

丢失处置：`harness revoke --device <id>`，服务端立即失效，vault 里再删掉该 device 的分片（可选保留以便取证）。

限流：`/v1/assets/*` 鉴权失败按 IP+key 前缀计数，5 次锁 15 分钟，锁定期间返回 429；成功一次即清空计数与锁定。限流器为进程内滑动窗口（`binding/limiter.py`），多副本部署时需换共享存储。遗留：`/v1/auth/apikey` 签发/轮换端点尚未加 admin 守卫，部署时该端点只在 tailnet 内可达。

### 12.5 Git 通道（当前的功能缺口，也是安全重点）

现状是「Gitea 不暴露端口」→ 客户端推不上去。两条路：

- **A（推荐）**：Gitea 只监听私有网（`wg0`）的 22 与 3000；每台笔记本一枚 SSH key，仓库设为 private；推送走 `ssh://git@10.x.x.x:2222/...`，**不走 HTTP**（避免 token 出现在 URL 与日志里）。
- **B（更轻）**：不用 Gitea，主机上建 bare repo + `git-shell`，客户端只持 SSH key。少了 Web UI 与 PR 流程，个人场景完全够。

两条都要做：仓库 private（已默认）、关闭注册（已做）、`GITEA_TOKEN` 改为环境变量注入而非落共享卷、token scope 收到 `write:repository` 单项。

> M5 落地情况：compose 已把 Gitea 端口绑定到 `${GITEA_BIND_ADDR:-127.0.0.1}` 的 3000/2222（默认回环，设成私有网卡地址即在私有网可达）；`gitea-init` 的 token 只取 `write:repository` 且不再写共享卷；服务端访问 Gitea API 的 `GITEA_TOKEN` 改为 `deploy/.env` 显式注入。

### 12.6 代码层需要改的四处

> 以下四处均已在 M5 落地（`tests/deploy/test_app_security.py`、`test_deploy_hardening.py`、`test_nginx_routing.py` 守护）。

| # | 位置 | 改法 |
|---|---|---|
| 1 | `server/app.py` CORS | `allow_origins` 收敛为 `["http://127.0.0.1:8080"]` 或同源；`allow_credentials` 与 `*` 不能并存 |
| 2 | `server/app.py` 路由注册 | 个人部署不注册 `.well-known/agent-card.json`（A2A 发现对单用户无意义，只增加暴露面） |
| 3 | `nginx.conf` webhook | `/v1/webhook/git` 不经公网入口暴露；只允许容器网段 + 严格 HMAC（`WEBHOOK_SECRET` 必改） |
| 4 | `nginx.conf` 体积 | `client_max_body_size` 已提到 200m；当前为本地采集 + Git 同步，尚无 REST 会话上传通道，8MB 分卷是未来上传器的约束 |

另加两条工程约束：

- **日志脱敏**：会话正文、token、完整路径不写日志；只记 `device_id / session_id / 字节数 / 结果`。已全量排查服务端日志路径，未发现 token / 会话正文 / 绝对路径落日志，未新增未使用的脱敏工具；未来加采集器时别破这条。
- **依赖固定**：镜像与 pip 依赖锁版本，`docker compose pull` 与 `uv lock` 定期跑，别用 `latest`。

### 12.7 静态数据与备份

- 全盘加密（BitLocker / VeraCrypt），尤其 `gitea-data` 与 `postgres-data` 两个卷。
- 备份 3-2-1：本地一份、异地加密一份（`age` 或 `restic`）、每季度做一次**恢复演练**。备份不加密等于把全套会话抄了个副本放外面。
- 不建议默认对 `conversations/` 做逐文件加密：加密后服务端无法检索，「换机免复述」的收益直接归零。除非要上公网对象存储，那时再权衡「加密 + 客户端本地明文缓存」。

### 12.8 运营清单（部署当天就要有）

- 主机防火墙默认 deny inbound，只放行 WireGuard 的 UDP 端口。
- 路由器关 UPnP、不开 DMZ、不做多余端口映射。
- 证书与磁盘到期监控（死掉的服务比不安全的服务更容易让人绕路）。
- 审计：登录、key 使用、push 记录、异常体积上传。
- 自动更新走「先拉镜像到 staging，再切换」，别开无脑自动重启。

### 12.9 一个非技术风险

家里的服务器一旦承载工作内容，等于把公司代码、客户信息、内部决策放到了**公司管控范围之外**。多数公司的保密协议对此有明确限制。上传前先确认：哪些项目的对话可以出公司网络，哪些必须留在本地。技术上已落地「按项目开关上传」（`projects/<p>/sync.yaml: upload: false`，只挡出站、入站照常），这比事后补救便宜得多。


