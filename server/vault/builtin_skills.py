"""内置金库技能的渐进披露模板（目录式 Skill）。

职责：提供 `vault-recording` 与 `vault-curation` 两个目录式技能包的
`SKILL.md` 与 `references/*.md` 正文，供布局初始化与核心引导迁移使用。
不负责：技能安装/版本校验/物化（分别由 skills.py、skill_versions.py、
materialize.py 处理），也不承载业务项目规则。
"""

from __future__ import annotations

RECORDING_SKILL_FILES: tuple[tuple[str, str], ...] = (
    (
        "SKILL.md",
        """---
name: vault-recording
version: 2
description: TeamHarness 个人金库日常记录 Skill：判错/纠正立即记、重复有效沉淀规则、稳定偏好写个人档案；按类型写入金库资产并记录原因场景。默认只写本机，不自行远端推送。
---

# 个人金库日常记录

> **适用范围**：只用于 TeamHarness 个人金库（`harness/`、`projects/`）。业务代码仓库的 Git/PR/CI/发布流程与本 Skill 无关，禁止套用金库同步规则。
> **入口**：先读金库根 `AGENTS.md` 与 `harness/skills/README.md`；需要细分类、检查清单或维护流程时再读下方 `references/`。

## 硬边界（先看）

- **默认只写本机，不自行同步/推送远端**：禁止模型自行执行 `git push`、`harness sync`、`harness service run`。只有用户在当轮明确要求同步时才执行 `harness sync`，且只允许进入请求分支 `requests/<device_id>`（或配置的 Fork 分支），绝不直接推/合并 `main`。写完本机后提示用户“需要时请同步”。
- **工具降级链**：MCP 不可用时用 CLI `harness ...`，CLI 也不可用时直接读写本机金库 Markdown（遵守路径/frontmatter/查重）；禁止伪造工具调用。MCP 接入用 `harness mcp print` 查看配置、`harness mcp setup --software <trae|claude_code|cursor|windsurf>` 写入配置。
- 只记录稳定、可复用或用户明确纠正的内容；一次性上下文、密钥与聊天原文不写入长期资产。

## 触发条件（命中即记）

| 时机 | 动作 | 落点 |
|---|---|---|
| 发现自己判断错 / 用户纠正 / 规则误导导致返工 | 先记 `rule_feedback misleading/corrected`，再按踩坑记录可复用教训 | 项目 `gotchas/` + `scenarios/`，必要时 `rule_submit kind=gotcha` |
| 同一做法重复验证有效 / 用户说“以后都这样” | 沉淀为规则候选或稳定偏好 | 项目规则 `projects/<p>/rules/`，跨项目用 `rule_submit` 候选 |
| 用户透露稳定偏好、背景、常用语、描述对象 | 写个人档案 | `harness/memory/Mxxx.md`（全局） |
| 项目有进展、决策、计划变化、任务收尾 | 更新项目信息（只写本项目） | `projects/<p>/docs/{progress,decisions,plan,todo}.md` |
| 项目经验确认可跨项目复用 | 提交预升维候选，由服务端夜间验收 | `rule_submit` 候选 |
| 结束一轮工作 | 自检上面是否命中；命中则写入本机并提示用户按需同步 | 金库本机文件 |

## 主线流程

1. **判类型**：按触发表和 `references/recording-types.md` 判断 type 与落点；不确定是否稳定时先写短期观察（`memory_remember` / `harness memory remember`，只进本机侧车）。
2. **写入前读检查**：执行前必须读 `references/record-checks.md`，逐条完成查重、证据摘要、状态/替代与技能回传要求。
3. **写入**：优先 MCP `asset_add` / `rule_submit` / `skill_record_change`，其次 CLI `harness asset add` / `harness rule submit` / `harness skill note`；不可用时直接写本机 Markdown。规则/踩坑升维按 `harness/skills/vault-curation/SKILL.md`。
4. **收尾**：按 `references/maintenance.md` 记效果反馈；未同步时只说明“已写本机，需要时请同步”，不要自行推送。

## 禁止项

- **禁止自行 `git push`、`harness sync`、`harness service run`，禁止直接推/合并 `main`。**
- 禁止只写报错原文、密钥、聊天原文、内网敏感信息或一次性上下文。
- 踩坑必须附可回测场景（已有 `scenario` 或缺省由工具生成），不能只写一段报错。
- 禁止不查重重复造条目、静默覆盖或删除旧资产。
- 禁止工具不可用时假装已调用 MCP/CLI，或在回复里编造写入结果。

## 按需读取

- 完整分类表、记忆/技能/工具/提示词落点、项目接入：`references/recording-types.md`
- 写入前检查与技能版本/回传：`references/record-checks.md`
- 效果反馈、审计与文档同步：`references/maintenance.md`
""",
    ),
    (
        "references/recording-types.md",
        """# 记录分类、落点与项目接入

> 执行前先读本文件；只记录稳定、可复用或用户明确纠正的内容。

## 什么时候值得记录

出现以下信号才落长期资产：

1. 用户明确纠正做法，或说“以后都这样 / 不要再这样”。
2. 同一做法被重复验证有效，或反复踩同一个坑。
3. 用户透露稳定的偏好、背景、常用语或描述对象。
4. 跑通可复用的流程、脚本或提示词，下次遇到同类任务可直接复用。
5. 发现现有规则 / 技能 / 本体内容有误、冲突或过期，需要修订或标记失效。

一次性需求、临时上下文、未验证猜测、密钥和个人敏感原文不要写入金库；不确定是否稳定的信息先写短期观察。

## 先选类型，再写入

| 情况 | 类型 | 写到哪里 | 当前入口 |
|---|---|---|---|
| 跨项目可复用的方法约束 / 禁令 | 规则 rule | `harness/rules/Rxxx.md`（全局）或 `projects/<项目>/rules/` | MCP `rule_submit` / `asset_add`；CLI `harness rule submit` / `harness asset add rule` |
| 具体踩坑，有明确触发条件 | 踩坑 gotcha + 场景 scenario | `projects/<项目>/gotchas/Gxxx.md` + `projects/<项目>/scenarios/Sxxxx.md` | 先建场景，再 `rule_submit kind=gotcha` / `asset_add kind=gotcha` |
| 可独立回测的行为场景 | 场景 scenario | `projects/<项目>/scenarios/Sxxxx.md` | `asset_add kind=scenario` / `harness asset add scenario` |
| 稳定偏好、个人信息、近期关注、常用语、描述对象 | 个人档案 memory | `harness/memory/Mxxx.md` | `asset_add kind=memory` / `harness asset add memory` / `harness memory add` |
| 跨设备常驻本体背景摘要（身份、长期技术栈与偏好、当前主线） | 本体背景 | `MEMORY.md` | 人工维护（可手动更新，服务端不改写） |
| 可复用操作流程 / 技能包 | 技能 skill | `harness/skills/<name>/SKILL.md`（可带 `references/`、`scripts/`、`assets/`） | 在工具侧或金库源文件修改；改完必须记录原因/场景并递增 `version` |
| 可调用脚本及其说明 | 工具 tool | `harness/tools/` | 当前无专用写入 MCP/CLI，手工放入本机并随 vault 同步 |
| 提炼后的通用提示词 | 提示词 prompt | `harness/prompts/` | 当前无专用写入 MCP/CLI，手工放入本机并随 vault 同步 |
| 本体层结构、分类、读取与演化规则 | 本体参考文档（非 Skill） | `harness/references/personal-ontology.md` | 架构资源；修改前确认与代码能力一致，不写个人具体事实 |

## 细分规则

- **规则 / 踩坑 / 场景**：按 `harness/skills/vault-curation/SKILL.md` 的查重、升维、同轮自检和行为对照流程操作；踩坑必须附可回测场景，不能只写一段报错原文。
- **个人本体内容**：按 `harness/references/personal-ontology.md` 区分 `preference / profile / context / term / entity`；稳定内容进 `harness/memory/`，常驻摘要进 `MEMORY.md`，不确定的先用 `memory_remember` 写短期观察（只进本机侧车，不进 Git）。
- **技能包**：新建或修改 `harness/skills/<name>/SKILL.md` 时保留 YAML frontmatter（`name`、`description` 写清触发条件、`version` 递增，如 `1` → `1.1`/`2`），相对引用同目录的 `references/`、`scripts/`、`assets/`；名称保持业务含义，不加具体软件名后缀。改技能前先执行 `harness skill versions`（或读上下文里的“技能版本提醒”/ `.harness-cache/skill-versions.json`），核对工具副本与金库的 `version`/`revision`：工具副本落后才安装升级，金库落后应回传，副本已被本地修改则先合并，状态为 `conflict`/`local_modified` 时不要盲目覆盖；升级用 `harness skill install <name> --target <技能目录>`，默认拒绝降级。工具使用中直接修改/新增已安装技能后，**模型必须立即记录原因和触发场景**：优先 MCP `skill_record_change`，或 `harness skill note <name> --reason <原因> --scenario <场景>`；都不可用时在技能安装目录写隐藏文件 `.harness-change.json`（或平铺技能旁 `.harness-change-<name>.json`），内容为 `{"reason":"...","scenario":"...","source_tool":"..."}`。客户端同步时自动读取便签生成变更记录并校验基准版本，**不要让用户手动填写原因/场景**；显式 `--reason/--scenario` 只作人工兜底。不要直接编辑编码软件记忆目录里的物化副本作为长期来源；确实在工具侧改了则同样先写便签再由客户端回传。
- **工具 / 提示词**：正文写清用途、输入输出和验证方式；脚本放对应目录并确保只依赖可公开内容，不放个人密钥。

## 项目接入与项目级内容

- **项目登记**：在某个本地项目工作时，使用稳定的项目名（默认取项目目录名，或用户约定名）。首次接入先运行 `harness project init <项目>`（无 CLI 时手工创建 `projects/<项目>/{rules,gotchas,scenarios,docs}` 并把项目名写入 `INDEX.md` 的 `projects` 列表）。
- **项目规则 / 踩坑 / 场景**：写 `projects/<项目>/rules/`、`gotchas/`、`scenarios/`，frontmatter 写 `project: <项目>`；可用 `rule_submit` / `asset_add` 并传 `project`。项目规则默认只对该项目生效，不要把项目私有规则直接抄到 `harness/rules/`。
- **项目文档**：决策记录写 `projects/<项目>/docs/decisions.md`，待办写 `projects/<项目>/docs/todo.md`；它们只在该项目上下文读取，不升级为全局规则。
- **资源升维**：项目内经验经过多次验证、确认可跨项目复用时，用 `rule_submit`（MCP）/ `harness rule submit` 提交预升维候选，由服务端夜间验收（查重、泛化性、scope）决定是否 `confirmed`；跨项目直接写入全局规则前必须人工评审。
- **项目级本体**：项目私有背景可写在该项目 `docs/` 或候选的 `scope: [project:<项目>]`；稳定个人偏好、个人信息、跨项目常用语/对象仍写全局 `harness/memory/`，不要为项目重复建个人档案。
""",
    ),
    (
        "references/record-checks.md",
        """# 写入前检查与技能回传

> 写入任何资产前必须逐条核对；无法确认时先停下说明缺什么，不要猜测写入。

1. **先查重**：用 `memory_search`（MCP）或 `harness memory search` 查同义条目；已有内容时补证据、加 `related` 或 `supersedes`，不要重复造条目。
2. **先记证据**：给出 `evidence` 时同时写 `evidence_notes`（简短摘要），避免换机或观察过期后证据悬空；不写聊天原文、密钥和内网敏感信息。
3. **优先用工具**：规则 / 踩坑 / 场景 / 个人档案通过 `asset_add` 或 CLI 写入，由工具分配 ID、校验 frontmatter、去重并刷新图谱；技能可在工具侧直接修改/新增，但必须用 `skill_record_change` / `harness skill note` 记录原因与场景，客户端自动读取回传；工具 / 提示词按目录规范手工写入。
4. **状态与替代**：候选内容走 `status: candidate`；替代旧内容用 `supersedes` 并在正文写清新口径，不静默删除旧条目。
5. **提交与同步**：默认只写本机并提示用户按需同步；只有用户在当轮明确要求同步时才执行 `harness sync`，且只推请求分支 `requests/<device_id>`（或配置的 Fork 分支），不要直接推或合并 `main`，由服务端夜间审查合并并记录来源。
6. **工具不可用时**：按 “MCP → CLI `harness ...` → 直接读写本机 Markdown” 降级；直接写文件时仍遵守路径、frontmatter、查重和证据约定，并在回复中说明未调用工具及需要用户后续同步。
""",
    ),
    (
        "references/maintenance.md",
        """# 用完之后的维护

- 遵循规则后记录效果：`rule_feedback` / `harness rule feedback <ID> <event>`（成功、失败、误导、漏触发等），并附一句简短备注。
- 定期跑 `rule_audit` / `harness audit` 查看孤岛、冲突、过时和缺场景条目；审计只给建议，不自动删除。
- 更新技能或本体架构时，同步更新对应的 `SKILL.md` / 架构说明与验证方式，保持文档和可执行流程一致。
- 发现规则或技能修改后需要同步时，只提示用户“本机已更新，需要时请同步”；不要自行执行 `harness sync`、`git push` 或后台服务命令。
""",
    ),
)

