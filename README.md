# TeamHarness 个人金库

> 把「规则 / 踩坑 / 场景 / 个人档案」和项目资料放进一个由 Git 托管的私有金库：换账号、换电脑时一条命令恢复上下文，不用从头搭。

## 是什么

TeamHarness 现在是一个**个人金库（vault）**：你在不同编码软件（Trae / Claude Code / Cursor / Codex / Windsurf / Qoder 等）里沉淀下来的经验，统一收进一个 Git 仓库，本机离线可用，服务端夜间做分析与去重，第二天客户端再拿回提炼后的结果。

- **本机磁盘是写时权威**：注入、编辑、开发只读本机 vault，断网也能用。
- **Git 只是搬运**：`harness sync` 在收尾 / 换机时做间歇同步，冲突本机赢、远端整份留档。
- **服务端只读快照、不回写仓库**：夜间批把建议写到 `distilled/`，客户端 `harness adopt` 合入。
- **四类资产**：抽象规则 `R`、踩坑实例 `G`、可回测场景 `S`、个人档案 `M`（偏好 `preference` / 个人信息 `profile` / 近期关注 `context` / 常用语 `term` / 描述对象 `entity`）；踩坑必须配场景，才能作为回归用例。
- **个人档案与规则同级**：`harness/memory/M0xx.md` 和规则走同一条链路——扫描、注入、夜间批去重合并、`adopt` 合入、回推同步；两者共用一套 frontmatter 元数据（`title / category / tags / aliases / related`），在统一资产索引里按分类成组、相邻展示，AI 可按分类双向查找；`MEMORY.md` 保留为简短的本体背景摘要。
- **记忆图谱与事实演化（M10）**：vault 仍是唯一真相（Markdown + Git），本机 `.harness-cache/memory.sqlite3` SQLite 侧车由 vault 派生、可随时重建；frontmatter 增加 `status / confidence / scope / valid_from / valid_to / evidence / supersedes`，支持短期观察（TTL 14 天）在夜间整理成带置信度的推断档案，冲突旧事实自动失效并保留时间线；提供离线检索、实体关系网、时间线、个人画像与观察写入工具。
- **不存对话原文**：只保留从对话里提炼出的规则、决策、待办与档案。

## 快速开始（客户端）

```bash
# 在仓库根目录安装（建议 uv）
uv sync
# 安装后提供 harness 命令；也可以 python -m server.vault.cli 调用
# Windows 桌面客户端启动时会自动写入 %USERPROFILE%\.local\bin\harness.cmd，并把该目录持久化到当前用户 PATH（HKCU\Environment\Path），新开终端即可直接使用 harness

# 1. 登记账号与本机 vault 目录（不拉仓库）
harness login alice --vault-url ssh://git@10.8.0.2:2222/alice/vault.git --local-root D:/vault

# 2. 一条命令恢复本机上下文：克隆/初始化 + 骨架 + 物化到编码软件记忆目录 + 上下文快照
harness bootstrap --account alice

# 3. 看当前状态（账号、device_id、vault、探测到的软件）
harness status
```

换一台电脑就是重新执行一次 `login` + `bootstrap`：vault 从远端拉全量，`harness/` 自动物化进本机编码软件的记忆目录，`context.md` 里带本体背景、项目续接简报与统一资产索引。

### 命令一览

| 命令 | 作用 |
|------|------|
| `harness login <账号>` | 登记或切换本机账号（一账号一 profile 目录，device_id 不变） |
| `harness bootstrap` | 克隆/初始化 vault + 骨架 + 物化 + 上下文快照 |
| `harness status` | 当前账号、vault、软件探测结果 |
| `harness materialize` | 把 `harness/` 重新物化到编码软件记忆目录 |
| `harness migrate` | 旧 TeamHarness 仓库布局（`rules/` + `modules/`）→ vault 布局 |
| `harness sync` | 与远端同步并把本机改动推到外部请求分支 `requests/<device_id>`（客户端不直接推 `main`） |
| `harness analyze` | 跑一次夜间批（确定性预筛 + 模型判定；无模型则降级为全转人工） |
| `harness adopt` | 把服务端产出的 `manifest.json` 合入本机 |
| `harness resume` | 某项目的续接简报（最近决策 / 未完成 TODO / 按分类分组的统一资产索引，离线） |
| `harness context` | 完整上下文（本体背景 + 续接简报 + 统一资产索引，离线） |
| `harness inject` | 输出每轮注入文本（受字数预算约束）；`--write` 写到 `.harness-cache/injection.md` |
| `harness dossier <项目>` | 生成项目档案草稿到 `distilled/`，`--apply` 才落地到 `projects/<项目>/docs/` |
| `harness project init <项目>` / `harness project list` | 建立 `projects/<项目>/` 目录与基础文档并把项目登记到 `INDEX.md`；重复调用幂等 |
| `harness skill list` / `harness skill install <技能> --target <技能目录>` | 查看金库技能并把目录式技能包或平铺技能安装到开发软件自己的技能目录（创建 `<target>/<name>/SKILL.md` 及附件；默认不覆盖不同内容，`--force` 才覆盖），并登记安装目标用于反向回传 |
| `harness skill note <技能> --reason <原因> --scenario <场景> [--source-tool <工具>] [--target <目录>]` | **模型专用**：在工具侧修改/新增技能后立即把原因与触发场景写入技能安装目录的隐藏便签 `.harness-change.json`；只写本机便签，不改金库，客户端回传自动读取 |
| `harness skill pending [--target <目录>]` | 检查已安装/物化到工具侧的技能副本是否被改动，列出待回传技能、变更文件及读取到的模型便签（`note` / `needs_record` / `missing_note_fields`）；`--json` 输出结构化结果 |
| `harness skill harvest [--reason <原因> --scenario <场景>] [--target <目录>] [--source-tool <工具>] [--dry-run]` | 将工具侧修改的技能反向回传金库；逐项读取模型便签，缺便签/冲突/单项异常只把该项写入失败收件箱并继续处理其他技能，已成功项照常回传并生成变更记录；显式 `--reason/--scenario` 仅作人工兜底；成功回传后清理便签；金库侧同时改动时归档到 `sync-conflicts/` 并返回冲突信息 |
| `harness change record --reason <原因> --scenario <场景> --action <create\|update\|delete> <目标路径...>` | 写入变更记录（`harness/changes/Cxxx.md` 或项目 `changes/`），供服务端审核与本机查询；`--source-tool` 记录来源工具 |
| `harness change list` / `harness change show <编号>` | 查询变更记录（含原因、场景、目标、操作、来源与前后哈希），`--json` 输出结构化结果 |
| `harness error list` / `show <编号>` / `resolve <编号...>` / `ignore <编号...>` | 查看/关闭/忽略本机失败收件箱（`.harness-cache/errors/`）：`list --status open\|resolved\|ignored\|all --source --category --limit`；`resolve/ignore --by --resolution` 支持多个编号；`--json` 输出结构化结果 |
| `harness memory add <陈述>` | 写一条个人档案（`harness/memory/M0xx.md`）：`--title / --category preference\|profile\|context\|term\|entity / --tags / --aliases / --related / --scope / --status confirmed\|inferred\|candidate\|deprecated / --confidence / --valid-from / --valid-to / --evidence / --evidence-notes / --supersedes / --json`；内容完全重复时不新建（已失效条目除外） |
| `harness asset add <rule\|gotcha\|scenario\|memory> <正文>` | 模型通用写入入口：自动编号并刷新图谱；`--project` 写项目资产，踩坑必须带已存在的 `--scenario`；提供 `--reason` 与 `--change-scenario` 时同步写变更记录；`--title / --category / --tags / --aliases / --related / --evidence / --evidence-notes / --status / --confidence / --valid-from / --valid-to / --source-tool / --json` |
| `harness rule feedback <资产ID> <事件>` | 记录规则触发 / 生效 / 失败 / 误判 / 冲突 / 漏触发等事件：`--project / --task-id / --note / --source / --json`；本地明细含备注，跨设备汇总只同步脱敏摘要 |
| `harness rule submit <正文>` | 开发端预升维提交候选：`--kind rule\|gotcha --project <项目> [--title] [--scope] [--scope-hypothesis] [--evidence-notes] [--trigger-context] [--expected-behavior] [--scenario] [--confidence] [--self-check <JSON>] [--behavior-test <JSON>] [--trigger-event] [--json]`；先过 `trigger` 环节，写入 `status=candidate`，默认仅本机可见，服务端夜间验收后自动晋级 / 收紧 / 驳回 |
| `harness seed import` | 幂等导入内置初始规则种子包（默认 `baseline`，33 条）：按 `seed_id` 跳过已导入规则，ID 被占用时自动顺延，不覆盖已有资产；`--pack / --account / --local-root / --json` |
| `harness audit` | 规则库健康审计（只读，不改删）：孤岛、效果异常、漏触发、误导、冲突、踩坑缺场景、证据无摘要、重复标题、过期 / 待复核；`--kind / --status ok\|review\|orphan\|stale / --stale-days / --review-days / --orphan-days / --limit / --json` |
| `harness memory list` | 列出个人档案（含状态 / 范围 / 标签 / 别名 / 关联），`--category` 过滤，`--json` 输出结构化结果 |
| `harness memory search [查询]` | 混合检索当前有效资产（BM25 + 1~2 跳图谱扩展）：`--kind / --project / --entity / --scope / --as-of / --depth / --limit / --include-inactive / --json` |
| `harness memory entity <名称>` | 查实体（ID / 标题 / 别名）的信息与关系网：`--depth / --limit / --as-of / --include-inactive / --json` |
| `harness memory timeline <名称>` | 查看节点有效期、关系边与相关观察的时间线：`--limit / --json` |
| `harness memory remember <观察>` | 写一条短期观察（只进本机 `.harness-cache/memory.sqlite3`，不进 Git）：`--category / --scope / --evidence / --source / --occurred-at / --json` |
| `harness memory observations` | 列出短期观察：`--status pending\|needs_review\|consolidated\|discarded / --include-expired / --limit / --json` |
| `harness memory consolidate` | 把待整理观察整理为长期记忆与关系边：`--no-llm`（确定性去重）/ `--dry-run` / `--limit / --json` |
| `harness memory profile [主题]` | 查看个人画像（按主题取偏好 / 信息 / 两跳相关规则）：`--as-of / --include-candidate / --limit / --json` |
| `harness graph rebuild` / `harness graph status` | 从 vault 全量重建 SQLite 记忆图谱 / 查看图谱状态（`--json`） |
| `harness service` | 独立后台同步服务（Windows 计划任务）：`install / uninstall / status / run`，不依赖任何编码软件 |

