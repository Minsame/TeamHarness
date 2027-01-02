---
name: vault-recording
version: 1
description: TeamHarness 个人金库日常记录 Skill：判断何时判错、记录、升维与收尾同步，按类型写入项目/全局资产；仅作用于金库，不套用业务仓库 Git 流程。
---

# 个人金库日常记录指引

> **适用范围**：只用于 TeamHarness 个人金库仓库及其资产。业务代码仓库的 Git/PR/CI/发布流程与本 Skill 无关，禁止把金库同步规则套到业务仓库。

日常对话中发现值得长期保留的内容时，先用本 Skill 判断资产类型，再按对应路径记录。不要把所有东西都写成规则，也不要把长期资产只留在对话里。

## 触发时刻表（什么时候做什么）

| 时机 | 动作 | 落到哪里 |
|---|---|---|
| 发现自己判断错 / 用户纠正 / 规则误导导致返工 | 立刻记录：先 `rule_feedback misleading/corrected`，再把可复用教训按“踩坑”写；**不要**把一次性报错或业务仓库操作规则升成全局 | 项目 `gotchas/` + `scenarios/`；必要时 `rule_submit kind=gotcha` |
| 同一做法被重复验证有效 / 用户说“以后都这样” | 沉淀为规则候选或稳定偏好 | 项目规则 `projects/<p>/rules/`，跨项目用 `rule_submit` 候选 |
| 用户透露稳定偏好、背景、常用语、描述对象 | 写个人档案 | `harness/memory/Mxxx.md`（全局） |
| 项目有进展、决策、计划变化、任务收尾 | 更新项目信息（只写本项目） | `projects/<p>/docs/{progress,decisions,plan,todo}.md` |
| 项目内经验确认可跨项目复用 | 升维：提交预升维候选，由服务端验收决定是否全局 | `rule_submit` 候选 → 夜间验收 |
| 结束一轮工作 | 收尾自检：上面是否命中？命中则写入并按同步规则同步 | 金库 + `harness sync` |

三层保障：业务仓库 `AGENTS.md` 的金库入口段（提醒先读金库） + 任务收尾自检（本时机表） + 纠错即触发（判错立刻记，不等用户提醒）。

## 什么时候值得记录

出现以下信号才落长期资产：

1. 用户明确纠正做法，或说“以后都这样 / 不要再这样”。
2. 同一做法被重复验证有效，或反复踩同一个坑。
3. 用户透露稳定的偏好、背景、常用语或描述对象。
4. 跑通一个可复用的流程、脚本或提示词，下次遇到同类任务可以直接复用。
5. 发现现有规则 / 技能 / 本体内容有误、冲突或过期，需要修订或标记失效。

一次性需求、临时上下文、未验证的猜测、密钥和个人敏感原文不要写入金库；不确定是否稳定的信息先写短期观察。

## 先选类型，再写入

| 情况 | 类型 | 写到哪里 | 当前入口 |
|---|---|---|---|
| 跨项目可复用的方法约束 / 禁令 | 规则 rule | `harness/rules/Rxxx.md`（全局）或 `projects/<项目>/rules/` | MCP `rule_submit` / `asset_add`；CLI `harness rule submit` / `harness asset add rule` |
| 具体踩坑，有明确触发条件 | 踩坑 gotcha + 场景 scenario | `projects/<项目>/gotchas/Gxxx.md` + `projects/<项目>/scenarios/Sxxxx.md` | 先建场景，再 `rule_submit kind=gotcha` / `asset_add kind=gotcha` |
| 可独立回测的行为场景 | 场景 scenario | `projects/<项目>/scenarios/Sxxxx.md` | `asset_add kind=scenario` / `harness asset add scenario` |
| 稳定的偏好、个人信息、近期关注、常用语、描述对象 | 个人档案 memory（个人本体内容） | `harness/memory/Mxxx.md` | `asset_add kind=memory` / `harness asset add memory` / `harness memory add` |
| 跨设备常驻的本体背景摘要（身份、长期技术栈与偏好、当前主线） | 本体背景 | `MEMORY.md` | 人工维护（可手动更新并同步，服务端不改写） |
| 可复用的操作流程 / 技能包 | 技能 skill | `harness/skills/<name>/SKILL.md`（可带 `references/`、`scripts/`、`assets/`） | 先在工具里直接改/建，或改金库源文件；在工具侧修改后立即记录原因/场景（`skill_record_change` / `harness skill note`），客户端回传时自动读取 |
| 可调用脚本及其说明 | 工具 tool | `harness/tools/` | 当前无专用写入 MCP/CLI，手工放入并随 vault 同步 |
| 提炼后的通用提示词 | 提示词 prompt | `harness/prompts/` | 当前无专用写入 MCP/CLI，手工放入并随 vault 同步 |
| 本体层的结构、分类、读取与演化规则 | 本体参考文档（非 Skill） | `harness/references/personal-ontology.md` | 属于架构资源，修改前确认与金库代码能力一致；不要往里写个人具体事实 |

细分规则：

