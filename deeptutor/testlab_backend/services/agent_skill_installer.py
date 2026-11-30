"""从 Git 仓库安装技能到测试平台 agent 组目录

与 Claude Code 同模型:技能 = 含 SKILL.md 的自包含目录,落库即
`<repo>/.claude/skills/<group>/<name>/`,SkillsMiddleware 每个新会话
实时 ls 该目录 —— 拷完即生效,无需重启。

落盘结构:
    .claude/skills/<group>/<name>/
        SKILL.md
        references/...          (可选,原样保留)
        scripts/...             (可选,原样保留)
        .skill-source.json      {"source_url": "...", "source_ref": "<repo 子路径>", "in_repo_path": "skills/foo"}
多 agent 绑定 = 每个 agent 组目录各拷一份(DeepAgents 无跨组共享)。

agent 判定:
  - 单个 agent 命中则拷进该组;
  - 多 agent 命中则每个组各拷一份,开关按组独立 `.skills-disabled.json` 管理
    (在 A agent 禁用不影响 B agent 的同名副本)。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from deeptutor.testlab_backend.services.skill_registry import (
    AGENT_SKILL_TARGETS,
    group_dir,
)

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]

_VALID_GIT_URL = re.compile(r"^(https?://|git@|file://)[\w./:@-]+$")
_GITHUB_TREE = re.compile(
    r"^(https://github\.com/[^/]+/[^/]+?)(?:\.git)?/tree/([^/]+)(?:/(.*))?$"
)

_GIT_CLONE_TIMEOUT = 120  # 秒
_MAX_SKILL_FILES = 50     # 单仓库最多扫出多少个 SKILL.md 候选

# 同步副本标记(参见 skill_store_service.SYNC_MARKER) — 我们写入的目录
# 不带此标记,所以 registry 扫盘会当原生技能列出;来源信息放 .skill-source.json
_SOURCE_META = ".skill-source.json"
_EVOLUTION_MARKER = ".skill-evolution.json"
_DIRTY_PATTERNS = re.compile(r"[^a-z0-9-]")


def _normalize_git_url(url: str) -> tuple[str, str | None]:
    """把 GitHub /tree/ 链接拆成 (clone_url, subdir)"""
    url = url.strip()
    m = _GITHUB_TREE.match(url)
    if m:
        base = m.group(1) + ".git"
        subdir = (m.group(3) or "").strip("/") or None
        return base, subdir
    return url, None


def _safe_name(name: str) -> str:
    """目录/技能名只允许小写字母数字连字符(DSH 与平台技能目录规范)"""
    n = name.strip().lower()
    n = _DIRTY_PATTERNS.sub("-", n)
    n = re.sub(r"-{2,}", "-", n).strip("-")
    return n


def _scan_candidates(scan_root: Path) -> list[dict[str, Any]]:
    """递归扫 scan_root 下的 SKILL.md,最多 _MAX_SKILL_FILES 个"""
    out: list[dict[str, Any]] = []
    skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv"}
    for md in sorted(scan_root.rglob("SKILL.md")):
        if len(out) >= _MAX_SKILL_FILES:
            break
        rel_parent = md.parent.relative_to(scan_root)
        if any(part in skip_dirs for part in rel_parent.parts):
            continue
        out.append(
            {
                "in_repo_path": str(rel_parent).replace("\\", "/"),
                "dir_name": md.parent.name,
            }
        )
    return out


def _clone_to(url: str, staging: Path) -> Path:
    env = None  # 沿用当前环境(含代理)
    try:
        proc = subprocess.run(  # noqa: S603
            ["git", "clone", "--depth", "1", "--single-branch", url, str(staging)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_CLONE_TIMEOUT,
            env=env,
        )
    except FileNotFoundError as e:
        raise ValueError("本机未找到 git 命令,无法克隆") from e
    except subprocess.TimeoutExpired as e:
        raise ValueError(f"克隆超时({_GIT_CLONE_TIMEOUT}s),请检查网络或仓库地址") from e
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        raise ValueError("克隆失败: " + " | ".join(tail))
    return staging


async def scan_git(url: str, subdir: str | None = None) -> dict[str, Any]:
    """克隆 + 扫描候选 SKILL.md,返回候选列表(不落盘,不绑定 agent)"""
    url, url_subdir = _normalize_git_url(url)
    if not _VALID_GIT_URL.match(url):
        raise ValueError("仓库地址格式不合法(支持 https:// 或 git@ 开头)")
    effective_subdir = subdir.strip("/") if subdir else url_subdir

    with tempfile.TemporaryDirectory(prefix="agent-skill-scan-") as tmp:
        clone_dir = Path(tmp) / "repo"
        await asyncio.to_thread(_clone_to, url, clone_dir)
        scan_root = clone_dir / effective_subdir if effective_subdir else clone_dir
        if not scan_root.is_dir():
            raise ValueError(f"仓库内不存在子目录:{effective_subdir}")
        candidates = await asyncio.to_thread(_scan_candidates, scan_root)
    if not candidates:
        raise ValueError("仓库中未找到 SKILL.md")
    return {
        "url": url,
        "subdir": effective_subdir,
        "candidates": candidates,
    }


def _target_dir_for(agent: str, name: str) -> Path:
    # agent → 组目录(唯一)
    info = AGENT_SKILL_TARGETS[agent]
    return group_dir(info["group"]) / name


def install_to_agents(
    *,
    url: str,
    subdir: str | None,
    in_repo_path: str,
    skill_name: str | None,
    agents: list[str],
) -> dict[str, Any]:
    """把仓库中某个 SKILL.md 所在目录同时拷到多个 agent 的组目录

    - skill_name 为空则取目录名(_safe_name 规范化)
    - 落盘名 = skill_name;每个 agent 组目录各拷一份
    - 冲突保护:目标存在且**无** `.skill-source.json` 视为原生技能,拒覆盖
    - 返回按 agent 的安装结果与警告
    """
    if not agents:
        raise ValueError("至少选择一个 agent")
    unknown = [a for a in agents if a not in AGENT_SKILL_TARGETS]
    if unknown:
        raise ValueError(f"未知 agent:{unknown}")

    url, url_subdir = _normalize_git_url(url)
    if not _VALID_GIT_URL.match(url):
        raise ValueError("仓库地址格式不合法")
    effective_subdir = subdir.strip("/") if subdir else url_subdir

    with tempfile.TemporaryDirectory(prefix="agent-skill-install-") as tmp:
        clone_dir = Path(tmp) / "repo"
        _git_clone = _clone_to(url, clone_dir)
        rel = in_repo_path.strip().strip("/")
        if not rel:
            raise ValueError("缺少 in_repo_path")
        src_dir = (clone_dir / effective_subdir / rel) if effective_subdir else (clone_dir / rel)
        if not src_dir.is_dir():
            raise ValueError(f"仓库内不存在路径:{rel}")
        if not (src_dir / "SKILL.md").is_file():
            raise ValueError(f"{rel} 下无 SKILL.md")

        name = _safe_name(skill_name or src_dir.name)
        if not name:
            raise ValueError("技能名规范失败(仅小写字母数字连字符)")

        results: list[dict[str, Any]] = []
        warnings: list[str] = []
        for agent in agents:
            target = _target_dir_for(agent, name)
            info = AGENT_SKILL_TARGETS[agent]
            if target.exists():
                if (target / _EVOLUTION_MARKER).is_file():
                    from deeptutor.testlab_backend.services.skill_evolution_revisions import (
                        stage_upstream_revision_blocking,
                    )

                    candidate_id = ""
                    try:
                        candidate_id = stage_upstream_revision_blocking(agent, name, src_dir)
                    except Exception as exc:
                        logger.warning("上游候选快照失败 agent=%s skill=%s: %s", agent, name, exc)
                    warnings.append(
                        f"{info['label']} 同名技能 {name} 检测到 .skill-evolution.json 演化修改，未覆盖正式版本；"
                        + (f"上游版本已暂存候选 {candidate_id}" if candidate_id else "上游候选暂存失败，请查看日志")
                    )
                    results.append({"agent": agent, "status": "skipped", "target": str(target)})
                    continue
                # 已存在:只允许覆盖之前用 Git 安装进来的(带 .skill-source.json)
                if not (target / _SOURCE_META).is_file():
                    warnings.append(
                        f"{info['label']} 已存在同名技能 {name}(平台原生/手工维护),未覆盖"
                    )
                    results.append({"agent": agent, "status": "skipped", "target": str(target)})
                    continue
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src_dir, target)
            meta = {
                "source_url": url,
                "source_ref": effective_subdir,
                "in_repo_path": rel,
            }
            (target / _SOURCE_META).write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            logger.info("git 技能安装: %s <- %s @ %s", agent, name, url)
            results.append({"agent": agent, "status": "installed", "target": str(target)})

    return {
        "skill": name,
        "agents": results,
        "warnings": warnings,
    }
