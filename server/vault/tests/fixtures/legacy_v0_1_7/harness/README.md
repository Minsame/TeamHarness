# harness/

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
