"""个人金库（vault）本地身份与骨架。

对应改造方案 `REDESIGN_PERSONAL_VAULT.md` 的 M1「身份与骨架」，本包负责四件事：

1. `paths`：本机机关目录（profile、凭据指针、上下文快照），与 vault 仓库分离。
2. `profile`：账号 → 本机配置目录的映射，一台机器一个稳定 `device_id`。
3. `layout`：vault 仓库的目录骨架与默认文件（identity / INDEX / gitattributes）。
4. `materialize` / `bootstrap`：把仓库里的 harness 物化到本机 coding 软件的记忆目录。

与现有模块的边界：
- 复用 `server.coding_adapters` 的软件指纹做探测，不重复实现路径逻辑。
- 不复用 `server.client.mapping`：旧 mapping 假设「仓库本身就是记忆目录」，
  新模型里 vault 与软件记忆目录是两个物理位置，映射语义要重写（见 M4）。
- 不修改 `server.client.*` 任何既有行为，保证 2700 条既有测试不受影响。
"""

from __future__ import annotations

__all__ = [
    "paths",
    "profile",
    "layout",
    "materialize",
    "bootstrap",
    "migrate",
    "sync_config",
    "service",
    "memory",
    "asset_meta",
    "memory_graph",
    "memory_consolidate",
]
