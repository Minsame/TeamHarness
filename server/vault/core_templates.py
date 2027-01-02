"""金库核心引导文档的内置模板、路径常量与旧模板迁移指纹。

职责：集中定义新金库骨架写入的引导文档与目录式技能文件清单，并记录
v0.1.7 及以前平铺核心文件的规范化 SHA256，供 layout.repair_core_files
精确识别旧模板后升级，避免覆盖用户手工修改。
不负责：文件读写、迁移流程与技能安装（由 layout.py / skills.py 处理）。
"""

from __future__ import annotations

from server.vault.builtin_skills import CURATION_SKILL_FILES, RECORDING_SKILL_FILES

IDENTITY_FILENAME = "MEMORY.md"
INDEX_FILENAME = "INDEX.md"
GITATTRIBUTES_FILENAME = ".gitattributes"
GITIGNORE_FILENAME = ".gitignore"

# harness 目录的说明文件（空目录 git 不跟踪，用 README 保住结构语义）
HARNESS_README_PATH = "harness/README.md"

# 技能目录总说明（不是 Skill，list_skills/harness_files 会显式排除）
SKILLS_README_PATH = "harness/skills/README.md"

# 开发软件接入入口文档：被用户告知金库路径后先读本文件
ENTRY_GUIDE_RELPATH = "AGENTS.md"

# 金库升维 Skill：目录式渐进披露（SKILL.md + references/）
CURATION_SKILL_RELPATH = "harness/skills/vault-curation/SKILL.md"

# 日常记录总入口 Skill：目录式渐进披露（SKILL.md + references/）
RECORDING_SKILL_RELPATH = "harness/skills/vault-recording/SKILL.md"

# 个人本体层架构参考文档（不是 Skill）：说明 MEMORY.md 与 harness/memory 的结构与维护
ONTOLOGY_SKILL_RELPATH = "harness/references/personal-ontology.md"

# v0.1.7 及以前核心引导文件的规范化（LF）SHA256：只有完全一致才自动升级/迁移
LEGACY_CORE_SHA256: dict[str, str] = {
    "AGENTS.md": "67e7a50e90120d12ad9858e1f82c4d513cdeeb1227bbe16c5dced721508701cc",
    "harness/README.md": "1d04c263492eb8b24d7c43d6fa20c936b3891e5e4fbe86b05609e752791a9252",
    "harness/references/personal-ontology.md": "b01798930a814cf147f70b7d423e6f921ad3365543354795348779b1a1b9c859",
    "harness/skills/vault-recording.md": "2735d64691530bf8e784338401da8ff5b125f9b030a40d22e3fe3f6067340739",
    "harness/skills/vault-curation.md": "bd3b665718d36d11bf101e165a04b5d9fb841a152314a38c028b8603a2da75be",
}

LEGACY_FLAT_SKILLS: tuple[tuple[str, str], ...] = (
    ("vault-recording", "harness/skills/vault-recording.md"),
    ("vault-curation", "harness/skills/vault-curation.md"),
)

HARNESS_README = """# harness/

本目录存放跨项目复用的 harness 资产，五个分区与资产类型一一对应：

| 分区 | 内容 |
|---|---|
| `rules/` | 抽象规则 `R0xx`：跨项目通用，直接遵守（会被物化到各 coding 软件的记忆目录） |
| `memory/` | 个人档案 `M0xx`（与规则同级）：偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象，和规则共用分类、标签、别名与关联 |
| `skills/` | 可复用操作流程；内置 `vault-recording/`、`vault-curation/` 目录式 Skill（`SKILL.md` + `references/`），说明见 `harness/skills/README.md` |
| `tools/` | 可调用脚本与其说明书 |
| `prompts/` | 提炼后的泛化提示词 |
| `references/` | 架构参考文档（如 `personal-ontology.md`），不是 Skill |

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
- 日常记录默认只写本机，模型不得自行执行 `git push` / `harness sync` / `harness service run`；
  只有用户当轮明确要求同步时才走 `harness sync`，且只推请求分支，不直接推 `main`。
"""

