"""一次性: 从 scheduler/infra/chat 3 个 agent.py 萃取 SYSTEM_PROMPT 落盘 dsh_profile 目录."""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

AGENTS = {
    "scheduler": ("deeptutor/testlab_backend/agents/scheduler/agent.py", "data/dsh_profile_scheduler_agent/scheduler_agent_prompt.txt"),
    "infra":     ("deeptutor/testlab_backend/agents/infra/agent.py",     "data/dsh_profile_infra_agent/infra_agent_prompt.txt"),
    "chat":      ("deeptutor/testlab_backend/agents/chat/agent.py",      "data/dsh_profile_chat_agent/chat_agent_prompt.txt"),
}

for slug, (src, dst) in AGENTS.items():
    src_path = REPO / src
    dst_path = REPO / dst
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    text = src_path.read_text(encoding="utf-8")

    # 抽所有 SYSTEM_PROMPT = """...""" 和 SYSTEM_PROMPT += """...""" 块,按出现顺序拼接
    pattern = re.compile(r'SYSTEM_PROMPT\s*(\+?=)\s*"""(.*?)"""', re.DOTALL)
    matches = pattern.findall(text)
    if not matches:
        print(f"[fail] {slug}: no SYSTEM_PROMPT block found")
        continue

    parts = [m[1] for m in matches]
    full = "\n".join(parts)
    # chat 没有 LEARNING_LOOP/SELF_EVOLUTION 拼接,加一段 dsh 提示语说明 chat skills 动态注入是 langgraph 特性,
    # 在 dsh 模式下由 dsh 自己有差别的注入. 但先不动 prompt 内容,保留原文.
    dst_path.write_text(full, encoding="utf-8")
    print(f"[ok] {slug}: {len(full)} chars -> {dst_path}  blocks={len(matches)}")
