export interface ParsedComposerAttachment {
  filename: string;
  status?: "uploading" | "ready" | "error";
  parsedText?: string;
  attachmentId?: string;
}

/** DSH parity: unfinished or failed drafts must never silently disappear. */
export function readyToSendAttachments(attachments: readonly ParsedComposerAttachment[]): boolean {
  return attachments.every(item => item.status === "ready" && item.parsedText !== undefined && !!item.attachmentId);
}

export function buildAssistantSourcesMessage(
  message: string,
  attachments: readonly ParsedComposerAttachment[],
): string {
  const sources = attachments.map(item =>
    `【附件ID:${item.attachmentId}｜${item.filename}】\n${item.parsedText ?? ""}`
  ).join("\n\n");
  if (!sources) return message.trim();
  return `${sources}\n\n${message.trim() || "请阅读并分析这些附件"}`;
}
