import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { APIParseDialog } from "@/features/testlab/legacy/components/api-tests/api-parse-dialog";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const fetchMock = vi.fn();
const conflict = {
  detail: {
    error: "发现破坏性变更，必须逐项审批",
    approval_scopes: [{
      change_key: "change-hash-123",
      operation: "DELETE /pets/{id}",
      level: "ERR",
      changes: [{ id: "operation-removed", message: "DELETE /pets/{id} was removed" }],
    }],
    operation_changes: {
      "DELETE /pets/{id}": [{ id: "operation-removed", message: "legacy display only", level: "ERR" }],
    },
  },
};

function response(payload: unknown, ok = true, status = 200) {
  return Promise.resolve({ ok, status, json: async () => payload } as Response);
}

function renderDialog(onSuccess = vi.fn()) {
  render(
    <APIParseDialog
      open
      onOpenChange={vi.fn()}
      projectIdentifier="project-test"
      onSuccess={onSuccess}
    />,
  );
  return onSuccess;
}

function selectFile(file: File) {
  fireEvent.change(document.querySelector<HTMLInputElement>("#openapiFile")!, {
    target: { files: [file] },
  });
}

function fillApproval() {
  fireEvent.change(screen.getByLabelText(/审批理由/), {
    target: { value: "调用方已完成兼容迁移，允许本次破坏性调整" },
  });
  fireEvent.change(screen.getByLabelText(/审批到期时间/), {
    target: { value: "2027-01-02T03:04" },
  });
}

function jsonBody(callIndex: number) {
  return JSON.parse(String(fetchMock.mock.calls[callIndex][1].body)) as Record<string, unknown>;
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

it("requires an explicit LLM review before import and persists a scoped JSON retry", async () => {
  fetchMock
    .mockReturnValueOnce(response({
      filename: "api.docx",
      spec: { openapi: "3.0.0", paths: { "/pets": {} } },
      quality: {
        summary: { total: 1, need_review: 1 },
        rows: [{ method: "GET", path: "/pets", summary: "", tag: "", parameter_count: 0, warnings: ["请复核"] }],
      },
    }))
    .mockReturnValueOnce(response(conflict, false, 409))
    .mockReturnValueOnce(response({
      spec_version_id: "spec-version-llm",
      contract_check: { status: "approved" },
      diff: { new: 0, changed: 1, unchanged: 0, removed: 0 },
    }));
  const onSuccess = renderDialog();
  selectFile(new File(["doc binary placeholder"], "api.docx"));
  fireEvent.click(screen.getByRole("button", { name: "开始解析" }));
  const importButton = await screen.findByRole("button", { name: /确认导入/ });

  expect(importButton).toBeDisabled();
  expect(fetchMock).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("checkbox", { name: /已逐项复核并确认 AI 转换结果/ }));
  fireEvent.click(importButton);
  expect(await screen.findByRole("heading", { name: "破坏性变更审批" })).toBeVisible();
  expect(screen.getByText("change-hash-123")).toBeVisible();
  expect(screen.getByText(/operation-removed/)).toBeVisible();
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(jsonBody(1)).toMatchObject({
    source: "llm", conversion_confirmed: true, approvals: [],
  });

  fireEvent.click(screen.getByRole("button", { name: "提交审批并继续导入" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("请为第 1 项破坏性变更填写审批理由和到期时间");
  expect(fetchMock).toHaveBeenCalledTimes(2);
  fillApproval();
  fireEvent.click(screen.getByRole("button", { name: "提交审批并继续导入" }));
  await waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1));
  expect(jsonBody(2).approvals).toEqual([{
    change_key: "change-hash-123",
    reason: "调用方已完成兼容迁移，允许本次破坏性调整",
    expires_at: new Date("2027-01-02T03:04").toISOString(),
  }]);
  expect(JSON.stringify(jsonBody(2).approvals)).not.toContain("operation");
  expect(screen.getByTestId("spec-version-id")).toHaveTextContent("spec-version-llm");
  expect(screen.getByTestId("contract-status")).toHaveTextContent("approved");
});

it("keeps the YAML file and adds scoped approvals to a complete multipart retry", async () => {
  fetchMock
    .mockReturnValueOnce(response(conflict, false, 409))
    .mockReturnValueOnce(response({
      spec_version_id: "spec-version-yaml",
      contract_check: { status: "approved" },
      diff: { new: 1, changed: 0, unchanged: 0, removed: 0 },
    }));
  const onSuccess = renderDialog();
  const file = new File(["openapi: 3.0.0\npaths: {}"], "api.yaml", { type: "application/yaml" });
  selectFile(file);
  fireEvent.click(screen.getByRole("button", { name: "开始解析" }));
  expect(await screen.findByRole("heading", { name: "破坏性变更审批" })).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("发现破坏性变更");
  expect(screen.queryByRole("button", { name: "开始解析" })).toBeNull();
  expect(fetchMock).toHaveBeenCalledTimes(1);
  fillApproval();
  fireEvent.click(screen.getByRole("button", { name: "提交审批并继续导入" }));
  await waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1));

  const [url, init] = fetchMock.mock.calls[1];
  expect(url).toBe("/api/v2/upload-api-doc-file");
  expect(init.method).toBe("POST");
  expect(init.body).toBeInstanceOf(FormData);
  const form = init.body as FormData;
  expect(form.get("project_identifier")).toBe("project-test");
  const retryFile = form.get("file");
  expect(retryFile).toBeInstanceOf(File);
  expect(retryFile).toEqual(file);
  expect(form.get("conversion_confirmed")).toBe("false");
  expect(JSON.parse(String(form.get("approvals")))).toEqual([{
    change_key: "change-hash-123",
    reason: "调用方已完成兼容迁移，允许本次破坏性调整",
    expires_at: new Date("2027-01-02T03:04").toISOString(),
  }]);
  expect([...form.keys()].sort()).toEqual(["approvals", "conversion_confirmed", "file", "project_identifier"]);
  expect(screen.getByTestId("spec-version-id")).toHaveTextContent("spec-version-yaml");
  expect(toast.error).not.toHaveBeenCalledWith("解析失败");
});

