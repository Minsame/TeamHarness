"""vault 仓库骨架：目录约定与默认文件。

设计原则：
- **只创建缺的东西，绝不覆盖已有内容**。用户手改过的 MEMORY.md 被模板冲掉，
  代价远高于少一个空目录，所以所有写文件动作都先判存在。
- 骨架与 `REDESIGN_PERSONAL_VAULT.md` 第 3 节一致，唯一差异是暂不生成
  `mapping.yaml`：旧 mapping 的 `root` 假设「仓库本身就是软件记忆目录」，
  新模型里二者分离，映射语义要到 M4 重写，现在生成只会留下一个错误配置。
- 空目录 Git 不跟踪，因此分子目录靠运行期补建（物化阶段会 mkdir），
  另写 `harness/README.md` 说明结构，让新克隆的仓库仍能看出意图。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from server.vault.prompts import BUILTIN_PROMPTS, PROMPTS_DIR_RELPATH, prompt_file_content

# 与 client 包一致的目录名（.teamharness 下的配置文件跨模块共用）
CONFIG_DIR = ".teamharness"
VAULT_CONFIG_FILENAME = "vault.yaml"
PIPELINE_CONFIG_FILENAME = "pipeline.yaml"
PIPELINE_CONFIG_RELPATH = f"{CONFIG_DIR}/{PIPELINE_CONFIG_FILENAME}"

# harness 下的五个资产分区，与既有 AssetType 一一对应
HARNESS_SECTIONS: tuple[str, ...] = ("rules", "memory", "skills", "tools", "prompts")

# 骨架目录（相对仓库根，POSIX 风格统一存储）
#
# 刻意不含 conversations/：对话原文不入库（详见第 3.1 节）。踩坑 G0xx 本身就是
# 对犯错场景的复现，带着复现步骤，等价于留住了关键上下文；存原文只会让仓库
# 无限膨胀，还换不来额外收益。
VAULT_DIRS: tuple[str, ...] = (
    "harness",
    *(f"harness/{section}" for section in HARNESS_SECTIONS),
    "harness/references",
    "projects",
    CONFIG_DIR,
)

# 项目级子目录：新增项目时按此结构补建（不预建空项目）
PROJECT_SUBDIRS: tuple[str, ...] = ("rules", "gotchas", "scenarios", "docs")

IDENTITY_FILENAME = "MEMORY.md"
INDEX_FILENAME = "INDEX.md"
GITATTRIBUTES_FILENAME = ".gitattributes"
GITIGNORE_FILENAME = ".gitignore"

# harness 目录的说明文件（空目录 git 不跟踪，用 README 保住结构语义）
HARNESS_README_PATH = "harness/README.md"

# 金库升维 Skill：随 vault 同步，项目经验提炼为跨项目规则候选
CURATION_SKILL_RELPATH = "harness/skills/vault-curation.md"

# 个人本体层架构参考文档（不是 Skill）：说明 MEMORY.md 与 harness/memory 的结构与维护
ONTOLOGY_SKILL_RELPATH = "harness/references/personal-ontology.md"

# 日常记录总入口 Skill：判断该记成哪类资产，以及各自的写入/同步方式
RECORDING_SKILL_RELPATH = "harness/skills/vault-recording.md"

# 开发软件接入入口文档：被用户告知金库路径后先读本文件
ENTRY_GUIDE_RELPATH = "AGENTS.md"

# 环节配置：默认全走内置实现，可把某个环节整体替换成自定义函数
DEFAULT_PIPELINE_CONFIG = """# TeamHarness 环节配置：每个环节默认走内置实现（builtin）
# 要把某个环节整体替换掉，把 handler 改成 "包.模块:函数"；options 会原样传给该实现
# 六环节：trigger（触发）→ record（记录）→ sync（同步）→ distill（提炼）→ validate（验收）→ use（使用）
stages:
  trigger:
    handler: builtin
  record:
    handler: builtin
  sync:
    handler: builtin
  distill:
    handler: builtin
  validate:
    handler: builtin
    options:
      high_confidence: 0.75
      max_probes: 2
      behavior_test: true
      use_local_evidence: true
  use:
    handler: builtin
"""

# ---------------------------------------------------------------------------
# 默认文件内容
# ---------------------------------------------------------------------------

DEFAULT_INDEX = """# INDEX

level: vault
vault: true

