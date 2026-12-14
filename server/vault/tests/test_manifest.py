"""manifest 与 adopt 的测试。

重点覆盖裁决表的五个分支：新增、跳过、被合并（aliases）、普通变更进 pending、
本地独有不动。这五条一旦有分支走错，结果要么是丢规则，要么是重复入库。
"""

from __future__ import annotations

import json
from pathlib import Path

from server.vault.manifest import (
    MANIFEST_RELPATH,
    AdoptResult,
    Manifest,
    ManifestEntry,
    adopt,
    compute_hash,
    load_manifest,
    scan_local,
    write_manifest,
)


def _entry(asset_id: str, content: str, **kwargs) -> ManifestEntry:
    """构造一条清单条目，hash 由正文现算。"""
    return ManifestEntry(
        asset_id=asset_id,
        content=content,
        content_hash=compute_hash(content),
        **kwargs,
    )


def _seed_asset(root: Path, rel: str, content: str) -> Path:
    """在 vault 里放一个资产文件。"""
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    return target


# ---------------------------------------------------------------------------
# 指纹与清单读写
# ---------------------------------------------------------------------------


def test_hash_is_stable_and_sensitive() -> None:
    """指纹对同一内容稳定，对内容变化敏感。"""
    assert compute_hash("abc") == compute_hash("abc")
    assert compute_hash("abc") != compute_hash("abd")
    # 16 位十六进制，足够做等值比较
    assert len(compute_hash("abc")) == 16


def test_manifest_roundtrip(tmp_path: Path) -> None:
    """写出再读回，字段不丢。"""
    manifest = Manifest(
        batch_id="b1",
        source_commit="abc123",
        prompt_version="p3",
        entries=[
            _entry(
                "R055",
                "# R055 合并规则\n",
                aliases=["G001", "G007"],
                contributors=["dev-a", "dev-b"],
                project="",
                title="跨设备复现的合并规则",
            )
        ],
    )
    path = write_manifest(manifest, tmp_path / MANIFEST_RELPATH)

    loaded = load_manifest(path)

    assert loaded is not None
    assert loaded.batch_id == "b1"
    assert loaded.source_commit == "abc123"
    assert loaded.prompt_version == "p3"
    entry = loaded.entries[0]
    assert entry.asset_id == "R055"
    assert entry.aliases == ["G001", "G007"]
    assert entry.contributors == ["dev-a", "dev-b"]
    assert entry.resolved_hash() == compute_hash("# R055 合并规则\n")


def test_load_missing_manifest_returns_none(tmp_path: Path) -> None:
    """没有清单是正常状态（首次同步），不该当成错误。"""
    assert load_manifest(tmp_path / "nope.json") is None


def test_load_broken_manifest_raises(tmp_path: Path) -> None:
    """清单损坏必须报出来，否则客户端会静默认为无事可做。"""
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")

    try:
        load_manifest(bad)
    except ValueError as exc:
        assert "解析失败" in str(exc)
    else:
        raise AssertionError("损坏的清单应当抛 ValueError")


def test_entry_path_defaults() -> None:
    """未指定路径时按 kind 与 project 推导落盘位置。"""
    global_rule = ManifestEntry(asset_id="R041", kind="rule")
    assert global_rule.resolved_path() == "harness/rules/R041.md"

    project_gotcha = ManifestEntry(asset_id="G001", kind="gotcha", project="demo")
    assert project_gotcha.resolved_path() == "projects/demo/gotchas/G001.md"

    project_scenario = ManifestEntry(asset_id="S0001", kind="scenario", project="demo")
    assert project_scenario.resolved_path() == "projects/demo/scenarios/S0001.md"


# ---------------------------------------------------------------------------
# 本地扫描
# ---------------------------------------------------------------------------


def test_scan_local_covers_three_layers(vault_root: Path) -> None:
    """扫描要覆盖顶层规则与各项目内的规则/踩坑/场景。

    键是限定 ID（项目/短 ID），因为短 ID 只在项目内唯一。
    """
    _seed_asset(vault_root, "harness/rules/R041.md", "# R041\n")
    _seed_asset(vault_root, "projects/demo/rules/R100.md", "# R100\n")
    _seed_asset(vault_root, "projects/demo/gotchas/G001.md", "# G001\n")
    _seed_asset(vault_root, "projects/demo/scenarios/S0001.md", "# S0001\n")

    assets = scan_local(vault_root)

    assert set(assets) == {"R041", "demo/R100", "demo/G001", "demo/S0001"}
    assert assets["demo/G001"].rel_path == "projects/demo/gotchas/G001.md"
    assert assets["demo/G001"].asset_id == "G001"
    assert assets["demo/G001"].kind == "gotcha"
    assert assets["demo/G001"].project == "demo"


def test_scan_local_keeps_same_id_across_projects(vault_root: Path) -> None:
    """两个项目各有一条 R001，必须都被扫到，不能互相覆盖。

    这是真实形态：项目内规则编号各自从 1 开始，同名是常态。
    早先直接用短 ID 当 dict 键，后写入的会顶掉先写入的，夜间批因此漏看资产。
    """
    _seed_asset(vault_root, "projects/alpha/rules/R001.md", "# alpha R001\n")
    _seed_asset(vault_root, "projects/beta/rules/R001.md", "# beta R001\n")

    assets = scan_local(vault_root)

    assert set(assets) == {"alpha/R001", "beta/R001"}
    assert assets["alpha/R001"].content_hash != assets["beta/R001"].content_hash