SKILLS_README_TEMPLATE = """# harness/skills/

本文件是技能目录说明，不是 Skill；`harness skill list` 与物化流程会忽略它。

开工先读金库根目录 `AGENTS.md`（硬边界、进入顺序、工具降级链都以它为准）。

## 内置金库 Skill（目录式渐进披露）

| Skill | 版本 | 入口 | 参考文档（按需读取） |
|---|---|---|---|
| `vault-recording` | 2 | `harness/skills/vault-recording/SKILL.md` | `references/recording-types.md`、`references/record-checks.md`、`references/maintenance.md` |
| `vault-curation` | 2 | `harness/skills/vault-curation/SKILL.md` | `references/submit-flow.md`、`references/self-check.md`、`references/behavior-test.md` |

- 先读 `SKILL.md` 的硬边界、触发条件、主线流程与禁止项；需要分类表、参数、检查清单或行为对照时再读对应 `references/`。
- 安装/升级：`harness skill list`、`harness skill versions`、`harness skill install <name> --target <技能目录>`；这些固定流程由软件/CLI 处理，模型只做语义判断。
- 在工具侧修改/新增技能后必须递增 `version`，并用 MCP `skill_record_change`、CLI `harness skill note` 或技能目录隐藏便签 `.harness-change.json` 记录原因与场景，不要让用户手填。

## MCP 接入

- 查看配置：`harness mcp print`；写入或合并本机编码软件配置：`harness mcp setup --software <trae|claude_code|cursor|windsurf>`；检查状态：`harness mcp status`。
- MCP 需要用户在对应开发软件中启用/重启后生效。工具列表里没有 MCP 工具时不要假装调用：按 “MCP → CLI `harness ...` → 直接读写本机 Markdown” 降级，并在回复中说明当前使用的层级。
- MCP 只承载需要语义判断的动作（`get_context`、`memory_*`、`asset_add`、`rule_submit`、`rule_feedback`、`skill_record_change`、`change_record`）；技能安装/回传、项目接入、同步/状态、失败收件箱等固定流程用 CLI 或软件后台完成。

## 同步边界（必须遵守）

- **默认只写本机。** 模型不得自行执行 `git push`、`harness sync`、`harness service run` 或其它远端写入命令；写完告诉用户“已写本机，需要时请同步”。
- 只有用户在当轮明确要求同步时才执行 `harness sync`，且只允许进入请求分支 `requests/<device_id>`（或配置的 Fork 分支）；绝不直接推/合并 `main`。
- 本规则仅适用于个人金库，不套用到业务代码仓库。
"""

CURATION_SKILL_TEMPLATE = dict(CURATION_SKILL_FILES)["SKILL.md"]
RECORDING_SKILL_TEMPLATE = dict(RECORDING_SKILL_FILES)["SKILL.md"]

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
- 写入后默认只在本机；模型不得自行同步/推送远端，只有用户当轮明确要求时才走 `harness sync` 的请求分支。

## 读取与检索

- 开场用 `get_context`（MCP）或 `harness context`：本体背景 → 项目续接简报 → 统一资产索引。
- 每轮注入用 `harness inject`，按预算优先保留本体背景与个人档案；完整正文按索引路径读 vault 源文件。
- 按主题检索用 `memory_search`、`memory_profile`、`memory_entity`、`memory_timeline`；个人档案与规则在同一分类下相邻，可双向查找。
- 具体个人内容写入 `MEMORY.md` 或 `harness/memory/`，不要写进本架构文档。
"""

ENTRY_GUIDE_TEMPLATE = """# 个人金库协作入口

> **适用范围**：本文件及本仓库所有 Skill/规则只适用于 TeamHarness 个人金库（`harness/`、`projects/`）。业务代码仓库的 Git 分支、PR、提交、CI 流程不适用金库的同步与请求分支规则；禁止把金库规则写进全局偏好或套到其他项目。

本文件是开发软件 / 编码 Agent 进入个人金库的第一入口。全局入口 Skill（`teamharness-entry`）会带实时金库路径，模型拿到路径后先读本文件，再按需安装和读取技能文档。

## 硬边界（优先于本文件其余内容）

1. **默认只读写本机金库，不自行同步或推送远端。** 模型禁止自行执行 `git push`、`harness sync`、`harness service run` 或其它会触发远端写入/后台任务的命令。只有用户在当轮明确要求同步时才允许执行 `harness sync`，且只允许进入请求分支 `requests/<device_id>`（或配置的 Fork 分支），绝不直接推/合并 `main`。写完本机后提示用户“需要时请同步”。
2. **工具按 “MCP → CLI `harness ...` → 直接读写本机 Markdown” 降级。** MCP 不可用时不要停住或假装调用：先按 `harness mcp print` 检查配置，必要时提示用户用 `harness mcp setup --software <trae|claude_code|cursor|windsurf>` 配置并重启开发软件；CLI 也不可用时直接读写本机 Markdown，并说明未调用工具、需要用户按需同步。
3. 只在个人金库内应用本文件；业务代码仓库按该仓库自身的 Git/PR/CI 约定执行。

