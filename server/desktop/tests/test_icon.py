"""托盘图标生成测试（Pillow）。

覆盖：
- make_icon 不同状态返回 PIL.Image
- STATE_COLORS 4 个状态齐全
- Pillow 缺失时返回 None（降级）
- save_icon_to_path 保存图标到文件
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from server.desktop import icon as icon_module
from server.desktop.icon import (
    DEFAULT_STATE,
    STATE_COLORS,
    make_icon,
    save_icon_to_path,
)


# ---------------------------------------------------------------------------
# STATE_COLORS
# ---------------------------------------------------------------------------


class TestStateColors:
    def test_包含4种状态(self):
        assert set(STATE_COLORS.keys()) == {"running", "starting", "stopped", "error"}

    def test_颜色为RGB元组(self):
        for state, color in STATE_COLORS.items():
            assert isinstance(color, tuple)
            assert len(color) == 3
            for c in color:
                assert 0 <= c <= 255

    def test_default状态为stopped(self):
        assert DEFAULT_STATE == "stopped"


# ---------------------------------------------------------------------------
# make_icon
# ---------------------------------------------------------------------------


PILLOW_INSTALLED = True
try:
    import PIL  # type: ignore[import-not-found]  # noqa: F401
except ImportError:
    PILLOW_INSTALLED = False


@pytest.mark.skipif(not PILLOW_INSTALLED, reason="Pillow 未安装")
class TestMakeIcon:
    def test_返回PILImage对象(self):
        from PIL import Image  # type: ignore[import-not-found]

        img = make_icon("running")
        assert isinstance(img, Image.Image)

    def test_尺寸默认为64(self):
        img = make_icon("running")
        assert img.size == (64, 64)

    def test_自定义尺寸(self):
        img = make_icon("stopped", size=128)
        assert img.size == (128, 128)

    def test_不同状态产生不同图标(self):
        """不同状态底色不同，像素颜色不同"""
        running_img = make_icon("running")
        stopped_img = make_icon("stopped")
        error_img = make_icon("error")
        starting_img = make_icon("starting")

        # 取顶部中央像素对比：
        # - bbox=(4,4,60,60)，圆角半径 12，弧线只切四角
        # - (32, 8) 在顶部填充区内（弧线之间），避开居中的字母 T
        def top_center_color(img):
            return img.convert("RGB").getpixel((32, 8))

        assert top_center_color(running_img) == STATE_COLORS["running"]
        assert top_center_color(stopped_img) == STATE_COLORS["stopped"]
        assert top_center_color(error_img) == STATE_COLORS["error"]
        assert top_center_color(starting_img) == STATE_COLORS["starting"]

    def test_未知状态退回stopped(self):
        img_unknown = make_icon("nonexistent")
        img_stopped = make_icon("stopped")
        assert img_unknown.convert("RGB").getpixel((4, 4)) == \
            img_stopped.convert("RGB").getpixel((4, 4))


@pytest.mark.skipif(PILLOW_INSTALLED, reason="测试 Pillow 缺失降级")
class TestMakeIconNoPillow:
    def test_Pillow缺失时返回None(self, monkeypatch):
        # 即使系统装了 Pillow，也强制模拟缺失
        import builtins
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "PIL" or name.startswith("PIL."):
                raise ImportError(name)
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        monkeypatch.setattr(icon_module, "_resolve_pil_image", lambda: None)

        assert make_icon("running") is None


# ---------------------------------------------------------------------------
# save_icon_to_path
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not PILLOW_INSTALLED, reason="Pillow 未安装")
class TestSaveIconToPath:
    def test_保存图标到文件(self, tmp_path: Path):
        path = tmp_path / "icon.png"
        result = save_icon_to_path("running", path)
        assert result is not None
        assert result.exists()
        assert result.stat().st_size > 0

    def test_父目录自动创建(self, tmp_path: Path):
        path = tmp_path / "subdir" / "deep" / "icon.png"
        result = save_icon_to_path("stopped", path)
        assert result is not None
        assert result.exists()