### 个人档案与个人本体（偏好 / 常用语 / 描述对象）

对话中模型可实时写入 `harness/memory/M0xx.md`，也可以直接用命令行：

```bash
harness memory add "回复默认用中文，先给结论" --title "回复语言" --category preference --tags 沟通
harness memory add "常用 Windows + Python 技术栈" --category profile
harness memory add "发版指把通过回归的版本打成 tag 并推送" --title "发版" --category term --aliases 上线,release --related R010
harness memory add "九峰是当前主推的多 Agent 工作台项目" --title "九峰" --category entity --aliases JF,九峰工作台 --related R001
harness memory list --category term --json
```

- 一条一个文件、文件名即 ID（`M001.md` 起）；frontmatter 记 `title / category / tags / aliases / related / updated_at / source`，正文是一句可执行陈述（常用语条目的正文是含义与用法，描述对象条目的正文是对人物 / 项目 / 概念 / 组织的描述）。
- **统一元数据**：规则、踩坑、场景、个人档案共用 `title / category / tags / aliases / related`。规则写了同一个 `category`（如 `preference` 或自定义分类名）就会和个人档案归入同一组；`aliases`（别名 / 常用说法）与 `tags` 一起参与 BM25 检索，`related` 记录关联资产 ID（如 `R010`、`M002`）。
- **统一资产索引**：`resume` / `context` / `inject`（含 bootstrap 快照与 MCP `get_context`）不再把个人档案当独立附属段，而是合并成按分类分组的资产索引：分组顺序为 个人分类（偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象）→ 自定义分类（字母序）→ 默认类型分组（规则 / 踩坑 / 场景 / 个人档案）；组内个人档案在前、规则在后，每行标注类型、标题、摘要、标签 / 别名 / 关联与路径。
- 注入顺序：本体背景（`MEMORY.md`）→ 当前项目续接（决策 / TODO）→ 统一资产索引；预算截断从尾部裁剪并注明省略条数，优先保留个人档案。
- 夜间批只在同一类资产内部判重（个人档案不与规则互相配对）；模型合并只产出正文，落盘前自动把左右两条的 `category / tags / aliases / related` 保留并取并集（提示词 `nightly-v3`）。
- 跨项目 / 提到顶层的个人档案升维仍走人工确认（`pending/`），自动合并只做同级同类去重精简。

### 记忆图谱、短期观察与夜间整理（M10）

在不改变「Vault Markdown + Git 是真相层」的前提下，本机增加一个派生 SQLite 记忆图谱侧车，用于把规则库与个人档案连成可检索、可追溯的关系网：

```bash
# 对话中实时记一条观察（只进本机侧车，不进 Git）
harness memory remember "用户偏好简洁中文输出" --category preference --scope writing
harness memory observations

# 夜间整理（或接入 harness service run --mode nightly 自动执行）
harness memory consolidate --dry-run --json
harness memory consolidate --no-llm       # 无模型时只做确定性去重；有模型时调模型做升维/推演

# 按主题查记忆、实体关系网、时间线与个人画像
harness memory search "中文输出" --scope writing --depth 2 --json
harness memory entity "九峰" --depth 2 --json
harness memory timeline M001 --json
harness memory profile coding --json
harness graph status --json
```

