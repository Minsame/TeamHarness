"""提示词外置与版本化。

提示词默认稿写在代码里兜底，用户可在 vault 的 `.teamharness/prompts/<name>.md`
里覆盖，改提示词不需要改代码或重新打包。文件格式：

    ---
    name: rule-validate
    prompt_version: rule-validate-v2
    ---
    提示词正文，支持 {{variable}} 占位符

读取规则：vault 文件存在且正文非空就用 vault 版本；否则退回内置默认稿。
版本号会随验收/预升维结果一起落盘，方便回放对比改了哪版提示词。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from server.vault.asset_meta import split_frontmatter

PROMPTS_DIR_RELPATH = ".teamharness/prompts"

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")

PROMPT_DEV_PRE_DISTILL = "dev-pre-distill"
PROMPT_RULE_VALIDATE = "rule-validate"
PROMPT_BEHAVIOR_JUDGE = "behavior-judge"
PROMPT_SUBAGENT_BEHAVIOR = "subagent-behavior"


class PromptError(ValueError):
    """提示词名称或文件不合法。"""


@dataclass(frozen=True)
class PromptTemplate:
    """加载后的提示词模板。"""

    name: str
    version: str
    text: str
    source: str  # vault / builtin


_DEV_PRE_DISTILL_VERSION = "dev-pre-distill-v1"
_DEV_PRE_DISTILL_TEXT = """你是开发侧的个人金库预升维助手。输入是开发过程中出现的错误、用户纠正或踩坑记录，以及所在项目与模块上下文。
你的任务是做一次「贴合项目的一次升维」，而不是照抄原话：
- 保留定位问题所需的上下文（模块、接口、约束、复现步骤），但不要写死具体文件路径、变量名或一次性需求编号；
- 提炼成同类问题可复用的表述，同时给出 scope 假设（如 project:demo、python、api、code-review），并说明哪些条件下应扩大或收紧范围；
- 证据不足或只是偶发问题时，宁可把 scope 收窄并降低 confidence；
- 不要编造未出现的文件、错误码、接口或结论。
只输出 JSON，不要解释性文字。"""

_RULE_VALIDATE_VERSION = "rule-validate-v1"
_RULE_VALIDATE_TEXT = """你是个人金库服务端的规则验收员。你看不到项目完整细节，只看到开发端提交的一条候选资产（含预升维表述、场景、证据摘要、scope 假设）。
请站在「其它任务/其它会话里注入这条规则是否真的有用」的角度判断：
1. generalizable：是否包含可复用经验，既不过度具体（只对一次任务成立），也不过度空泛（无法指导行动）；
2. scope_fit：scope 是过宽（overbroad）、合适（fit）还是过窄（narrow），并给出 suggested_scope；
3. misleading_risk：注入提示词后误导模型的风险（low / medium / high）；
4. verdict：confirm（可直接晋级为 confirmed）/ narrow（收紧 scope 后再验）/ reject（重复、错误、空泛或高误导风险，驳回标 deprecated）；
5. probes：仅当 verdict 为 confirm 时，给出 1~2 个「带规则 vs 不带规则」对照测试场景，每个包含 scenario（给助手的任务或问题）与 expected（带规则时应表现出的正确行为，不要直接抄规则原文）。
拿不准就降低 confidence，不要为了显得确定而抬高。
只输出 JSON，不要解释性文字。"""

_BEHAVIOR_JUDGE_VERSION = "behavior-judge-v1"
_BEHAVIOR_JUDGE_TEXT = """你在做「带规则 vs 不带规则」的对照验收。输入是同一测试场景下两份助手回答：A 为不带规则，B 为带规则，以及期望行为 expected。
判断 B 相对 A 是否更符合期望，并且没有生搬硬套规则或引入误导。
verdict 只能取：
- helpful：B 明显更符合期望且无副作用
- neutral：两者无明显差异，或差异无法判断
- misleading：B 被规则带偏、答非所问或错误套用规则
只输出 JSON，不要解释性文字。"""

_SUBAGENT_BEHAVIOR_VERSION = "subagent-behavior-v1"
_SUBAGENT_BEHAVIOR_TEXT = """你是独立执行任务的编程助手。请根据下面给出的场景，自行查看代码仓库与相关资料，给出你的判断或操作建议。
不要猜测出题意图，不要假设存在某条必须遵守的规则；如果发现信息不足，请说明还需要什么。
只输出你的判断与依据，不要解释任务背景。"""

BUILTIN_PROMPTS: dict[str, dict[str, str]] = {
    PROMPT_DEV_PRE_DISTILL: {
        "version": _DEV_PRE_DISTILL_VERSION,
        "text": _DEV_PRE_DISTILL_TEXT,
    },
    PROMPT_RULE_VALIDATE: {
        "version": _RULE_VALIDATE_VERSION,
        "text": _RULE_VALIDATE_TEXT,
    },
    PROMPT_BEHAVIOR_JUDGE: {
        "version": _BEHAVIOR_JUDGE_VERSION,
        "text": _BEHAVIOR_JUDGE_TEXT,
    },
    PROMPT_SUBAGENT_BEHAVIOR: {
        "version": _SUBAGENT_BEHAVIOR_VERSION,
        "text": _SUBAGENT_BEHAVIOR_TEXT,
    },
}


def prompt_path(root: Path | str, name: str) -> Path:
    """返回提示词在 vault 里的覆盖文件路径。"""
    if not _NAME_RE.match(str(name or "")):
        raise PromptError(f"提示词名称不合法：{name!r}")
    return Path(root) / PROMPTS_DIR_RELPATH / f"{name}.md"


def prompt_file_content(name: str) -> str:
    """生成写入 vault 的默认提示词文件内容（frontmatter + 正文）。"""
    builtin = BUILTIN_PROMPTS.get(name)
    if builtin is None:
        raise PromptError(f"未知内置提示词：{name!r}")
    meta: dict[str, Any] = {
        "name": name,
        "prompt_version": builtin["version"],
    }
    head = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).rstrip("\n")
    return f"---\n{head}\n---\n{builtin['text'].strip()}\n"


def load_prompt(root: Path | str | None, name: str) -> PromptTemplate:
    """加载提示词：优先 vault 覆盖文件，缺失或损坏时退回内置默认稿。"""
    builtin = BUILTIN_PROMPTS.get(name)
    if builtin is None:
        raise PromptError(f"未知提示词：{name!r}")
    if root:
        path = prompt_path(root, name)
        if path.is_file():
            try:
                raw = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                raw = ""
            meta, body = split_frontmatter(raw)
            text = body.strip()
            if text:
                version = str(meta.get("prompt_version") or "").strip() or f"{name}-vault"
                return PromptTemplate(name=name, version=version, text=text, source="vault")
    return PromptTemplate(
        name=name,
        version=builtin["version"],
        text=builtin["text"].strip(),
        source="builtin",
    )


def render_prompt(text: str, variables: dict[str, Any] | None = None) -> str:
    """替换 `{{name}}` 占位符；未提供的占位符保持原样，便于发现漏传。"""
    if not variables:
        return text

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in variables:
            return match.group(0)
        value = variables[key]
        if value is None:
            return ""
        if isinstance(value, (list, tuple)):
            return "、".join(str(item) for item in value)
        return str(value)

    return _PLACEHOLDER_RE.sub(_replace, text)


__all__ = [
    "BUILTIN_PROMPTS",
    "PROMPTS_DIR_RELPATH",
    "PROMPT_BEHAVIOR_JUDGE",
    "PROMPT_DEV_PRE_DISTILL",
    "PROMPT_RULE_VALIDATE",
    "PROMPT_SUBAGENT_BEHAVIOR",
    "PromptError",
    "PromptTemplate",
    "load_prompt",
    "prompt_file_content",
    "prompt_path",
    "render_prompt",
]