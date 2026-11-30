"""基座个性化技能库桥接。

融合约定:测试平台不再维护独立的技能入口;方法论 skill 先按测试平台原有
目录结构({skills_root}/{组}/{名}/SKILL.md)查找,找不到时回退到基座
「个性化」技能库(deeptutor SkillService):
  - 用户技能:{admin_workspace}/skills/{名}/SKILL.md
  - 内置技能:deeptutor/skills/builtin/{名}/SKILL.md

这样用户在个性化里装的技能,测试平台的用例生成/API 用例等流水线
可以直接当作方法论规范使用,无需在两边重复配置。
"""

from __future__ import annotations

import logging
from pathlib import Path

from deeptutor.testlab_backend.config.settings import settings

logger = logging.getLogger(__name__)

# 仓库根(= .claude/skills 所在):testlab_backend/services → 上溯 3 级;
# 迁移前该文件少一级目录,parents[2] 曾指向旧仓根,迁入后必须 +1 否则候选路径全落空
_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def testlab_skill_root(group: str, settings_attr: str = "testcase_skills_root") -> Path:
    """测试平台自身的技能根:{项目根}/{settings 属性}/{组}。"""
    return _PROJECT_ROOT / getattr(settings, settings_attr) / group


def base_skill_roots() -> list[Path]:
    """基座个性化技能库目录(用户技能 + 内置技能),读取失败时为空列表。"""
    roots: list[Path] = []
    try:
        from deeptutor.services.skill.service import BUILTIN_SKILLS_ROOT, SkillService

        svc = SkillService()
        roots.append(Path(svc.root))
        roots.append(Path(BUILTIN_SKILLS_ROOT))
    except Exception as e:  # 基座路径服务未就绪等场景,降级为空
        logger.warning("读取基座个性化技能根失败(降级为空): %s", e)
    return roots


def find_skill_text(group: str, name: str, settings_attr: str = "testcase_skills_root") -> str | None:
    """按名找 SKILL.md 全文:测试平台自身根优先,回退基座个性化技能库。

    找不到返回 None;每次调用现读文件(不缓存),用户改动立即生效。
    若该 skill 在所属 agent 下被禁用(.skills-disabled.json),也返回 None。
    """
    # 开关禁用:短路,任何路径都不再读取
    try:
        from deeptutor.testlab_backend.services.skill_registry import is_disabled_globally

        if is_disabled_globally(group, name):
            logger.info("skill 已被禁用,跳过加载: %s (组=%s)", name, group)
            return None
    except Exception as e:  # 注册表异常不阻塞主流程
        logger.warning("读取 skill 开关状态失败(继续尝试加载): %s", e)

    candidates = [testlab_skill_root(group, settings_attr) / name / "SKILL.md"]
    for root in base_skill_roots():
        candidates.append(root / name / "SKILL.md")
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text:
            return text
    logger.warning("skill 文件缺失,已跳过: %s(组=%s,基座个性化里也未找到)", name, group)
    return None