- **真相层与派生层分离**：`harness/memory/M0xx.md`、规则 / 踩坑 / 场景与 `MEMORY.md` 仍是可读可改可合并的 Git 资产；`.harness-cache/memory.sqlite3` 只存节点、边、观察（observations）、情节（episodes）与重建元信息，可随时 `harness graph rebuild` 从 vault 全量重建（幂等）。数据库损坏时自动隔离为 `memory.sqlite3.corrupt-<时间戳>` 并重建；图谱不可用时检索 / 实体 / 画像自动回退到扫描 + BM25。
- **事实元数据扩展**：frontmatter 在既有 `title / category / tags / aliases / related` 上增加 `status`（`confirmed` / `inferred` / `candidate` / `deprecated`，缺省 `confirmed`）、`confidence`（0~1）、`scope`（适用范围列表）、`valid_from / valid_to`（YYYY-MM-DD）、`evidence`（观察 / 来源 ID）、`supersedes`（被替代资产 ID）；个人档案 `memory add` 支持对应参数。`scope` 多次更新取并集，已 `deprecated` 的条目不再参与新建去重，允许以新条目重新激活。
- **注入过滤**：`resume / context / inject` 只输出当前有效资产（排除 `status=deprecated`、`valid_to` 已过、`valid_from` 未到），索引行在非默认状态 / 有置信度 / 有范围 / 有过期时间时追加 `状态：推断 0.86；范围：coding；有效期至：…`；旧条目仍留在文件中，可通过 `memory timeline` / `memory search --include-inactive` 追溯。
- **短期观察**：`memory remember` / MCP `memory_remember` 写入本机侧车，默认 TTL 14 天，分类沿用 `preference / profile / context / term / entity`；不进 Git、不跨设备同步，未整理的观察过期后不再进入整理批次。
- **夜间整理**：`harness service run --mode nightly` 在拉取 → 夜间批 → `adopt` 之后执行 `consolidate_memories`：有模型时把 pending 观察按 schema 整理为创建 / 更新 / 替代 / 关系 / 丢弃；置信度 ≥ 0.75 才落盘为 `harness/memory/M0xx.md`（`status=inferred`），低置信、缺证据、schema 异常等进入 `needs_review` 并保留观察；无模型时只做确定性去重（无匹配观察保持 pending，不误标待确认）。冲突时旧条目标 `deprecated` + `valid_to` + `superseded_by`，新条目写 `supersedes`；推断关系边只写图谱，不改规则正文。整理报告落 `distilled/memory-consolidate/{last,pending}.json`（本机审计，不进 Git）。
- **同步联动**：`sync` 成功后自动重建图谱，`nightly` 在整理后再重建并回推；`.harness-cache/` 与 `distilled/*/` 由 `.git/info/exclude` 本地排除，但 `distilled/manifest.json` 仍随同步下发（`distilled/` 整体在默认 `.gitignore` 中不入库）。
- **MCP 工具**：`server/mcp_server` 现暴露 17 个工具：原有 16 个（`get_context`、5 个停用的团队工具、5 个离线记忆工具 `memory_search / memory_entity / memory_timeline / memory_remember / memory_profile`、`asset_add / rule_feedback / rule_audit / rule_submit`、`skill_record_change`）加语义工具 `change_record`（均只读写本机 vault / 侧车，不访问网络）。`get_context` 与 `memory_search` 命中资产时会自动记录 `surfaced` 事件。固定流程（技能列表/安装/回传、项目初始化/接入、同步/状态、失败收件箱查询与关闭）不暴露给模型，由软件后台与 CLI 自动处理。

### 规则触发 / 效果记录、审计与提炼 Skill（M11）

```bash
# 写入规则 / 踩坑 / 场景 / 个人档案（自动编号；踩坑必须关联场景）
harness asset add rule "发版前必须跑全量回归" --title "发版回归" --tags release,testing
harness asset add scenario "部署缺依赖时进程直接退出" --project demo --trigger-context "执行部署脚本" --expected-behavior "先检查依赖"
harness asset add gotcha "忘记检查依赖导致脚本静默退出" --project demo --scenario S0001

# 规则触发与效果反馈
harness rule feedback R001 applied --task-id task-1
harness rule feedback R001 success --note "帮模型避开了回退"
harness audit                       # 人读审计报告；--json 给结构化结果
```

- **事件模型（`rule_events.py`）**：事件类型 `surfaced / applied / success / failed / misleading / not_applicable / corrected / conflict / trigger_miss / scenario_pass / scenario_fail`。本机明细写 `.harness-cache/usage/events.jsonl`（可带对话备注与任务号）；跨设备汇总写 `usage/<device_id>.jsonl`（只含事件 ID、时间、资产、事件、项目、来源，不含原文 / 备注，随 `harness sync` 提交）。`context / inject`、CLI `memory search` 与 MCP `get_context / memory_search` 会自动记录 `surfaced`，其余事件由模型或人通过 `rule feedback` / `rule_feedback` 写入。
- **只读审计（`rule_health.py`）**：按 `ok / review / orphan / stale` 分类给出复核、合并、归档建议，不自动修改或删除资产。覆盖结构孤岛、长期未使用、失败占比过高、漏触发、误导 / 纠正、冲突上报、踩坑缺场景关联、证据只有 ID 没有摘要、重复标题、过期 / 即将过期、复核过旧；已 `deprecated` 的条目跳过。事件里只写短 ID（如 `R001`）且带 `--project demo` 时，优先归到 `demo/R001`，不会误算到全局同名规则。
- **证据摘要持久化**：frontmatter 新增 `evidence_notes`（与 `evidence` 对应），`memory remember` / `memory consolidate` 落盘个人档案时自动写入 `"<观察ID>: <观察摘要>"`，避免以后 `evidence` 只剩找不到的 ID。
- **通用规则提炼 Skill**：`harness/skills/rule-curation.md`（模板内置于 `layout.py`，`ensure_layout` 首次创建、不覆盖用户修改，随 `materialize` 物化到各编码软件）说明何时提炼、如何选 kind / category、先查重、证据摘要、开发端预升维提交（`rule_submit` / `harness rule submit`）、调用 `asset_add / rule_feedback / rule_audit`、不要改物化副本等约定，供没有专用开发插件的通用编码模型直接使用。`harness/skills/<name>/SKILL.md` 目录式技能包也支持同步与物化，会连同同目录的 `references/`、`scripts/` 等附件一起复制到目标记忆目录（忽略隐藏文件与 `__pycache__`）。
- **宿主私有 skill 槽位隔离**：`.teamharness/hosts.yaml` 可登记某编码软件保留的专有技能槽位（`host` + `slots[].slot` + 可选 `vault_source` 血缘标注）。物化命中私有槽位且宿主侧已有专有版本时，整包保留、公库同名件不覆盖、该槽位不进托管清单；宿主侧缺失则回退物化公库件兜底；未登记的软件/技能一律走公库。登记册缺失或损坏按无私有槽位处理，不阻断同步。主动安装（`skill install`）不做私有槽位拦截：是否安装/覆盖由模型自行决定，仍受既有冲突拒绝与版本/漂移保护约束。
- **个人本体层架构 Skill**：`harness/references/personal-ontology.md`（模板内置于 `core_templates.py`，首次创建、不覆盖修改）说明 `MEMORY.md` 常驻本体背景与 `harness/memory/Mxxx.md` 五类个人档案（偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象）的关系、frontmatter 演化字段、证据与替代规则、短期观察到夜间整理的流程，以及 `context / inject / memory_search` 等读取方式；具体个人内容由本人后续填写，不在架构模板里预置。
- **日常记录总入口 Skill（目录式渐进披露，v0.1.8）**：`harness/skills/vault-recording/SKILL.md`（模板内置于 `builtin_skills.py`，`version: 2`）前置硬边界、触发条件、主线流程与禁止项，细则拆到同目录 `references/{recording-types,record-checks,maintenance}.md` 按需读取；覆盖规则 / 踩坑 / 场景 / 个人档案 / 本体背景 / 技能包 / 工具 / 提示词 / 本体架构，并说明查重、证据、状态替代、反馈与技能回传。**默认只写本机，模型不得自行 `git push` / `harness sync` / `harness service run`；只有用户当轮明确要求同步时才走请求分支，绝不直接推 `main`。**
- **升维 Skill（目录式渐进披露，v0.1.8）**：`harness/skills/vault-curation/SKILL.md` 精简为触发信号、主线流程（读取 → 一次升维 → `rule_submit` → 同轮自检 → 反馈）与禁止项，参数、自检字段、子 agent 行为对照拆到 `references/{submit-flow,self-check,behavior-test}.md`；模板同样内置于 `builtin_skills.py`，版本 `2`。
- **金库协作入口与项目接入**：根目录 `AGENTS.md`、`harness/README.md`、`harness/skills/README.md`（模板内置于 `core_templates.py`）作为开发软件进入金库的指引，说明硬边界（默认只写本机、不自行远端推送）、阅读顺序、按需安装技能到开发软件技能目录（目录式复制整个技能包）、MCP 接入与工具降级链（`harness mcp print/setup/status`，MCP → CLI → 直接读写本机 Markdown）、项目登记与 `projects/<项目>/{rules,gotchas,scenarios,docs}` 落点、项目经验预升维、个人本体写入与请求分支同步规则。启动和同步前的 `repair_core_files` 会把与 v0.1.7 内置模板哈希完全一致的旧平铺技能与旧 `AGENTS.md`/`harness/README.md` 自动迁移到新版，用户修改过的内容保持原样且不会生成同名重复技能。`harness project init <项目>` 负责建立项目目录、`docs/decisions.md`、`docs/todo.md` 并登记 `INDEX.md`；`harness skill list/install` 负责列出和安装金库技能（`harness/skills/README.md` 不会被当成技能或物化）。

