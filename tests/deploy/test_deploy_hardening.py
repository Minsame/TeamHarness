"""部署配置安全收口回归（静态检查，不起容器）。

对应 REDESIGN_PERSONAL_VAULT.md §12.3 / §12.5 / §12.6：
- nginx 只绑 127.0.0.1，密码学边界交给隧道 / 私有网
- Gitea 只绑指定地址（默认回环），不写共享卷 token
- 必填密钥无弱默认值（compose 用 ${VAR:?…} 强制显式设置）
- deploy/.env.example 给出完整必填清单
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = PROJECT_ROOT / "deploy" / "docker-compose.yaml"
NGINX = PROJECT_ROOT / "deploy" / "nginx.conf"
ENV_EXAMPLE = PROJECT_ROOT / "deploy" / ".env.example"


@pytest.fixture(scope="module")
def compose_text() -> str:
    return COMPOSE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def compose_data(compose_text: str) -> dict:
    return yaml.safe_load(compose_text)


@pytest.fixture(scope="module")
def nginx_text() -> str:
    return NGINX.read_text(encoding="utf-8")


class TestComposeHardening:
    def test_compose_yaml可解析(self, compose_data: dict) -> None:
        assert "services" in compose_data
        for name in ("postgres", "gitea", "gitea-init", "asset-service", "nginx"):
            assert name in compose_data["services"]

    def test_nginx只绑本机回环(self, compose_data: dict) -> None:
        ports = compose_data["services"]["nginx"]["ports"]
        assert ports == ["127.0.0.1:${NGINX_PORT:-8080}:80"]

    def test_gitea端口只绑指定地址且默认回环(self, compose_data: dict) -> None:
        ports = compose_data["services"]["gitea"]["ports"]
        assert len(ports) == 2
        for item in ports:
            assert item.startswith("${GITEA_BIND_ADDR:-127.0.0.1}:")
        assert any(item.endswith(":3000") for item in ports)
        assert any(item.endswith(":2222") for item in ports)

    @pytest.mark.parametrize(
        "var",
        ["POSTGRES_PASSWORD", "GITEA_SECRET_KEY", "WEBHOOK_SECRET", "GITEA_ADMIN_PASS"],
    )
    def test_密钥变量必填(self, compose_text: str, var: str) -> None:
        assert f"${{{var}:?" in compose_text, f"{var} 应使用 ${{VAR:?…}} 强制显式设置"
        assert f"${{{var}:-" not in compose_text, f"{var} 不应保留弱默认值"

    def test_不再有已知弱默认口令(self, compose_text: str) -> None:
        assert "change-me-in-prod" not in compose_text
        assert "teamharness-admin" not in compose_text

    def test_不再把token写入共享卷(self, compose_text: str) -> None:
        assert "/var/lib/gitea/teamharness-env" not in compose_text
        assert "GITEA_TOKEN=$${TOKEN}" not in compose_text

    def test_gitea初始化token仅最小scope(self, compose_text: str) -> None:
        assert '"scopes":["write:repository"]' in compose_text
        assert "write:admin" not in compose_text

    def test_旧团队链路开关透传给服务(self, compose_text: str) -> None:
        assert "TEAMHARNESS_ENABLE_LEGACY_ROUTES: ${TEAMHARNESS_ENABLE_LEGACY_ROUTES:-0}" in compose_text
        assert "TEAMHARNESS_CORS_ORIGINS: ${TEAMHARNESS_CORS_ORIGINS:-}" in compose_text


class TestNginxHardening:
    def test_保留mime类型引入(self, nginx_text: str) -> None:
        assert "include       mime.types;" in nginx_text

    def test_花括号配平(self, nginx_text: str) -> None:
        assert nginx_text.count("{") == nginx_text.count("}")

    def test_上传体积上限200m(self, nginx_text: str) -> None:
        assert "client_max_body_size 200m;" in nginx_text
        assert "client_max_body_size 50m;" not in nginx_text

    def test_webhook仅放行内网网段(self, nginx_text: str) -> None:
        start = nginx_text.index("location = /v1/webhook/git")
        body = nginx_text[start : nginx_text.index("}", start)]
        assert "allow 172.16.0.0/12;" in body
        assert "deny all;" in body
        assert body.index("deny all;") < body.index("proxy_pass")

    def test_旧团队链路入口层404(self, nginx_text: str) -> None:
        for path in ("/v1/comm/", "/v1/team/", "/.well-known/agent-card.json"):
            assert path in nginx_text
        assert "return 404;" in nginx_text


class TestEnvExample:
    def test_env示例存在且被git跟踪(self) -> None:
        assert ENV_EXAMPLE.is_file()
        gitignore = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
        assert "!.env.example" in gitignore

    @pytest.mark.parametrize(
        "var",
        [
            "POSTGRES_PASSWORD",
            "GITEA_SECRET_KEY",
            "WEBHOOK_SECRET",
            "GITEA_ADMIN_PASS",
            "NGINX_PORT",
            "GITEA_BIND_ADDR",
            "LLM_BASE_URL",
        ],
    )
    def test_env示例覆盖关键变量(self, var: str) -> None:
        text = ENV_EXAMPLE.read_text(encoding="utf-8")
        assert f"{var}=" in text, f".env.example 缺少 {var}"