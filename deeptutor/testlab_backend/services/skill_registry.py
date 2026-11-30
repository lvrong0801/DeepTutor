"""测试平台各 Agent 技能注册表(扫盘驱动)

每个 agent 的技能 = DeepTutor 仓库 `.claude/skills/<group>/` 下真实存在的
SKILL.md(支持两种形态):
  - `<group>/<name>/SKILL.md`       (普通分组技能)
  - `<group>/SKILL.md`              (组级单文件技能,如 .claude/skills/android/SKILL.md)
                                     这种情况视 skill name = group 名

slug 统一为 `<group>/<name>`;组级单文件的 slug 为 `<group>/<group>`。

开关状态放在 `<group>/.skills-disabled.json`,键是被禁用的 skill name 列表;
find_skill_text 读取前会先查这个文件——禁用即返回 None,pipeline 会按"文件
缺失跳过"的正常路径走,不会炸。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

# DeepTutor 仓库根(= .claude 的父目录);testlab_backend/services/ → 上溯 3 级
_REPO_ROOT = Path(__file__).resolve().parents[3]
_SKILLS_BASE = _REPO_ROOT / ".claude" / "skills"

# 同步进来的副本标记文件(参见 skill_store_service.SYNC_MARKER);
# 扫盘时视为"非平台原生"技能,为了在绑定功能做精确清理,不在 registry 列出
_SYNC_MARKER = ".skill-origin.json"

# graph 名 → {label, group}
# group 即 .claude/skills/ 下的子目录名;同一 group 只能被一个 agent 拥有
AGENT_SKILL_TARGETS: dict[str, dict[str, str]] = {
    "chat_agent":             {"label": "测试顾问",   "group": "chat"},
    "testcase_generator_agent":{"label": "测试用例",   "group": "testcase"},
    "api_agent":              {"label": "API 测试",    "group": "api"},
    "web_agent":              {"label": "Web 测试",    "group": "web_mcp"},
    "web_cli_agent":          {"label": "Web CLI",    "group": "web_cli"},
    "perf_agent":             {"label": "性能测试",   "group": "perf"},
    "perf_llm_agent":         {"label": "大模型性能", "group": "perf_llm"},
    "perf_business_agent":    {"label": "业务性能",   "group": "perf_business"},
    "scheduler_agent":        {"label": "定时任务",   "group": "scheduler"},
    "infra_agent":            {"label": "工具库",     "group": "infra"},
    "android_agent":          {"label": "APP 测试",    "group": "android"},
    "security_agent":         {"label": "渗透测试",   "group": "security"},
}

_GROUP_TO_AGENT: dict[str, str] = {
    v["group"]: k for k, v in AGENT_SKILL_TARGETS.items()
}


@dataclass(frozen=True, slots=True)
class AgentInfo:
    agent: str
    label: str
    group: str


def all_agents() -> list[AgentInfo]:
    """返回所有声明的 agent(含磁盘上暂无技能目录的)"""
    return [
        AgentInfo(agent=name, label=info["label"], group=info["group"])
        for name, info in AGENT_SKILL_TARGETS.items()
    ]


def agent_spec(agent: str) -> AgentInfo | None:
    info = AGENT_SKILL_TARGETS.get(agent)
    if info is None:
        return None
    return AgentInfo(agent=agent, label=info["label"], group=info["group"])


def group_agent(group: str) -> str | None:
    return _GROUP_TO_AGENT.get(group)


def group_dir(group: str) -> Path:
    return _SKILLS_BASE / group


def disabled_file(group: str) -> Path:
    return group_dir(group) / ".skills-disabled.json"


def read_disabled_names(group: str) -> set[str]:
    """读取 <group>/.skills-disabled.json 的被禁用 skill name 列表"""
    path = disabled_file(group)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    if isinstance(data, dict):
        names = data.get("disabled")
        if isinstance(names, list):
            return {str(n) for n in names if n}
    return set()


def _write_disabled(group: str, names: set[str]) -> None:
    path = disabled_file(group)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"disabled": sorted(names)}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _parse_frontmatter(text: str) -> dict:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
    if not m:
        return {}
    try:
        data = yaml.safe_load(m.group(1))
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _skill_description(skill_md: Path) -> str | None:
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    desc = _parse_frontmatter(text).get("description")
    return str(desc).strip() if desc else None


def _skill_source_url(skill_md: Path) -> str | None:
    """读 .skill-source.json(Git 安装时写入) → 该技能的来源 git 地址"""
    meta = skill_md.parent / ".skill-source.json"
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    url = data.get("source_url")
    return str(url) if url else None


def scan_group_skills(group: str) -> list[tuple[str, Path]]:
    """扫 .claude/skills/<group>/ 下的所有 SKILL.md。返回 [(name, skill_md_path), ...]

    - `<group>/<name>/SKILL.md`  → name = 子目录名
    - `<group>/SKILL.md`         → name = group(组目录自身即技能)
    排除带 _SYNC_MARKER 印记的目录(那是绑定同步进来的,不算平台原生)。
    """
    out: list[tuple[str, Path]] = []
    base = group_dir(group)
    if not base.is_dir():
        return out
    # 组级单文件技能
    single = base / "SKILL.md"
    if single.is_file() and not (base / _SYNC_MARKER).is_file():
        out.append((group, single))
    # 子目录技能
    for sub in sorted(p for p in base.iterdir() if p.is_dir()):
        if sub.name.startswith("."):
            continue
        md = sub / "SKILL.md"
        if not md.is_file():
            continue
        if (sub / _SYNC_MARKER).is_file():
            continue
        out.append((sub.name, md))
    return out


def is_skill_enabled(agent: str, name: str) -> bool:
    spec = agent_spec(agent)
    if spec is None:
        return False
    return name not in read_disabled_names(spec.group)


def set_skill_enabled(agent: str, name: str, enabled: bool) -> None:
    spec = agent_spec(agent)
    if spec is None:
        raise ValueError(f"未知 agent:{agent}")
    current = read_disabled_names(spec.group)
    if enabled:
        current.discard(name)
    else:
        current.add(name)
    _write_disabled(spec.group, current)


def is_disabled_globally(group: str, name: str) -> bool:
    """find_skill_text 的开关检查:True 表示应该跳过该 skill"""
    agent = _GROUP_TO_AGENT.get(group)
    if agent is None:
        return False
    return not is_skill_enabled(agent, name)


def list_agent_skills(agent: str) -> list[dict[str, Any]]:
    """列出 agent 的全部磁盘技能,带开关与路径"""
    spec = agent_spec(agent)
    if spec is None:
        return []
    disabled = read_disabled_names(spec.group)
    items: list[dict[str, Any]] = []
    for name, md_path in scan_group_skills(spec.group):
        slug = f"{spec.group}/{name}"
        source_url = _skill_source_url(md_path)
        items.append(
            {
                "slug": slug,
                "name": name,
                "description": _skill_description(md_path),
                "license": None,
                "source_type": "testlab-git" if source_url else "testlab",
                "source_url": source_url,
                "source_ref": None,
                "group": spec.group,
                "group_agent": agent,
                "agents": [agent] if name not in disabled else [],
                "removable": False,
                "created_at": None,
                "tags": [spec.label],
                "present": True,
                "enabled": name not in disabled,
                "path": str(md_path),
            }
        )
    return items


def list_all_testlab_skills() -> list[dict[str, Any]]:
    """汇总全部 agent 的磁盘技能"""
    out: list[dict[str, Any]] = []
    for agent in AGENT_SKILL_TARGETS:
        out.extend(list_agent_skills(agent))
    return out


def read_skill_content(slug: str) -> str | None:
    """slug = '<group>/<name>' 或 '<group>/<group>'"""
    if "/" not in slug:
        return None
    group, _, name = slug.partition("/")
    base = group_dir(group)
    # 子目录形态
    md = base / name / "SKILL.md"
    if md.is_file():
        try:
            return md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
    # 组级单文件形态
    if name == group:
        md = base / "SKILL.md"
        if md.is_file():
            try:
                return md.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return None
    return None