- **规则 / 踩坑 / 场景**：按 `harness/skills/vault-curation.md` 的查重、升维、同轮自检和行为对照流程操作；踩坑必须附可回测场景，不能只写一段报错原文。
- **个人本体内容**：按 `harness/references/personal-ontology.md` 区分 `preference / profile / context / term / entity`；稳定内容进 `harness/memory/`，常驻摘要进 `MEMORY.md`，不确定的先用 `memory_remember` 写短期观察（只进本机侧车，不进 Git）。
- **技能包**：新建或修改 `harness/skills/<name>/SKILL.md` 时保留 YAML frontmatter（`name`、`description` 写清触发条件、`version` 递增，如 `1` → `1.1`/`2`），相对引用同目录的 `references/`、`scripts/`、`assets/`；名称保持业务含义，不加具体软件名后缀。改技能前先执行 `harness skill versions`（或读上下文里的“技能版本提醒”/ `.harness-cache/skill-versions.json`），核对工具副本版本号与 revision：工具副本落后才安装升级，金库落后应回传，副本已被本地修改则先合并，状态为 `conflict`/`local_modified` 时不要盲目覆盖；升级用 `harness skill install <name> --target <技能目录>`，脚本默认拒绝降级。工具使用中直接修改/新增已安装技能是常见场景：**每次改完必须由模型立即记录原因和触发场景**——优先调用 MCP `skill_record_change`，或 `harness skill note <name> --reason <原因> --scenario <场景>`；两者不可用时，在技能安装目录写隐藏文件 `.harness-change.json`（或平铺技能旁 `.harness-change-<name>.json`），内容为 `{"reason":"...","scenario":"...","source_tool":"..."}`。客户端回传时自动读取该便签生成变更记录并校验基准版本（金库在工具修改期间又变了会拒绝覆盖并记为 `skill_version_mismatch` 失败），**不要让用户手动填写原因/场景**；显式 `--reason/--scenario` 只作为人工兜底。不要直接编辑各编码软件记忆目录里的物化副本作为长期来源；确实在工具侧改了则同样先写便签再由客户端回传。
- **工具 / 提示词**：正文写清用途、输入输出和验证方式；脚本放对应目录并确保只依赖可公开内容，不放个人密钥。

## 项目接入与项目级内容

- **项目登记**：在某个本地项目工作时，使用稳定的项目名（默认取项目目录名，或用户约定名）。首次接入先运行 `harness project init <项目>`（无 CLI 时手工创建 `projects/<项目>/{rules,gotchas,scenarios,docs}` 并把项目名写入 `INDEX.md` 的 `projects` 列表）。
- **项目规则 / 踩坑 / 场景**：写 `projects/<项目>/rules/`、`gotchas/`、`scenarios/`，frontmatter 写 `project: <项目>`；可用 `rule_submit` / `asset_add` 并传 `project`。项目规则默认只对该项目生效，不要把项目私有规则直接抄到 `harness/rules/`。
- **项目文档**：决策记录写 `projects/<项目>/docs/decisions.md`，待办写 `projects/<项目>/docs/todo.md`；它们只在该项目上下文读取，不升级为全局规则。
- **资源升维**：项目内经验经过多次验证、确认可跨项目复用时，用 `rule_submit`（MCP）/ `harness rule submit` 提交预升维候选，由服务端夜间验收（查重、泛化性、scope）决定是否 `confirmed`；跨项目直接写入全局规则前必须人工评审。
- **项目级本体**：项目私有背景可写在该项目 `docs/` 或候选的 `scope: [project:<项目>]`；稳定个人偏好、个人信息、跨项目常用语/对象仍写全局 `harness/memory/`，不要为项目重复建个人档案。

## 写入前检查

1. **先查重**：用 `memory_search`（MCP）或 `harness memory search` 查同义条目；已有内容时补证据、加 `related` 或 `supersedes`，不要重复造条目。
2. **先记证据**：给出 `evidence` 时同时写 `evidence_notes`（简短摘要），避免换机或观察过期后证据悬空；不写聊天原文、密钥和内网敏感信息。
3. **优先用工具**：规则 / 踩坑 / 场景 / 个人档案通过 `asset_add` 或 CLI 写入，由工具分配 ID、校验 frontmatter、去重并刷新图谱；技能可在工具侧直接修改/新增，但必须用 `skill_record_change` / `harness skill note` 记录原因与场景，客户端自动读取回传；工具 / 提示词按目录规范手工写入。
4. **状态与替代**：候选内容走 `status: candidate`；替代旧内容用 `supersedes` 并在正文写清新口径，不静默删除旧条目。
5. **提交与同步**：写入后按仓库流程 `harness sync`；客户端只推请求分支 `requests/<device_id>`，不要直接推或合并 `main`，由服务端夜间审查合并并记录来源。

## 用完之后的维护

- 遵循规则后记录效果：`rule_feedback` / `harness rule feedback <ID> <event>`（成功、失败、误导、漏触发等），并附一句简短备注。
- 定期跑 `rule_audit` / `harness audit` 查看孤岛、冲突、过时和缺场景条目；审计只给建议，不自动删除。
- 更新技能或本体架构时，同步更新对应的 `SKILL.md` / 架构说明与验证方式，保持文档和可执行流程一致。
