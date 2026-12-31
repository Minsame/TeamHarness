"""生成 Windows 桌面更新包与 `latest.json`。

输入是 PyInstaller COLLECT 输出目录（`personal-vault.exe`、`harness.exe` + `_internal`）；
输出 zip 只包含这三项，避免把本机金库、profile 或缓存发布出去。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tomllib
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ASSET_NAME = "personal-vault-windows.zip"
EXPECTED_EXE = "personal-vault.exe"
CLI_EXE = "harness.exe"
INTERNAL_DIR = "_internal"
DEFAULT_REPO = "Minsame/TeamHarness"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_zip(source_dir: Path, zip_path: Path) -> None:
    exe = source_dir / EXPECTED_EXE
    cli_exe = source_dir / CLI_EXE
    internal = source_dir / INTERNAL_DIR
    if not exe.is_file():
        raise SystemExit(f"缺少可执行文件：{exe}")
    if not cli_exe.is_file():
        raise SystemExit(f"缺少 CLI 可执行文件：{cli_exe}")
    if not internal.is_dir():
        raise SystemExit(f"缺少运行时目录：{internal}")

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(exe, EXPECTED_EXE)
        archive.write(cli_exe, CLI_EXE)
        for file in internal.rglob("*"):
            if file.is_file():
                archive.write(file, f"{INTERNAL_DIR}/{file.relative_to(internal)}")


def pyproject_version(project_root: Path) -> str:
    meta = tomllib.loads((project_root / "pyproject.toml").read_text(encoding="utf-8"))
    return str(meta.get("project", {}).get("version") or "0.0.0")


def main() -> int:
    parser = argparse.ArgumentParser(description="打包 TeamHarness Windows 更新包")
    parser.add_argument("--dist", default="dist/personal-vault", help="PyInstaller COLLECT 输出目录")
    parser.add_argument("--output", default=".", help="zip 与 latest.json 输出目录")
    parser.add_argument("--version", default="", help="覆盖清单版本号；默认读取 pyproject.toml")
    parser.add_argument("--min-client", default="", help="最低兼容客户端版本；默认与当前版本一致")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/name，用于生成 Release 下载链接")
    parser.add_argument("--notes", default="", help="更新说明")
    args = parser.parse_args()

    source_dir = Path(args.dist).resolve()
    output_dir = Path(args.output).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    version = args.version or pyproject_version(Path(__file__).resolve().parents[1])
    min_client = args.min_client or version
    repo = args.repo.strip().rstrip("/")
    release_tag = f"v{version}"
    asset_url = f"https://github.com/{repo}/releases/download/{release_tag}/{ASSET_NAME}"

    zip_path = output_dir / ASSET_NAME
    build_zip(source_dir, zip_path)
    manifest = {
        "version": version,
        "release_tag": release_tag,
        "min_client": min_client,
        "published_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "asset": {
            "name": ASSET_NAME,
            "size": zip_path.stat().st_size,
            "sha256": sha256_file(zip_path),
            "url": asset_url,
        },
        "notes": args.notes,
    }
    manifest_path = output_dir / "latest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"zip": str(zip_path), "manifest": str(manifest_path), "version": version}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
