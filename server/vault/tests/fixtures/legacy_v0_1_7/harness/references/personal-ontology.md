# 个人本体层架构（参考文档，不是 Skill）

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
