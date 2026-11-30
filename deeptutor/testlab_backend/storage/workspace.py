"""
按用户隔离的 workspace 目录计算(RBAC 阶段 B).

设计文档 §5.2,落地 Dify 的 file_service prefix 模式:
- agent 各自的 workspace_root 是逻辑根(如 backend/workspace/webtest)
- 老 admin 数据(23G)保留在根目录原状
- 新用户落地到 <agent_root>/<user_id>/[<project_id>/]

调用约定:
- 仅在能拿到 ctx / current_user 的"运行时调用点"使用本模块
- 切勿在 module-level / agent 装配阶段调用(那时拿不到 user_id)
"""
from __future__ import annotations

import logging
from pathlib import Path
from uuid import UUID

logger = logging.getLogger(__name__)


# 系统/默认管理员 UUID(老 23G 数据挂在它名下,鉴权关闭时也是 default_user_id)
ADMIN_UUID = UUID("00000000-0000-0000-0000-000000000001")


def user_workspace(
    agent_root: Path,
    user_id: UUID | None,
    project_id: UUID | None = None,
) -> Path:
    """计算某个 agent 在某个用户/项目视角下的实际 workspace 目录.

    规则:
    - user_id 为 None 或等于 ADMIN_UUID → 落到 agent_root 本身(向后兼容 23G 历史数据)
    - 其他 user_id → 落到 agent_root/<user_id>/
    - 若提供 project_id → 再下一级 <user_id>/<project_id>/
      (admin + project_id 也走 agent_root/<project_id>/,便于按项目分目录)

    Args:
        agent_root: agent 自己的 workspace 根(如 settings.web_mcp_workspace_root).
        user_id: 当前用户.id;None 视为未登录/系统通道 → 等价 admin.
        project_id: 可选项目维度,落第三级子目录.

    Returns:
        Path(不一定存在,如需创建用 ensure_user_workspace).
    """
    base = Path(agent_root)
    if user_id is None or user_id == ADMIN_UUID:
        return base / str(project_id) if project_id else base
    user_dir = base / str(user_id)
    return user_dir / str(project_id) if project_id else user_dir


def ensure_user_workspace(
    agent_root: Path,
    user_id: UUID | None,
    project_id: UUID | None = None,
) -> Path:
    """与 user_workspace 相同,但同步把目录创建出来后再返回.

    适合以"立即读写"为目的的调用点.若需要在 module-level 仅取路径不创建,请用 user_workspace.
    """
    target = user_workspace(agent_root, user_id, project_id)
    target.mkdir(parents=True, exist_ok=True)
    logger.debug("RBAC workspace ensured: %s (user=%s project=%s)", target, user_id, project_id)
    return target