# 项目登记表：新增项目必须在这里登记（沿用「防孤岛」规则）
projects: []

counts:
  projects: 0
"""

DEFAULT_IDENTITY = """# 本体背景

> 这份文件是跨设备、跨账号共享的「我是谁、我在做什么」的常驻上下文。
> 换电脑或换 coding 软件后，agent 应先读这一份，再决定去召回哪些资产。
> 正文由本人维护；服务端只做索引与摘要，不改写这里的内容。

## 身份与角色

（待填：职业、角色、主要职责）

## 长期技术栈与偏好

（待填：语言、框架、工程约定、禁用写法）

## 当前主线

（待填：正在推进的项目目标与关键约束）
"""

HARNESS_README = """# harness/

本目录存放跨项目复用的 harness 资产，五个分区与资产类型一一对应：

| 分区 | 内容 |
|---|---|
| `rules/` | 抽象规则 `R0xx`：跨项目通用，直接遵守（会被物化到各 coding 软件的记忆目录） |
| `memory/` | 个人档案 `M0xx`（与规则同级）：偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象，和规则共用分类、标签、别名与关联 |
| `skills/` | 可复用的操作流程（含触发条件与验证步骤） |
| `tools/` | 可调用脚本与其说明书 |
| `prompts/` | 提炼后的泛化提示词 |

## 三层结构（与 distill_team/promotion 的 PromotionLayer 对应）

1. **顶层 `harness/rules/R0xx`**：抽象规则，不再升维。注入时直接给断言。
2. **项目内 `projects/<p>/rules/`**：规则在本项目的断言版，可就地加严，不可放宽。
3. **项目内 `projects/<p>/gotchas/G0xx`**：踩坑实例，必带复现步骤。

## 约定

- 一个资产一个 `.md` 文件，文件名用 ID（`R041.md`、`G001.md`）。
- 正文开头的 frontmatter 沿用既有资产规范（id / type / owner / tags / version）。
- 踩坑入库时必须同时写一条 `scenarios/S0xxx`：`trigger_context` 填复现步骤，
  `expected_behavior` 填禁令。没有可回测的场景，踩坑就只是段散文。
- 这里的内容是**源**，各 coding 软件目录里的副本由物化阶段生成，不要反向往这里改。
"""

CURATION_SKILL_TEMPLATE = """---
name: vault-curation
version: 1
description: TeamHarness 个人金库专用升维 Skill：项目经验提炼为规则/踩坑候选、查重、证据与行为对照；仅作用于金库资产，不适用于业务仓库 Git 流程。
---

# 个人金库升维 Skill

> **适用范围**：只用于 TeamHarness 个人金库仓库及其资产（`harness/`、`projects/`）。业务代码仓库的分支、PR、提交、验收流程不适用本 Skill；不要把金库的请求分支/服务端审查规则套到业务仓库。

## 触发与读取位置

- 开场或做需要历史约定的任务前：先调用 `get_context`（MCP）或执行 `harness context`，读取 `MEMORY.md`、项目续接简报和统一资产索引。
- 资产源头只在本机 vault：
  - 规则：`harness/rules/Rxxx.md`，项目规则：`projects/<项目>/rules/Rxxx.md`
  - 踩坑：`projects/<项目>/gotchas/Gxxx.md`，场景：`projects/<项目>/scenarios/Sxxxx.md`
  - 个人档案（偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象）：`harness/memory/Mxxx.md`
- 需要正文时按索引里的 `rel_path` 读取 vault 源文件；各 coding 工具记忆目录里的副本是物化产物，不要改副本。
- 需要按主题找信息时用 `memory_search` / `memory_profile` / `memory_entity` / `memory_timeline`；按主题和分类都能同时找到规则与个人档案。

## 什么时候提炼

出现以下信号时，考虑沉淀为长期资产，而不是只回复当前问题：

1. 用户明确纠正了你的做法，或说“以后都这样 / 不要再这样”。
2. 同一做法在任务中被重复验证有效，或反复踩同一个坑。
3. 用户透露稳定的偏好、背景信息、常用说法、术语或描述对象。
4. 做完一个可复用的流程，值得写成场景或规则。

不确定是否稳定、证据不足或属于一次性上下文：先用 `memory_remember` / `harness memory remember` 写短期观察（只进本机侧车，不进 Git），等夜间整理。

## 开发端预升维与提交（踩坑 / 纠正）

