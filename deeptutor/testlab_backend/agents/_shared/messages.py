"""Framework-neutral message helpers shared by DSH and business middleware."""
from langchain_core.messages import ContentBlock, SystemMessage


def append_to_system_message(system_message: SystemMessage | None, text: str) -> SystemMessage:
    """Append a text block without discarding existing content blocks."""
    new_content: list[ContentBlock] = list(system_message.content_blocks) if system_message else []
    if new_content:
        text = f"\n\n{text}"
    new_content.append({"type": "text", "text": text})
    return SystemMessage(content_blocks=new_content)
