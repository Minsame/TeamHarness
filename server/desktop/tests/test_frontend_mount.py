"""前端静态文件挂载测试（server.app 同源部署）。

覆盖：
- create_app('asset') 后 GET / 返回 200 + index.html 内容
- GET /vendor/vue.global.prod.js 返回 JS（200）
- GET /v1/system/info 已注册 API 路由不被 catch-all 截获
- /index.html 响应头含 no-cache
- 环境变量 TEAMHARNESS_FRONTEND_DIR 显式指定目录
- TEAMHARNESS_FRONTEND_DIR 指向不存在目录时不挂载
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


# ---------------------------------------------------------------------------
# 默认挂载（开发环境 frontend/ 目录）
# ---------------------------------------------------------------------------


class TestDefaultMount:
    """默认 frontend/ 目录被挂载到 /"""

    @pytest.fixture
    def client(self):
        from server.app import create_app

        app = create_app("asset")
        return TestClient(app)

    def test_GET根路径返回index_html(self, client):
        r = client.get("/")
        assert r.status_code == 200
        assert "TeamHarness" in r.text
        assert "<html" in r.text.lower()

    def test_GET_vendor_js返回JS文件(self, client):
        r = client.get("/vendor/vue.global.prod.js")
        assert r.status_code == 200
        # Vue.global.prod.js 应包含 Vue 关键字
        assert "Vue" in r.text or "vue" in r.text.lower()
        assert len(r.text) > 1000  # 不是空响应

    def test_GET_services_api_js返回JS文件(self, client):
        r = client.get("/services/api.js")
        assert r.status_code == 200
        assert "TeamHarnessAPI" in r.text or "function" in r.text

    def test_GET_glass2_css与首页引用(self, client):
        page = client.get("/")
        assert 'data-glass="2"' in page.text
        assert 'href="/glass2.css"' in page.text
        r = client.get("/glass2.css")
        assert r.status_code == 200
        assert ".global-error" in r.text and "999px" in r.text

    def test_GET_healthz正常200(self, client):
        r = client.get("/healthz")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["role"] == "asset"

    def test_GET_v1_system_info不被catch_all截获(self, client):
        """已注册 API 路由优先于 catch-all，返回 JSON 而非 index.html"""
        r = client.get("/v1/system/info")
        assert r.status_code == 200
        body = r.json()
        assert "version" in body or "mode" in body

    def test_GET不存在的路径回退到index_html(self, client):
        """Vue Router history 模式：未知路径回退到 index.html"""
        r = client.get("/some-frontend-route")
        assert r.status_code == 200
        assert "<html" in r.text.lower()

    def test_index_html响应头禁止缓存(self, client):
        r = client.get("/")
        assert r.status_code == 200
        cache_control = r.headers.get("cache-control", "")
        assert "no-cache" in cache_control
        assert "no-store" in cache_control


# ---------------------------------------------------------------------------
# 环境变量显式指定目录
# ---------------------------------------------------------------------------


class TestExplicitFrontendDir:
    def test_显式指定存在的目录时挂载(self, tmp_path: Path, monkeypatch):
        # 构造一个临时前端目录
        fe = tmp_path / "custom_frontend"
        fe.mkdir()
        index = fe / "index.html"
        index.write_text('<!DOCTYPE html><html><body>Custom Frontend</body></html>')

        monkeypatch.setenv("TEAMHARNESS_FRONTEND_DIR", str(fe))

        from server.app import create_app

        app = create_app("asset")
        client = TestClient(app)

        r = client.get("/")
        assert r.status_code == 200
        assert "Custom Frontend" in r.text

    def test_指定不存在的目录时不挂载(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("TEAMHARNESS_FRONTEND_DIR", str(tmp_path / "nonexistent"))

        from server.app import _resolve_frontend_dir

        assert _resolve_frontend_dir() is None

    def test_空环境变量时回退默认查找(self, monkeypatch):
        monkeypatch.delenv("TEAMHARNESS_FRONTEND_DIR", raising=False)

        from server.app import _resolve_frontend_dir

        p = _resolve_frontend_dir()
        # 开发环境下应找到项目根的 frontend/
        if p is not None:
            assert p.is_dir()
            assert "frontend" in str(p)


# ---------------------------------------------------------------------------
# _resolve_frontend_dir 解析逻辑
# ---------------------------------------------------------------------------


class TestResolveFrontendDir:
    def test_环境变量优先(self, tmp_path: Path, monkeypatch):
        # 显式环境变量优先于默认 frontend/
        custom = tmp_path / "env_frontend"
        custom.mkdir()
        (custom / "index.html").write_text("env")

        monkeypatch.setenv("TEAMHARNESS_FRONTEND_DIR", str(custom))

        from server.app import _resolve_frontend_dir

        p = _resolve_frontend_dir()
        assert p == custom

    def test_MEIPASS打包环境优先于开发目录(self, tmp_path: Path, monkeypatch):
        """sys._MEIPASS（PyInstaller 打包后）优先于开发目录"""
        meipass = tmp_path / "_MEIPASS"
        meipass.mkdir()
        fe = meipass / "frontend"
        fe.mkdir()
        (fe / "index.html").write_text("packaged")

        # 模拟 sys._MEIPASS
        monkeypatch.setattr("server.app.sys._MEIPASS", str(meipass), raising=False)
        # 添加 _MEIPASS 属性
        import sys
        monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)

        # 清除环境变量
        monkeypatch.delenv("TEAMHARNESS_FRONTEND_DIR", raising=False)

        from server.app import _resolve_frontend_dir

        p = _resolve_frontend_dir()
        assert p == fe


# ---------------------------------------------------------------------------
# 打包后无 frontend 目录时降级
# ---------------------------------------------------------------------------


class TestNoFrontend:
    def test_无前端目录时不挂载不报错(self, tmp_path: Path, monkeypatch):
        """打包后无 frontend 目录时 create_app 不挂载，不抛异常"""
        # 指向不存在的目录
        monkeypatch.setenv("TEAMHARNESS_FRONTEND_DIR", str(tmp_path / "nonexistent"))

        # 同时 mock sys._MEIPASS 为不存在的路径
        import sys
        # 不存在 _MEIPASS 属性时 getattr 返回 None
        if hasattr(sys, "_MEIPASS"):
            monkeypatch.delattr(sys, "_MEIPASS", raising=False)

        from server.app import create_app

        app = create_app("asset")
        client = TestClient(app)

        # / 没有挂载，应该返回 404
        r = client.get("/")
        assert r.status_code == 404

        # /v1/system/info 正常返回（已注册的 API 路由不受影响）
        r2 = client.get("/v1/system/info")
        assert r2.status_code == 200
