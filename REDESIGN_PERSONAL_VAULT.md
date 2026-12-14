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
│   └── backup/<时间戳>/          # 被合并/覆盖前的旧文件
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
| 每日一次定时（可选，默认关） | 双向 | 同上 |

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

**批次边界钉在 commit 上。** 夜间分析不跑在活仓库上，否则分析到一半又来新推送就错位。`analysis_run(batch_id, as_of_commit, started_at, finished_at, status)` 先冻结快照再分析，任务幂等可重跑，失败不阻塞白天使用。

**跨设备去重的判据是「2+ 台独立复现」。** `cross_member` 改为 `cross_device`：同一模式在家用机和笔记本各自踩过才算稳定，才够升维；只有一台机器产生的先在项目内待着。

**合并必须留别名和贡献者。** 服务端把 G001（家用机）+ G007（笔记本）合并成 R055，本机 G001 得能认出「我被并进去了」。所以条目必带 `aliases: [G001, G007]` 与 `contributors: [device-a, device-b]`。没有这层，次日合入时本机会当成两条陌生新规则，重复入库。

**下发走 manifest，不走全量。** `distilled/manifest.json` 每条给 `id / version / content_hash / aliases / supersedes / scope / priority / source_commit`，客户端比对本地指纹只拉变化项。指纹的用途在这里，不在每轮注入。

### 5.5 合入决策交给模型

不做硬编码的三档人工确认。模型每次合入输出结构化判定，路由由可计算的阈值决定：

```json
{"asset_id":"R055","decision":"adopt|merge|reject",
 "confidence":0.0-1.0,
 "verdict":"exact|subset|cross|none",
 "retest":"all_pass|partial|all_fail",
 "reason":"一句话", "evidence":["G001","G007"]}
```

`confidence < 0.75` 或 `verdict = cross` 或 `retest = partial` → 落 `pending/`；其余自动执行。模型有把握就让它定，不必每条都问人。

现有枚举够用，无需新造：`DedupVerdict` 四判、`RetestResult` 三态、`PromotionStatus.PENDING_CONFIRMATION`（注释就是「熔断，待人工确认」）、`circuit_breaker_reason` 字段——这套状态机原本就是为这个场景准备的。

**三条红线，模型碰不到**（判断错误不可逆，conf=1.0 也不放行）：

1. 不物理删除，只打 `status=deprecated`；
2. 不覆盖未提交改动；
3. 覆盖前必留 `.bak`（沿用 `materialize.py` 现有行为）。

**两条可复现性要求**：`prompt_version` 入库，同一份 manifest 重放必须得同一结论；`reason` + `evidence` 落 `analysis_run`，否则一周后看到 pending 里躺着一条，没人知道模型当时在纠结什么。

**成本现实**：夜间批不能逐条调模型，两千条规则就是两千次调用，`BudgetManager` 当天打爆。先做确定性预筛——`content_hash` 相同直接判 `exact` 跳过，`difflib` 相似度 <0.6 直接判 `none`，只把 0.6–0.9 区间和需要抽象合并的批次送模型。`dedup.py` 本来就是先算相似度再分档，把「中间档交模型」接上去即可，能筛掉八成。

### 5.6 另外两块新增

1. **项目档案 job**：输入某项目的规则 + 踩坑 + 决策 → 产出 `docs/{overview,decisions,todo}.md` 草稿，存 DB 由 API 返回，客户端拉取落地。**服务端不直接 commit**。
2. **续接简报（resume）**：`GET /v1/context/resume?project=&since=` → 最近决策、未完成 TODO、相关规则 top-k。这是换机场景真正的验收点。

---

## 6. 换机 / 换账号的实际路径

```
harness login <account>          # 切 profile；首次输入仓库地址 + token（进 keychain）
harness bootstrap                # 一条命令恢复全部上下文
```

`bootstrap` 五步，全部有现成积木：

1. `git clone --filter=blob:none`（部分克隆，历史够检索、首拉不慢）
2. `coding_adapters/registry` 探测本机装了哪些 agent 软件
3. `working_copy` + `mapping` 把 `harness/` 物化到各软件的记忆目录
4. `desktop/auto_connect` 写 MCP 配置
5. 拉 `resume` 简报 + `MEMORY.md` + 项目 `INDEX.md`，作为「固定上下文」注入（对应 `agent_binding` 的 `fixed`）

**验收标准**：新机器一条命令后，开 Trae / Claude Code 第一句话就带着项目背景和上次进度，不需要人复述。

---

## 7. 数据模型增量（最小改动）

先**不**新建 `project` 表：现有 `module_path` 直接承载项目，`recall` 的索引下钻逻辑不用改。

只加两张表 + 三列：

```
analysis_run(batch_id, as_of_commit, started_at, finished_at, status,
             prompt_version, model, stats_json)        # 夜间批的批次记录，幂等可重跑

pending_candidate(id, asset_id, payload_json, confidence, verdict, retest,
                  reason, evidence_json, batch_id, created_at)   # 模型拿不准的落盘

asset_index += account_id, device_id, aliases, contributors
```

`aliases` / `contributors` 是合并识别的关键：次日客户端拿 manifest 合入时，靠 `aliases` 认出「这条规则吞并了我本地哪几条」。`owner` 保留兼容，`member × team` 在 vault 模型下恒等于「本人 × 空团队」。

