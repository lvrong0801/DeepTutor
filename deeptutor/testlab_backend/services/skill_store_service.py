"""技能库服务

集中管理技能包(SKILL.md 目录)的三种形态:
- 内置: .claude/skills/<组>/<技能>/(随平台发布,slug 记为 "<组>/<技能>",只读)
- 下载: backend/workspace/skill-store/<slug>/(git 克隆 / zip 上传安装)

绑定到 agent = 把技能目录拷进该 agent 的 skills 组目录(.claude/skills/<组>/),
SkillsMiddleware 每个新会话实时 ls 该目录,因此新对话即生效,无需重启服务;
同步目录写入标记文件 .skill-origin.json 用于解绑时精确清理(内置目录永不删除)。
"""

import asyncio
import io
import json
import logging
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

import yaml
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.skill_package import SkillAgentBinding, SkillPackage

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]

# graph 名 → 该 agent 的 skills 组目录(repo 相对)。
# 与各 agent 的 SkillsMiddleware sources 一一对应;chat_agent 无 skills,不在此列。
AGENT_SKILL_TARGETS: dict[str, dict] = {
    "chat_agent": {"label": "测试顾问 AI 助手", "dir": ".claude/skills/chat"},
    "testcase_generator_agent": {"label": "测试用例", "dir": ".claude/skills/testcase"},
    "api_agent": {"label": "API 测试", "dir": ".claude/skills/api"},
    "web_agent": {"label": "Web 测试", "dir": ".claude/skills/web_mcp"},
    "perf_agent": {"label": "性能测试", "dir": ".claude/skills/perf"},
    "scheduler_agent": {"label": "定时任务", "dir": ".claude/skills/scheduler"},
    "infra_agent": {"label": "工具库", "dir": ".claude/skills/infra"},
    "android_agent": {"label": "APP 测试", "dir": ".claude/skills/android"},
    "security_agent": {"label": "渗透测试", "dir": ".claude/skills/security"},
}

# 内置组目录 → 所属 graph(用于展示「已有技能」的归属)
GROUP_TO_AGENT = {
    Path(v["dir"]).name: k for k, v in AGENT_SKILL_TARGETS.items()
}

SYNC_MARKER = ".skill-origin.json"
_EVOLUTION_MARKER = ".skill-evolution.json"
_VALID_SLUG = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$")


def _store_root() -> Path:
    root = Path(settings.skill_store_root)
    return root if root.is_absolute() else (REPO_ROOT / root)


def _skills_tree_root() -> Path:
    return REPO_ROOT / ".claude" / "skills"


def _parse_frontmatter(text: str) -> dict:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
    if not m:
        return {}
    data = yaml.safe_load(m.group(1))
    return data if isinstance(data, dict) else {}