## 进入顺序

1. 读 `harness/README.md`：了解资产布局与同步约定。
2. 开工先查失败收件箱：CLI `harness error list` 或读上下文注入的“待处理失败”区块（客户端还会在 `.harness-cache/errors/` 持久化）；按每条 `next_actions` 修复，修完由软件/CLI `harness error resolve <编号> --resolution <说明>` 关闭；单点失败不应阻断其他工作。
3. 读 `harness/skills/README.md`：了解内置技能、MCP 接入方式与默认不推送边界；按需安装 `vault-recording` 与 `vault-curation`。
4. 读 `harness/skills/vault-recording/SKILL.md`：判断何时判错、记录、升维与收尾；分类表/检查/维护按需读同目录 `references/`。
5. 做规则 / 经验提炼时读 `harness/skills/vault-curation/SKILL.md`（参数、自检、行为对照按需读 `references/`）；涉及个人档案 / 本体时参考 `harness/references/personal-ontology.md`。
6. 读 `MEMORY.md` 获取常驻本体背景；如果为空说明用户尚未填写，不要编造个人事实。
7. 进入具体项目工作时，先看 `projects/<项目>/project.yaml` 与 `docs/{overview,progress,plan,decisions,todo}.md`，再读该项目 `rules/`、`gotchas/`、`scenarios/`；新项目用 `harness project init/join` 接入（见下）。

## 按需安装 Skill

- 目录式技能包在 `harness/skills/<name>/`：需要时把整个目录复制到当前开发软件自己的技能目录（如 `.agents/skills/<name>/`、`.trae/skills/<name>/`、`.claude/skills/<name>/`，以该软件约定为准），保留 `references/`、`scripts/`、`assets/` 的相对结构。
- 历史平铺技能在 `harness/skills/<name>.md`：复制为 `<技能目录>/<name>/SKILL.md`；新金库统一使用目录式技能。
- 技能带 `version`（frontmatter，缺省 `0.0.0`）与 `revision`（内容哈希）。安装、检查、回传、同步等固定流程由软件/CLI 自动处理，模型只做语义判断（改哪里、为何改、场景是什么）；需要核对时先跑 `harness skill versions`（已登记目录与已知工具如豆包工作的技能目录一起查重），状态 `identical`/`vault_newer`/`vault_older`/`local_modified`/`conflict`/`unregistered` 决定是升级、回传、合并还是登记，同名多副本会标“重复副本”。
- 至少安装 `vault-recording`、`vault-curation`；其他技能按任务需要安装。升级用 `harness skill install <name> --target <技能目录>`：目标未改动且金库版本较新会自动更新并清理旧文件，目标已被本地修改会拒绝覆盖，默认拒绝降级（明确覆盖用 `--force`），避免旧副本覆盖新修改。
- 各开发软件目录里的技能副本可以在使用中直接修改或新增：**模型改完必须记录原因与触发场景并递增技能 `version`**（MCP `skill_record_change` / CLI `harness skill note`，或技能目录隐藏便签 `.harness-change.json`）。客户端同步前自动读取便签回传金库并生成变更记录，不需要用户手填；回传会校验工具副本的基准版本/哈希，若金库在期间又被更新则拒绝覆盖、归档工具副本并写入 `skill_version_mismatch` 失败；缺便签/冲突只写入失败收件箱的对应项，其他带便签技能照常回传，模型下次开工读失败摘要补写即可。也可以先改金库源文件，再重新安装或物化。

## 工具降级链（MCP → CLI → 直接读写文件）

1. 优先用 MCP 做需要语义判断的动作（`get_context` / `memory_search` / `asset_add` / `rule_submit` / `rule_feedback` / `skill_record_change` / `change_record` 等）；技能安装/回传、项目初始化/接入、同步/状态、失败收件箱查询与关闭属于固定流程，由软件后台和 CLI 自动处理，不放在 MCP 工具面里。MCP 需要开发软件配置并启动 TH 的 MCP 入口：先 `harness mcp print` 查看配置，或用 `harness mcp setup --software <trae|claude_code|cursor|windsurf>` 合并写入本机配置，再用 `harness mcp status` 检查是否就绪；未配置时不要假装调用 MCP。
2. MCP 不可用时用 CLI：`harness context`、`harness inject --write`、`harness project ...`、`harness asset add`、`harness rule submit`、`harness status`。
3. CLI 也不可用时，可直接读写本机金库 Markdown 源文件，但必须遵守路径、frontmatter、查重与证据约定，并在完成后提示用户“已写本机，需要时请同步”。

