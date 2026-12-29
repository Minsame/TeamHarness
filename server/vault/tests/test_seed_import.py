"""内置种子规则包的加载、幂等导入与 CLI 入口测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.vault import assets, seeds
from server.vault.asset_meta import split_frontmatter
from server.vault.cli import main
from server.vault.layout import ensure_layout

_FORBIDDEN = ("trae", "豆包", "doubao", "~/.trae-cn", "user_profile.md")


def test_baseline_pack_has_33_clean_rules() -> None:
    rules = seeds.load_seed_rules()
    assert len(rules) == 33
    seed_ids = [rule["meta"]["seed_id"] for rule in rules]
    assert seed_ids == [f"R{index:03d}" for index in range(1, 34)]
    for rule in rules:
        meta = rule["meta"]
        assert meta["status"] == "inferred"
        assert 0.8 <= float(meta["confidence"]) <= 0.95
        assert str(meta["source"]).startswith("import:legacy-baseline@")
        assert rule["body"].strip()
        raw = rule["path"] + rule["body"] + json.dumps(meta, ensure_ascii=False, default=str).lower()
        for marker in _FORBIDDEN:
            assert marker not in raw.lower(), f"{rule['path']} 含禁用字样 {marker}"


def test_import_seed_pack_creates_all_and_is_idempotent(vault_root: Path) -> None:
    ensure_layout(vault_root, account="alice")

    first = seeds.import_seed_pack(vault_root)
    assert first["total"] == 33
    assert first["created"] == 33
    assert first["skipped"] == 0
    assert first["failed"] == 0
    assert first["errors"] == []
    files = sorted((vault_root / "harness/rules").glob("R*.md"))
    assert [path.stem for path in files] == [f"R{index:03d}" for index in range(1, 34)]
    first_meta, first_body = split_frontmatter(files[0].read_text(encoding="utf-8"))
    assert first_meta["seed_id"] == "R001"
    assert first_meta["status"] == "inferred"
    assert first_meta["source"].startswith("import:legacy-baseline@")
    assert "结论" in first_body

    second = seeds.import_seed_pack(vault_root)
    assert second["created"] == 0
    assert second["skipped"] == 33
    assert second["failed"] == 0
    assert len(list((vault_root / "harness/rules").glob("R*.md"))) == 33


def test_import_seed_pack_avoids_existing_rule_id_conflict(vault_root: Path) -> None:
    ensure_layout(vault_root, account="alice")
    manual = assets.add_asset(
        vault_root,
        "rule",
        "手工规则占用 R001，种子导入不能覆盖它。",
        title="手工规则",
        asset_id="R001",
    )
    assert manual["created"] is True

    result = seeds.import_seed_pack(vault_root)
    assert result["created"] == 33
    assert result["failed"] == 0
    first = result["items"][0]
    assert first["seed_id"] == "R001"
    assert first["asset_id"] == "R002"
    assert "手工规则" in (vault_root / "harness/rules/R001.md").read_text(encoding="utf-8")
    meta, _body = split_frontmatter((vault_root / "harness/rules/R002.md").read_text(encoding="utf-8"))
    assert meta["seed_id"] == "R001"
    assert len(list((vault_root / "harness/rules").glob("R*.md"))) == 34


def test_import_seed_pack_marks_duplicate_body_without_seed_id(vault_root: Path) -> None:
    ensure_layout(vault_root, account="alice")
    first_seed = seeds.load_seed_rules()[0]
    assets.add_asset(vault_root, "rule", first_seed["body"], title="手工同文规则")

    result = seeds.import_seed_pack(vault_root)
    first = result["items"][0]
    assert first["seed_id"] == "R001"
    assert first["asset_id"] == "R001"
    assert first["status"] == "skipped"
    assert first["reason"] == "duplicate_body"
    meta, _body = split_frontmatter((vault_root / "harness/rules/R001.md").read_text(encoding="utf-8"))
    assert meta["seed_id"] == "R001"

    second = seeds.import_seed_pack(vault_root)
    assert second["items"][0]["reason"] == "already_imported"
    assert len(list((vault_root / "harness/rules").glob("R*.md"))) == 33


def test_import_seed_pack_rejects_bad_pack_and_uninitialized_vault(tmp_path: Path) -> None:
    with pytest.raises(seeds.SeedImportError):
        seeds.import_seed_pack(tmp_path)
    uninitialized = tmp_path / "empty"
    uninitialized.mkdir()
    with pytest.raises(seeds.SeedImportError, match="骨架"):
        seeds.import_seed_pack(uninitialized)
    with pytest.raises(seeds.SeedImportError):
        seeds.load_seed_rules("../baseline")


def test_cli_seed_import_json_is_idempotent(
    vault_root: Path,
    app_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ensure_layout(vault_root, account="alice")
    assert main(["login", "alice", "--local-root", str(vault_root)]) == 0
    capsys.readouterr()

    code = main(["seed", "import", "--json"])
    first = json.loads(capsys.readouterr().out)
    assert code == 0
    assert first["created"] == 33
    assert first["failed"] == 0

    code = main(["seed", "import", "--json"])
    second = json.loads(capsys.readouterr().out)
    assert code == 0
    assert second["created"] == 0
    assert second["skipped"] == 33