开发端带着项目细节，先做一次贴合项目的升维再交给服务端验收：

1. 写清这次的问题：触发上下文（什么场景、什么错误）、期望行为、证据摘要，以及你判断的 scope 假设（项目 / 模块 / 语言 / 场景），说明哪些条件下应该扩大或收紧范围。
2. 一次升维：保留定位问题需要的模块与约束，但不要把具体文件路径、变量名、一次性需求编号写死；表述要能让同类问题复用，又不至于空泛到无法执行。
3. 用 `rule_submit`（MCP）或 `harness rule submit` 提交：
   - `kind=rule`：写清 statement、scope、scope_hypothesis、evidence_notes、confidence；
   - `kind=gotcha`：必须带场景信息（已有 `scenario`，或提供 `trigger_context` + `expected_behavior` 由工具自动建场景）。
4. 提交后的条目是 `status: candidate`，只在本机注入/物化可见，同步后其它设备默认过滤；服务端夜间验收会判断泛化性与误导风险，并对高置信候选做“带规则 vs 不带规则”对照测试，结论自动处置：通过晋级 `confirmed`、越界收紧 `scope`、驳回标 `deprecated`。
5. 不要跳过开发端升维直接把报错原文塞进规则库；也不要把一次性偶发问题硬提成全局规则。

## 同轮自检与子 agent 行为对照

能当场确认的候选，尽量在提交这一轮顺手完成自检与对照，减少服务端重复调用：

1. **同轮自检**：开发模型基于当前上下文直接判断，不额外调模型，把结论作为 `self_check` 传给 `rule_submit`：
   - `generalizable`（是否可复用）、`scope_fit`（overbroad / fit / narrow）、`suggested_scope`、`misleading_risk`（low / medium / high）、`confidence`（0~1）、`verdict`（confirm / narrow / reject）、`reason`。
2. **隔离子 agent 行为对照**：准备同一个具体场景（只写现象、任务和目标路径，不写规则原文、不写期望结论、不暗示测试目的）。派生两个全新独立上下文的子 agent：
   - A 组（不带规则）：不注入候选规则、不挂金库上下文/记忆，只给场景和 `.teamharness/prompts/subagent-behavior.md` 的提示词，让子 agent 自行查代码和资料作答；
   - B 组（带规则）：同样场景与提示词，只让候选规则按正常使用方式可见，不额外说明“这条规则是对的/请遵循它”；
   - 两组使用同一模型、同一工作区与工具权限；裁判盲评（随机顺序）判断 B 相对 A 是 `helpful` / `neutral` / `misleading`，优先参考本地测试结果。
3. 把对照结果作为 `behavior_test` 传给 `rule_submit`：
   `{"method":"subagent_contrast","isolation":"clean_context","probes":[{"scenario":"...","expected":"...","baseline":"A 组回答","with_rule":"B 组回答","verdict":"helpful|neutral|misleading","reason":"...","confidence":0.9}]}`
4. 服务端优先采信本地证据：高置信 `confirm` + `scope_fit=fit` + `misleading_risk=low` + 项目级规则 + 对照全部 `helpful` 可直接晋级且不再调模型；对照出现 `misleading` 直接驳回；`neutral` 保持候选待复核；缺少本地证据或全局规则仍走服务端复核。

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

## 使用与效果反馈

- 遵循某条规则开始动作时可记 `applied`；做完后按结果记 `success` / `failed` / `not_applicable`。
- 发现规则误导你、与其它规则冲突、应该触发却没触发：分别记 `misleading` / `conflict` / `trigger_miss` 并附一句简短备注（不写对话原文和密钥）。
- 场景回测结果记 `scenario_pass` / `scenario_fail`。
- 工具：MCP `rule_feedback` 或 `harness rule feedback <ID> <event> --note "..."`。
- 定期用 `rule_audit` / `harness audit` 查看孤岛、效果异常、缺场景、重复与过时提醒；审计只给建议，不自动删除。
"""

ONTOLOGY_SKILL_TEMPLATE = """# 个人本体层架构（参考文档，不是 Skill）

> **适用范围**：只描述 TeamHarness 个人金库的本体层结构；不适用于业务仓库，也不需要单独安装为 Skill。需要时由金库 `AGENTS.md` / `vault-recording` 按需引用。