### 资源全链路拆分与候选验收（M12）

资源全链路拆成六个可独立替换的环节：触发 `trigger` → 记录 `record` → 同步 `sync` → 提炼 `distill` → 验收 `validate` → 使用 `use`。

- **环节配置（`.teamharness/pipeline.yaml`）**：每个环节默认 `handler: builtin`，可改成 `包.模块:函数` 指向自定义实现（函数签名 `(ctx: StageContext, **kwargs)`），`options` 与调用方参数合并后放入 `ctx.options`；缺少文件时回退内置默认，未知环节 / 非法 handler / 模块无法导入会抛出带原因的错误。`trigger` 默认只对错误、失败、误导、用户纠正、漏触发等信号放行，成功事件直接跳过。
- **提示词外置**：内置 `dev-pre-distill`、`rule-validate`、`behavior-judge`、`subagent-behavior` 四份提示词（`prompts.py`），默认稿打包兜底；在 vault 写 `.teamharness/prompts/<名称>.md`（frontmatter 带 `prompt_version`）即可覆盖，无需改代码，验收报告记录当次使用的版本。
- **开发端预升维与同轮自检（`pre_distill.py`）**：`harness rule submit` / MCP `rule_submit` 把开发端带项目上下文的一次升维写成 `status=candidate` 的规则或踩坑，frontmatter 记录 `origin_device / pre_distill / scope_hypothesis / review_status=pending / distill_prompt_version`，可选写入 `self_check`（同轮自检）与 `local_behavior_test`（隔离子 agent 对照证据），踩坑可同时自动建场景并关联。候选默认只对提交设备可见：`resume / context / inject / materialize / memory_search` 会过滤其它设备的候选（旧的无 `origin_device` 候选保持兼容可见），避免未验收规则干扰别的设备。
- **开发端子 agent 行为对照**：`rule-curation.md` 约定在同一轮派生两个全新独立上下文的子 agent，使用 `.teamharness/prompts/subagent-behavior.md` 的无引导提示词，只给同一场景让 agent 自行查代码与资料作答；A 组不注入候选规则/金库上下文，B 组仅按正常方式让候选规则可见，再盲评 `helpful / neutral / misleading` 并随 `behavior_test` 提交。提示词不写规则原文、期望结论或测试目的；本地证据格式见 `pre_distill._normalize_behavior_test`。
- **服务端验收（`validation.py`）**：夜间批在 `distill → adopt` 后自动验收候选。正文与已有有效条目完全重复的直接驳回；启用 `use_local_evidence`（默认 true）时优先使用本地证据——自检高置信且范围合适/低误导/项目级 + 本地对照全 `helpful` 直接晋级（零模型调用），本地对照出现 `misleading` 直接驳回，`neutral` 保持候选待复核；缺少本地证据或需服务端复核时按模型判定 `confirm / narrow / reject`，`narrow` 按 `suggested_scope` 收紧 `scope` 并保留候选待下一轮；只有高置信（≥ 0.75）且非高误导风险的 `confirm` 才跑服务端行为对照，且本地对照已通过时不再重复调用；无模型且无可用本地证据时候选保持 `candidate` 并标 `review_status=unverified`。报告写到 `distilled/validation/<时间戳>.json`，结果摘要进入夜间结果 `detail.validation` 与消息。
- **自动处置**：通过行为对照 → `confirmed`（`approved`）；收紧范围 → 候选保留（`scope_narrowed`）；越界或误导 → `deprecated`（`rejected` / `rejected_behavior`）；每轮最多 2 次验收，未定论保留候选（`needs_review`）。不做 DSH 专属适配，自定义编码端通过 Skill + Tool 接入同一套触发与提交入口。

### 初始规则种子包（M13）

- **内置种子**：`server/vault/seed_assets/baseline/rules/` 共 33 条清洗后的通用经验规则，一条一个 Markdown（含 `seed_id / title / category / tags / aliases / scope / status / confidence / evidence_notes / source / updated_at`），默认 `status: inferred`、`source: import:legacy-baseline@ac35a6c`，旧编号保留在 `aliases` 便于追溯。
- **幂等导入**：`harness seed import` 通过 `server/vault/seeds.py` 调用 `assets.add_asset` 写入当前 vault；已有相同 `seed_id` 的规则直接跳过，目标编号 `Rxxx` 被占用时由 `next_asset_id` 自动顺延，不覆盖手工规则；返回 `created / skipped / failed / items / errors / warnings`，`--json` 可给脚本消费。
- **适用场景**：新建 vault 初始化个人规则库，或把清洗后的通用经验批量导入现有 vault；种子内容与代码分离，后续升级种子包只改数据文件。

### 后台同步服务（Windows）

后台服务只操作 vault 这个 Git 仓库，不针对某个编码软件做适配；开发端可先做一次贴合项目的预升维提交候选，服务端夜间批负责去重、验收、升维与回推：

```powershell
harness service install --mode sync --account alice                       # 每次登录后 60 秒自动同步一次
harness service install --mode nightly --account alice --at 03:00 --env-file C:\harness\llm.env   # 每天定时跑夜间批并回推
harness service run --mode sync --account alice --json                    # 手动执行一次（与计划任务同一入口）
harness service status --json                                             # 计划任务是否注册 + 最近一次运行结果
harness service uninstall --mode sync                                     # 删除计划任务
```

- 计划任务用与当前解释器同目录的 `pythonw.exe` 启动（不弹控制台窗口），也可用 `python -m server.vault.service run ...` 等价调用。
- 结果写入 `%APPDATA%\harness\logs\service.log` 与 `%APPDATA%\harness\service\last-run.json`（`HARNESS_HOME` 可覆盖）。
- `--mode sync`：本机提交 → 拉取裁决 → 推送 → 成功后重建本机记忆图谱；`--mode nightly`：拉取 → 夜间批 → 合入清单 → 候选验收与自动处置 → 整理短期观察为个人记忆 → 重建图谱 → 回推，`--env-file` 读入模型配置；整理失败会让本次结果 `ok=false` 并在消息与详情中说明原因，但已落盘变更仍会回推。
- 本地没有配置远端时不报错：同步任务如实记录原因，夜间批照常分析并跳过回推。
- **同步基线与请求分支**：同步基线优先取远端 `main`（没有则 `master`），本地分支名不同也按远端主分支合并/快进；本地改动推送到 `requests/<device_id>`（或 Fork 同名分支），不对请求分支做强制推送。远端请求分支若保留着旧客户端的领先/分叉提交，推送前先按同一套逐文件本地优先规则合并其历史与远端独有改动（重叠版本留档 `sync-conflicts/`），再用普通快进推送，避免 `non-fast-forward` 卡死客户端。远端只增加空提交（服务端空合并）时也会快进本地，请求分支已等于本地旧提交不会阻止拉取远端主分支更新。

### 轻量 Windows 桌面程序（M11，客户端 / 服务端双模式）

