# 个人金库协作入口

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
