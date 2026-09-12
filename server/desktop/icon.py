"""动态生成托盘图标（Pillow）。

对应阶段5：避免依赖外部 .ico 文件，运行时按状态生成不同颜色的图标。

状态 → 颜色映射：
- running（运行中）：绿色 #67c23a
- starting（启动中）：黄色 #e6a23c
- stopped（已停止）：灰色 #909399
- error（异常）：红色 #f56c6c

设计：64x64 圆角方块 + 居中字母 T（TeamHarness），不同状态用不同底色。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# 状态颜色（与前端 Element Plus 主题色对齐）
STATE_COLORS: dict[str, tuple[int, int, int]] = {
    "running": (103, 194, 58),    # #67c23a 绿
    "starting": (230, 162, 60),   # #e6a23c 黄
    "stopped": (144, 147, 153),   # #909399 灰
    "error": (245, 108, 108),     # #f56c6c 红
}

DEFAULT_STATE = "stopped"


def _resolve_pil_image() -> Any:
    """延迟 import PIL，缺失时返回 None。

    Pillow 是可选依赖（pyproject.toml [project.optional-dependencies].tray），
    缺失时桌面 GUI 降级为无图标（pystray 仍能运行，但托盘显示默认系统图标）。
    """
    try:
        from PIL import Image, ImageDraw  # type: ignore[import-not-found]
        return Image, ImageDraw
    except ImportError:
        logger.warning("Pillow 未安装，托盘图标生成降级为默认系统图标")
        return None


def make_icon(state: str = DEFAULT_STATE, size: int = 64) -> Any:
    """生成指定状态的托盘图标。

    state：running / starting / stopped / error（不识别时退回 stopped）
    size：图标尺寸（pystray 在 Windows 上通常用 64x64）
    返回 PIL.Image.Image，Pillow 缺失时返回 None（pystray 用默认图标）
    """
    pil = _resolve_pil_image()
    if pil is None:
        return None
    Image, ImageDraw = pil

    color = STATE_COLORS.get(state, STATE_COLORS[DEFAULT_STATE])

    # 创建 RGBA 透明背景图标
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 圆角方块底（margin=4，圆角半径=12）
    margin = max(2, size // 16)
    radius = max(4, size // 5)
    bbox = (margin, margin, size - margin, size - margin)
    draw.rounded_rectangle(bbox, radius=radius, fill=color + (255,))

    # 居中字母 T（白色）
    # Pillow 不同版本字体 API 略有差异；缺失字体时用默认位图字体
    text = "T"
    font = _load_font(size)
    # 计算文本居中位置
    text_bbox = draw.textbbox((0, 0), text, font=font)
    text_w = text_bbox[2] - text_bbox[0]
    text_h = text_bbox[3] - text_bbox[1]
    x = (size - text_w) // 2 - text_bbox[0]
    y = (size - text_h) // 2 - text_bbox[1]
    draw.text((x, y), text, fill=(255, 255, 255, 255), font=font)

    return img


def _load_font(size: int) -> Any:
    """加载字体，优先用系统字体，缺失时用默认位图字体。"""
    pil = _resolve_pil_image()
    if pil is None:
        return None
    Image = pil[0]

    # 优先尝试常见 Windows 字体
    candidates = [
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/consola.ttf",
    ]
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont_truetype(path, size // 2)
            except Exception:  # noqa: BLE001
                continue

    # 退化用默认位图字体
    try:
        from PIL import ImageFont  # type: ignore[import-not-found]
        return ImageFont.load_default()
    except Exception:  # noqa: BLE001
        return None


def ImageFont_truetype(path: str, size: int) -> Any:
    """加载 TrueType 字体（独立函数便于测试 mock）。"""
    from PIL import ImageFont  # type: ignore[import-not-found]
    return ImageFont.truetype(path, size)


def save_icon_to_path(state: str, path: str | Path) -> Path | None:
    """生成图标并保存到路径（调试 / PyInstaller spec datas 用）。

    Pillow 缺失时返回 None。
    """
    img = make_icon(state)
    if img is None:
        return None
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(p))
    return p