不想敲命令时可用同一个桌面程序管理个人金库，客户端与服务器装同一份程序，首次启动按分步引导完成配置：

```powershell
# 源码运行
uv run --frozen python -m server.vault.desktop

# 打包（PyInstaller，按目录分发，无控制台窗口）
uv run --extra tray pyinstaller deploy/vault_desktop.spec --noconfirm --clean
# 产物：dist/personal-vault/personal-vault.exe（约 35 MB 目录，zip 后更小）
```

- **首次启动分步引导**：缺少配置或旧配置尚未完成引导时进入四步向导（选择使用方式 → 填写本机档案 / Git 仓库地址 / 本机保存位置 / 贡献方式 → 初始化或跳过 → 完成进入主界面）。第 4 步说明后台调度规则：后台同步与夜间整理只在本程序运行时执行，隐藏到托盘可继续运行，关闭窗口或托盘退出即停止，不注册 Windows 计划任务；完成时尝试清理旧版遗留计划任务。旧 `desktop.yaml` 会自动回填已有字段；完成后写入 `onboarding_completed: true`，后续启动直接进入主界面。主界面顶部「使用引导」可随时重新打开，返回主界面不丢原配置；`基本配置` 页也可随时修改贡献方式。启动时的核心引导文件自动修复只作用于**已经是 Git 仓库**的 vault 目录；尚未初始化的目录不会被提前写入，避免首次克隆/初始化前被核心文件占成“目录非空且不是 Git 仓库”。若曾在 v0.1.6 及以前于未初始化目录启动并看到“目录非空且不是 Git 仓库”，请先确认目录里没有需要保留的数据，删除被误生成的 `vault` 目录后再重新打开 0.1.7 完成初始化（0.1.7 不会自动清理已被写脏的旧目录）。
- **核心引导自动升级（v0.1.8）**：`harness/skills/vault-recording` 与 `harness/skills/vault-curation` 改为目录式渐进披露 Skill（`SKILL.md` + `references/`，version 2），并在 `AGENTS.md`、`harness/skills/README.md` 与全局入口 Skill 中前置“默认只写本机、模型不得自行 `git push` / `harness sync` / `harness service run`、只允许用户明确要求后同步请求分支”以及 MCP 配置/降级指引；已初始化的旧金库在启动或同步前自动把与 v0.1.7 内置模板哈希一致的旧平铺文件迁到新版，用户改过的 `personal-ontology.md` 等文件不覆盖。服务端与客户端安装 0.1.8 后各自本地迁移，Git 远端仅在用户要求同步时走请求分支。
- **应用内后台调度与托盘**：程序启动且金库目录就绪后，按配置执行一次启动同步；服务端模式按 `nightly_at` 在程序运行期间触发平台夜间整理。主界面顶部和「同步与计划」页可「隐藏到托盘」；托盘菜单包含打开主界面 / 隐藏到托盘 / 立即同步 / 立即夜间整理（仅服务端）/ 退出并停止后台任务。关闭主窗口等同于完全退出，会停止后台调度与托盘；「同步与计划」保留「清理旧版计划任务」入口。无托盘依赖或环境不可用时降级为窗口内后台调度，关闭窗口同样退出。
- **外部贡献方式（客户端永不直推 main）**：两种方式都先形成带来源的请求，由服务端夜间审查后决定接受、修改合并或驳回：
  - **直接推送请求分支**（默认）：客户端把自己的提交推到上游仓库的 `requests/<device_id>`；配置了 `GITHUB_TOKEN`/`GH_TOKEN` 或 `GITEE_TOKEN` 时会幂等创建同仓库 PR（已有同源开放 PR 直接复用），否则给出 PR 手动创建链接并提示原因。贡献者需要对自己的 SSH 公钥/令牌有上游仓库推送权限（协作者）。
  - **Fork 仓库并提交 PR**：填写 Fork 仓库地址或贡献者账号，客户端推到自己的 Fork 同名请求分支；配置令牌时自动创建 PR，否则给出 compare 手动创建链接。贡献者只需自己的仓库与账号。
  - 令牌可在桌面端「基本配置」填写并保存在本机 `%APPDATA%\harness\platform.env`（不写金库、不写 `desktop.yaml`），启动和任务执行时自动注入 `GITEE_TOKEN` / `GITHUB_TOKEN`；也可继续用系统环境变量提供，桌面端保存的令牌优先。`manual`（默认严格 PR）策略下：裸请求分支不合并；开放 PR 先读平台审批状态（Gitee 读审查人 `assignees[].accept`/`assignees_number` 与测试人 `testers[].accept`/`testers_number`，GitHub 读最新 review 的 `APPROVED`，至少 `sync.required_approvals` 人通过），审查或测试未通过则跳过并写原因；审批通过且敏感路径/陈旧冲突校验通过后，调用平台 PR 合并 API（Gitee/GitHub 均为 `PUT .../pulls/{number}/merge`）合入 `main`，再把服务端本机快进到新 `main`。`auto` 为基座阶段显式开启的本地自动合并。敏感路径（`secret/`、`.env`、私钥、`distilled/`）和与 `main` 新改动重叠的请求一律拒绝；审计写入 `distilled/requests/`。平台侧建议把 `main` 设为保护分支（仅服务端管理员可推送/合并 PR）。
- **本机使用 / 常开整理两种入口**：在引导第 1 步或重新打开引导时选择，底层对应原来的客户端 / 服务端模式。本机使用只做同步、物化和状态查看；常开整理额外负责夜间提炼、合并规则和个人画像。
- **账号默认取当前电脑名**：账号只是本机 profile 名称（隔离 device_id、默认 vault 目录与本地观察库），不是 Git 账号或密码；多台机器可各用各的电脑名，同一个 vault 仍可同步。手动操作失败时界面会弹出并展示具体原因（例如目录非空、不是 Git 仓库、物化错误）；后台自动同步 / 夜间整理失败不弹窗打断，在「同步与计划」状态行红字显示最近失败原因、更新托盘提示，并在底部结果区与状态与日志页保留完整明细。
- **状态页先给健康结论和下一步动作**：就绪面板依次提示金库初始化、远端配置、SSH 公钥、模型配置、应用内后台调度、最近运行结果、冲突留档和编码工具探测；正常 / 注意 / 异常分色，异常项直接提供初始化、查看公钥、配置模型、重试同步、夜间整理、物化或查看冲突按钮。
- **SSH 公钥辅助与同步稳定性**：填写 `git@...` / `ssh://...` 仓库地址并首次保存时，程序自动检查本机 `~/.ssh`（优先 `id_ed25519`，其次 `id_ecdsa` / `id_rsa`）；没有密钥就生成 ed25519 密钥（`HARNESS_SSH_DIR` 可覆盖目录），并弹窗显示公钥和复制按钮，照提示添加到 Gitee / GitHub / GitLab 账号即可。之后可随时点「基本配置 → SSH 公钥」再次查看 / 复制；拉取仓库遇到 `Permission denied (publickey)` 时会给出中文说明并自动弹出公钥窗口。git 子进程默认禁用交互式账号提示、首次连接自动接受新主机指纹（`StrictHostKeyChecking=accept-new`，已有配置可覆盖），避免后台任务因提示卡住；fetch / push 失败会在结果里带出具体 git 原因；执行同步 / 物化 / 安装任务期间动作按钮会暂时禁用，结束后自动恢复。
- **服务端模式模型配置**：提供 OpenAI、DeepSeek、Moonshot、通义千问、vLLM 等兼容接口和 Anthropic Claude 预设，选择后自动填入常用接口地址和模型名；密钥只写本地 `%APPDATA%\harness\llm.env`，界面不回显完整密钥，可点「测试连接」发起一次最小请求验证账号、地址和模型是否可用。未配置模型时夜间整理只做确定性预筛。
- **平台令牌配置（客户端 / 服务端通用）**：桌面端「基本配置」提供 Gitee 平台令牌、GitHub 平台令牌（可选）遮罩输入、配置状态提示和「清除平台令牌」按钮；保存配置时令牌原子写入本机 `%APPDATA%\harness\platform.env`（尝试限制为仅当前用户可读，不进入金库），留空沿用已有，清除会删除本地文件并清除当前进程变量。客户端同步、服务端夜间整理和命令行 `harness service run` 都会在 `service.run_once` 前自动加载该文件；Gitee 私人令牌仍需在 Gitee 设置 → 安全设置 → 私人令牌手工生成一次。
- 配置文件 `%APPDATA%\harness\desktop.yaml`（`HARNESS_HOME` 可覆盖）；界面按「基本配置 / 同步与计划 / 模型配置（仅常开整理）/ 状态与日志」标签分区，顶部有「使用引导」「隐藏到托盘」和右上角问号说明。
- 应用内调度、立即同步 / 立即夜间整理与命令行 `harness service run` 走同一个 `service.run_once` 入口，同样写 `logs/service.log` 与 `service/last-run.json`；打包后的 exe 仍保留 `--run-service` 兼容入口，但桌面端不再自动安装或依赖计划任务。
- 托盘依赖 `pystray` + `Pillow`（打包 spec 已包含），Windows 下开箱可用；缺少依赖时降级为窗口内后台调度。命令行 `harness service install / uninstall` 仍保留用于显式创建或清理旧式计划任务，桌面端首次完成引导和「同步与计划」页可清理旧版 `HarnessVaultSync / HarnessVaultNightly` 残留。

