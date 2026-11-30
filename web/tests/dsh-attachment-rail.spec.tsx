import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DshAttachmentRail, type ComposerAttachmentItem } from "@/components/chat/home/DshAttachmentRail";
import { buildAssistantSourcesMessage, readyToSendAttachments } from "@/features/testlab/legacy/lib/composer-attachments";
import { parseAssistantSourceFile } from "@/features/testlab/legacy/lib/api/testcase-gen";

const image: ComposerAttachmentItem = {
  id: "picture", filename: "screen.png", kind: "image", size: 2048,
  previewUrl: "data:image/png;base64,fixture", status: "ready",
};

describe("shared DSH attachment presentation", () => {
  it("opens an original image and supports removal and retry", () => {
    const onRemove = vi.fn();
    const onRetry = vi.fn();
    render(<DshAttachmentRail items={[image, {
      id: "broken", filename: "failed.pdf", kind: "file", size: 4096,
      status: "error", error: "无法解析此 PDF",
    }]} onRemove={onRemove} onRetry={onRetry} />);

    fireEvent.click(screen.getByRole("button", { name: "查看原图 screen.png" }));
    expect(screen.getByRole("dialog", { name: "原图预览 screen.png" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "关闭原图预览" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(onRetry).toHaveBeenCalledWith("broken");
    fireEvent.click(screen.getByRole("button", { name: "移除附件 failed.pdf" }));
    expect(onRemove).toHaveBeenCalledWith("broken");
  });

  it("accepts a real drop into the attachment rail", () => {
    const onAddFiles = vi.fn();
    render(<DshAttachmentRail items={[]} onRemove={vi.fn()} onAddFiles={onAddFiles} />);
    const file = new File(["synthetic"], "notes.docx", {
      type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    });
    fireEvent.drop(screen.getByLabelText("待发送附件"), { dataTransfer: { files: [file] } });
    expect(onAddFiles).toHaveBeenCalledWith([file]);
  });
});

describe("assistant attachment messages", () => {
  it("rejects unfinished and failed drafts rather than silently sending no content", () => {
    expect(readyToSendAttachments([{ filename: "read.pdf", status: "ready", parsedText: "内容", attachmentId: "stored-1" }])).toBe(true);
    expect(readyToSendAttachments([{ filename: "read.pdf", status: "uploading" }])).toBe(false);
    expect(readyToSendAttachments([{ filename: "read.pdf", status: "error" }])).toBe(false);
    expect(readyToSendAttachments([])).toBe(true);
  });

  it("uses one persistent route for every real assistant, including project chats", async () => {
    let url = "";
    let body: FormData | undefined;
    vi.stubGlobal("fetch", vi.fn(async (input: string, init: RequestInit) => {
      url = input;
      body = init.body as FormData;
      return new Response(JSON.stringify({filename: "guide.txt", file_type: "txt", text: "内容", chars: 2,
        truncated: false, attachment_id: "persisted-id", module_id: "web_agent", persisted: true}), {status: 200});
    }));
    const result = await parseAssistantSourceFile(new File(["内容"], "guide.txt"),
      {graph_id: "web_agent"}, "PR-1");
    expect(url).toBe("/api/ai-sources/parse-file");
    expect(body?.get("module_id")).toBe("web_agent");
    expect(body?.get("project_id")).toBe("PR-1");
    expect(result.attachment_id).toBe("persisted-id");
    vi.unstubAllGlobals();
  });

  it("returns every parsed document to the current agent in source order", () => {
    const output = buildAssistantSourcesMessage("提取表格字段", [
      { filename: "image.png", parsedText: "提取的界面结构", status: "ready", attachmentId: "stored-image" },
      { filename: "guide.docx", parsedText: "提取的接口表格", status: "ready", attachmentId: "stored-doc" },
    ]);
    expect(output).toContain("【附件ID:stored-image｜image.png】\n提取的界面结构");
    expect(output).toContain("【附件ID:stored-doc｜guide.docx】\n提取的接口表格");
    expect(output.endsWith("\n\n提取表格字段")).toBe(true);
    expect(buildAssistantSourcesMessage("", [])).toBe("");
  });
});
