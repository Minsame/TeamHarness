# 技术栈规则归档（2026-08-31 分层时删除的项目级副本快照）

> 本文件是 2026-08-31「全面分层」时从 `.trae/rules/` 删除的 4 个技术栈规则文件的原样归档，
> 仅作历史回滚源，**不用于下钻读取**——技术栈规则的当前有效版本在全局 `~/.trae-cn/rules/`
> （fastapi-rules.md / db-rules.md / pytest-rules.md / python-rules.md）。
> 注意：全局文件已持续演进（如 pytest-rules.md 已追加 testmon 规则），
> 本归档是删除时点的快照，与全局当前版本存在差异。
>
> 回滚方式：若需恢复项目级自动加载，从本文件各段落复制回 `.trae/rules/` 即可。

---

<!-- 原文件：.trae/rules/fastapi-rules.md（2026-08-31 归档） -->

# fastapi-rules.md

> 本文件存放 FastAPI 框架相关的工程踩坑规则
> 来源：多项目经验提炼，跨项目复用。
> 追溯链格式：`[来源类型: 新提炼|导入 | 来源: ...]`

## API 设计

### 参数命名语义
参数命名与类型注解须与实际语义一致（如 `transport: httpx.BaseTransport` 不可当作 `client: httpx.BaseClient` 使用），否则 IDE 与静态检查无法发现隐性 bug。
`[来源类型: 新提炼 | 来源: Agent 1 / SubTask 1.1 / 第一波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### 响应体状态标志聚合
响应体状态标志（如 `degraded`）应汇总所有来源信号（consistency 解析阶段 + 执行阶段），不得在单一返回点硬编码 `False` 覆盖已计算的降级信号。
`[来源类型: 新提炼 | 来源: Agent 4 / SubTask 4.4 / 第二波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### 服务类 ↔ HTTP 路由注册一致性（契约三件套）
实现对外契约 API（spec/overview 声明的 HTTP 端点）时，"服务类 + HTTP 路由注册 + 契约验证用例"必须三件套同步交付，缺一会导致契约验证阶段才发现断层。仅实现服务类不注册路由时，服务类域内测试 PASS（直接调用服务类），但 HTTP 契约测试 FAIL（路由 404）——这种断层在单 Agent 域内测试中不可见，跨 Agent 契约验证才暴露。
- **判定规则**：每实现一个 spec/overview 声明的 HTTP 端点，必须：① 服务类 + 域内测试；② router 注册端点 + 端点测试（happy path + 服务未注入降级，如 503）；③ 契约验证（`router.routes` 含 `path` + `methods`，用 `TestClient` 验证非 404）
- **降级一致性**：服务实例通过模块级全局变量 + `configure_xxx()` 注入时，未注入端点应返回 503（与已注入端点的 200 区分），不阻断同 router 的其他路由
- 反例：`PRReviewDedupService` / `DashboardService` 服务类已实现，但 `governance_router` 只注册了 `/v1/metrics*`，缺 `/v1/review/dedup` 和 `/v1/governance/dashboard` → Agent 10 契约验证 FAIL（xfail 标记上报）
- 正例：服务类实现后立即在 `governance_router` 注册端点，并用 `TestClient.post("/v1/review/dedup")` 验证非 404；服务未注入时返回 503（不阻断 `/v1/metrics*` 路由）
- 适用范围：所有 FastAPI（或类似框架）多 Agent 协作场景，尤其是"服务类实现"与"路由注册"可能由不同 Agent / 不同阶段负责时
`[来源类型: 新提炼 | 来源: Agent 9 / SubTask 9.1+9.3 + Agent 10 / SubTask 10.2+10.6 / 第三波+第四波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### 配置文件路由表 ↔ 代码 router 一致性校验
反向代理配置（nginx.conf）的路由表与 FastAPI 代码实际注册的 router 路径若不一致，单进程测试无法发现——契约测试用 `router.routes` 静态检查代码内路由，不经过 nginx 转发；nginx.conf 是纯文本配置，无自动化校验。表现为 nginx 转发到不存在端点的 service（404/502），或代码已注册的端点无 nginx 路由（外部不可达）。
- **判定规则**：每次 nginx.conf 变更或新增 HTTP 端点时，必须有测试解析 nginx.conf 的 `location` 块 → 路由表，与各 role 的 `router.routes` 实际路径比对，断言每条 nginx 路由都能在对应 service 找到匹配的 router
- **反例**：nginx.conf 配置 `/v1/distill/` → distill-service，但 distill_team 模块无任何 router（grep 无 `APIRouter`），`/v1/distill/team/*` 端点 404；nginx.conf 配置 `/v1/metrics` → distill-service，但该端点实际由 asset-service 的 governance_router 提供（且 nginx.conf 兜底注释自承"含 /v1/metrics*"走 asset-service，但精确匹配 `location = /v1/metrics` 优先级更高导致转发错误）
- **正例**：测试解析 nginx.conf 提取 `location /v1/distill/ { proxy_pass http://distill-service; }`，验证 distill role 的 `router.routes` 含至少一个 `/v1/distill/*` 路径；不匹配则 FAIL
- 适用范围：所有"反向代理 + 多 service"架构（nginx/traefik/envoy + FastAPI/Flask），尤其是路由表与服务端 router 分离维护时
`[来源类型: 新提炼 | 来源: 依赖分析 / nginx.conf + distill_team 模块 / 2026-08-10 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`


---

<!-- 原文件：.trae/rules/db-rules.md（2026-08-31 归档） -->

# db-rules.md

> 本文件存放 数据库操作（SQLAlchemy / ORM / schema）相关的工程踩坑规则
> 来源：多项目经验提炼，跨项目复用。
> 追溯链格式：`[来源类型: 新提炼|导入 | 来源: ...]`

## 数据库

### SQLAlchemy 隐性陷阱
- **ORM `default=` 是 Python 端默认值**，仅 ORM insert 时触发；原始 SQL `text()` INSERT 不触发，须用 `server_default` 或显式包含 NOT NULL 列值。SQLite 下 `BigInteger, primary_key=True, autoincrement=True` 不自增，须用 `BigInteger().with_variant(Integer, "sqlite")`。
- **schema 变更须同步测试断言**：唯一约束改名/加字段后，`test_schema.py` 中的约束名断言须同步更新，否则跨域 schema 测试断裂。
`[来源类型: 新提炼 | 来源: Agent 2 / SubTask 2.11 + Agent 5 / SubTask 5.8 / 第一波+第二波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`


### 测试 DB 后端必须覆盖生产 DB 驱动与特性
测试用 SQLite 内存库绕过生产 DB 驱动（如 psycopg / asyncpg）和特性（pgvector / server_default / JSONB），导致依赖声明缺失或 PG 特有 SQL 在生产才暴露。单元测试用 SQLite 作快速反馈合理，但合并前必须有 PG 后端测试覆盖驱动加载、扩展、PG 特有语法。
- **判定规则**：CI 测试矩阵至少包含 SQLite（快速反馈）+ 生产 DB（PG/MySQL）。依赖声明变更时验证 `pip install -e .` 或 `pip install --dry-run` 成功（非仅 `-r requirements.txt`）。schema 变更须在 PG 后端验证 `server_default` / 扩展（pgvector） / 索引类型。生产默认启用的依赖不可声明为 optional（`pip install -e .` 默认不装）
- **反例**：pyproject.toml 缺 `psycopg` 声明，但 docker-compose 用 `postgresql+psycopg://` → `pip install -e .` 装不上 psycopg，生产运行时 `ModuleNotFoundError`；所有测试用 SQLite 内存库不加载 psycopg，永远不触发。延伸：pgvector 声明为 `[project.optional-dependencies].pgvector`，但 docker-compose 默认 `TEAMHARNESS_VECTOR_STORE: pgvector` → 生产默认需要的依赖被声明为可选
- **正例**：CI 用 testcontainers 起真实 PG 容器跑集成测试，验证 psycopg 驱动加载 + pgvector 扩展可用 + `server_default` 生效；pyproject.toml 为依赖单一来源，生产默认启用的依赖放入 `[project].dependencies` 而非 optional
- 适用范围：所有"SQLite 测试 + PG 生产"架构，以及依赖声明与测试 DB 解耦的场景
`[来源类型: 新提炼 | 来源: 依赖分析 / pyproject.toml + binding/tests/conftest.py / 2026-08-10]`


---

<!-- 原文件：.trae/rules/pytest-rules.md（2026-08-31 归档） -->

# pytest-rules.md

> 本文件存放 pytest 测试框架相关的工程踩坑规则
> 来源：多项目经验提炼，跨项目复用。
> 追溯链格式：`[来源类型: 新提炼|导入 | 来源: ...]`

## 测试

### 测试全局状态隔离
测试中使用的全局/上下文状态（`contextvars.ContextVar`、FastAPI 模块级服务变量等）必须在 `conftest.py` 用 `autouse` fixture 或 `yield` teardown 清理，避免跨用例状态污染。
- contextvars：每个测试前后清理 contextvar 值
- FastAPI 模块级变量：`configure_xxx_api()` 注入的全局变量须在 fixture 末尾 reset 回 None
`[来源类型: 新提炼 | 来源: Agent 4 / SubTask 4.10 + Agent 5 / SubTask 5.11 / 第一波+第二波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### 测试构造物语义
测试构造物须保持语义准确：
- **fixture 须单一语义**：不可同时含合规与违规元素；违规元素应拆为独立 fixture（如"干净仓库"与"含孤儿资产仓库"分开）
- **mock 须模拟真实语义**：mock 文件系统类 API（如 `ls_tree`）应返回直接子条目而非全量扁平列表，否则递归遍历会失败；mock HTTP 响应对象须实现真实类全部被调用的方法（如 `_FakeResponse` 须实现 `.json()`，不能只 stub `.text`）
- **fixture 正交标记统计**：测试集 fixture 若有多个正交标记（如 `is_convention=True` + `expected_cold_start=True`），统计任一标记数量时必须包含交叉场景，不能只数"纯"场景
`[来源类型: 新提炼 | 来源: Agent 1 / SubTask 1.10 + Agent 4 / SubTask 4.11 + Agent 7 / SubTask 7.x + Agent 8 / SubTask 8.10 / 第一波+第二波+第三波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### Windows mtime 测试不可靠
Windows 文件系统 mtime 精度有限（通常 2 秒粒度），测试中通过 `time.sleep()` + 比较文件 mtime 判定"文件已修改"不可靠——同一秒内修改的文件 mtime 可能相同。须用 `os.utime(path, (atime, mtime))` 显式设置确定性时间戳，确保断言稳定可复现。
- 反例：`time.sleep(1); assert file.mtime > old_mtime` → Windows 上可能相等 → 断言随机失败
- 正例：`os.utime(path, (time.time(), time.time() + 100))` 显式设置未来时间戳
`[来源类型: 新提炼 | 来源: Agent 7 / SubTask 7.x / 第三波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### 确定性随机数生成
确定性抽样 / 随机数生成函数若需在循环中产生分布，**种子必须与循环变量组合**，不能只用固定种子。固定种子会导致每次调用创建的新 RNG 返回同一个随机值，所有迭代结果相同（如全部 `False` 或全部命中同一分支），破坏分布语义。
- 反例：`should_human_review(skip=i, seed=42)` 内部 `random.Random(42)` → 所有 i 返回同一值 → true_count=0
- 正例：`random.Random(base + skip_count_this_week)` → 不同输入产生不同输出
- 适用范围：所有"确定性 + 循环调用"场景（抽样、洗牌、分桶）
`[来源类型: 新提炼 | 来源: Agent 8 / SubTask 8.6 / 第三波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### 集成测试不假设实现名称与签名
集成测试跨模块验证时，**不要假设实现的具体类名 / 模块位置 / 构造签名**——这些是各 Agent 自主决定的实现细节。须先 `Grep`/`Read` 查实际实现再写断言，或用 `try/except ImportError` + `hasattr` 容错。常见假设陷阱：
- **类名假设**：`EmbeddingMigrationService` 实际叫 `EmbeddingMigration`；`BudgetManager` 在 `budget` 模块而非 `llm_provider` 模块
- **常量位置假设**：`COLD_START_CONFIDENCE` 是类属性（`ColdStartBypass.COLD_START_CONFIDENCE`）而非模块级常量
- **类型假设**：`StorageBackend` 是 `@dataclass` 不可迭代，`StorageKind` 才是 `Enum` 可迭代（`for b in StorageBackend` → `TypeError: 'type' object is not iterable`）
- **构造签名假设**：`Database(url)` 抛 `TypeError`（只接受关键字参数 `sync_engine=`/`async_engine=`），须用工厂函数 `create_database(sync_url=..., async_url=...)`
- 判定规则：集成测试写断言前先查实现（`Grep "^class \w+"` / `Read` 构造函数），不凭 spec 文档的类名假设
`[来源类型: 新提炼 | 来源: Agent 10 / SubTask 10.5 + 10.6 / 第四波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### Mock 返回值格式须匹配被测函数期望的 schema
mock 依赖（如 mock LLM）的返回值**必须匹配被测函数期望的格式**，否则解析失败触发 fallback，误判为功能 bug。JSON 字符串解析后访问 `.get()` 时，若实际是 list 而非 dict 会抛 `'list' object has no attribute 'get'`。
- 反例：mock LLM 返回 `{"content": '[{"category":"..."}]'}`（JSON 数组），但被测函数期望 `{"candidates":[...]}`（JSON 对象含 candidates 键）→ `_parse_llm_json` 解析成功但 `data.get("candidates")` 返回 None → 触发 fallback → 测试误判"注入 LLM 后仍走 fallback"
- 正例：mock LLM 返回 `{"content": '{"candidates":[{"category":"..."}]}'}`（符合 schema）→ 解析成功 → `used_fallback=False`
- 适用范围：所有"mock 返回 JSON + 被测函数按 schema 解析"场景（LLM / HTTP API / 配置文件）
`[来源类型: 新提炼 | 来源: Agent 10 / SubTask 10.6 / 第四波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### xfail 标记须验证测试逻辑本身无 bug
`@pytest.mark.xfail`（无 `raises=` 参数时）默认捕获**任何异常**使测试显示为 xfail，会掩盖测试代码本身的 bug（如遍历到错误类型抛 `AttributeError`、`NameError`、`TypeError` 等）。这类 bug 在 xfail 下显示为"符合预期"，移除 xfail 后才暴露为 ERROR/FAIL——契约修复后移除 xfail 时往往同时触发测试逻辑 bug，导致"修复了实现却测试 ERROR"的困惑。
- **xfail 测试也须保证内部代码无 bug**：标记 xfail 前 / 移除 xfail 后，用 `pytest --runxfail`（忽略 xfail 标记）跑一遍，验证测试逻辑本身能正确区分 pass/fail，而非因代码 bug 异常退出
- **strict=True 更危险**：strict xfail 下，测试因 bug 异常被捕获为 xfail（"预期 fail"），修复实现后测试仍因 bug ERROR → XPASS-fail（strict 下 XPASS 算失败）→ 误判为"实现未修复"。务必先 `--runxfail` 验证测试逻辑
- 适用范围：所有 xfail 标记的测试（尤其是"契约缺失/功能未实现"类 xfail，待修复后移除标记时）
`[来源类型: 新提炼 | 来源: Agent 10 / SubTask 10.6 / 第四波 — xfail 移除后暴露 candidates 过滤 bug | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### dir(module) 名称过滤须 isinstance 类型校验
用 `dir(module)` + 名称模式（如 `"router" in name.lower()`）收集模块属性时，会捕获**所有名字含该模式的属性**，包括 import 进来的类（如 `from fastapi import APIRouter` 使 `APIRouter` 成为模块属性）、函数（如 `build_router`）、子模块等，不只是目标实例。遍历到非目标类型时，访问其实例属性（如 `APIRouter.routes`）会抛 `AttributeError`（类无实例属性）。
- 反例：`candidates = [getattr(m, n) for n in dir(m) if "router" in n.lower()]` → 捕获 `APIRouter` 类 + `build_router` 函数 + `governance_router` 实例 → `for r in candidates: for route in r.routes:` 遍历到类时抛 `AttributeError: type object 'APIRouter' has no attribute 'routes'`
- 正例：① `isinstance` 类型过滤：`[getattr(m, n) for n in dir(m) if isinstance(getattr(m, n), APIRouter)]`；② 直接引用具名实例：`from server.x import governance_router`（已知模块只有一个目标 router 时最简洁）
- 适用范围：所有 `dir(module)` + 名称模式过滤收集属性的场景（收集 router / service / config 实例等）
`[来源类型: 新提炼 | 来源: Agent 10 / SubTask 10.6 / 第四波 — test_api_contracts.py candidates 过滤 bug | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`


### 跨进程边界须有集成测试覆盖
单进程内 import + mock 的测试无法覆盖跨进程边界（nginx ↔ FastAPI、PG ↔ SQLAlchemy、CDN ↔ 浏览器），所有跨进程链路都是测试盲区。单元测试用 mock 合理，但合并前必须有跨进程集成测试覆盖关键链路。
- **判定规则**：项目若有以下任一跨进程边界，CI 必须有对应的集成测试：① 反向代理（nginx/traefik）→ 应用服务器：测试真实 HTTP 转发链路；② 应用 → 外部 DB：测试真实驱动加载 + schema 建表 + 索引创建；③ 前端 CDN 依赖：测试 CDN 资源可达或纳入构建。最小覆盖：docker-compose up → 真实 HTTP 请求关键端点 → 验证响应
- **反例**：TeamHarness 所有测试都是单进程内 import + mock，nginx.conf 路由表无任何测试解析校验，nginx ↔ FastAPI 断层（/v1/distill/ 转发到无 router 的 service）只在生产暴露；test_e2e_and_compose.py 用 mock_server 模拟，不真正 docker compose up
- **正例**：CI 用 docker-compose up -d --wait 起真实服务，httpx 请求 /healthz + 关键业务端点，验证 nginx 转发 + FastAPI 处理 + PG 持久化全链路；nginx.conf 路由表有测试解析并校验与 router.routes 一致性
- 适用范围：所有有跨进程边界的项目（反向代理、多服务 compose、外部 DB、CDN 前端）
`[来源类型: 新提炼 | 来源: 依赖分析 / tests/ + deploy/ / 2026-08-10]`


---

<!-- 原文件：.trae/rules/python-rules.md（2026-08-31 归档） -->

# python-rules.md

> 本文件存放 Python 语言特性相关的工程踩坑规则
> 来源：多项目经验提炼，跨项目复用。
> 追溯链格式：`[来源类型: 新提炼|导入 | 来源: ...]`

## 文件系统

### 目录遍历安全
`Path.iterdir()` / `Path.glob()` 调用前必须先 `is_dir()` 短路（目录不存在视为空）；禁止把 `is_dir()` 判断写在生成器表达式内部（生成器内层已先调用 `iterdir()` 会抛 `FileNotFoundError`）。
`[来源类型: 新提炼 | 来源: Agent 1 / SubTask 1.10 / 第一波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

## 解析

### 状态机解析空行处理
状态机解析（如 markdown 段落）须区分"跳过空行"与"状态切换"——空行不应直接触发状态切换，应跳过后看下一行内容决定状态。否则 header 后空行会立即结束 metadata 区，后续 metadata 行被误归入 body。
`[来源类型: 新提炼 | 来源: Agent 1 / SubTask 1.7 / 第一波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### 二进制魔数匹配
用 `startswith(magic)` 判定文件头时，`read(N)` 的 N 须 ≥ `len(magic)`（如 `b"\x00GIT-CRYPT"` 是 9 字节，`read(8)` 永不匹配）。建议读取 `len(magic) + 冗余` 字节。
`[来源类型: 新提炼 | 来源: Agent 1 / SubTask 1.8 / 第一波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

## API 设计

### 打包/解压 arcname 对称
打包/解压 API 的 arcname 语义必须对称且文档化：
- 打包带顶层目录名时，解压须处理"顶层名与目标路径不匹配"（检测单子目录并上移内容）
- 解压目标参数语义应与同函数其他参数同构（如 `sqlite_dest` 是文件路径，`repo_dest` 也应是目录路径而非父目录）
`[来源类型: 新提炼 | 来源: Agent 3 / SubTask 3.3 / 第一波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

## 模板

### JSON 模板禁用 str.format()
含 JSON 大括号的 prompt/模板禁用 `str.format()`（`{candidates}` 会被误判为占位符抛 `KeyError`），改用 `.replace()` + 自定义占位符（如 `__X__`）或 `string.Template` 的 `$x` 语法。
`[来源类型: 新提炼 | 来源: Agent 5 / SubTask 5.3 / 第二波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

## 数据结构

### dataclass 字段语义四准则 + 业务规则优先
dataclass 作为 DTO / 领域模型时须遵守四条准则，且业务规则优先于默认值：
- **DTO 默认值**：除语义必填字段外，其余字段（计数器、可选返回值）应给默认值，避免调用方须按顺序传所有位置参数
- **@property 派生值不可构造**：dataclass 中用 `@property` 暴露的派生值（如加权总分 `total`）不能出现在构造参数中，测试和调用方都应只设置原始字段
- **测试构造只设原始字段**：测试构造 dataclass 时须遵守上述约束，只设置原始字段，不传 @property 派生值（如 `SixDimScore(total=0.8)` 会触发 `TypeError`）
- **默认值不覆盖业务规则**：dataclass 字段默认值不能隐式覆盖业务规则（如冷启动期所有产出 `confidence` 必须为 `low`，不能被 dataclass 默认值 `"medium"` 覆盖；业务规则须在赋值点显式强制）
`[来源类型: 新提炼 | 来源: Agent 5 / SubTask 5.1 + Agent 7 / SubTask 7.x + Agent 8 / SubTask 8.4 + 8.10 / 第一波+第二波+第三波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### 参数传递完整性（注入 + 透传 + 契约同步）
参数传递须在三个维度保持完整，任一维度断裂都会导致隐性 bug：
- **透传完整性（数据层）**：factory / helper 函数接受的参数必须全部传递到底层 VO / 构造函数，**禁止"接受但不传"**。若某字段由服务内部计算（如 `content_hash`），helper 须显式允许通过 VO 覆盖，否则测试用显式指定的字段值会被静默忽略
  - 反例：`upsert_asset(content_hash="hash-abc")` 接受参数但未传给 `AssetVO.content_hash`，服务内部按内容重算 hash，测试用 `"hash-abc"` 检索时无匹配
  - 正例：`make_asset_vo(content_hash=content_hash)` 透传到 `AssetVO(content_hash=content_hash)`，服务优先用 VO 已有值
- **注入参数必须实际使用（逻辑层）**：方法 / 函数接受的注入参数（如依赖注入、策略注入）必须在内部实际使用，**禁止"接受后忽略"**。否则测试注入的值（如 `deep_stage`）不生效，方法仍走默认分支，导致测试断言失败
  - 反例：`_get_deep_stage(deep_stage=None)` 接受参数但内部直接 `self.deep_stage`，测试注入的 `deep_stage` 被忽略
  - 正例：`stage = deep_stage if deep_stage is not None else self.deep_stage`
- **接口契约同步（契约层）**：接口契约变更（新增必填参数 / 改签名）后，所有调用方 / 测试构造须同步更新，否则调用时缺参数抛 `TypeError` 或语义不符
  - 反例：`Signal` 新增 `content_excerpt` 参数，测试构造 `Signal(...)` 未传该参数 → 缺参数错误
  - 正例：契约变更时全局检索所有构造点同步更新
`[来源类型: 新提炼 | 来源: Agent 7 / SubTask 7.x + Agent 9 / SubTask 9.1 + 9.13 / 第三波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### 按可空字段分组的 None 语义
按可空字段（如 `category`、`owner`）分组聚合时，**None 值的语义须显式处理**——是"同组合并"还是"各自独立"取决于业务逻辑，不能用 `None` 作为 dict key 默认合并（否则所有无值项被错误合并到同一组）。
- 反例：`collect_convention_clusters` 按 `r.category` 分组，`category=None` 的资产全部合并到 `None` 键 → 不同资产被误归为同簇
- 正例：无 category 的资产用 `f"__individual_{r.id}"` 作为唯一 key，确保各自独立成簇
- 判定规则：分组前明确 None 语义——同组（用固定 key 如 `"__unspecified__"`）vs 各自独立（用唯一 key 如 `f"__individual_{id}"`）
`[来源类型: 新提炼 | 来源: Agent 8 / SubTask 8.5 / 第三波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

## 导入

### 模块级名称先定义后使用 + 别名单一来源
Python 模块级代码自上而下执行，装饰器 / 基类 / 运行时求值的类型注解等模块级名称**必须先 import / 定义后使用**。重构 import 别名（如 `from dataclasses import dataclass as dataclass_local`）时须确保所有引用点同步更新；**无必要时不要别名**，别名越少越不容易出现"别名引用点遗漏"。
- 反例：`@dataclass_local` 装饰器出现在 `from dataclasses import dataclass as dataclass_local` 之前 → `NameError`
- 正例：顶部 `from dataclasses import dataclass`，直接 `@dataclass`，不引入别名
`[来源类型: 新提炼 | 来源: Agent 9 / SubTask 9.1 / 第三波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

### import 语句不支持条件表达式（探测式 import 正确写法）
Python `import` 语句**不能用三元表达式 / 条件表达式**（`from X import Y if cond else None` 是 `SyntaxError`，不是合法 Python 语法）。需要"可能存在也可能不存在"的探测式 import 时，必须用 `try/except ImportError`。
- 反例：`from server.x import Y if hasattr(__import__(...), "Y") else None` → `SyntaxError`（整个模块无法加载，所有测试 collection error）
- 正例：`try: from server.x import Y except ImportError: pass`（Y 可能不存在时跳过，后续用 `hasattr` 兜底）
- 适用范围：所有"可选导出 / 不同实现版本可能缺失的符号"的探测式 import
`[来源类型: 新提炼 | 来源: Agent 10 / SubTask 10.5 / 第四波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

## 替身与降级

### Stub / No-op 替身类构造签名兼容
当某依赖（如 `prometheus_client`）可选未安装时，常用 Stub / No-op 类降级。**Stub 类必须与被替身类构造签名兼容**：实现 `__init__(self, *args, **kwargs): pass` + 各方法 no-op 返回，否则调用方按真实类签名传参（如 `Gauge("name", "desc", ["labels"])`）会抛 `takes no arguments`。
- 反例：`_NoOpMetric` 无 `__init__`，`Gauge("name", "desc", ["labels"])` → `TypeError: takes no arguments`
- 正例：`_NoOpMetric.__init__(self, *args, **kwargs): pass` + `labels(**_)` 返回 self
- 适用范围：所有"可选依赖 + stub 降级"模式（Prometheus / qdrant-client / pgvector 等）
`[来源类型: 新提炼 | 来源: Agent 9 / SubTask 9.5 + 9.6 / 第三波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

## 路径处理

### 路径层级 split 语义
按 module_path 前缀统计直接子模块时，`rest.split("/", 1)` **必返回至少 1 元素**（无分隔符时 `parts=["rest"]`，`len=1`）。用 `if len(parts) > 1 and parts[0]` 作条件会**漏掉无子路径的直接子层**（如 `modules/backend/auth` 相对 `modules/backend/` 的 rest 是 `"auth"`，`split("/", 1) → ["auth"]`，`len=1` 被跳过）。正确写法：`if parts[0]:`（取第一段为子模块名，无论是否有更深层级）。
- 统计语义："直接子层算一个，孙层不算" → 取 `parts[0]` 即可（孙层 `auth/sub` 的 `parts[0]="auth"` 与直接子层 `auth` 的 `parts[0]="auth"` 自动合并）
`[来源类型: 新提炼 | 来源: Agent 9 / SubTask 9.4 + 9.11 / 第三波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

## 过滤聚合

### 过滤循环空结果默认值语义
"过滤 + 聚合"循环（如 `for x in items: if x.score < threshold: continue; result.append(x)`）执行后若结果为空，**默认值不能保留"待定"语义**，须根据业务语义显式设为"无冲突"/"通过"。否则会向调用方传递错误信号（如 PR Review 中"有候选但无一达阈值"本应 `keep_separate`，却保留默认 `needs_review`）。
- 判定规则：循环后 `if result:` 分支处理非空结果；`else:` 分支必须显式设默认值，不能省略
- 业务映射：去重无匹配 → `keep_separate`；校验无违规 → `pass`；告警无触发 → `ok`
`[来源类型: 新提炼 | 来源: Agent 9 / SubTask 9.1 / 第三波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`

## 容错

### 冷启动期功能容错（content-based fallback）
依赖向量检索 / embedding 的模块（聚类、召回、语义去重），**必须有 content-based fallback**，否则冷启动期（embedding 未就绪、向量库为空、`embedding_id IS NULL`）功能完全失效——所有资产成为孤点，无法形成簇或匹配。
- 反例：`_find_neighbors` 在 `embedding_id` 为空时直接返回 `[]` → 冷启动期聚类完全失效
- 正例：向量检索无结果时退化为 content 匹配（优先 `content_hash` 精确匹配，其次 `content_snapshot`），相似度固定 1.0
- 适用范围：所有"向量依赖 + 冷启动期"场景（聚类 / 召回 / 语义去重 / 相似度计算）
`[来源类型: 新提炼 | 来源: Agent 8 / SubTask 8.1 / 第三波 | 迁移自: TeamHarness gotchas.md | 迁移时间: 2026-08-11]`