个人本体层回答“我是谁、我偏好什么、我正在关注什么”。这里定义结构、分类和维护约定，不保存具体个人事实；具体内容由本人或基于对话证据逐步补充，不要凭空编造。

## 两层载体

1. `MEMORY.md`：人工维护的常驻本体背景摘要，写身份与角色、长期技术栈与偏好、当前主线；每轮注入优先读取，服务端不自动改写。
2. `harness/memory/Mxxx.md`：可增删、可合并、可单独引用的结构化个人档案；一条一个文件，与规则共用分类、标签、别名和关联，在统一资产索引中按分类相邻展示。

## 五类个人档案

| category | 含义 | 示例方向 |
|---|---|---|
| `preference` | 偏好：稳定的做事方式、风格与取舍 | 回复语言、格式偏好、禁止写法 |
| `profile` | 个人信息：身份、角色、背景、长期项目 | 职业身份、技术栈、负责系统 |
| `context` | 近期关注：阶段性目标、临时重点（可过期） | 当前迭代目标、近期在看的模块 |
| `term` | 常用语：术语、缩写、口头禅、行话 | 团队对某流程或指标的说法 |
| `entity` | 描述对象：人物、项目、概念、组织 | 某项目、某系统、某合作方的描述 |

## frontmatter 约定

可省略的字段按正文或缺省值推断，推荐显式写出：

- 基础：`title`、`category`、`tags`、`aliases`、`related`（关联其他资产 ID）
- 演化：`status`（`confirmed / inferred / candidate / deprecated`）、`confidence`、`scope`
- 有效期：`valid_from`、`valid_to`
- 证据：`evidence`（来源 ID）、`evidence_notes`（证据摘要，换机后仍可追溯）、`supersedes`（替代的旧条目）
- 其他：`updated_at`、`source`

## 写入与演化

- 用户明确说明或从多轮对话中稳定推断出的信息才写档案；一次性上下文先写短期观察（`memory_remember` / `harness memory remember`，只进本机 `.harness-cache/memory.sqlite3` 侧车，不进 Git，默认 14 天过期）。
- 写入前先用 `memory_search` 查重；已有同义条目时补充证据或关联，不重复造条目。
- 优先用工具写入：MCP `asset_add`（`kind=memory`）或 CLI `harness asset add memory` / `harness memory add`；正文写成可独立理解的陈述，不写“用户刚才说”。
- 冲突或替代旧口径时用 `supersedes` 并在正文说明，不静默删除旧条目。
- 夜间整理会把短期观察整理为带置信度的推断档案，并在同类资产内部去重合并；图谱与侧车都是派生数据，可重建，不要手改。

## 读取与检索

- 开场用 `get_context`（MCP）或 `harness context`：本体背景 → 项目续接简报 → 统一资产索引。
- 每轮注入用 `harness inject`，按预算优先保留本体背景与个人档案；完整正文按索引路径读 vault 源文件。
- 按主题检索用 `memory_search`、`memory_profile`、`memory_entity`、`memory_timeline`；个人档案与规则在同一分类下相邻，可双向查找。
- 具体个人内容写入 `MEMORY.md` 或 `harness/memory/`，不要写进本架构文档。
"""

RECORDING_SKILL_TEMPLATE = """---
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
"""

ENTRY_GUIDE_TEMPLATE = """# 个人金库协作入口

> **适用范围**：本文件及本仓库所有 Skill/规则只适用于 TeamHarness 个人金库（`harness/`、`projects/`）。业务代码仓库的 Git 分支、PR、提交、CI 流程不适用金库的同步与请求分支规则；禁止把金库规则写进全局偏好或套到其他项目。

本文件是开发软件 / 编码 Agent 进入个人金库的第一入口。全局入口 Skill（`teamharness-entry`）会带实时金库路径，模型拿到路径后先读本文件，再按需安装和读取技能文档。

## 进入顺序