def _read_skill_meta(skill_dir: Path) -> dict | None:
    md = skill_dir / "SKILL.md"
    if not md.is_file():
        return None
    try:
        fm = _parse_frontmatter(md.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None
    name = str(fm.get("name", "")).strip()
    if not name or not _VALID_SLUG.match(name) or "--" in name:
        return None
    return {
        "name": name,
        "description": str(fm.get("description", "")).strip(),
        "license": str(fm.get("license", "")).strip() or None,
        "compatibility": str(fm.get("compatibility", "")).strip() or None,
    }


def _find_skill_dirs(root: Path, max_depth: int = 3) -> list[Path]:
    """在目录树中找技能目录(含 SKILL.md 的目录),最多下钻 max_depth 层。"""
    found: list[Path] = []
    root = root.resolve()

    def walk(d: Path, depth: int) -> None:
        if len(found) >= 50 or depth > max_depth:
            return
        if (d / "SKILL.md").is_file():
            found.append(d)
            return  # 技能目录不再下钻
        try:
            children = sorted(p for p in d.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name != "node_modules")
        except OSError:
            return
        for c in children:
            walk(c, depth + 1)

    walk(root, 0)
    return found


# ===================================================================== 内置扫描

def scan_builtin_skills() -> list[dict]:
    """扫描 .claude/skills/<组>/<技能>/ 内置技能。"""
    tree = _skills_tree_root()
    items: list[dict] = []
    if not tree.is_dir():
        return items
    for group_dir in sorted(p for p in tree.iterdir() if p.is_dir()):
        # 组目录自身即技能(SKILL.md 直接在组目录下,如 .claude/skills/android)
        if (group_dir / "SKILL.md").is_file() and not (group_dir / SYNC_MARKER).is_file():
            meta = _read_skill_meta(group_dir)
            if meta:
                items.append(
                    {
                        "slug": f"{group_dir.name}/{group_dir.name}",
                        "name": meta["name"],
                        "description": meta["description"],
                        "license": meta["license"],
                        "source_type": "builtin",
                        "source_url": None,
                        "group": group_dir.name,
                        "group_agent": GROUP_TO_AGENT.get(group_dir.name),
                    }
                )
        for skill_dir in sorted(p for p in group_dir.iterdir() if p.is_dir()):
            if (skill_dir / SYNC_MARKER).is_file():
                continue  # 同步进来的不算内置
            meta = _read_skill_meta(skill_dir)
            if not meta:
                continue
            items.append(
                {
                    "slug": f"{group_dir.name}/{skill_dir.name}",
                    "name": meta["name"],
                    "description": meta["description"],
                    "license": meta["license"],
                    "source_type": "builtin",
                    "source_url": None,
                    "group": group_dir.name,
                    "group_agent": GROUP_TO_AGENT.get(group_dir.name),
                }
            )
    return items


def _resolve_skill_dir(skill_ref: str, db: AsyncSession | None = None) -> Path | None:
    """skill_ref → 磁盘目录。store slug 或内置 "<组>/<名>"。"""
    if "/" in skill_ref:
        group, _, name = skill_ref.partition("/")
        d = _skills_tree_root() / group / name
        if (d / "SKILL.md").is_file() and not (d / SYNC_MARKER).is_file():
            return d
        # 组目录自身即技能的情形:slug 记为 <组>/<组>
        g = _skills_tree_root() / group
        if name == group and (g / "SKILL.md").is_file() and not (g / SYNC_MARKER).is_file():
            return g
        return None
    d = _store_root() / skill_ref
    return d if (d / "SKILL.md").is_file() else None


def read_skill_content(skill_ref: str) -> str | None:
    d = _resolve_skill_dir(skill_ref)
    if not d:
        return None
    try:
        return (d / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


# ===================================================================== 安装

def _stage_from_git(url: str, subdir: str | None, staging: Path) -> Path:
    """git clone 到 staging,返回要扫描的根目录(可能带子目录)。同步阻塞,调用处须放线程池。"""
    import subprocess

    clone_dir = staging / "repo"
    env = None
    try:
        proc = subprocess.run(  # noqa: S603
            ["git", "clone", "--depth", "1", "--single-branch", url, str(clone_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=settings.skill_git_timeout,
            env=env,
        )
    except FileNotFoundError as e:
        raise ValueError("本机未找到 git 命令,无法从仓库克隆技能") from e
    except subprocess.TimeoutExpired as e:
        raise ValueError(f"克隆超时({settings.skill_git_timeout}s),请检查网络或换个来源") from e
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        raise ValueError("克隆失败: " + " | ".join(tail))

    target = clone_dir if not subdir else (clone_dir / subdir.strip().strip("/"))
    if not target.is_dir():
        raise ValueError(f"仓库内不存在子目录: {subdir}")
    return target


def _stage_from_zip(content: bytes, staging: Path) -> Path:
    extract_dir = staging / "zip"
    extract_dir.mkdir(parents=True, exist_ok=True)
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as e:
        raise ValueError("上传的不是有效的 zip 文件") from e
    base = extract_dir.resolve()
    total = 0
    for info in zf.infolist():
        dest = (base / info.filename).resolve()
        if not str(dest).startswith(str(base)):
            raise ValueError("zip 包含越界路径,已拒绝")
        if info.is_dir():
            continue
        total += info.file_size
        if total > 50 * 1024 * 1024:
            raise ValueError("zip 解压后超过 50MB,已拒绝")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out)
    return extract_dir


async def _install_one(db: AsyncSession, skill_dir: Path, source_type: str, source_url: str | None, source_ref: str | None) -> dict:
    meta = _read_skill_meta(skill_dir)
    if not meta:
        raise ValueError(f"{skill_dir.name}: 缺少合法 SKILL.md(需含 name/description frontmatter,name 须小写字母数字连字符)")
    slug = meta["name"]
    if "/" in slug or slug != skill_dir.name:
        # 平台技能目录规范:目录名须与 name 相同;克隆来的目录名不一致时以 name 为准重命名落盘
        pass
    store_dir = _store_root() / slug
    store_dir.parent.mkdir(parents=True, exist_ok=True)
    if store_dir.exists():
        shutil.rmtree(store_dir)
    shutil.copytree(skill_dir, store_dir)

    row = (
        await db.execute(select(SkillPackage).where(SkillPackage.slug == slug))
    ).scalar_one_or_none()
    if row is None:
        row = SkillPackage(slug=slug, name=slug)
        db.add(row)
    row.name = slug
    row.description = meta["description"] or None
    row.source_type = source_type
    row.source_url = source_url
    row.source_ref = source_ref
    row.license = meta["license"]
    row.compatibility = meta["compatibility"]
    await db.flush()
    return {"slug": slug, "name": slug, "description": meta["description"], "source_type": source_type}


async def install_from_git(db: AsyncSession, url: str, subdir: str | None) -> list[dict]:
    url = url.strip()
    if not re.match(r"^(https?://|git@)[\w./:@-]+$", url):
        raise ValueError("仓库地址格式不合法(支持 https:// 或 git@ 开头)")
    # 兼容 GitHub /tree/<branch>/<subdir> 链接
    m = re.match(r"^(https://github\.com/[^/]+/[^/]+?)(?:\.git)?/tree/([^/]+)(?:/(.*))?$", url)
    if m:
        url = m.group(1) + ".git"
        if m.group(3) and not subdir:
            subdir = m.group(3)
    with tempfile.TemporaryDirectory(prefix="skill-git-") as tmp:
        scan_root = await asyncio.to_thread(_stage_from_git, url, subdir, Path(tmp))
        skill_dirs = _find_skill_dirs(scan_root)
        if not skill_dirs:
            raise ValueError("仓库中未找到技能目录(含 SKILL.md);可用子目录参数指定位置")
        installed = []
        for d in skill_dirs:
            rel = str(d.relative_to(scan_root)) if d != scan_root else (subdir or None)
            installed.append(await _install_one(db, d, "store-git", url, rel))
    return installed


async def install_from_upload(db: AsyncSession, filename: str, content: bytes) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="skill-zip-") as tmp:
        scan_root = await asyncio.to_thread(_stage_from_zip, content, Path(tmp))
        skill_dirs = _find_skill_dirs(scan_root)
        if not skill_dirs:
            raise ValueError("压缩包中未找到技能目录(含 SKILL.md)")
        installed = []
        for d in skill_dirs:
            installed.append(await _install_one(db, d, "store-upload", filename or None, None))
    return installed


async def uninstall_skill(db: AsyncSession, slug: str) -> None:
    row = (
        await db.execute(select(SkillPackage).where(SkillPackage.slug == slug))
    ).scalar_one_or_none()
    if row is None:
        raise KeyError("技能不存在(内置技能不可卸载)")
    agents = (
        await db.execute(select(SkillAgentBinding.agent).where(SkillAgentBinding.skill_ref == slug))
    ).scalars().all()
    for agent in agents:
        _remove_synced(agent, slug)
    await db.execute(delete(SkillAgentBinding).where(SkillAgentBinding.skill_ref == slug))
    await db.delete(row)
    store_dir = _store_root() / slug
    if store_dir.exists():
        shutil.rmtree(store_dir)


# ===================================================================== 绑定同步

def _sync_target_dir(agent: str) -> Path:
    info = AGENT_SKILL_TARGETS[agent]
    return REPO_ROOT / info["dir"]


def _remove_synced(agent: str, slug: str) -> None:
    target = _sync_target_dir(agent) / slug
    marker = target / SYNC_MARKER
    if target.is_dir() and marker.is_file():
        shutil.rmtree(target, ignore_errors=True)
        logger.info("技能同步移除: %s <- %s", agent, slug)


def _write_synced(agent: str, src_dir: Path, skill_ref: str) -> str | None:
    """把 src_dir 拷到 agent 组目录。返回错误信息或 None。"""
    name = src_dir.name if "/" not in skill_ref else skill_ref.rsplit("/", 1)[1]
    target_root = _sync_target_dir(agent)
    target = target_root / name
    if target.exists() and (target / _EVOLUTION_MARKER).is_file():
        from deeptutor.testlab_backend.services.skill_evolution_revisions import (
            stage_upstream_revision_blocking,
        )

        candidate_id = ""
        try:
            candidate_id = stage_upstream_revision_blocking(agent, name, src_dir)
        except Exception as exc:
            logger.warning("Store 上游候选快照失败 agent=%s skill=%s: %s", agent, name, exc)
        return (
            f"{AGENT_SKILL_TARGETS[agent]['label']} 同名技能 {name} 检测到 {_EVOLUTION_MARKER} 演化修改，未覆盖正式版本；"
            + (f"上游版本已暂存候选 {candidate_id}" if candidate_id else "上游候选暂存失败，请查看日志")
        )
    if target.exists() and not (target / SYNC_MARKER).is_file():
        return f"{AGENT_SKILL_TARGETS[agent]['label']} 已存在同名技能 {name}(内置或手工维护),未覆盖"
    if target.exists():
        shutil.rmtree(target)
    target_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src_dir, target)
    (target / SYNC_MARKER).write_text(json.dumps({"ref": skill_ref}, ensure_ascii=False), encoding="utf-8")
    logger.info("技能同步安装: %s <- %s (%s)", agent, skill_ref, target)
    return None


async def set_skill_bindings(db: AsyncSession, skill_ref: str, agents: list[str]) -> dict:
    src_dir = _resolve_skill_dir(skill_ref)
    if src_dir is None:
        raise KeyError(f"技能不存在: {skill_ref}")
    unknown = [a for a in agents if a not in AGENT_SKILL_TARGETS]
    if unknown:
        raise ValueError(f"未知 agent: {unknown}")

    current = set(
        (await db.execute(select(SkillAgentBinding.agent).where(SkillAgentBinding.skill_ref == skill_ref))).scalars().all()
    )
    desired = set(agents)
    own_agent = GROUP_TO_AGENT.get(skill_ref.partition("/")[0]) if "/" in skill_ref else None
    # 内置技能绑定到本组 agent 是隐式成立的无操作:不复制目录、不落绑定行
    db_desired = desired - {own_agent} if own_agent else desired
    warnings: list[str] = []
    failed: set[str] = set()

    for agent in db_desired - current:
        err = _write_synced(agent, src_dir, skill_ref)
        if err:
            warnings.append(err)
            failed.add(agent)
        else:
            db.add(SkillAgentBinding(skill_ref=skill_ref, agent=agent))
    for agent in current - db_desired:
        _remove_synced(agent, skill_ref.rsplit("/", 1)[-1])
        await db.execute(
            delete(SkillAgentBinding).where(
                SkillAgentBinding.skill_ref == skill_ref, SkillAgentBinding.agent == agent
            )
        )
    await db.flush()
    return {"skill_ref": skill_ref, "agents": sorted(desired - failed), "warnings": warnings}


async def list_skill_bindings(db: AsyncSession) -> dict[str, list[str]]:
    rows = (await db.execute(select(SkillAgentBinding.skill_ref, SkillAgentBinding.agent))).all()
    out: dict[str, list[str]] = {}
    for ref, agent in rows:
        out.setdefault(ref, []).append(agent)
    return out


def list_agents() -> list[dict]:
    return [
        {"name": name, "label": info["label"], "skills_dir": info["dir"]}
        for name, info in AGENT_SKILL_TARGETS.items()
    ]