`migrations/` 已有 alembic，走正常版本迁移。

---

## 8. 里程碑（每步可独立验证）

| 阶段 | 内容 | 验收 |
|---|---|---|
| M0 | 基线：uv + Python **3.12**（3.13 上 pygit2/pydantic 生态不稳），跑通现有测试子集 | 现有测试通过，知道哪些是红的 |
| M1 | 身份与骨架：profile 分身、`login`、vault 布局、`bootstrap` 物化 | 新目录 clone 后 harness 自动落盘到软件记忆目录 |
| M2 | 同步：`git_ops` 补 fetch/push/脏检查 + `sync` 编排 + `manifest` 下发与 adopt 合入 | 两机并行改规则 24h，`sync` 零数据丢失，冲突全部留档可查 |
| M3 | 夜间批：`analysis_run` 冻结快照 + 确定性预筛 + 模型判定 + pending 落盘 | 同一 `as_of_commit` 重跑两次结论一致 |
| M4 | 分析与续接：项目档案 job + resume + MCP `get_context` + DSH 每轮注入接本地 | 开箱带背景，无需复述；断网可注入 |
| M5 | 瘦身：摘 team/comm 路由、迁移脚本、重写 README/TECH_PROPOSAL | 文档与代码一致，无死代码路径 |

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
| M3 夜间批 | 未开始 | 待加 `analysis_run` / `pending_candidate`，接确定性预筛与模型判定 |
| M4 分析与续接 | 未开始 | 待接 `context.md` 到 MCP 工具、项目档案 job、DSH 每轮注入 |
| M5 瘦身 | 未开始 | 待摘 team/comm 路由 |

全量回归：**2779 passed / 3 failed / 16 skipped**，三个红与 M0 基线完全一致（`test_llm_provider` 两条、`test_dashboard_visual` 一条），无新增失败。`server/vault` 自身 81 条全绿。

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
| API Key 已是 sha256 存储 + rotate/revoke | `binding/auth_service.py` | 基线不错，缺有效期与设备绑定 |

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

现有 `AgentApiKey`（sha256 存储 + rotate + revoke）够用，补三件事：

1. **一设备一 key**：key 绑定 `device_id`，入库时记录签发设备；`status` 与 `bootstrap` 都带 device_id，服务端拒绝「A 设备的 key 从 B 设备用」。
2. **有效期 + 自动轮换**：默认 90 天，到期前 7 天 CLI 提示 `harness login --rotate`。
3. **最小 scope**：读（recall/context）、写（上传会话、push）、管理（签发 key）。laptop 只拿读写，管理 key 只放在服务器本地或 tailnet 管理机。

凭据存放：钥匙串（Windows Credential Manager / macOS Keychain），**不写进 profile.yaml、不进仓库**——`config.py:461` 已有「api_key 不落盘」的先例，沿用它。

丢失处置：`harness revoke --device <id>`，服务端立即失效，vault 里再删掉该 device 的分片（可选保留以便取证）。

限流：`/v1/auth/*` 与管理端点只允许 tailnet 来源；登录失败按 IP+key 前缀计数，5 次锁 15 分钟。

### 12.5 Git 通道（当前的功能缺口，也是安全重点）

现状是「Gitea 不暴露端口」→ 客户端推不上去。两条路：

- **A（推荐）**：Gitea 只监听私有网（`wg0`）的 22 与 3000；每台笔记本一枚 SSH key，仓库设为 private；推送走 `ssh://git@10.x.x.x:2222/...`，**不走 HTTP**（避免 token 出现在 URL 与日志里）。
- **B（更轻）**：不用 Gitea，主机上建 bare repo + `git-shell`，客户端只持 SSH key。少了 Web UI 与 PR 流程，个人场景完全够。

两条都要做：仓库 private（已默认）、关闭注册（已做）、`GITEA_TOKEN` 改为环境变量注入而非落共享卷、token scope 收到 `write:repository` 单项。

### 12.6 代码层需要改的四处

| # | 位置 | 改法 |
|---|---|---|
| 1 | `server/app.py` CORS | `allow_origins` 收敛为 `["http://127.0.0.1:8080"]` 或同源；`allow_credentials` 与 `*` 不能并存 |
| 2 | `server/app.py` 路由注册 | 个人部署不注册 `.well-known/agent-card.json`（A2A 发现对单用户无意义，只增加暴露面） |
| 3 | `nginx.conf` webhook | `/v1/webhook/git` 不经公网入口暴露；只允许容器网段 + 严格 HMAC（`WEBHOOK_SECRET` 必改） |
| 4 | `nginx.conf` 体积 | `client_max_body_size` 从 50m 提到 200m，并让采集器按 8MB 分卷（否则大批量上传会 413） |

另加两条工程约束：

- **日志脱敏**：会话正文、token、完整路径不写日志；只记 `device_id / session_id / 字节数 / 结果`。现有 logger 基本只记事件，加采集器时别破这条。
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

家里的服务器一旦承载工作内容，等于把公司代码、客户信息、内部决策放到了**公司管控范围之外**。多数公司的保密协议对此有明确限制。上传前先确认：哪些项目的对话可以出公司网络，哪些必须留在本地。技术上可以做到「按项目开关上传」（`projects/<p>/sync.yaml: upload: false`），这比事后补救便宜得多。