### 旧仓库迁移

```bash
# 预演：只报告会搬哪些文件，不动磁盘
harness migrate D:/old-teamharness --account alice --dry-run

# 原地迁移（或 --target 指定新目录）
harness migrate D:/old-teamharness --account alice
```

迁移规则：根 `rules/ memory/ skills/ tools/ prompts/` → `harness/*`；`modules/<模块>/…` → `projects/<项目>/…`（`submodules/<子>` 压平为 `projects/<模块>-<子>/`）；`.teamharness/private/` 资产按同一规则纳入 vault，无法归类的进 `secret/private/`。只改名挪位置，不覆盖已有文件：同名同内容跳过、同名不同内容记冲突并保留双方，有冲突时退出码为 1。

### 与编码软件配合

1. **物化**：`harness bootstrap` / `harness materialize` 把 vault 的 `harness/` 写到 `coding_adapters` 探测到的记忆目录（规则为源，软件目录里的是副本，不反向修改）。
2. **每轮注入（离线）**：`harness inject` 输出「本体背景 → 最近决策与未完成 TODO → 统一资产索引（个人档案与规则同级、按分类分组）」，默认 4000 字符预算；`harness inject --write` 原子写入 `<vault>/.harness-cache/injection.md`，供只支持文件注入的客户端读取。
3. **MCP 工具**：`server/mcp_server` 暴露 17 个工具（个人金库语义链路见上文 M11 / M12）：`asset_add / rule_feedback / rule_audit / rule_submit` 负责通用写入、效果反馈、审计与预升维提交；`get_context` 与 5 个记忆工具只读 / 只写本机 vault 与 SQLite 侧车（不访问网络），`get_context` 返回本体背景、续接简报与统一资产索引（含 `index` 分组字段，保留 `rule_index` / `memory_index` 兼容字段）；`skill_record_change` 记录工具侧技能修改便签，`change_record` 记录资产变更原因/场景；其余 5 个（`ask_peer` / `list_peers` / `share_asset` / `search_team_assets` / `resume_conversation`）属于已停用的团队链路，保留代码但服务端默认不再注册对应路由。技能安装/回传、项目、同步、错误收件箱等固定流程走软件后台与 CLI。DSH 接入配置见 `deploy/dsh-teamharness.cordis.yml`。

## 部署服务端（家里常开的机器）

服务端负责两件事：托管 vault 的 Git 远端，以及读快照做夜间分析与项目档案草稿。

```bash
cp deploy/.env.example deploy/.env
# 必填：POSTGRES_PASSWORD / GITEA_SECRET_KEY / WEBHOOK_SECRET / GITEA_ADMIN_PASS（未设置 compose 直接报错，不会用默认口令上线）
docker compose -f deploy/docker-compose.yaml up -d
```

| 服务 | 说明 |
|------|------|
| nginx | 统一入口 + 前端静态文件；**只绑 `127.0.0.1:${NGINX_PORT}`** |
| asset-service | 资产 / 鉴权 / 绑定 / governance 接口；旧 team / comm / well-known 路由默认不注册 |
| recall-service | 召回接口 `/v1/recall/*` |
| distill-service | LLM 代理与 budget 接口 `/v1/llm/*` |
| PostgreSQL (pgvector) | 元数据与向量后端，不对宿主机暴露端口 |
| Qdrant | 可选向量库（默认走 PGVector），不暴露端口 |
| Gitea | 自托管 Git；只绑 `GITEA_BIND_ADDR`（默认 `127.0.0.1`），需要私有网访问时设为私有网卡地址 |
| gitea-init | 一次性初始化：建管理员、建仓库、配 webhook，token 仅最小 scope `write:repository` 且不落共享卷 |

夜间分析与档案：

```bash
harness analyze --account alice                 # 产出 distilled/<run_id>/run.json、distilled/manifest.json 与 pending/
harness dossier demo --account alice            # 起草项目档案（有模型出模型稿，异常降级确定性稿）
harness dossier demo --account alice --apply    # 落地到 projects/demo/docs/（只覆盖托管且未被手改的文件）
```

需要每天自动跑「拉取 → 分析 → 合入回推」时，推荐在常开主机运行桌面程序并选择服务端模式（应用内调度按 `nightly_at` 执行，关闭窗口/退出即停止）；也仍可用 `harness service install --mode nightly --account alice --at 03:00 --env-file <模型配置>` 显式注册计划任务（见上文「后台同步服务」）。

模型通过 `LLM_PROVIDER` / `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` 配置；不配置时 `analyze` 只做确定性预筛，`dossier` 出确定性草稿。

## 安全模型（摘要）

详细威胁模型与运营清单见 `REDESIGN_PERSONAL_VAULT.md` 第 12 节。已经落地的默认安全姿态：

- **不开公网入站**：所有容器端口只绑 `127.0.0.1`，对外访问走 WireGuard / Tailscale / Cloudflare Tunnel 等出口隧道；Gitea 通过 `GITEA_BIND_ADDR` 只绑私有网地址。
- **入口层收口**：nginx 对 `/v1/comm/`、`/v1/team/`、`/.well-known/agent-card.json` 直接返回 404；`/v1/webhook/git` 只允许容器与内网网段并配合 HMAC；`client_max_body_size` 200m。
- **应用层收口**：`server/app.py` 默认不注册 team / comm / well-known 路由（需要回退时设 `TEAMHARNESS_ENABLE_LEGACY_ROUTES=1`）；CORS 只放行本机同源白名单（`TEAMHARNESS_CORS_ORIGINS` 可追加，禁止 `*` 与 credentials 并存）。
- **密钥不入库**：`secret/` 在默认 `.gitignore` 中强制排除；compose 的密钥变量用 `${VAR:?…}` 强制显式设置；`gitea-init` 不再把 token 写进共享卷。
- **凭据不落仓库**：账号 profile、device_id 在本机机关目录（`%APPDATA%/harness`，可用 `HARNESS_HOME` 覆盖），与 vault 仓库物理分离。
- **API Key 加固**：key 绑定 `device_id`、默认 90 天有效期、分 `admin / member / read` 三档 scope；鉴权失败按 IP+key 前缀计数，5 次锁 15 分钟（429）；旧 key 无设备/有效期记录按 member 兜底放行。
- **按项目上传开关**：`projects/<p>/sync.yaml` 设 `upload: false` 时，该项目改动不随出站提交；入站拉取照常。配置缺失 / 损坏 / 字段非布尔一律按可上传兜底。