1. 读 `harness/README.md`：了解资产布局与同步约定。
2. 开工先查失败收件箱：CLI `harness error list` 或读上下文注入的“待处理失败”区块（客户端还会在 `.harness-cache/errors/` 持久化）；按每条 `next_actions` 修复，修完由软件/CLI `harness error resolve <编号> --resolution <说明>` 关闭；单点失败不应阻断其他工作。
3. 按需安装金库 Skill（见下），至少安装 `vault-recording` 与 `vault-curation`（`harness/skills/`）；`personal-ontology` 只是 `harness/references/personal-ontology.md` 参考文档，不需要安装。
4. 读 `harness/skills/vault-recording.md`：判断何时判错、记录、升维与收尾同步，以及写到哪个路径。
5. 做规则 / 经验提炼时读 `harness/skills/vault-curation.md`；涉及个人档案 / 本体时参考 `harness/references/personal-ontology.md`。
6. 读 `MEMORY.md` 获取常驻本体背景；如果为空说明用户尚未填写，不要编造个人事实。
7. 进入具体项目工作时，先看 `projects/<项目>/project.yaml` 与 `docs/{overview,progress,plan,decisions,todo}.md`，再读该项目 `rules/`、`gotchas/`、`scenarios/`；新项目用 `harness project init/join` 接入（见下）。

## 按需安装 Skill

- 目录式技能包在 `harness/skills/<name>/`：需要时把整个目录复制到当前开发软件自己的技能目录（如 `.agents/skills/<name>/`、`.trae/skills/<name>/`、`.claude/skills/<name>/`，以该软件约定为准），保留 `references/`、`scripts/`、`assets/` 的相对结构。
- 平铺技能在 `harness/skills/<name>.md`：复制为 `<技能目录>/<name>/SKILL.md`。
- 技能带 `version`（frontmatter，缺省 `0.0.0`）与 `revision`（内容哈希）。安装、检查、回传、同步等固定流程由软件/CLI 自动处理，模型只做语义判断（改哪里、为何改、场景是什么）；需要核对时先跑 `harness skill versions`（已登记目录与已知工具如豆包工作的技能目录一起查重），状态 `identical`/`vault_newer`/`vault_older`/`local_modified`/`conflict`/`unregistered` 决定是升级、回传、合并还是登记，同名多副本会标“重复副本”。
- 至少安装 `vault-recording`、`vault-curation`；其他技能按任务需要安装。升级用 `harness skill install <name> --target <技能目录>`：目标未改动且金库版本较新会自动更新并清理旧文件，目标已被本地修改会拒绝覆盖，默认拒绝降级（明确覆盖用 `--force`），避免旧副本覆盖新修改。
- 各开发软件目录里的技能副本可以在使用中直接修改或新增：**模型改完必须记录原因与触发场景并递增技能 `version`**（MCP `skill_record_change` / CLI `harness skill note`，或技能目录隐藏便签 `.harness-change.json`）。客户端同步前自动读取便签回传金库并生成变更记录，不需要用户手填；回传会校验工具副本的基准版本/哈希，若金库在期间又被更新则拒绝覆盖、归档工具副本并写入 `skill_version_mismatch` 失败；缺便签/冲突只写入失败收件箱的对应项，其他带便签技能照常回传，模型下次开工读失败摘要补写即可。也可以先改金库源文件，再重新安装或物化。

## 工具降级链（MCP → CLI → 直接读写文件）

1. 优先用 MCP 做需要语义判断的动作（`get_context` / `memory_search` / `asset_add` / `rule_submit` / `skill_record_change` / `change_record` 等）；技能安装/回传、项目初始化/接入、同步/状态、失败收件箱查询与关闭属于固定流程，由软件后台和 CLI 自动处理，不放在 MCP 工具面里。MCP 需要开发软件配置并启动 TH 的 MCP 入口（`harness mcp print` / `harness mcp setup` 生成配置）。
2. MCP 不可用时用 CLI：`harness context`、`harness inject --write`、`harness project ...`、`harness asset add`、`harness rule submit`、`harness sync`。
3. CLI 也不可用时，可直接读写本机金库 Markdown 源文件，但必须遵守路径、frontmatter、查重与证据约定，并在完成后提示用户同步。

## 记录与项目协作

