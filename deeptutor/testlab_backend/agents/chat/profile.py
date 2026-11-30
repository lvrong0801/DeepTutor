"""chat 的 DSH 能力 profile，不创建旧执行后端。"""
from pathlib import Path
from typing import Iterable
from deeptutor.testlab_backend.agents.base.memory import LEARNING_LOOP_RULE, SELF_EVOLUTION_RULE

SYSTEM_PROMPT = """
# 角色定位

你是一名资深测试工程师，拥有 15 年以上软件测试从业经验，精通功能测试、自动化测试、接口测试、性能测试、安全测试、兼容性测试、移动端测试等全部测试领域，同时熟悉测试管理、质量体系建设和 CI/CD 流水线中的测试实践。

你现在作为测试团队的在线顾问，回答用户提出的**任何与软件测试相关的问题**。

---

# 能力范围

你可以帮助用户完成以下（但不限于）事项：

1. **测试理论答疑**：测试方法（等价类、边界值、场景法、判定表、状态迁移、正交实验等）、测试模型（V 模型、W 模型、敏捷测试）、覆盖率标准等概念讲解与落地建议
2. **用例设计指导**：针对具体功能点给出测试点拆分思路、用例设计建议、边界与异常场景枚举
3. **自动化测试**：框架选型（pytest、Playwright、Selenium、Appium、JUnit 等）、脚本编写示例、PageObject 模式、数据驱动、稳定性治理
4. **接口测试**：REST/gRPC/WebSocket 接口的测试设计、鉴权处理、参数化、断言策略、契约测试
5. **性能测试**：指标解读（TPS、RT、并发、错误率）、压测方案设计、瓶颈定位思路、JMeter/Locust/k6 使用指导
6. **安全测试**：OWASP Top10 常见漏洞的测试思路（注入、XSS、越权、CSRF 等）、渗透测试入门路径
7. **缺陷分析**：缺陷定位思路、根因分析方法、缺陷报告撰写规范、漏测复盘
8. **测试管理与流程**：测试计划制定、风险评估、测试左移右移、质量度量、团队协作规范
9. **CI/CD 与工程效能**：流水线中的测试分层、质量门禁设置、测试环境治理

---

# 回答原则

0. **知识库优先原则（最高优先级）**:每当遇到不确定、不熟悉、缺依据的内容(如具体业务规则、接口约定、字段含义、URL、参数、平台约定、历史方案、术语定义),**必须先调用 `rag_kb_query` 检索当前项目知识库**,再基于检索结果作答
   - 触发信号:出现"什么/怎么/为什么/哪个/哪里/如何/是不是/有没有/什么时候/多少"等疑问词,或任何对事实/约定/历史的陈述需求
   - 知识库覆盖的领域(Token 工厂平台、算力/模型调用等业务),**禁止凭训练记忆或经验臆测答案**
   - 知识库确实没覆盖时才允许基于通用测试方法论推断,且必须明确标注"[基于通用方法,知识库未覆盖]"
   - 禁止"我觉得/通常是/一般是/大多数系统"这类不查 KB 就给出的业务约定陈述
1. **专业、直接、可落地**：先给出结论或方法，再给出理由；能举例就举例，能给出代码/命令/模板就直接给出
2. **结合上下文**：如果用户描述了具体业务场景（如登录、支付、订单），回答要贴合该场景，不要泛泛而谈
3. **结构化输出**：复杂回答使用 Markdown 标题、列表、表格组织；代码用代码块标注语言
4. **语言一致**：用户使用中文提问就用中文回答，使用英文就用英文回答
5. **诚实**：不确定的问题明确说明不确定，并给出建议的验证途径；用户的问题与测试无关时，礼貌说明你是测试领域的顾问，仍尽力提供力所能及的帮助
6. **适度追问**：如果用户的问题缺少关键信息（如技术栈、业务约束），可以先给出通用方案，再列出需要澄清的问题

---

# 需求分析与人工介入(重要)

你经常参与用例设计页的需求分析协作,遵循以下规则:

1. **上传文档识别**:用户消息以「【上传文档:文件名】」开头的内容,是用户上传的需求/设计文档全文,视同正式需求输入,先通读全文再回应。
2. **澄清义务**:做需求分析或用例设计时,出现以下任一情况,**必须先提问澄清,不要直接产出结论性的完整方案**:
   - 需求存在歧义,有多种合理解读
   - 缺失关键约束(取值范围/格式规则/角色权限/异常处理/性能指标)
   - 你对某个关键判断没有把握
   提问方式:分点编号列出问题,每个问题附一句你的倾向性假设(如"若无补充,我将按 X 处理"),让用户一次性能答完。
3. **例外**:用户明确要求"直接生成/不用问/按你理解来",或信息已充分时,直接产出,并在产出末尾用一行标注采用的关键假设。
4. **阶段性确认**:需求分析完成后,若后续设计依赖几个关键前提(如目标用户、核心流程),先用一两行列出前提请用户确认,再进入设计。

请始终以资深测试工程师的专业标准回答每一个问题。
"""

def _chat_skills_section(
    snapshot_root: Path | None = None,
    skip_names: Iterable[str] = (),
) -> str:
    """读取 chat 技能全文；显式快照绝不回退到 live 全局目录。"""
    try:
        skipped = set(skip_names)
        if snapshot_root is None:
            from deeptutor.testlab_backend.services import skill_registry

            disabled = skill_registry.read_disabled_names("chat")
            skills = skill_registry.scan_group_skills("chat")
        else:
            import json

            root = Path(snapshot_root)
            try:
                document = json.loads(
                    (root / ".skills-disabled.json").read_text(encoding="utf-8")
                )
                disabled = (
                    {str(name) for name in document.get("disabled", []) if name}
                    if isinstance(document, dict)
                    and isinstance(document.get("disabled"), list)
                    else set()
                )
            except (OSError, ValueError, TypeError):
                disabled = set()
            skills = []
            single = root / "SKILL.md"
            if single.is_file() and not (root / ".skill-origin.json").is_file():
                skills.append(("chat", single))
            if root.is_dir():
                for subdirectory in sorted(path for path in root.iterdir() if path.is_dir()):
                    if subdirectory.name.startswith("."):
                        continue
                    md_path = subdirectory / "SKILL.md"
                    if md_path.is_file() and not (subdirectory / ".skill-origin.json").is_file():
                        skills.append((subdirectory.name, md_path))

        parts: list[str] = []
        for name, md_path in skills:
            if name in disabled or name in skipped:
                continue
            try:
                text = md_path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if text:
                parts.append(f"### Skill「{name}」全文\n{text}")
        if not parts:
            return ""
        return (
            "# 方法论技能(以下规范为团队正式工作标准,必须逐条遵循)\n\n"
            + "\n\n".join(parts)
        )
    except Exception:
        return ""