## 仓库布局（vault）

```
<vault>/
├── MEMORY.md                    # 身份与偏好（本体背景）
├── INDEX.md
├── harness/                     # 全局资产分区（物化到编码软件记忆目录）
│   ├── rules/  memory/  skills/  tools/  prompts/   # memory/ 即个人档案 M0xx（偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象，与规则同级）
├── projects/<项目>/
│   ├── rules/  gotchas/  scenarios/
│   ├── docs/                    # 档案落地：overview.md / decisions.md / todo.md
│   ├── sync.yaml                # 可选：upload: false 关闭该项目出站同步
│   └── INDEX.md
├── secret/                      # 显式密钥目录，永不进仓库
├── distilled/                   # 服务端分析产物与备份（默认 .gitignore 排除；manifest.json 可在未忽略的仓库同步下发）
├── .harness-cache/              # 本机派生缓存：injection.md、memory.sqlite3 图谱侧车（不入库）
└── .teamharness/                # vault 配置
    ├── vault.yaml               # vault 版本与归属账号
    ├── pipeline.yaml            # 六个环节的 handler 与 options（可整环节替换）
    └── prompts/                 # 可覆盖提示词：dev-pre-distill / rule-validate / behavior-judge / subagent-behavior
```

## 开发与测试

```bash
uv run --frozen pytest -q server/vault server/mcp_server   # 金库与 MCP
uv run --frozen pytest -q tests/deploy                      # 部署与路由一致性、安全姿态
uv run --frozen pytest -q                                   # 全量

uv pip install ruff                                         # 静态检查工具（需装进 .venv）
python tools/spec_check.py                                  # 全仓门禁（ruff + 结构约束 + 存量基线）
python tools/spec_check.py --staged                         # pre-commit 钩子调用：只查暂存 .py
python tools/spec_check.py --vault <金库目录>               # 指定金库（缺省读 HARNESS_VAULT_ROOT）记录规则事件
```

**静态检查门禁**：`.githooks/pre-commit`（仓库已设 `core.hooksPath=.githooks`）在提交前运行 `tools/spec_check.py --staged`，拦截新增的 ruff 违规（E4/E7/E9/F：未定义名、未使用导入/变量、重定义等）、空 `except` 块、`breakpoint()/pdb.set_trace()` 调试残留，以及超过有效代码行上限的文件（逻辑 1000 / 测试 1500 / 样式 1200 / 常量 2000）。历史存量冻结在 `.specgate-baseline.json`（只降不升），只有比基线多出来的违规才失败；规则阈值与排除目录在 `.specgate.json`。紧急跳过用 `git commit --no-verify` 并在提交说明写明原因。

**lint 违规事件（规则动态暴露的数据源）**：有新增违规时，`spec_check` 把每条违规追加到 `.harness-cache/lint-events.jsonl`（字段 `ts / code / rel / line / rule_ids`，同天同文件同码同行去重）；若配置了金库（`--vault` 或环境变量 `HARNESS_VAULT_ROOT`），再扫描金库 `harness/rules/*.md` 的可选 frontmatter 字段 `lint_codes`（规则码列表，如 R010 的 `[F821]`），把命中规则以 `failed` 事件写入金库 `rule_events`（`source=lint.spec_check`，本机 `.harness-cache/usage/events.jsonl` + 跨设备 `usage/<device_id>.jsonl`），供后续按触发次数决定规则是否显式注入。

部署测试包含：nginx location 与 FastAPI 路由一致性、旧团队链路 404 与默认不注册、CORS 白名单、compose 必填密钥与回环绑定、`.env.example` 完整性（静态检查，不起容器）。

## 目录结构

```
TeamHarness/
├── server/
│   ├── app.py                   # FastAPI 统一入口（role 路由 + 前端挂载 + CORS）
│   ├── vault/                   # 个人金库：CLI、同步、夜间批、续接、档案、迁移
│   │   ├── cli.py  paths.py  profile.py  layout.py  projects.py  skills.py  git_ops.py
│   │   ├── materialize.py  host_slots.py  bootstrap.py  sync.py  manifest.py
│   │   ├── nightly.py  resume.py  context.py  dossier.py  migrate.py
│   │   ├── service.py  memory.py  memory_graph.py  memory_consolidate.py
│   ├── mcp_server/              # MCP Server（15 工具：get_context + 5 记忆工具 + asset_add/rule_feedback/rule_audit/rule_submit + 5 旧团队工具）
│   ├── binding/  assets/  governance/  recall/  distill_personal/
│   ├── comm/  team/  async_comm/  transport/   # 旧团队链路（默认不注册路由）
│   ├── coding_adapters/         # 本机编码软件探测与记忆目录路径
│   └── desktop/                 # 桌面端（托盘 / 内嵌运行时 / 自动接入）
├── deploy/
│   ├── docker-compose.yaml  nginx.conf  .env.example
│   ├── Dockerfile  desktop_entry.py  all_in_one_entry.py
│   └── dsh-teamharness.cordis.yml
├── frontend/                    # Web UI（同源挂载）
├── tests/                       # 跨模块与部署测试
├── tools/spec_check.py          # 静态检查门禁（ruff + 结构约束 + 存量基线）
├── .githooks/pre-commit         # 提交前门禁钩子（core.hooksPath=.githooks）
├── .specgate.json               # 门禁配置（ruff 规则集、行数上限、排除目录）
├── .specgate-baseline.json      # 存量违规基线（只降不升）
├── REDESIGN_PERSONAL_VAULT.md   # 改造方案与实施状态（设计与验收以它为准）
├── TECH_PROPOSAL.md             # 当前技术方案（与代码一致）
└── pyproject.toml
```

## 技术栈

- **后端**：FastAPI + SQLAlchemy + PostgreSQL + PGVector
- **客户端**：Python 3.12 + uv，`harness` CLI（`server.vault.cli:main`）
- **Git**：本机 git 命令（`git_ops` 封装），服务端 Gitea
- **MCP**：Model Context Protocol stdio
- **前端**：Vue 3 SPA（同源挂载）
- **桌面端**：pystray + Pillow + PyInstaller

## 金库边界、入口与接入（本轮补齐）