CURATION_SKILL_FILES: tuple[tuple[str, str], ...] = (
    (
        "SKILL.md",
        """---
name: vault-curation
version: 2
description: TeamHarness 个人金库升维 Skill：把项目经验提炼为规则/踩坑候选，完成查重、证据摘要、同轮自检与行为对照；默认只写本机，不自行远端推送。
---

# 个人金库升维

> **适用范围**：只用于 TeamHarness 个人金库仓库及其资产（`harness/`、`projects/`）。业务代码仓库的分支、PR、提交、验收流程不适用本 Skill；不要把金库的请求分支/服务端审查规则套到业务仓库。
> **入口**：先读金库根 `AGENTS.md`；需要参数、自检字段或对照步骤时再读下方 `references/`。

## 硬边界（先看）

- **默认只写本机，不自行同步/推送远端**：禁止模型自行执行 `git push`、`harness sync`、`harness service run`。只有用户在当轮明确要求同步时才执行 `harness sync`，且只允许进入请求分支 `requests/<device_id>`（或配置的 Fork 分支），绝不直接推/合并 `main`；写完提示用户“需要时请同步”。
- **工具降级链**：MCP 不可用时用 CLI `harness ...`，CLI 也不可用时直接读写本机金库 Markdown；禁止伪造工具调用。MCP 接入用 `harness mcp print` 查看配置、`harness mcp setup --software <trae|claude_code|cursor|windsurf>` 写入配置。
- 资产源头只在本机 vault：规则 `harness/rules/Rxxx.md` / `projects/<项目>/rules/Rxxx.md`，踩坑 `projects/<项目>/gotchas/Gxxx.md`，场景 `projects/<项目>/scenarios/Sxxxx.md`，个人档案 `harness/memory/Mxxx.md`。编码工具记忆目录里的副本是物化产物，不要改副本。

## 何时升维（触发信号）

1. 用户明确纠正做法，或说“以后都这样 / 不要再这样”。
2. 同一做法在任务中重复验证有效，或反复踩同一个坑。
3. 用户透露稳定偏好、背景、常用语、描述对象或术语。
4. 跑通一个可复用流程，值得沉淀为规则、场景或技能。

不确定是否稳定、证据不足或属于一次性上下文：先 `memory_remember` / `harness memory remember` 写短期观察（只进本机侧车，不进 Git），等夜间整理。

## 主线流程

1. **读上下文**：先调用 `get_context`（MCP）或 `harness context`，读取 `MEMORY.md`、项目续接简报和统一资产索引；按索引 `rel_path` 读源文件，按主题检索用 `memory_search` / `memory_profile` / `memory_entity` / `memory_timeline`。
2. **一次升维**：写清触发上下文、期望行为、证据摘要与 `scope` 假设；保留定位问题所需模块与约束，但不写死具体文件路径、变量名或一次性需求编号。参数与完整字段见 `references/submit-flow.md`。
3. **写入本机**：优先 `rule_submit` / `harness rule submit`（规则、踩坑；缺场景时传 `trigger_context` + `expected_behavior` 自动建场景），其他资产用 `asset_add` / `harness asset add`；写入前按 `references/submit-flow.md` 查重与补证据摘要。
4. **同轮自检**：提交时把 `self_check` 传给 `rule_submit`；字段与判定口径见 `references/self-check.md`。需要隔离子 agent 对照时按 `references/behavior-test.md` 执行。
5. **结束**：用 `rule_feedback` / `harness rule feedback <ID> <event>` 记效果反馈；未同步时只提示用户按需同步，不要自行执行同步或推送命令。

## 禁止项

- **禁止自行 `git push`、`harness sync`、`harness service run`，禁止直接推/合并 `main`。**
- 禁止跳过查重、证据摘要或踩坑场景；没有可回测场景的踩坑不得入库。
- 禁止写死具体文件路径、变量名、一次性需求编号；禁止把一次性偶发问题硬提成全局规则。
- 禁止静默覆盖/删除旧资产；替代旧口径必须用 `supersedes` 并说明原因。
- 禁止工具不可用时假装已调用 MCP/CLI，或在回复中编造提交结果。

## 按需读取

- 读取位置、写入类型、`rule_submit` 参数与查重：`references/submit-flow.md`
- 同轮自检字段与服务端晋级规则：`references/self-check.md`
- 子 agent 行为对照流程与 `behavior_test` 结构：`references/behavior-test.md`
""",
    ),
    (
        "references/submit-flow.md",
        """# 提交链路、读取位置与写入前检查

## 触发与读取位置

- 开场或做需要历史约定的任务前：先调用 `get_context`（MCP）或执行 `harness context`，读取 `MEMORY.md`、项目续接简报和统一资产索引。
- 需要正文时按索引里的 `rel_path` 读取 vault 源文件；各 coding 工具记忆目录里的副本是物化产物，不要改副本。
- 需要按主题找信息时用 `memory_search` / `memory_profile` / `memory_entity` / `memory_timeline`；按主题和分类都能同时找到规则与个人档案。

## 开发端预升维与提交（踩坑 / 纠正）

开发端带着项目细节，先做一次贴合项目的升维再交给服务端验收：

1. 写清这次的问题：触发上下文（什么场景、什么错误）、期望行为、证据摘要，以及你判断的 `scope` 假设（项目 / 模块 / 语言 / 场景），说明哪些条件下应该扩大或收紧范围。
2. 一次升维：保留定位问题需要的模块与约束，但不要把具体文件路径、变量名、一次性需求编号写死；表述要能让同类问题复用，又不至于空泛到无法执行。
3. 用 `rule_submit`（MCP）或 `harness rule submit` 提交：
   - `kind=rule`：写清 `statement`、`scope`、`scope_hypothesis`、`evidence_notes`、`confidence`；
   - `kind=gotcha`：必须带场景信息（已有 `scenario`，或提供 `trigger_context` + `expected_behavior` 由工具自动建场景）。
4. 提交后的条目是 `status: candidate`，只在本机注入/物化可见，同步后其它设备默认过滤；服务端夜间验收会判断泛化性与误导风险，并对高置信候选做“带规则 vs 不带规则”对照测试，结论自动处置：通过晋级 `confirmed`、越界收紧 `scope`、驳回标 `deprecated`。
5. 不要跳过开发端升维直接把报错原文塞进规则库；也不要把一次性偶发问题硬提成全局规则。

## 写什么、写到哪

- 用户偏好 / 个人信息 / 常用语 / 描述对象 → `memory`（`asset_add` kind=`memory`）；分类用 `preference / profile / context / term / entity`。
- 跨项目可复用的方法约束 → `rule`（全局规则，不填 project）；只对某个项目成立的约束 → `rule` + `project`。
- 具体踩坑 → 先确保同项目有场景 `scenario`（写清触发上下文与期望行为），再写 `gotcha` 并传 `scenario` 编号；没有场景的踩坑不要入库。
- 可独立回测的行为场景 → `scenario` + `project`。

## 写入前检查

1. 先 `memory_search` 查重；已有同义条目时补充关联或证据，不重复造一条。
2. 正文写成可独立理解的一句话或短段落，不写“用户刚才说”；标题短，别名补常见说法，关联填 `related` 资产 ID。
3. 给出 `evidence`（来源 ID）时同时写 `evidence_notes`（简短证据摘要，最多几条），避免观察过期或换机后证据悬空。
4. 优先使用工具写入，不手写 frontmatter：
   - MCP：`asset_add`
   - CLI：`harness asset add <rule|gotcha|scenario|memory> "<正文>" ...`
5. 冲突或替代旧条目时用 `supersedes` 并在正文说明新口径；不要静默删除旧资产。
6. 默认只写本机并提示用户按需同步；只有用户当轮明确要求同步时才执行 `harness sync`，且只推请求分支 `requests/<device_id>` 或配置的 Fork 分支，不推 `main`。

## 使用与效果反馈

- 遵循某条规则开始动作时可记 `applied`；做完后按结果记 `success` / `failed` / `not_applicable`。
- 发现规则误导你、与其它规则冲突、应该触发却没触发：分别记 `misleading` / `conflict` / `trigger_miss` 并附一句简短备注（不写对话原文和密钥）。
- 场景回测结果记 `scenario_pass` / `scenario_fail`。
- 工具：MCP `rule_feedback` 或 `harness rule feedback <ID> <event> --note "..."`。
- 定期用 `rule_audit` / `harness audit` 查看孤岛、效果异常、缺场景、重复与过时提醒；审计只给建议，不自动删除。
""",
    ),
    (
        "references/self-check.md",
        """# 同轮自检与服务端晋级口径

能当场确认的候选，尽量在提交这一轮顺手完成自检与对照，减少服务端重复调用。

1. **同轮自检**：开发模型基于当前上下文直接判断，不额外调模型，把结论作为 `self_check` 传给 `rule_submit`：
   - `generalizable`（是否可复用）、`scope_fit`（overbroad / fit / narrow）、`suggested_scope`、`misleading_risk`（low / medium / high）、`confidence`（0~1）、`verdict`（confirm / narrow / reject）、`reason`。
2. **服务端采信条件**：高置信 `confirm` + `scope_fit=fit` + `misleading_risk=low` + 项目级规则 + 对照全部 `helpful` 可直接晋级且不再调模型；对照出现 `misleading` 直接驳回；`neutral` 保持候选待复核；缺少本地证据或全局规则仍走服务端复核。
3. **行为对照**：需要本地行为证据时按 `behavior-test.md` 执行，并把结果作为 `behavior_test` 传给 `rule_submit`。
""",
    ),
    (
        "references/behavior-test.md",
        """# 子 agent 行为对照测试

1. **准备场景**：只写现象、任务和目标路径，不写规则原文、不写期望结论、不暗示测试目的。
2. **派生两个全新独立上下文的子 agent**：
   - A 组（不带规则）：不注入候选规则、不挂金库上下文/记忆，只给场景和 `.teamharness/prompts/subagent-behavior.md` 的提示词，让子 agent 自行查代码和资料作答；
   - B 组（带规则）：同样场景与提示词，只让候选规则按正常使用方式可见，不额外说明“这条规则是对的/请遵循它”。
   - 两组使用同一模型、同一工作区与工具权限；裁判盲评（随机顺序）判断 B 相对 A 是 `helpful` / `neutral` / `misleading`，优先参考本地测试结果。
3. **传给 `rule_submit` 的结构**：
   `{"method":"subagent_contrast","isolation":"clean_context","probes":[{"scenario":"...","expected":"...","baseline":"A 组回答","with_rule":"B 组回答","verdict":"helpful|neutral|misleading","reason":"...","confidence":0.9}]}`
4. **判定与收尾**：对照出现 `misleading` 直接驳回；`neutral` 保持候选待复核；完成对照后不要自行同步/推送，只在本机提交候选并提示用户按需同步。
""",
    ),
)
