import * as React from "react";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EnhancedTestArtifactsPanel } from "@/features/testlab/legacy/components/web-tests/test-artifacts-panel-enhanced";
import { listWebTests } from "@/features/testlab/legacy/lib/api/web-tests";

vi.mock("@/features/testlab/legacy/lib/api/web-tests", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/features/testlab/legacy/lib/api/web-tests")>();
  return { ...actual, listWebTests: vi.fn() };
});

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

const caseArtifact = {
  id: "attachment-1", type: "web_test_case", file_name: "test-cases.json",
  description: "场景测试用例", file_size: 100, content_type: "application/json",
  object_name: "web-tests/PR-1/sub-functions/scene-1/test-cases.json",
  created_at: "2026-11-17T00:00:00Z",
};

function artifact(id: string) {
  return { ...caseArtifact, id };
}

function mockArtifacts(artifacts: Array<typeof caseArtifact>) {
  const contents: Record<string, string | null> = {
    "attachment-1": JSON.stringify(Array.from({ length: 10 }, (_, index) => ({
      name: `用例-${index + 1}`, steps: [{ action: "click" }],
    }))),
    "attachment-2": '[{"name": "另一附件用例"}]',
    fallback: JSON.stringify({ test_cases: null, cases: [{ name: "兼容结构用例" }] }),
    invalid: "not-json",
    failed: null,
  };
  vi.stubGlobal("fetch", vi.fn().mockImplementation(async (input: RequestInfo | URL) => {
    const url = input instanceof Request ? input.url : String(input);
    if (url.includes("/artifacts")) {
      return Response.json({ data: { artifacts } });
    }
    const id = url.match(/attachments\/([^/]+)\/content/)?.[1];
    if (id && id in contents) {
      return contents[id] === null
        ? new Response("unavailable", { status: 503 })
        : Response.json({ content: contents[id] });
    }
    throw new Error(`未预期的附件请求: ${url}`);
  }));
}


describe("测试用例真实数量展示", () => {
  beforeEach(() => {
    vi.spyOn(console, "log").mockImplementation(() => undefined);
    vi.mocked(listWebTests).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 100 });
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("完整读取十个真实用例后仅上报一次十条数量，不因附件文件数变成一", async () => {
    const onCount = vi.fn();
    mockArtifacts([caseArtifact]);

    render(<EnhancedTestArtifactsPanel projectId="PR-1" subFunctionId="scene-1" onTestCasesCountChange={onCount} />);

    await screen.findByText("用例-1");
    expect(await screen.findByText("10 条用例")).toBeInTheDocument();
    await waitFor(() => expect(onCount).toHaveBeenCalledTimes(1));
    expect(onCount).toHaveBeenCalledWith(10, "scene-1");
    expect(screen.queryByText("用例读取失败，统计已保留")).not.toBeInTheDocument();
  });

  it("有效空数组是可以核验的零条，而不是一个附件文件", async () => {
    const onCount = vi.fn();
    mockArtifacts([caseArtifact]);
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.includes("/artifacts")) return Response.json({ data: { artifacts: [caseArtifact] } });
      return Response.json({ content: "[]" });
    });

    render(<EnhancedTestArtifactsPanel projectId="PR-1" subFunctionId="scene-1" onTestCasesCountChange={onCount} />);

    expect(await screen.findByText("0 条用例")).toBeInTheDocument();
    await waitFor(() => expect(onCount).toHaveBeenCalledWith(0, "scene-1"));
  });

  it("和后端兼容同一套 test_cases / cases 回退结构", async () => {
    const onCount = vi.fn();
    mockArtifacts([artifact("fallback")]);

    render(<EnhancedTestArtifactsPanel projectId="PR-1" subFunctionId="scene-1" onTestCasesCountChange={onCount} />);

    expect(await screen.findByText("1 条用例")).toBeInTheDocument();
    expect(await screen.findByText("兼容结构用例")).toBeInTheDocument();
    await waitFor(() => expect(onCount).toHaveBeenCalledWith(1, "scene-1"));
  });

  it.each(["invalid", "failed"])("任一附件读取失败时不上报缺漏汇总: %s", async (badId) => {
    const onCount = vi.fn();
    mockArtifacts([caseArtifact, artifact(badId)]);

    render(<EnhancedTestArtifactsPanel projectId="PR-1" subFunctionId="scene-1" onTestCasesCountChange={onCount} />);

    expect(await screen.findByText("用例读取失败，统计已保留")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("verified-case-count")).toHaveTextContent("—"));
    expect(onCount).not.toHaveBeenCalled();
  });
});