## 记录与项目协作

- 所有记录先按 `vault-recording` 的触发表确定类型和落点；规则 / 踩坑 / 场景 / 个人档案优先用 `asset_add` / `rule_submit` 或 CLI 写入本机金库；工具 / 提示词按目录规范手工维护。技能可以在工具侧直接修改/新增，但模型必须在改完后递增 `version` 并用 `skill_record_change` / `harness skill note` / 隐藏便签记录原因与场景，先看 `harness skill versions` 避免覆盖其它工具的新版本，客户端回传自动读取并校验基准版本，不把填写原因的工作推给用户。
- **项目接入**：首次接入已有业务仓库运行 `harness project join <仓库路径> [--name <项目>]`（或 `harness project init <项目> --repo <仓库路径>`）：建立 `projects/<项目>/project.yaml`（绑定本地代码仓）与 `docs/`（overview/progress/plan/decisions/todo），并在业务仓库 `AGENTS.md` 的 `<!-- teamharness:start/end -->` 标记段写入金库入口。
- **项目规则 / 经验**：写进 `projects/<项目>/rules/`、`gotchas/`、`scenarios/`，不要直接写成全局规则；项目决策、计划、进度、待办写 `docs/`。
- **资源升维**：在项目内验证可跨项目复用的经验，用 `rule_submit` / `harness rule submit` 提交预升维候选，由服务端夜间验收；跨项目直接写入 `harness/rules/` 前必须人工评审。
- **个人本体**：稳定偏好 / 个人信息 / 常用语 / 描述对象写 `harness/memory/Mxxx.md`（全局）；跨设备常驻摘要由用户维护 `MEMORY.md`；不确定的临时信息用 `memory_remember` 写短期观察（只进本机侧车，不进 Git）。
- 写入前先查重、带证据摘要、用 `supersedes` 替代旧口径；不写密钥、聊天原文和一次性上下文。

## 同步规则

- **模型默认不触发同步/推送。** 只有用户在当轮明确要求同步时，才由 `harness sync` 或桌面客户端执行；客户端只推外部请求分支 `requests/<device_id>`（或配置的 Fork PR），不要直接向 `main` 推送或合并。同步前会自动回传带便签的技能修改。
- 同步/回传/图谱/夜间任务等单点失败写入本机 `.harness-cache/errors/` 失败收件箱，并注入下次模型上下文；失败不阻断其他流程，模型读到后按 `next_actions` 修复，由软件/CLI（`harness error resolve`）或自动回传成功后关闭对应失败。
- 服务端夜间审查请求后决定接受、修改后合并或驳回，并记录来源；协作时不要绕过请求分支直接改远端主分支。
- 以上同步规则仅针对金库仓库；业务代码仓库按该仓库自身的 Git/PR 约定执行。
- 无法调用 MCP / CLI 时可以直接读写本机 vault 的 Markdown 源文件，但仍遵守路径、frontmatter、查重和证据约定；写完后提示用户同步。

## 当前工具入口提示

- 规则 / 踩坑 / 场景 / 档案：MCP `asset_add` / `rule_submit` / `rule_feedback` 或 CLI `harness asset add`、`harness rule submit`、`harness rule feedback`。
- 项目：`harness project init <项目> [--repo <仓库>]`、`harness project join <仓库> [--name <项目>]`；技能：`harness skill list`、`harness skill install <name> --target <技能目录>`、`harness skill status --target <技能目录>`。
- MCP：`harness mcp print` / `harness mcp setup --software <trae|claude_code|cursor|windsurf>` / `harness mcp status`。
- 上下文与状态：`harness context` / `harness inject --write`、桌面客户端，或 `harness status`；只有用户明确要求同步时才使用 `harness sync`。
"""

CORE_GUIDE_FILES: tuple[tuple[str, str], ...] = (
    (ENTRY_GUIDE_RELPATH, ENTRY_GUIDE_TEMPLATE),
    (HARNESS_README_PATH, HARNESS_README),
    (SKILLS_README_PATH, SKILLS_README_TEMPLATE),
    *((f"harness/skills/vault-recording/{rel}", content) for rel, content in RECORDING_SKILL_FILES),
    *((f"harness/skills/vault-curation/{rel}", content) for rel, content in CURATION_SKILL_FILES),
    (ONTOLOGY_SKILL_RELPATH, ONTOLOGY_SKILL_TEMPLATE),
)
