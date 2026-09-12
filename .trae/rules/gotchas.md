# TeamHarness 工程踩坑规则（断言版）

> 本文件由 TRAE 自动加载，只保留「触发条件 + 核心禁令」断言，低上下文占用。
> **下钻协议**：每条规则带 Rxxx ID，完整版（判定规则/反例/正例/适用范围/追溯链）
> 存于 `.trae/meta/rules-full/<ID>.md`，下钻只读该单文件（约 1KB），勿全量读入。
> 技术栈通用规则（Python/pytest/FastAPI/DB）：全局 `~/.trae-cn/rules/` 按需读取
> （2026-08-31 全面分层 + 2026-09-09 按条拆分，详见 rules-full.md 索引）

## API 设计

- **R036｜测试注入路径与生产注入路径一致性**：Service 注入禁止「测试 `build_router(svc)` 旁路 + 生产 `configure_xxx()` 空转」双轨制——测试与生产必须走同一条注入路径，生产 wrapper 不得只记日志不调用 configure

## 后端资产访问控制

- **R041｜资产归属验证（owner 与 API Key 一致性）**：按 owner 过滤的查询端点必须从认证上下文（API Key → member）推导 owner，禁止信任客户端传参（不一致 403）
- **R042｜ACL 入参格式校验（grantee_id 格式验证）**：grantee_id / member_id 入参必须先校验类型 / 长度（≤64）/ 格式，失败返回 4xx，不进 ORM 查询层
- **R043｜资产可见性与关系管理（ACL + 图结构）**：restricted 资产必须 owner + ACL 授权列表双校验；资产关系必须用 `asset_links` 图结构，禁止 JSON 字段存关系列表

## 前端安全与健壮性

- **R044｜HTTP 请求层安全（401 拦截 + 超时控制）**：`request()` 封装必须含 401 拦截（清凭证跳登录）+ AbortController 超时（默认 15 秒）
- **R045｜表单提交重入控制（handleUpdateScope 重入守卫）**：触发异步操作的交互函数必须重入守卫——入口置位 + finally 复位（或按钮 disabled 绑定 processing 状态）
- **R046｜Vue 生命周期异步声明（onMounted + await）**：生命周期钩子 callback 内用 `await` 必须声明 `async`，否则 await 后代码静默不执行
- **R047｜登录态异步校验与浏览器导航集成**：`checkLogin` 必须异步验证 API Key 有效性（不能只查本地 token）；须监听 `popstate` 支持浏览器前进/后退导航

## 工程流程治理

- **R048｜资产同步与代码审查门禁**：rule / tool 资产入库前必须经 Gitea PR review and approval，`share_asset` 只是传输层，不替代 PR 流程
- **R049｜Gitea 分支保护**：main 分支禁直推、必须 PR + ≥1 approval 合并、禁 force push

## 测试策略

- **R050｜日常迭代用 pytest-testmon 增量测试**：本地日常测试跑 `pytest --testmon`（自动只跑受改动影响的测试，跳过未改动代码的测试）；无改动显示 `no tests ran` 属正常；合并/发布前必须不带 testmon 全量跑一次；CI 禁用 testmon（无 baseline + coverage 开销）；`.testmondata*` 已在 .gitignore