it("does not submit an operation-wide approval for an old 409 report", async () => {
  fetchMock.mockReturnValueOnce(response({
    detail: { error: "legacy conflict", operation_changes: conflict.detail.operation_changes },
  }, false, 409));
  renderDialog();
  selectFile(new File(['{"openapi":"3.0.0","paths":{}}'], "api.json", { type: "application/json" }));
  fireEvent.click(screen.getByRole("button", { name: "开始解析" }));

  expect(await screen.findByRole("heading", { name: "破坏性变更审批" })).toBeVisible();
  expect(screen.getByText(/没有可提交的 change_key 审批范围/)).toBeVisible();
  expect(screen.getByRole("button", { name: "提交审批并继续导入" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "返回修改" }));
  expect(screen.getByRole("button", { name: "开始解析" })).toBeVisible();
});


it("shows severity, evidence and structural before/after without claiming verified truth", async () => {
  fetchMock.mockReturnValueOnce(response({
    filename: "offline-preview.md",
    spec: { openapi: "3.0.0", paths: { "/teams/{id}": {} } },
    quality: {
      summary: { total: 2, need_review: 0, info_count: 1 },
      rows: [
        { method: "GET", path: "/health", summary: "", tag: "", parameter_count: 0,
          severity: "info", warnings: ["未发现参数，需确认原文是否确实无参数"] },
        { method: "GET", path: "/teams/{id}", summary: "", tag: "", parameter_count: 1,
          severity: "review", warnings: [],
          refinement: {
            status: "completed", changed_fields: ["parameters"],
            source: [{ locator: "matched_api_path", line_start: 3, line_end: 4, excerpt_hash: "cafe1234cafe1234" }],
            changes: { parameters: {
              before: [],
              after: [{ name: "id", in: "path", required: true, schema: { type: "integer" } }],
            } },
          } },
      ],
    },
  }));
  renderDialog();
  selectFile(new File(["offline UI sample"], "sample.md"));
  fireEvent.click(screen.getByRole("button", { name: "开始解析" }));
  expect(await screen.findByText(/未发现需重点复核的缺失/)).toBeVisible();
  expect(screen.getByText(/普通提示 1 个/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "查看 GET /teams/{id} 的补充记录" }));
  expect(screen.getByText(/第 3–4 行/)).toBeVisible();
  expect(screen.getByText("cafe1234cafe1234")).toBeVisible();
  expect(screen.getByText("补前：[]")).toBeVisible();
  expect(screen.getByText("补后：[{\"name\":\"id\",\"in\":\"path\",\"required\":true,\"schema\":{\"type\":\"integer\"}}]")).toBeVisible();
  expect(screen.getByText(/不代表字段已由事实确认/)).toBeVisible();
  expect(screen.getByRole("checkbox", { name: /已逐项复核并确认 AI 转换结果/ })).toBeEnabled();
});


it("blocks confirmation and preview fetch when a required path parameter is unresolved", async () => {
  fetchMock.mockReturnValueOnce(response({
    filename: "missing.md",
    spec: { openapi: "3.0.0", paths: { "/teams/{id}": {} } },
    quality: {
      summary: { total: 1, need_review: 1, info_count: 0 },
      rows: [{
        method: "GET", path: "/teams/{id}", summary: "", tag: "", parameter_count: 0,
        issues: [{ code: "required_path_parameter", field: "parameters", severity: "review", message: "缺少必填 path 参数: id" }],
        warnings: ["缺少必填 path 参数: id"],
        refinement: { status: "no_source", source: [], error: "未定位到原文" },
      }],
    },
  }));
  renderDialog();
  selectFile(new File(["missing parameter"], "missing.md"));
  fireEvent.click(screen.getByRole("button", { name: "开始解析" }));
  expect(await screen.findByText(/仍有 1 个必填 path 参数未补齐/)).toBeVisible();
  expect(screen.getByRole("checkbox", { name: /已逐项复核并确认 AI 转换结果/ })).toBeDisabled();
  expect(screen.getByRole("button", { name: /确认导入/ })).toBeDisabled();
  expect(fetchMock).toHaveBeenCalledTimes(1);
});