- 所有记录先按 `vault-recording` 的触发表确定类型和落点；规则 / 踩坑 / 场景 / 个人档案优先用 `asset_add` / `rule_submit` 或 CLI 写入本机金库；工具 / 提示词按目录规范手工维护。技能可以在工具侧直接修改/新增，但模型必须在改完后递增 `version` 并用 `skill_record_change` / `harness skill note` / 隐藏便签记录原因与场景，先看 `harness skill versions` 避免覆盖其它工具的新版本，客户端回传自动读取并校验基准版本，不把填写原因的工作推给用户。
- **项目接入**：首次接入已有业务仓库运行 `harness project join <仓库路径> [--name <项目>]`（或 `harness project init <项目> --repo <仓库路径>`）：建立 `projects/<项目>/project.yaml`（绑定本地代码仓）与 `docs/`（overview/progress/plan/decisions/todo），并在业务仓库 `AGENTS.md` 的 `<!-- teamharness:start/end -->` 标记段写入金库入口。
- **项目规则 / 经验**：写进 `projects/<项目>/rules/`、`gotchas/`、`scenarios/`，不要直接写成全局规则；项目决策、计划、进度、待办写 `docs/`。
- **资源升维**：在项目内验证可跨项目复用的经验，用 `rule_submit` / `harness rule submit` 提交预升维候选，由服务端夜间验收；跨项目直接写入 `harness/rules/` 前必须人工评审。
- **个人本体**：稳定偏好 / 个人信息 / 常用语 / 描述对象写 `harness/memory/Mxxx.md`（全局）；跨设备常驻摘要由用户维护 `MEMORY.md`；不确定的临时信息用 `memory_remember` 写短期观察（只进本机侧车，不进 Git）。
- 写入前先查重、带证据摘要、用 `supersedes` 替代旧口径；不写密钥、聊天原文和一次性上下文。

## 同步规则

- 本机金库改动由桌面客户端或 `harness sync` 同步；客户端只推外部请求分支 `requests/<device_id>`（或配置的 Fork PR），不要直接向 `main` 推送或合并。同步前会自动回传带便签的技能修改。
- 同步/回传/图谱/夜间任务等单点失败写入本机 `.harness-cache/errors/` 失败收件箱，并注入下次模型上下文；失败不阻断其他流程，模型读到后按 `next_actions` 修复，由软件/CLI（`harness error resolve`）或自动回传成功后关闭对应失败。
- 服务端夜间审查请求后决定接受、修改后合并或驳回，并记录来源；协作时不要绕过请求分支直接改远端主分支。
- 以上同步规则仅针对金库仓库；业务代码仓库按该仓库自身的 Git/PR 约定执行。
- 无法调用 MCP / CLI 时可以直接读写本机 vault 的 Markdown 源文件，但仍遵守路径、frontmatter、查重和证据约定；写完后提示用户同步。

## 当前工具入口提示

- 规则 / 踩坑 / 场景 / 档案：MCP `asset_add` / `rule_submit` / `rule_feedback` 或 CLI `harness asset add`、`harness rule submit`、`harness rule feedback`。
- 项目：`harness project init <项目> [--repo <仓库>]`、`harness project join <仓库> [--name <项目>]`；技能：`harness skill list`、`harness skill install <name> --target <技能目录>`、`harness skill status --target <技能目录>`。
- 上下文与同步：`harness context` / `harness inject --write`、桌面客户端，或 `harness status` / `harness sync`。
"""


DEFAULT_GITATTRIBUTES = """# 全仓库统一 LF，防止 Windows 机器的 CRLF 把每一行都变成变更
* text=auto eol=lf

# JSON 快照（manifest 等）按二进制对待，减少无意义 diff
*.json binary
"""

DEFAULT_GITIGNORE = """# 显式密钥目录：永远不进仓库（替换原方案的 private/ 隔离规则）
secret/

# 两侧都改时的远端留档：本地审计材料，不该随仓库传播，否则越积越多
sync-conflicts/

# 夜间分析的产出与待确认队列：由服务端生成、客户端拉取，
# 提交回仓库会和服务端产物打架（服务端严格只读仓库）
distilled/

# 本机缓存与派生索引
.harness-cache/

