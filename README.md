# TeamHarness

> 团队级 AI 协作资产共享平台 — 沉淀成员的规则 / 记忆 / Skill / Tool，自动去重并提炼泛化 Prompt。

## 是什么

TeamHarness 把团队成员散落在各 coding 软件（Trae / Cursor / Claude Code / Windsurf 等）中的 rules、memory、skills、tools 统一管理：

- **Git 为权威源**：资产文件走 git PR + Code Review，版本可追溯
- **DB 为索引层**：从 git 派生向量索引 + 元数据索引，供 AI 召回
- **规则提炼闭环**：场景测试集 → 语义去重 → 高维回测聚合 → 收敛性看板
- **桌面端**：Windows 系统托盘 exe，内嵌 FastAPI + 本地 Web UI + All-in-One runtime
- **自动接入**：exe 启动时自动探测本机 agent 软件并写入 MCP 配置

## 快速开始

### 部署中心服务器（Linux / Docker）

```bash
git clone https://github.com/Minsame/TeamHarness.git
cd TeamHarness
cp deploy/.env.example .env
# 修改 .env 中的密码/密钥
docker compose -f deploy/docker-compose.yaml up -d
```

服务列表：

| 服务 | 端口 | 职责 |
|------|------|------|
| nginx | 8080 | 统一入口 + 前端静态文件 |
| asset-service | 8080 | 资产管理 / PR Review / 语义去重 / governance 看板 |
| recall-service | 8081 | 向量召回 / 语义搜索 |
| distill-service | 8082 | LLM 提炼 / Budget 管理 |
| PostgreSQL | 5432 | 元数据库 + PGVector |
| Gitea | 3000 | 自托管 Git（资产仓库 SSOT） |

### 颁发 API Key

```bash
curl -X POST http://localhost:8080/v1/auth/apikey \
  -H "Content-Type: application/json" \
  -d '{"member_name": "alice", "role": "member"}'
# → {"api_key": "th_xxx", "member_id": "..."}
```

### 桌面端（Windows）

```bash
# 安装可选依赖
pip install -e ".[tray]"

# 开发模式
python deploy/desktop_entry.py

# 或打包为 exe
pyinstaller deploy/desktop.spec --noconfirm --clean
# 生成 dist/teamharness-desktop.exe
```

启动后：
- 系统托盘出现 TeamHarness 图标
- 自动启动内嵌 FastAPI（默认 `http://127.0.0.1:8080`）
- 右键菜单 → **"自动接入 Agent"** → 自动探测本机 Trae/Claude Code/Cursor/Windsurf 并写入 MCP 配置
- 右键菜单 → **"打开 Web UI"** → 浏览器打开资产管理界面

### 自动接入工作流

```
exe 启动 → 托盘"自动接入 Agent"
  → 探测本机已安装的 AI coding 软件
  → 为每个检测到的软件写入 mcp.json
  → agent 软件读取 mcp.json，spawn exe --mcp-stdio
  → MCP 协议握手，5 个工具可用：
     ask_peer / list_peers / search_team_assets / share_asset / resume_conversation
```

## 架构

```
┌─────────────────────────────────────────────────────────┐
│                    客户端层（成员侧）                      │
│                                                          │
│  ┌──────────────┐   ┌──────────────┐   ┌──────────────┐ │
│  │ Trae         │   │ Claude Code  │   │ Cursor       │ │
│  │ (mcp.json)   │   │ (config.json)│   │ (mcp.json)   │ │
│  └──────┬───────┘   └──────┬───────┘   └──────┬───────┘ │
│         │ MCP stdio         │                   │         │
│  ┌──────▼──────────────────▼───────────────────▼──────┐  │
│  │ teamharness-desktop.exe                           │  │
│  │  ├─ MCP Server (5 tools)                          │  │
│  │  ├─ FastAPI (内嵌, :8080)                         │  │
│  │  ├─ All-in-One Runtime (SQLite + 向量 + git)      │  │
│  │  ├─ 前端 Web UI (Vue SPA, 同源挂载)                │  │
│  │  └─ 系统托盘 GUI (pystray + Pillow)               │  │
│  └───────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────┘
                          │ HTTP (API Key)
                          ▼
┌─────────────────────────────────────────────────────────┐
│                    中心服务器（Docker）                    │
│                                                          │
│  nginx:8080 → asset-service / recall-service /          │
│               distill-service                            │
│                                                          │
│  PostgreSQL + PGVector    Gitea (Git SSOT)               │
│  (元数据 + 向量索引)      (资产文件 + PR Review)           │
└─────────────────────────────────────────────────────────┘
```