- **边界**：金库 `AGENTS.md`、`vault-recording`、`vault-curation` 均声明只适用于 TeamHarness 个人金库仓库/资产，业务代码仓库的 Git/PR/CI 不套用金库同步规则。`personal-ontology` 降为 `harness/references/personal-ontology.md` 参考文档（非 Skill）。
- **全局入口 Skill**：`server/vault/entry_skill.py` 生成 `<全局技能目录>/teamharness-entry/SKILL.md`，正文带实时金库绝对路径并只指向 `<vault>/AGENTS.md`，不写任何项目规则；`bootstrap` 运行时与 `harness entry-skill [--target ...]` 会刷新。
- **项目接入**：`harness project init <项目> [--repo <仓库>]` 或 `harness project join <仓库> [--name <项目>]` 建立 `projects/<项目>/project.yaml`（repo 绑定）与 `docs/{overview,progress,plan,decisions,todo}.md`，并从现有 README/git log/ROADMAP/CHANGELOG 确定性起草；join 会在业务仓库 `AGENTS.md` 的 `<!-- teamharness:start/end -->` 标记段写入金库入口（保留其它内容，重复执行幂等）。
- **续接/上下文**：`resume` 读取 overview/progress/plan；`context/inject/resume` 支持 `--cwd` 按 `project.yaml.repo` 自动选项目（payload 的 `project_source=cwd`）。
- **本体图谱**：项目 `docs/*.md` 作为 `doc` 节点入图（正文截断 2000 字防膨胀），`documents` 边指向项目节点，项目节点摘要取 overview；资产 `scope: [project:<p>]` 生成 `applies_to project:<p>` 边。
- **技能安装状态与反向回传**：`skill install` 在 `<target>/.harness-skills.json` 记录每文件 sha256，并把安装目标登记到 `<vault>/.harness-cache/skill-targets.json`；`harness skill status --target <目录>` 返回 `ok/missing/drift`。模型在工具使用中修改/新增技能后，必须立即调用 MCP `skill_record_change`、CLI `harness skill note`，或在技能目录写隐藏便签 `.harness-change.json`（平铺物化技能为同目录 `.harness-change-<技能名>.json`），记录 `reason`/`scenario`/`source_tool`；便签以 `.` 开头不进入技能哈希与回传内容。`harness skill pending` 检测工具侧副本改动并附带读取到的模型便签；`harness skill harvest` 按技能逐项处理：带完整便签的项回写金库、生成变更记录并清理便签；缺便签/损坏便签/冲突/单项异常的项只写入失败收件箱（缺便签项返回 `needs_record` 与 `missing_records`），不阻断其他技能回传；补写便签后重跑自动成功并关闭对应失败记录。工具侧与金库侧同时改动时归档到 `sync-conflicts/skill-harvest-<时间戳>/<技能名>`，不静默覆盖。桌面端「回传技能修改」按钮只读展示模型记录的原因/场景，缺失便签时提示“模型未记录”并禁用回传，不再要求用户在弹窗手填。
- **技能版本与查重防覆盖**：`server/vault/skill_versions.py` 读取技能 frontmatter `version`（缺省 `0.0.0`）并按技能内容计算 `revision`；`harness skill versions` 扫描已登记目录、全局入口候选目录与已知工具（含豆包工作 `DoubaoWork/skills`、`.doubaowork/.../.skills|.user_skills`）中的同名副本，状态区分 `identical / vault_newer / vault_older / local_modified / conflict / unregistered`，同名多副本标“重复副本”，结果写入 `<vault>/.harness-cache/skill-versions.json` 并注入上下文「技能版本提醒」。`skill install` 在目标未改动且金库版本较新时自动升级并清理旧文件，目标被本地修改时拒绝覆盖，默认拒绝降级（`--force` 才强覆盖），清单记录 `version / revision / sha256`。回传便签携带基准 `base_version / base_revision`，金库在工具修改期间又更新时拒绝覆盖、归档工具副本并写入 `skill_version_mismatch` 失败。同步成功后自动刷新版本缓存，CLI 可用 `harness skill versions [--json] [--target ...]`。
- **AI-native 模型操作面**：MCP 共 17 个工具，模型操作面只保留需要语义判断的 `change_record`（定义在 `server/mcp_server/model_tools.py`）；`skill_list / skill_install / skill_pending / skill_harvest / project_init / project_join / change_list / vault_sync / vault_status / error_list / error_show / error_resolve / error_ignore` 13 个固定流程工具已从 MCP 撤出，对应 Python/CLI/桌面能力保留并由软件自动调用；工具异常返回结构化 `error_code / retryable / hint`，非参数异常写入失败收件箱。
- **失败收件箱（错误持久化供下次模型自修）**：`server/vault/failures.py` 把错误写入 `<vault>/.harness-cache/errors/E000x.json`（本机侧车，不进 Git），字段含指纹去重、`action_key`、来源/操作/错误码、分类（`auto_retry / model_fix / human_action`）、脱敏消息与详情、目标、`next_actions`、状态与处理说明；已解决记录复发会自动重开。客户端同步前自动回传有便签技能；错误不阻断主同步/夜间任务/其他技能，`vault_context` 与 `build_injection` 在靠前位置展示未解决失败，模型下次读上下文即可按 `next_actions` 修复并 `error_resolve`；同步成功/补齐变更记录/图谱重建成功/夜间任务成功会自动关闭对应失败。桌面状态页新增「失败收件箱」观测页，运行任务失败写入该页与结果区，不再用阻塞错误弹窗，就绪检查展示未解决失败。
- **变更记录与审核**：`changes.py` 在 `harness/changes/`（全局资产）与 `projects/<项目>/changes/`（项目资产）维护 `Cxxx` 记录，字段含目标、操作、原因、场景、来源工具、证据、状态及前后哈希；`asset add --reason --change-scenario` 一并写入。客户端 `run_sync()` 同步前自动回传带便签技能，在结果中返回 `skill_harvest`、剩余 `pending_skill_changes` 与 `missing_change_records`，缺失变更记录写入失败收件箱并在补齐后自动关闭；服务端 `request_review` 校验请求提交中必须包含覆盖本次资产改动的变更记录，缺失以 `missing_change_record` 拒绝合并。规则、本体、项目资产与技能的改动均应记录原因和场景，便于服务端审核与本机 `change list/show` 查询。
- **MCP**：`harness mcp print|setup --software <trae|claude_code|cursor|windsurf>|status` 生成/合并指向实时金库的 MCP 配置；打包入口 `personal-vault.exe --mcp` 启动 stdio MCP（`server.mcp_server`，构建前需安装 `mcp>=1.0,<2`，2.x 的 lowlevel Server API 不兼容）。
- **同步与审核**：`sync()` 默认拒绝推送 `main/master`（仅服务端回推显式 `allow_protected=True`）；服务端夜间拉取只拉不推、仅合并后回推允许。`.teamharness/vault.yaml` 的 `sync.review_policy` 默认 `manual`（严格 PR），`sync.required_approvals` 默认 1；基座阶段可显式设 `auto`。审查结果写 `distilled/requests/last.json` 与 `distilled/requests/client/<device>.md` 回执。
  - **严格 PR 上线行为**：需要服务端环境变量 `GITEE_TOKEN`/`GITEE_ACCESS_TOKEN`（或 `GITHUB_TOKEN`/`GH_TOKEN`）才能调用平台审批/合并 API；缺令牌时报告 `pr_api_error=missing_platform_token` 且不合并任何请求。审批未满足的 PR 以 `approval_pending: ...` 跳过，审批通过但校验失败或平台合并失败以 `rejected` 记录。合并成功后会本地 fetch + reset 快进到远端 `main`；`service.run_nightly` 的收尾同步仍用显式 `allow_protected=True` 回推服务端生成的整理结果，因此平台保护规则需允许服务端管理员账号推送 `main`。
  - shortcut: GitHub 审批只按最新 review 的 `APPROVED` 计数，不读取分支保护“必需审查人数”配置（用 `sync.required_approvals` 代替）；Gitee 以 PR 详情里的审查人 `assignees[].accept`/`assignees_number` 与测试人 `testers[].accept`/`testers_number` 为准（Gitee 默认会给 PR 分配审查人和测试人，两者都通过才能调用合并 API；真实合并被测试门禁拦截时，报告原因会是 `platform_merge_failed: ... HTTP 405 此 Pull Request 未通过设置的测试`）。平台侧仍需配置：远端默认分支切到 `main`、开启 `main` 分支保护（可推送/合并仅仓库管理员即服务端账号）。

## License

MIT