# 本机专有覆盖（如服务端地址、个人路径）
*.local.yaml
"""

# 核心引导文件：缺失或为空时由 repair_core_files 从内置模板补回
CORE_GUIDE_FILES: tuple[tuple[str, str], ...] = (
    (ENTRY_GUIDE_RELPATH, ENTRY_GUIDE_TEMPLATE),
    (HARNESS_README_PATH, HARNESS_README),
    (RECORDING_SKILL_RELPATH, RECORDING_SKILL_TEMPLATE),
    (CURATION_SKILL_RELPATH, CURATION_SKILL_TEMPLATE),
    (ONTOLOGY_SKILL_RELPATH, ONTOLOGY_SKILL_TEMPLATE),
)


@dataclass
class LayoutResult:
    """骨架初始化结果。

    created_dirs / created_files 用于 CLI 报告；skipped_files 表示「文件已存在，
    按保护规则跳过」，这是正常情况（例如用户已经改过 MEMORY.md）。
    """

    root: Path
    created_dirs: list[str] = field(default_factory=list)
    created_files: list[str] = field(default_factory=list)
    skipped_files: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        """是否有实际改动（用于判断要不要提示用户提交）。"""
        return bool(self.created_dirs or self.created_files)


def vault_config_content(account: str) -> str:
    """生成 .teamharness/vault.yaml 内容。

    这里声明的口径是**约定**而不是生效开关：M2 的 sync 与 M3 的夜间批会读它，
    把口径写进仓库是为了让配置跟着资产一起走，换机时不用另配一份。
    """
    data: dict[str, Any] = {
        "vault_version": 2,
        "account": account,
        "layout": {
            "rules": "harness/rules/",
            "projects": "projects/",
            "gotchas": "projects/<project>/gotchas/",
            "scenarios": "projects/<project>/scenarios/",
        },
        "assets": {
            # ID 前缀决定语义与层级，注入时据此区分用法：
            # R 直接遵守，G 先判断复现条件是否命中
            "rule_prefix": "R",
            "gotcha_prefix": "G",
            "scenario_prefix": "S",
            "archive_prefix": "E",
        },
        "sync": {
            # 本机磁盘是写时权威；同步只在三个时刻发生，非常驻
            "auto_commit": True,
            # 两侧都改时保留本机版本，远端整份落到 sync-conflicts/<时间戳>/
            "conflict_policy": "local_wins",
            # 请求审查策略：manual=严格 PR（默认，不自动合并裸请求分支）；auto=基座阶段显式开启
            "review_policy": "manual",
            # 严格 PR 合并前要求的平台审批通过人数（Gitee assignees.accept / GitHub APPROVED）
            "required_approvals": 1,
        },
        "materialize": {
            # 默认不覆盖本机已有文件，保护用户手改
            "overwrite": False,
        },
    }
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def repair_core_files(root: Path | str) -> list[str]:
    """补回缺失或内容为空的核心引导文件，返回本次修复的相对路径。

    只处理内置模板文件，非空文件保持原样，避免覆盖用户或模型手工维护的内容。
    """
    base = Path(root)
    repaired: list[str] = []
    for rel, content in CORE_GUIDE_FILES:
        target = base / rel
        if target.is_file():
            try:
                if target.read_text(encoding="utf-8", errors="replace").strip():
                    continue
            except OSError as exc:
                raise OSError(f"无法读取核心引导文件：{target}") from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        repaired.append(rel)
    return repaired


def _write_if_missing(path: Path, content: str, *, result: LayoutResult) -> None:
    """存在则跳过，不存在则写入（骨架的唯一写文件入口）。"""
    rel = str(path).replace("\\", "/")
    if path.exists():
        result.skipped_files.append(rel)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    result.created_files.append(rel)


def ensure_layout(root: Path | str, *, account: str) -> LayoutResult:
    """初始化 vault 骨架（幂等）。

    Args:
        root: vault 仓库根目录（可以还不存在，或是一个刚 clone 下来的空仓库）。
        account: 仓库归属账号，写入 vault.yaml 作为声明。

    Returns:
        LayoutResult：本次实际创建了什么、跳过了什么。
    """
    if not account or not account.strip():
        raise ValueError("account 不能为空：vault 骨架需要记录归属账号")

    base = Path(root)
    result = LayoutResult(root=base)

    # 1. 目录：先建父再建子，重复创建不会报错，但仍按实际新增记账
    for rel in VAULT_DIRS:
        target = base / rel
        if target.is_dir():
            continue
        target.mkdir(parents=True, exist_ok=True)
        result.created_dirs.append(rel)

    # 2. 文件：全部走「存在即跳过」，保护用户正文
    _write_if_missing(base / IDENTITY_FILENAME, DEFAULT_IDENTITY, result=result)
    _write_if_missing(base / INDEX_FILENAME, DEFAULT_INDEX, result=result)
    _write_if_missing(base / HARNESS_README_PATH, HARNESS_README, result=result)
    _write_if_missing(base / CURATION_SKILL_RELPATH, CURATION_SKILL_TEMPLATE, result=result)
    _write_if_missing(base / ONTOLOGY_SKILL_RELPATH, ONTOLOGY_SKILL_TEMPLATE, result=result)
    _write_if_missing(base / RECORDING_SKILL_RELPATH, RECORDING_SKILL_TEMPLATE, result=result)
    _write_if_missing(base / ENTRY_GUIDE_RELPATH, ENTRY_GUIDE_TEMPLATE, result=result)
    _write_if_missing(base / GITATTRIBUTES_FILENAME, DEFAULT_GITATTRIBUTES, result=result)
    _write_if_missing(base / GITIGNORE_FILENAME, DEFAULT_GITIGNORE, result=result)
    _write_if_missing(
        base / CONFIG_DIR / VAULT_CONFIG_FILENAME,
        vault_config_content(account),
        result=result,
    )
    _write_if_missing(
        base / PIPELINE_CONFIG_RELPATH,
        DEFAULT_PIPELINE_CONFIG,
        result=result,
    )
    for name in BUILTIN_PROMPTS:
        _write_if_missing(
            base / PROMPTS_DIR_RELPATH / f"{name}.md",
            prompt_file_content(name),
            result=result,
        )

    result.created_files.extend(repair_core_files(base))
    return result


def ensure_project(root: Path | str, project: str) -> list[str]:
    """为某个项目补建子目录，返回本次新建的相对路径。

    项目目录不预建：`projects/` 下有什么，就代表真正在做的项目有哪些，
    预建一堆空壳只会让 `INDEX.md` 的登记失去意义。
    """
    base = Path(root)
    created: list[str] = []
    for sub in PROJECT_SUBDIRS:
        rel = f"projects/{project}/{sub}"
        target = base / "projects" / project / sub
        if target.is_dir():
            continue
        target.mkdir(parents=True, exist_ok=True)
        created.append(rel)
    return created


def vault_summary(root: Path | str) -> dict[str, Any]:
    """统计 vault 现状，供 `status` 与 bootstrap 报告使用。

    统计失败一律降级为 0，不让「目录不存在」这种正常状态抛出异常。
    """
    base = Path(root)

    def _count_md(directory: Path, pattern: str = "*.md") -> int:
        if not directory.is_dir():
            return 0
        return sum(1 for p in directory.glob(pattern) if p.is_file())

    sections: dict[str, int] = {}
    for section in HARNESS_SECTIONS:
        sections[section] = _count_md(base / "harness" / section)

    projects_dir = base / "projects"
    projects = (
        sorted(p.name for p in projects_dir.iterdir() if p.is_dir())
        if projects_dir.is_dir()
        else []
    )

    # 三层资产分开统计：混在一起看不出「规则沉淀到哪一层了」
    rule_total = sections.get("rules", 0)
    gotcha_total = 0
    scenario_total = 0
    for name in projects:
        project_dir = projects_dir / name
        gotcha_total += _count_md(project_dir / "gotchas")
        scenario_total += _count_md(project_dir / "scenarios")
        rule_total += _count_md(project_dir / "rules")

    return {
        "has_git": (base / ".git").exists(),
        "harness": sections,
        "harness_total": sum(sections.values()),
        "projects": projects,
        "rules_total": rule_total,
        "gotchas_total": gotcha_total,
        "scenario_total": scenario_total,
        "has_identity": (base / IDENTITY_FILENAME).is_file(),
    }


__all__ = [
    "CONFIG_DIR",
    "CORE_GUIDE_FILES",
    "DEFAULT_GITATTRIBUTES",
    "DEFAULT_GITIGNORE",
    "DEFAULT_IDENTITY",
    "DEFAULT_INDEX",
    "ENTRY_GUIDE_RELPATH",
    "ENTRY_GUIDE_TEMPLATE",
    "GITATTRIBUTES_FILENAME",
    "GITIGNORE_FILENAME",
    "HARNESS_README",
    "HARNESS_SECTIONS",
    "IDENTITY_FILENAME",
    "INDEX_FILENAME",
    "LayoutResult",
    "PIPELINE_CONFIG_FILENAME",
    "PIPELINE_CONFIG_RELPATH",
    "PROJECT_SUBDIRS",
    "DEFAULT_PIPELINE_CONFIG",
    "VAULT_CONFIG_FILENAME",
    "VAULT_DIRS",
    "ensure_layout",
    "ensure_project",
    "repair_core_files",
    "vault_config_content",
    "vault_summary",
]

