/**
 * 测试数据集 API(API/Web/性能三模块共用,按 module 区分)
 */

import { apiClient } from "./client";

export type DatasetModule = "api" | "web" | "perf" | "perf_llm" | "perf_business" | "android";
export type DatasetKind = "json" | "text" | "table";

export interface DatasetItem {
  id: string;
  module: DatasetModule;
  module_label: string;
  name: string;
  kind: DatasetKind;
  kind_label: string;
  row_count: number | null;
  source_filename: string | null;
  description: string | null;
  content_chars: number;
  created_at: string;
  updated_at: string;
}

export interface DatasetDetail extends DatasetItem {
  content: string;
}

function base(projectIdentifier: string) {
  return `/projects/${projectIdentifier}/datasets`;
}

export async function listDatasets(
  projectIdentifier: string,
  module: DatasetModule,
  search?: string,
): Promise<{ items: DatasetItem[]; total: number }> {
  return apiClient.get(base(projectIdentifier), {
    params: { module, search: search || undefined,
      include_legacy_perf: ["perf_llm", "perf_business"].includes(module) || undefined },
  });
}

export async function getDataset(
  projectIdentifier: string,
  datasetId: string,
): Promise<DatasetDetail> {
  return apiClient.get(`${base(projectIdentifier)}/${datasetId}`);
}

export async function createDataset(
  projectIdentifier: string,
  body: {
    module: DatasetModule;
    name: string;
    kind: "json" | "text";
    content: string;
    description?: string;
  },
): Promise<DatasetDetail> {
  return apiClient.post(base(projectIdentifier), body);
}

export async function uploadDataset(
  projectIdentifier: string,
  body: { module: DatasetModule; name: string; description?: string; file: File },
): Promise<DatasetDetail> {
  const formData = new FormData();
  formData.append("module", body.module);
  formData.append("name", body.name);
  if (body.description) formData.append("description", body.description);
  formData.append("file", body.file);

  const response = await fetch(`${"/api/v2"}${base(projectIdentifier)}/upload`, {
    method: "POST",
    credentials: "include",
    body: formData,
  });
  if (!response.ok) {
    let message = `HTTP error! status: ${response.status}`;
    try {
      const error = await response.json();
      message = error?.detail || error?.message || message;
    } catch {
      /* 非 JSON 响应 */
    }
    throw new Error(message);
  }
  return response.json();
}

export async function updateDataset(
  projectIdentifier: string,
  datasetId: string,
  body: { name?: string; content?: string; description?: string },
): Promise<DatasetDetail> {
  return apiClient.patch(`${base(projectIdentifier)}/${datasetId}`, body);
}

export async function deleteDataset(
  projectIdentifier: string,
  datasetId: string,
): Promise<void> {
  return apiClient.delete(`${base(projectIdentifier)}/${datasetId}`);
}

/** 导出格式:table 选 csv/xlsx,json/text 选 raw(原文导出) */
export type DatasetExportFormat = "csv" | "xlsx" | "raw";

function parseContentDispositionName(header: string | null, fallback: string): string {
  if (header) {
    const star = header.match(/filename\*=(?:utf-8|UTF-8)''([^;]+)/);
    if (star?.[1]) {
      try {
        return decodeURIComponent(star[1].trim());
      } catch {
        /* 非法编码时用原名 */
      }
    }
    const plain = header.match(/filename="?([^";]+)"?/);
    if (plain?.[1]) return plain[1].trim();
  }
  return fallback;
}

/** 下载数据集附件(浏览器触发保存) */
export async function exportDataset(
  projectIdentifier: string,
  dataset: Pick<DatasetItem, "id" | "name" | "kind">,
  format: DatasetExportFormat,
): Promise<void> {
  const response = await fetch(
    `${"/api/v2"}${base(projectIdentifier)}/${dataset.id}/export?format=${format}`,
    { credentials: "include" },
  );
  if (!response.ok) {
    let message = `HTTP error! status: ${response.status}`;
    try {
      const error = await response.json();
      message = error?.detail || error?.message || message;
    } catch {
      /* 非 JSON 响应 */
    }
    throw new Error(message);
  }
  const ext = format === "raw" ? (dataset.kind === "json" ? ".json" : ".txt") : `.${format}`;
  const filename = parseContentDispositionName(
    response.headers.get("content-disposition"),
    `${dataset.name}${ext}`,
  );
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}
