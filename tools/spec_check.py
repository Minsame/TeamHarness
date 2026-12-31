"""仓库确定性门禁（spec_check）：ruff 静态检查 + 结构约束 + 存量基线 + lint 事件记录。

职责：
- 用 ruff（E4/E7/E9/F）查语法错误、未定义名、未使用导入/变量、重定义等静态问题；
- 结构约束：单文件有效代码行硬上限（存量冻结只降不升）、禁止空 except 块、禁止断点调试残留；
- 只读代码，不改任何文件；仅 --update-baseline 时写基线；
- 有新增违规时，追加到项目本地 `.harness-cache/lint-events.jsonl`（同天同文件同码同行去重）；
  若配置了金库（--vault 或 HARNESS_VAULT_ROOT），再按规则 frontmatter 的 `lint_codes`
  映射把命中规则以 `failed` 事件（source=lint.spec_check）写入金库 rule_events。

用法：
  python tools/spec_check.py                    # 全仓检查
  python tools/spec_check.py --staged           # 只检查暂存的 .py（pre-commit 调用）
  python tools/spec_check.py a.py b.py          # 指定文件
  python tools/spec_check.py --vault <金库>     # 指定金库根目录（默认取 HARNESS_VAULT_ROOT）
  python tools/spec_check.py --update-baseline  # 把当前存量冻结进 .specgate-baseline.json
退出码：0 通过；1 存在新增违规；2 配置或工具错误。
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, NamedTuple

ROOT = Path(__file__).resolve().parent.parent
CONFIG_NAME = ".specgate.json"
RUFF_CHUNK = 40

CODE_FILE_LINES = "FILE_LINES"
CODE_EMPTY_EXCEPT = "SPEC001"
CODE_BREAKPOINT = "SPEC002"

DEFAULT_LINT_EVENTS = ".harness-cache/lint-events.jsonl"
ENV_VAULT_ROOT = "HARNESS_VAULT_ROOT"
LINT_EVENT_SOURCE = "lint.spec_check"


class Violation(NamedTuple):
    rel: str
    code: str
    line: int
    message: str


class SpecCheckError(RuntimeError):
    """配置缺失或工具不可用。"""


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SpecCheckError(f"读取失败：{path}（{exc}）") from exc
    except json.JSONDecodeError as exc:
        raise SpecCheckError(f"JSON 不合法：{path}（{exc}）") from exc
    if not isinstance(data, dict):
        raise SpecCheckError(f"应为 JSON 对象：{path}")
    return data


def load_config(root: Path) -> dict[str, Any]:
    path = root / CONFIG_NAME
    if not path.is_file():
        raise SpecCheckError(f"缺少门禁配置：{path}")
    cfg = _load_json(path)
    cfg.setdefault("ruff_select", ["E4", "E7", "E9", "F"])
    cfg.setdefault("exclude_dirs", [])
    cfg.setdefault("max_effective_lines", {})
    cfg.setdefault("baseline", ".specgate-baseline.json")
    cfg.setdefault("lint_events", DEFAULT_LINT_EVENTS)
    return cfg


def _is_excluded(rel: str, cfg: dict[str, Any]) -> bool:
    parts = rel.replace("\\", "/").split("/")
    return any(part in set(cfg.get("exclude_dirs") or []) for part in parts[:-1])


def _limit_for(rel: str, cfg: dict[str, Any]) -> int:
    limits = cfg.get("max_effective_lines") or {}
    default = int(limits.get("default", 1000))
    parts = rel.replace("\\", "/").split("/")
    name = parts[-1]
    if "tests" in parts[:-1] or name.startswith("test_"):
        return int(limits.get("test", 1500))
    if name.endswith((".html", ".css", ".vue", ".scss")):
        return int(limits.get("style", 1200))
    if "const" in name or "constants" in name:
        return int(limits.get("const", 2000))
    return default


def _effective_lines(text: str) -> int:
    count = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        count += 1
    return count


def _ast_violations(rel: str, text: str) -> list[Violation]:
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError:
        return []  # 语法错误由 ruff 的 E9 报出
    found: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Try, getattr(ast, "TryStar", ast.Try))):
            for handler in node.handlers:
                body = handler.body
                empty_pass = len(body) == 1 and isinstance(body[0], ast.Pass)
                empty_ellipsis = (
                    len(body) == 1
                    and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and body[0].value.value is Ellipsis
                )
                if empty_pass or empty_ellipsis:
                    found.append(
                        Violation(rel, CODE_EMPTY_EXCEPT, handler.lineno, "空 except 块（禁止静默吞异常）")
                    )
        elif isinstance(node, ast.Call):
            func = node.func
            is_breakpoint = isinstance(func, ast.Name) and func.id == "breakpoint"
            is_set_trace = (
                isinstance(func, ast.Attribute)
                and func.attr == "set_trace"
                and isinstance(func.value, ast.Name)
                and func.value.id == "pdb"
            )
            if is_breakpoint or is_set_trace:
                found.append(Violation(rel, CODE_BREAKPOINT, node.lineno, "断点调试残留（breakpoint/pdb.set_trace）"))
    return found


def _ruff_violations(root: Path, rels: list[str], cfg: dict[str, Any]) -> list[Violation]:
    select = ",".join(str(code) for code in cfg.get("ruff_select") or [])
    found: list[Violation] = []
    for start in range(0, len(rels), RUFF_CHUNK):
        chunk = rels[start : start + RUFF_CHUNK]
        command = [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--no-cache",
            "--output-format",
            "json",
            "--select",
            select,
            "--",
            *chunk,
        ]
        proc = subprocess.run(command, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode not in (0, 1):
            raise SpecCheckError(f"ruff 执行失败（退出码 {proc.returncode}）：{proc.stderr.strip()[:400]}")
        if "No module named ruff" in proc.stderr:
            raise SpecCheckError("未安装 ruff：在 .venv 执行 uv pip install ruff")
        if not proc.stdout.strip():
            continue
        try:
            items = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise SpecCheckError(f"ruff 输出无法解析：{exc}") from exc
        for item in items:
            raw = str(item.get("filename") or "")
            try:
                rel = Path(raw).resolve().relative_to(root).as_posix()
            except ValueError:
                rel = raw.replace("\\", "/")
            location = item.get("location") or {}
            found.append(
                Violation(
                    rel,
                    str(item.get("code") or "RUFF"),
                    int(location.get("row") or 0),
                    str(item.get("message") or ""),
                )
            )
    return found


def collect_violations(
    root: Path, rels: list[str], cfg: dict[str, Any], *, with_lines: bool = True
) -> tuple[list[Violation], dict[str, int]]:
    """返回（规则违规，被检查文件的有效代码行数）。"""
    violations: list[Violation] = []
    line_counts: dict[str, int] = {}
    py_rels: list[str] = []
    for rel in rels:
        path = root / rel
        if path.suffix.lower() != ".py" or not path.is_file():
            continue
        py_rels.append(rel)
        text = path.read_text(encoding="utf-8", errors="replace")
        violations.extend(_ast_violations(rel, text))
        if with_lines:
            line_counts[rel] = _effective_lines(text)
    violations.extend(_ruff_violations(root, py_rels, cfg))
    return violations, line_counts


def _count_by_key(violations: Iterable[Violation]) -> Counter[str]:
    counter: Counter[str] = Counter()
    for item in violations:
        counter[f"{item.rel}|{item.code}"] += 1
    return counter


def _load_baseline(root: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    path = root / str(cfg.get("baseline") or ".specgate-baseline.json")
    if not path.is_file():
        return {"version": 1, "counts": {}, "max_lines": {}}
    data = _load_json(path)
    data.setdefault("version", 1)
    data.setdefault("counts", {})
    data.setdefault("max_lines", {})
    return data


def evaluate(
    root: Path,
    rels: list[str],
    cfg: dict[str, Any],
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """计算当前违规与基线之差；返回新违规列表与需要展示的汇总。"""
    baseline = baseline if baseline is not None else _load_baseline(root, cfg)
    violations, line_counts = collect_violations(root, rels, cfg)
    current = _count_by_key(violations)
    allowed_counts: dict[str, int] = dict(baseline.get("counts") or {})
    new_violations: list[Violation] = []
    seen: Counter[str] = Counter()
    for item in violations:
        key = f"{item.rel}|{item.code}"
        seen[key] += 1
        if seen[key] > int(allowed_counts.get(key, 0)):
            new_violations.append(item)

    baseline_lines: dict[str, int] = dict(baseline.get("max_lines") or {})
    new_line_violations: list[Violation] = []
    over_limit: dict[str, int] = {}
    for rel, count in line_counts.items():
        limit = _limit_for(rel, cfg)
        allowed = max(limit, int(baseline_lines.get(rel, 0)))
        if count > allowed:
            over_limit[rel] = count
            new_line_violations.append(
                Violation(rel, CODE_FILE_LINES, 0, f"有效代码行 {count} 超过上限 {allowed}（标准上限 {limit}）")
            )
        elif count > limit:
            over_limit[rel] = count

    return {
        "violations": violations,
        "counts": dict(current),
        "line_counts": line_counts,
        "over_limit": over_limit,
        "new_violations": new_violations + new_line_violations,
        "baseline": baseline,
    }


def update_baseline(root: Path, rels: list[str], cfg: dict[str, Any]) -> Path:
    violations, line_counts = collect_violations(root, rels, cfg)
    payload = {
        "version": 1,
        "counts": dict(sorted(_count_by_key(violations).items())),
        "max_lines": {
            rel: count for rel, count in sorted(line_counts.items()) if count > _limit_for(rel, cfg)
        },
    }
    path = root / str(cfg.get("baseline") or ".specgate-baseline.json")
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _frontmatter_lines(text: str) -> list[str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return []
    stop = len(lines)
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            stop = index
            break
    return lines[1:stop]


def _parse_lint_codes(lines: list[str]) -> list[str]:
    """从 frontmatter 行里解析 lint_codes（支持行内 [A, B] 与块列表 - A）。"""
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("lint_codes:"):
            continue
        rest = stripped[len("lint_codes:"):].strip()
        if rest.startswith("[") and rest.endswith("]"):
            raw_items = rest[1:-1].split(",")
        elif rest:
            raw_items = [rest]
        else:
            raw_items = []
            for follow in lines[index + 1:]:
                follow_stripped = follow.strip()
                if not follow_stripped.startswith("-"):
                    break
                raw_items.append(follow_stripped[1:])
        codes: list[str] = []
        for item in raw_items:
            code = item.strip().strip("'\"").strip()
            if code and code not in codes:
                codes.append(code)
        return codes
    return []


def load_rule_lint_codes(vault_root: Path) -> dict[str, list[str]]:
    """扫描金库 harness/rules/*.md 的 lint_codes，返回大写规则码 -> 规则 ID 列表。"""
    rules_dir = Path(vault_root) / "harness" / "rules"
    mapping: dict[str, list[str]] = {}
    if not rules_dir.is_dir():
        return mapping
    for path in sorted(rules_dir.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SpecCheckError(f"读取规则失败：{path}（{exc}）") from exc
        for code in _parse_lint_codes(_frontmatter_lines(text)):
            bucket = mapping.setdefault(code.upper(), [])
            if path.stem not in bucket:
                bucket.append(path.stem)
    return mapping


def lint_events_path(root: Path, cfg: dict[str, Any]) -> Path:
    raw = str(cfg.get("lint_events") or DEFAULT_LINT_EVENTS)
    path = Path(raw)
    return path if path.is_absolute() else root / path


def append_lint_events(
    root: Path,
    violations: Iterable[Violation],
    cfg: dict[str, Any],
    rule_map: dict[str, list[str]] | None = None,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """把新增违规追加到项目本地 lint 事件文件；同天同文件同码同行只记一次。"""
    stamp = (now or datetime.now().astimezone()).isoformat(timespec="seconds")
    day = stamp[:10]
    path = lint_events_path(root, cfg)
    seen: set[tuple[str, str, str, int]] = set()
    if path.is_file():
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SpecCheckError(f"读取 lint 事件失败：{path}（{exc}）") from exc
        for line in text.splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                key = (
                    str(item.get("ts") or "")[:10],
                    str(item.get("rel") or ""),
                    str(item.get("code") or ""),
                    int(item.get("line") or 0),
                )
                seen.add(key)
    records: list[dict[str, Any]] = []
    for item in violations:
        key = (day, item.rel, item.code, item.line)
        if key in seen:
            continue
        seen.add(key)
        rule_ids = list((rule_map or {}).get(item.code.upper(), []))
        records.append(
            {"ts": stamp, "code": item.code, "rel": item.rel, "line": item.line, "rule_ids": rule_ids}
        )
    if not records:
        return []
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        raise SpecCheckError(f"写入 lint 事件失败：{path}（{exc}）") from exc
    return records


def record_rule_events(root: Path, vault_root: Path, records: Iterable[dict[str, Any]]) -> int:
    """按记录的 rule_ids 写金库 rule_events 的 failed 事件（source=lint.spec_check），返回写入条数。"""
    mapped = [record for record in records if record.get("rule_ids")]
    if not mapped:
        return 0
    package_root = str(Path(__file__).resolve().parent.parent)
    if package_root not in sys.path:
        sys.path.insert(0, package_root)
    try:
        from server.vault import rule_events
    except ImportError as exc:
        raise SpecCheckError(f"无法导入规则事件模块：{exc}") from exc
    project = root.name[:80]
    count = 0
    try:
        for record in mapped:
            note = f"{record['code']} {record['rel']}:{record['line']}"[:240]
            for rule_id in record["rule_ids"]:
                rule_events.record_event(
                    vault_root,
                    str(rule_id),
                    rule_events.EVENT_FAILED,
                    project=project,
                    source=LINT_EVENT_SOURCE,
                    note=note,
                )
                count += 1
    except (rule_events.RuleEventError, OSError) as exc:
        raise SpecCheckError(f"写入金库规则事件失败：{exc}") from exc
    return count


def resolve_vault_root(explicit: str = "") -> tuple[Path | None, str]:
    """解析金库根目录（显式参数 > HARNESS_VAULT_ROOT），返回（路径或 None, 原因）。"""
    raw = (explicit or os.environ.get(ENV_VAULT_ROOT) or "").strip()
    if not raw:
        return None, "未配置金库（--vault / HARNESS_VAULT_ROOT）"
    path = Path(raw).expanduser()
    if not path.is_dir():
        return None, f"金库目录不存在：{raw}"
    return path, ""


def _record_lint_feedback(root: Path, violations: list[Violation], cfg: dict[str, Any], explicit_vault: str) -> None:
    vault, reason = resolve_vault_root(explicit_vault)
    rule_map = load_rule_lint_codes(vault) if vault else {}
    records = append_lint_events(root, violations, cfg, rule_map)
    rule_count = 0
    if vault and records:
        try:
            rule_count = record_rule_events(root, vault, records)
        except SpecCheckError as exc:
            print(f"spec_check 警告：规则事件未写入（本地事件已记录）：{exc}", file=sys.stderr)
    message = f"lint 事件已记录：本地 {len(records)} 条（{lint_events_path(root, cfg)}）"
    if vault:
        message += f"，金库规则事件 {rule_count} 条（{vault}）"
    else:
        message += f"；{reason}，跳过规则库事件"
    print(message)


def all_python_files(root: Path, cfg: dict[str, Any]) -> list[str]:
    rels: list[str] = []
    for path in sorted(root.rglob("*.py")):
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            continue
        if _is_excluded(rel, cfg) or not path.is_file():
            continue
        rels.append(rel)
    return rels


def staged_python_files(root: Path, cfg: dict[str, Any]) -> list[str]:
    proc = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "--", "*.py"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise SpecCheckError(f"读取暂存文件失败：{proc.stderr.strip()[:300]}")
    rels: list[str] = []
    for line in proc.stdout.splitlines():
        rel = line.strip().replace("\\", "/")
        if rel.endswith(".py") and not _is_excluded(rel, cfg) and (root / rel).is_file():
            rels.append(rel)
    return sorted(set(rels))


def _print_report(result: dict[str, Any], checked: int) -> None:
    new_items: list[Violation] = result["new_violations"]
    if not new_items:
        print(f"spec_check 通过：检查 {checked} 个 .py，无新增违规（存量 {len(result['violations'])} 条已冻结在基线）。")
        return
    print(f"spec_check 未通过：检查 {checked} 个 .py，新增 {len(new_items)} 条违规：")
    for item in new_items[:80]:
        where = f"{item.rel}:{item.line}" if item.line else item.rel
        print(f"  {where}  [{item.code}] {item.message}")
    if len(new_items) > 80:
        print(f"  ... 其余 {len(new_items) - 80} 条省略")
    print("修复后重跑；确属存量误报时由人工复核后执行 --update-baseline。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TeamHarness 确定性门禁（ruff + 结构约束 + 存量基线）")
    parser.add_argument("paths", nargs="*", help="要检查的 .py 路径（默认全仓）")
    parser.add_argument("--staged", action="store_true", help="只检查 git 暂存的 .py 文件")
    parser.add_argument("--update-baseline", action="store_true", help="把当前存量写入基线文件")
    parser.add_argument(
        "--vault",
        default="",
        help="金库根目录（覆盖 HARNESS_VAULT_ROOT）：读取规则 lint_codes 并写入规则事件",
    )
    args = parser.parse_args(argv)

    root = ROOT
    try:
        cfg = load_config(root)
        if args.paths:
            rels = []
            for raw in args.paths:
                path = Path(raw)
                path = path if path.is_absolute() else (Path.cwd() / path)
                rel = path.resolve().relative_to(root).as_posix()
                if not _is_excluded(rel, cfg):
                    rels.append(rel)
        elif args.staged and not args.update_baseline:
            rels = staged_python_files(root, cfg)
        else:
            rels = all_python_files(root, cfg)

        if args.update_baseline:
            if not rels:
                print("spec_check：没有可写入基线的 Python 文件。")
                return 0
            path = update_baseline(root, rels, cfg)
            print(f"spec_check 基线已更新：{path}（{len(rels)} 个 .py）")
            return 0

        if not rels:
            print("spec_check 通过：没有需要检查的 .py 文件。")
            return 0
        result = evaluate(root, rels, cfg)
        _print_report(result, len(rels))
        if result["new_violations"]:
            _record_lint_feedback(root, result["new_violations"], cfg, args.vault)
        return 0 if not result["new_violations"] else 1
    except SpecCheckError as exc:
        print(f"spec_check 错误：{exc}", file=sys.stderr)
        return 2
    except ModuleNotFoundError as exc:
        print(f"spec_check 错误：{exc}（先在 .venv 安装 ruff：uv pip install ruff）", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