**通信拓扑**：固定中心服务器（默认）。中心服务器全量存储所有资产，子机器只存自己的；资产修改走 git 同步。

## 影子通信系统

成员间 AI 协作的核心：**在线实时与离线影子是同一接口的两种执行路径**，调用方不感知 peer 是否在线。

### 工作机制

```
ask_peer("前端同学，Vue 还是 React？")
  │
  ├── peer 在线 → 实时通信
  │   ├── transport.deliver(ask) → peer 回答 → transport.fetch()
  │   ├── ConversationEvent(realtime=True, degraded=False)
  │   └── 对话状态 active
  │
  └── peer 离线 → 影子联络（自动降级）
      ├── 读取本地 PeerSnapshot（peer 的 harness 资产快照）
      ├── answer_generator(question, snapshot) 生成模拟回答
      ├── ConversationEvent(degraded=True, based_on=snapshot_version)
      └── 对话状态 paused（reason=peer_offline）
          │
          │   peer 上线后
          └── SyncProtocol.sync_with_peer()
              ├── 推送 outbox（pending_delivery → delivered）
              ├── 拉取 inbox（peer 的回复）
              └── 对账：ConflictResolver 比对 simulated vs realtime
                  ├── 相似度 ≥ 0.8 → confirmed（自动确认）
                  ├── 相似度 ≤ 0.3 → needs_human_review（人工介入）
                  └── 中间区间 → revised（自动修订）
```

### 关键组件

| 组件 | 职责 |
|------|------|
| `PeerComm` | 统一入口，自动选择实时/影子路径 |
| `ShadowComm` | 离线影子联络，基于本地快照模拟回答 |
| `ConversationLog` | append-only JSONL，event_id 幂等去重，in_reply_to 回复链 |
| `Mailbox` | 双箱结构（inbox/outbox），5 种状态机 |
| `PeerSnapshot` | peer 本地快照（harness/manifest/vector_clock），TTL 30 天 |
| `SyncProtocol` | peer 上线时推送/拉取/对账三阶段 |
| `ConflictResolver` | 语义相似度三区间决策（confirmed/revised/needs_human_review） |

### 对话恢复

peer 离线 → `paused` → 会话超时 → `timeout_disconnect` → peer 上线 → `resume_conversation` 基于 `in_reply_to` 链重建上下文 → `resumed`。

### 接入方式

```
# MCP 工具（agent 软件调用）
ask_peer(peer_id="bob", question="...")        # 定向提问
ask_peer(tag="frontend", question="...")       # tag 路由（probe 多候选 → 取首个响应 → 无响应转影子）

# CLI
teamharness ask-peer --peer bob --question "..."
teamharness shadow-log                          # 查看影子通信报告

# REST API（服务端持久化）
POST /v1/comm/ask    # 记录 ask 事件
POST /v1/comm/answer # 记录 answer
POST /v1/comm/reconcile  # 对账
GET  /v1/comm/shadow-log # 影子通信日志
GET  /.well-known/agent-card.json  # A2A 发现（声明 shadow-comm 扩展）
```

## 规则提炼闭环

```
对话记录 → 一级提炼（个人 dream）→ 入库
  → 场景测试集（rule_scenarios 表 + COVERS 继承）
  → 语义去重（embedding cosine 相似度）
  → 高维回测聚合（子规则场景覆盖 + origin 血统标记防回流）
  → 收敛性看板（规则数 × 覆盖率 / 信息增益 / 晋升链健康度）
```