# ---------------------------------------------------------------------------
# 合入裁决
# ---------------------------------------------------------------------------


def test_adopt_adds_new_asset(vault_root: Path) -> None:
    """本地没有 → 直接新增。"""
    manifest = Manifest(batch_id="b1", entries=[_entry("R050", "# R050 新规则\n")])

    result = adopt(vault_root, manifest)

    assert result.ok
    assert result.added == ["R050"]
    written = vault_root / "harness" / "rules" / "R050.md"
    assert written.read_text(encoding="utf-8") == "# R050 新规则\n"


def test_adopt_skips_identical(vault_root: Path) -> None:
    """指纹相同 → 跳过，不动文件。"""
    _seed_asset(vault_root, "harness/rules/R050.md", "# R050\n")
    manifest = Manifest(entries=[_entry("R050", "# R050\n")])

    result = adopt(vault_root, manifest)

    assert result.skipped == ["R050"]
    assert result.added == []


def test_adopt_puts_ordinary_change_into_pending(vault_root: Path) -> None:
    """本地改过、清单也改过 → 进 pending，不覆盖。

    M2 还没有模型判定，所以这里保守落队列；M3 接上模型后由 confidence 决定。
    """
    _seed_asset(vault_root, "harness/rules/R050.md", "# R050 本地版本\n")
    manifest = Manifest(entries=[_entry("R050", "# R050 清单版本\n")])

    result = adopt(vault_root, manifest)

    assert result.pending == ["R050"]
    # 本地内容原样保留
    text = (vault_root / "harness" / "rules" / "R050.md").read_text(encoding="utf-8")
    assert "本地版本" in text
    # 待确认条目落盘，人能看见
    pending_file = vault_root / "distilled" / "pending" / "R050.json"
    assert pending_file.is_file()
    payload = json.loads(pending_file.read_text(encoding="utf-8"))
    assert payload["asset_id"] == "R050"
    assert "需确认" in payload["_pending_reason"]


def test_adopt_merges_via_alias(vault_root: Path) -> None:
    """本机 ID 出现在 aliases 里 → 视为被合并：替换成新规则并删掉旧文件。"""
    _seed_asset(vault_root, "projects/demo/gotchas/G001.md", "# G001 家用机的坑\n")
    manifest = Manifest(
        entries=[
            _entry(
                "R055",
                "# R055 合并后的规则\n",
                aliases=["G001"],
                contributors=["dev-a", "dev-b"],
            )
        ]
    )

    result = adopt(vault_root, manifest)

    assert any("R055" in item for item in result.replaced)
    # 新规则落盘
    assert (vault_root / "harness" / "rules" / "R055.md").is_file()
    # 旧文件删掉，否则注入时同一条规则会出现两次
    assert not (vault_root / "projects" / "demo" / "gotchas" / "G001.md").exists()
    # 删之前留了备份
    backups = list((vault_root / "distilled" / "backup").rglob("G001.md"))
    assert backups, "被合并的旧文件应当留一份备份"


def test_adopt_keeps_local_only_assets(vault_root: Path) -> None:
    """本地有、清单没有 → 不动（本地新增尚未上报）。"""
    _seed_asset(vault_root, "harness/rules/R900.md", "# R900 本地新增\n")
    manifest = Manifest(entries=[_entry("R055", "# R055\n")])

    result = adopt(vault_root, manifest)

    assert result.local_only == ["R900"]
    assert (vault_root / "harness" / "rules" / "R900.md").is_file()


def test_adopt_dry_run_writes_nothing(vault_root: Path) -> None:
    """预演不写文件、不建 pending。"""
    manifest = Manifest(entries=[_entry("R050", "# R050\n")])

    result = adopt(vault_root, manifest, dry_run=True)

    assert result.dry_run
    assert result.added == ["R050"]
    assert not (vault_root / "harness" / "rules" / "R050.md").exists()
    assert not (vault_root / "distilled").exists()


def test_adopt_errors_on_missing_content(vault_root: Path) -> None:
    """清单条目缺正文时记错误，不写空文件。"""
    manifest = Manifest(entries=[ManifestEntry(asset_id="R050", content="")])

    result = adopt(vault_root, manifest)

    assert not result.ok
    assert any("缺少正文" in err for err in result.errors)
    assert not (vault_root / "harness" / "rules" / "R050.md").exists()


def test_adopt_no_backup_flag(vault_root: Path) -> None:
    """关掉备份时不产生 backup 目录，但旧文件仍会被删。"""
    _seed_asset(vault_root, "projects/demo/gotchas/G001.md", "# G001\n")
    manifest = Manifest(entries=[_entry("R055", "# R055\n", aliases=["G001"])])

    adopt(vault_root, manifest, backup=False)

    assert not (vault_root / "distilled" / "backup").exists()
    assert not (vault_root / "projects" / "demo" / "gotchas" / "G001.md").exists()


def test_adopt_result_ok_property() -> None:
    """有错误时 ok 为假。"""
    assert AdoptResult().ok is True
    failed = AdoptResult()
    failed.errors.append("boom")
    assert failed.ok is False