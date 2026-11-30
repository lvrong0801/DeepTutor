"""跨会话记忆(AGENTS.md 模式)

DSH 在生成 profile 时注入相应内容;文件仍采用 AGENTS.md 语义。
路径由当前 agent 的运行工作区与记忆绑定共同决定。

本模块只负责"种子不存在时播种";已存在的记忆文件绝不覆盖(api/perf 已有内容)。
"""

from pathlib import Path

_SEED_TEMPLATE = """\
# {label}长期记忆

跨会话持久记忆:记录用户的稳定偏好与项目级约定。
由助手在交互中按需用 `edit_file` 维护;临时性信息(单次任务细节)不写入此文件。

## 用户偏好
(待积累)

## 项目约定
(待积累)
"""


def memory_sources(workspace_root: str | Path, label: str) -> list[str]:
    """确保 <workspace>/memories/AGENTS.md 存在(缺失则写种子),返回传给 memory= 的列表。"""
    mem_file = Path(workspace_root).resolve() / "memories" / "AGENTS.md"
    if not mem_file.exists():
        mem_file.parent.mkdir(parents=True, exist_ok=True)
        mem_file.write_text(_SEED_TEMPLATE.format(label=label), encoding="utf-8")
    return ["/memories/AGENTS.md"]


LEARNING_LOOP_RULE = (
    "系统已注入长期记忆区(`<agent_memory>`,来自 `/memories/AGENTS.md`):历史会话沉淀的"
    "用户偏好与项目约定,回答时优先遵守;用户纠正你的做法或表达稳定偏好时,立即用 `edit_file` "
    "更新该文件。用户反馈或实战中沉淀出可复用的工作套路时,若是现有技能范畴,用 `edit_file` "
    "更新对应 `/skills/*/SKILL.md`;临时性信息不入记忆。禁止把密钥、账号密码写入记忆或技能。"
    "执行失败场景记忆:执行类工具结果带 `memory_hint` 字段时,说明该目标同类失败已跨会话沉淀,"
    "必须先处理根因(环境/凭证/配置)并与用户确认后再执行,禁止反复发送相同失败请求、"
    "禁止换同义参数伪装绕过;修复验证成功后此记忆由系统清除。"
)

SELF_EVOLUTION_RULE = (
    "平台能力缺口自我完善规则:用户要的能力平台当前没有(配置键没定义/工具没这类/页面没入口)时,"
    "**允许并应优先直接改平台代码落地**——工作目录就是本平台仓库(backend/ 是 FastAPI 8002,"
    "automatic_ui/ 是 Next 3000),你已有完整读写与执行工具。"
    "流程:① 最少语义定位(config.normalize/REST/agent prompt/skills 任一层即算缺口);"
    "② 小步实现(模型→归一化→执行→提示词,前端能不做就不做);③ 自验:compile/import/yarn build 任选一,"
    "不全链路跑通不算交差;④ 结尾如实汇报:改了哪些文件、为什么、需要用户重启哪些进程。 "
    "**禁止以「我没这个配置/接口/功能」为由无限查找猜测**——查找决定超过 3 次仍无落点,"
    "立即转入「自行开发」路径。同时守住底线:不动凭证与密钥、不动生产数据、不删用户成果物、"
    "不动 WDAC 拦截的新建二进制;大改(数据模型/公共接口)先询。"
)