- **冷启动容错**：向量库为空时退化为 content_hash 精确匹配
- **防回流**：场景标记 origin（center/member），检测跨成员规则出现时排除中心自身产生的场景
- **收敛性判定**：良性循环（覆盖率↑ + 信息增益↓）vs 恶性循环（覆盖率停滞 + 规则数↑）

## 配置

### 环境变量（docker-compose）

| 变量 | 默认 | 说明 |
|------|------|------|
| `POSTGRES_PASSWORD` | change-me | PG 密码 |
| `GITEA_SECRET_KEY` | change-me | Gitea 密钥 |
| `WEBHOOK_SECRET` | change-me | webhook 签名密钥 |
| `LLM_PROVIDER` | openai | LLM 类型（openai/anthropic） |
| `LLM_BASE_URL` | (空) | LLM API 端点（空时降级为 Mock） |
| `LLM_API_KEY` | (空) | LLM API Key |
| `NGINX_PORT` | 8080 | 宿主机映射端口 |

### 桌面端命令行

```
teamharness-desktop.exe [--host 127.0.0.1] [--port 8080]
                        [--data-dir DIR]
                        [--no-browser]
                        [--headless]        # 无 GUI（CI/调试）
                        [--mcp-stdio]       # MCP stdio server 模式
                        [--auto-connect]    # 自动接入本机 agent 软件
                        [--log-level INFO]
```

## 开发

```bash
# 安装开发依赖
pip install -e ".[dev,tray]"

# 运行测试
pytest server/desktop/tests/ -v          # 桌面端
pytest tests/deploy/ -v                  # 部署
pytest server/distill_team/promotion/tests/ -v  # 规则提炼
pytest                                    # 全量

# 启动开发服务器
python -m server.app --role asset --port 8080
python -m server.app --role recall --port 8081
python -m server.app --role distill --port 8082
```

## 项目结构

```
TeamHarness/
├── server/
│   ├── app.py                 # FastAPI 统一入口（role 路由 + 前端挂载）
│   ├── assets/api.py          # 资产管理 API（前端界面用）
│   ├── binding/               # 成员绑定 + API Key 鉴权
│   ├── governance/             # 治理看板 + 收敛性指标
│   ├── recall/                # 向量召回服务
│   ├── distill_team/promotion/ # 规则提炼闭环
│   ├── distill_personal/      # LLM 提炼 + Budget
│   ├── comm/                  # 成员间 AI 通信（A2A）
│   ├── coding_adapters/       # 本机 agent 软件探测（6 款）
│   ├── mcp_server/            # MCP Server（5 工具，stdio 协议）
│   └── desktop/               # 桌面端模块
│       ├── tray.py            # 系统托盘 GUI
│       ├── runtime.py         # 内嵌 FastAPI 运行时
│       ├── autostart.py       # Windows 开机自启
│       ├── icon.py            # 动态托盘图标
│       └── auto_connect.py   # 自动接入 agent 软件
├── deploy/
│   ├── docker-compose.yaml    # 中心服务器部署
│   ├── nginx.conf             # 反向代理配置
│   ├── desktop_entry.py       # 桌面端入口
│   ├── desktop.spec           # PyInstaller 打包配置
│   └── dsh-teamharness.cordis.yml  # DSH 插件 overlay
├── frontend/                  # Vue SPA 前端
├── tests/                     # 跨模块集成测试
└── pyproject.toml
```

## 技术栈

- **后端**：FastAPI + SQLAlchemy + PostgreSQL + PGVector
- **向量检索**：Qdrant / sqlite-vec（All-in-One 降级）
- **Git**：Gitea（自托管）/ pygit2 + libgit2
- **桌面端**：pystray（系统托盘）+ Pillow（图标）+ PyInstaller（打包）
- **前端**：Vue 3 SPA（同源挂载到 FastAPI）
- **MCP**：Model Context Protocol stdio（agent 软件接入）

## License

MIT
