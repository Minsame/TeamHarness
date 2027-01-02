---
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
