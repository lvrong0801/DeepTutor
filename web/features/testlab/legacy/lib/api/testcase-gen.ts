import { apiClient } from "./client";

// ---------- 类型 ----------

export const CASE_TYPES = [
  "functional",
  "ui",
  "boundary",
  "exception",
  "realtime",
  "permission",
  "scenario",
  "security",
  "api",
  "performance",
] as const;
export const TEST_CATEGORIES = ["functional", "ui", "api", "performance", "security"] as const;
export const PRIORITIES = ["P0", "P1", "P2", "P3"] as const;

export const CASE_TYPE_LABELS: Record<string, string> = {
  functional: "功能",
  boundary: "边界",
  exception: "异常",
  realtime: "实时性",
  permission: "权限",
  scenario: "场景",
  ui: "界面",
  api: "接口",
  performance: "性能",
  security: "安全",
};

export const CASE_CATEGORY_LABELS: Record<string, string> = {
  functional: "功能",
  ui: "界面",
  api: "接口",
  performance: "性能",
  security: "安全",
};

export const REVIEW_STATE_LABELS: Record<string, string> = {
  pending: "待评审",
  approved: "已通过",
  edited: "已修改",
  rejected: "已拒绝",
};

export const CASE_STATUS_LABELS: Record<string, string> = {
  draft: "草稿",
  adopted: "已采纳",
  archived: "已归档",
};

export const TASK_STATUS_LABELS: Record<string, string> = {
  pending: "排队中",
  running: "执行中",
  done: "已完成",
  error: "失败",
  cancelled: "已取消",
};

export const TASK_KIND_LABELS: Record<string, string> = {
  analyze: "提取测试点",
  generate: "生成用例",
  expert_review: "专家评审",
};

export interface SourceItem {
  kind: string;
  payload: unknown;
}

export interface AnalysisBatch {
  id: string;
  objective: string;
  mode: "review" | "direct";
  status: string;
  sources: SourceItem[];
  requested_count: number;
  case_types: string[];
  priority_bias: string;
  scenario_count: number;
  point_count: number;
  case_count: number;
  reviewed_count: number | null;
  pending_count: number | null;
  task_id: string | null;
  error: string | null;
  /** 本批产出的测试点/用例归入的项目版本号;null=未归档 */
  case_version?: number | null;
  created_at: string | null;
  updated_at: string | null;
  scenarios?: Scenario[];
}

/** 项目在用版本(由本批次的 case_version 派生) */
export interface CaseVersion {
  case_version: number;
  batches: number;
  points: number;
  cases: number;
  latest_at: string | null;
}

export interface Scenario {
  id: string;
  batch_id: string;
  seq: number;
  name: string;
  module: string | null;
  flow_kind: "main" | "exception";
  actors: string[];
}

export interface SourceQuote {
  kind?: string;
  source: string;
  quote: string;
}

export interface TestPoint {
  id: string;
  batch_id: string;
  scenario_id: string | null;
  module: string | null;
  title: string;
  intent: string | null;
  test_category: string;
  priority_suggested: string;
  design_methods: string[];
  source_quotes: SourceQuote[];
  review_state: string;
  review_comment: string | null;
  expert_verdict: string | null;
  expert_comment: string | null;
  is_manual: boolean;
  case_version?: number | null;
  created_at: string | null;
}

export interface LibraryCaseStep {
  step?: number;
  action: string;
  expected: string;
}

export interface LibraryCase {
  id: string;
  batch_id: string | null;
  case_no: string | null;
  title: string;
  module: string | null;
  sub_module: string | null;
  feature_point: string | null;
  case_type: string;
  test_category: string;
  priority: string;
  design_methods: string[];
  preconditions: string | null;
  steps: LibraryCaseStep[];
  expected_result: string | null;
  test_data: string | null;
  related_interface: string | null;
  remarks: string | null;
  requirement_ref: string | null;
  source_quotes: SourceQuote[];
  point_ids: string[];
  status: string;
  requirement_changed: boolean;
  case_version?: number | null;
  created_at: string | null;
  updated_at?: string | null;
}

export interface CaseStats {
  total: number;
  modules: number;
  batches: number;
  stale: number;
  by_status: { draft: number; adopted: number; archived: number };
}

export interface GenTask {
  id: string;
  kind: string;
  status: string;
  payload: Record<string, unknown>;
  result: Record<string, unknown>;
  error: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface DocTemplate {
  key: string;
  name: string;
  description: string;
  content: string;
}

export interface CaseDocument {
  id: string;
  title: string | null;
  content: string;
  source: string;
  template_key: string | null;
  created_at: string | null;
  updated_at: string | null;
}

// ---------- 事件流 ----------

export interface TaskEvent {
  seq: number;
  type: string;
  [key: string]: unknown;
}

export interface TaskEventHandlers {
  onEvent?: (event: TaskEvent) => void;
  onError?: (error: Error) => void;
  onDone?: () => void;
}

export function streamTaskEvents(
  projectIdentifier: string,
  taskId: string,
  handlers: TaskEventHandlers,
  lastEventId = 0
): () => void {
  const controller = new AbortController();
  const url = `/api/v2/projects/${projectIdentifier}/testcase/tasks/${taskId}/events?last_event_id=${lastEventId}`;

  (async () => {
    try {
      const response = await fetch(url, {
        credentials: "include",
        signal: controller.signal,
        headers: { Accept: "text/event-stream" },
      });
      if (!response.ok || !response.body) {
        throw new Error(`事件流请求失败: ${response.status}`);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buffer.indexOf("\n\n")) !== -1) {
          const raw = buffer.slice(0, idx);
          buffer = buffer.slice(idx + 2);
          const dataLine = raw
            .split("\n")
            .find((line) => line.startsWith("data:"));
          if (!dataLine) continue;
          const payload = dataLine.slice(5).trim();
          if (!payload) continue;
          try {
            handlers.onEvent?.(JSON.parse(payload) as TaskEvent);
          } catch {
            // 忽略无法解析的帧
          }
        }
      }
      handlers.onDone?.();
    } catch (error) {
      if ((error as Error).name === "AbortError") return;
      handlers.onError?.(error as Error);
    }
  })();

  return () => controller.abort();
}

// ---------- REST ----------

const base = (projectIdentifier: string) =>
  `/projects/${projectIdentifier}/testcase`;

// ---------- 来源文件解析 ----------

export interface ParsedSourceFile {
  filename: string;
  file_type: string;
  text: string;
  chars: number;
  truncated: boolean;
  /** 解析前的原始字符数(截断时用于说明丢了多少) */
  total_chars?: number;
  /** PDF 等分页文档的总页数 */
  pages?: number | null;
  /** 实际解析到的页数 */
  pages_read?: number | null;
  /** 实际使用的解析器,例如 pymupdf4llm / pymupdf4llm+vision / python-docx */
  parser?: string | null;
  /** 解析覆盖情况说明(页数、公式回退、扫描页识别失败等) */
  notes?: string[];
  attachment_id?: string;
  module_id?: string;
  project_id?: string | null;
  persisted?: boolean;
  download_url?: string;
}

export interface KnowledgeBaseStatus {
  available: boolean;
  kb_name: string | null;
  server_url: string | null;
  reason: string | null;
  detail: string | null;
}

/** 知识库(RAG)是否真的能检索:开关默认打开前必须先问它 */
export async function getKnowledgeBaseStatus(
  projectIdentifier: string
): Promise<KnowledgeBaseStatus> {
  const response = await fetch(
    `/api/v2${base(projectIdentifier)}/knowledge-base/status`,
    { credentials: "include" }
  );
  if (!response.ok) {
    throw new Error(`知识库状态检查失败: ${response.status}`);
  }
  return response.json();
}


export const SOURCE_FILE_ACCEPT =
  ".docx,.pdf,.xlsx,.csv,.txt,.md,.json,.yaml,.yml,.xml,.log,.png,.jpg,.jpeg,.webp,.bmp,.gif";

export async function parseSourceFile(
  projectIdentifier: string,
  file: File
): Promise<ParsedSourceFile> {
  const formData = new FormData();
  formData.append("file", file);

  const response = await fetch(
    `/api/v2${base(projectIdentifier)}/sources/parse-file`,
    {
      method: "POST",
      credentials: "include",
      body: formData,
    }
  );

  if (!response.ok) {
    let message = `上传失败: ${response.status}`;
    try {
      const data = await response.json();
      message = data?.detail || data?.message || message;
    } catch {
      // 保留默认错误信息
    }
    throw new Error(message);
  }

  return response.json();
}

export async function parseAssistantSourceFile(
  file: File,
  assistant: { graph_id?: string } | null,
  projectIdentifier?: string,
): Promise<ParsedSourceFile> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("module_id", assistant?.graph_id || "");
  if (projectIdentifier) formData.append("project_id", projectIdentifier);
  const response = await fetch("/api/ai-sources/parse-file", {
    method: "POST",
    credentials: "include",
    body: formData,
  });
  if (!response.ok) {
    let message = `上传失败: ${response.status}`;
    try {
      const data = await response.json();
      message = data?.detail || data?.message || message;
    } catch {
      // The HTTP failure is still actionable without a JSON body.
    }
    throw new Error(message);
  }
  return response.json();
}

// ---------- 网页抓取 ----------

export interface ParsedWebPage {
  url: string;
  title: string;
  text: string;
  chars: number;
  truncated: boolean;
}

export async function parseSourceUrl(
  projectIdentifier: string,
  url: string
): Promise<ParsedWebPage> {
  const response = await fetch(
    `/api/v2${base(projectIdentifier)}/sources/parse-url`,
    {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    }
  );

  if (!response.ok) {
    let message = `抓取失败: ${response.status}`;
    try {
      const data = await response.json();
      message = data?.detail || data?.message || message;
    } catch {
      // 保留默认错误信息
    }
    throw new Error(message);
  }

  return response.json();
}

export interface TaskCreatePayload {
  kind: "analyze" | "generate" | "expert_review";
  objective?: string;
  mode?: "review" | "direct";
  sources?: SourceItem[];
  count?: number;
  case_types?: string[];
  per_type_counts?: Record<string, number>;
  priority?: string;
  batch_id?: string;
  point_ids?: string[];
  cases_per_point?: number;
  /** 归档到哪个项目版本;"new"=后端分配下一个新版本;数字字符串=复用已有版本 */
  version?: string;
}

export const testcaseGenApi = {
  // 任务
  createTask: (p: string, body: TaskCreatePayload) =>
    apiClient.post<GenTask>(`${base(p)}/tasks`, body),
  listTasks: (p: string, limit = 20, offset = 0) =>
    apiClient.get<{ tasks: GenTask[]; total: number }>(`${base(p)}/tasks`, {
      params: { limit, offset },
    }),
  getTask: (p: string, taskId: string) =>
    apiClient.get<GenTask>(`${base(p)}/tasks/${taskId}`),
  cancelTask: (p: string, taskId: string) =>
    apiClient.post<GenTask>(`${base(p)}/tasks/${taskId}/cancel`),
  retryTask: (p: string, taskId: string) =>
    apiClient.post<{ id: string; status: string }>(`${base(p)}/tasks/${taskId}/retry`),

  // 批次
  listBatches: (p: string, limit = 30) =>
    apiClient.get<{ batches: AnalysisBatch[] }>(`${base(p)}/analysis-batches`, {
      params: { limit },
    }),
  getBatch: (p: string, batchId: string) =>
    apiClient.get<AnalysisBatch>(`${base(p)}/analysis-batches/${batchId}`),
  deleteBatch: (p: string, batchId: string) =>
    apiClient.delete<void>(`${base(p)}/analysis-batches/${batchId}`),

  // 版本管理
  listVersions: (p: string) =>
    apiClient.get<{ versions: CaseVersion[] }>(`${base(p)}/versions`),
  setBatchVersion: (p: string, batchId: string, case_version: number | null) =>
    apiClient.put<AnalysisBatch>(`${base(p)}/analysis-batches/${batchId}/version`, {
      case_version,
    }),

  // 测试点
  listPoints: (
    p: string,
    params: {
      batch_id?: string;
      scenario_id?: string;
      review_state?: string;
      test_category?: string;
      case_version?: number;
      q?: string;
      limit?: number;
      offset?: number;
    } = {}
  ) => apiClient.get<{ points: TestPoint[]; total: number }>(`${base(p)}/points`, { params }),
  createPoint: (p: string, body: Partial<TestPoint> & { batch_id: string; title: string }) =>
    apiClient.post<TestPoint>(`${base(p)}/points`, body),
  updatePoint: (p: string, pointId: string, body: Partial<TestPoint>) =>
    apiClient.put<TestPoint>(`${base(p)}/points/${pointId}`, body),
  reviewPoints: (p: string, ids: string[], action: "approve" | "reject", comment = "") =>
    apiClient.post<{ updated: number }>(`${base(p)}/points/review`, { ids, action, comment }),
  deletePoints: (p: string, ids: string[]) =>
    apiClient.post<{ deleted: number }>(`${base(p)}/points/delete`, { ids }),
  clearPoints: (p: string, batchId: string) =>
    apiClient.post<{ deleted: number }>(`${base(p)}/points/clear`, { batch_id: batchId }),
  movePoints: (p: string, ids: string[], scenarioId: string | null) =>
    apiClient.post<{ updated: number }>(`${base(p)}/points/move`, { ids, scenario_id: scenarioId }),
  expertReview: (p: string, body: { batch_id?: string; point_ids?: string[]; objective?: string }) =>
    apiClient.post<GenTask>(`${base(p)}/points/expert-review`, body),

  // 用例库
  listCases: (
    p: string,
    params: {
      batch_id?: string;
      module?: string;
      case_type?: string;
      test_category?: string;
      priority?: string;
      status?: string;
      stale?: boolean;
      case_version?: number;
      q?: string;
      limit?: number;
      offset?: number;
    } = {}
  ) => apiClient.get<{ cases: LibraryCase[]; total: number }>(`${base(p)}/cases`, { params }),
  getCase: (p: string, caseId: string) =>
    apiClient.get<LibraryCase>(`${base(p)}/cases/${caseId}`),
  createCase: (p: string, body: Partial<LibraryCase> & { title: string }) =>
    apiClient.post<LibraryCase>(`${base(p)}/cases`, body),
  updateCase: (p: string, caseId: string, body: Partial<LibraryCase>) =>
    apiClient.put<LibraryCase>(`${base(p)}/cases/${caseId}`, body),
  setCaseStatus: (p: string, ids: string[], status: string) =>
    apiClient.post<{ updated: number }>(`${base(p)}/cases/status`, { ids, status }),
  deleteCases: (p: string, ids: string[]) =>
    apiClient.post<{ deleted: number }>(`${base(p)}/cases/delete`, { ids }),
  caseExportUrl: (p: string, format: "xlsx" | "csv" | "json", ids?: string[], caseVersion?: number) =>
    `/api/v2/projects/${p}/testcase/cases/export?format=${format}${ids?.length ? `&ids=${ids.join(",")}` : ""}${caseVersion ? `&case_version=${caseVersion}` : ""}`,

  // 统计
  getStats: (p: string, caseVersion?: number) =>
    apiClient.get<CaseStats>(`${base(p)}/stats`, {
      params: caseVersion ? { case_version: caseVersion } : {},
    }),
  getModules: (p: string) => apiClient.get<{ modules: string[] }>(`${base(p)}/modules`),

  // 文档
  listDocuments: (p: string) =>
    apiClient.get<{ documents: CaseDocument[] }>(`${base(p)}/documents`),
  getDocument: (p: string, docId: string) =>
    apiClient.get<CaseDocument>(`${base(p)}/documents/${docId}`),
  createDocument: (p: string, body: { title?: string | null; content?: string; source?: string; template_key?: string }) =>
    apiClient.post<CaseDocument>(`${base(p)}/documents`, body),
  updateDocument: (p: string, docId: string, body: { title?: string | null; content?: string }) =>
    apiClient.put<CaseDocument>(`${base(p)}/documents/${docId}`, body),
  deleteDocument: (p: string, docId: string) =>
    apiClient.delete<void>(`${base(p)}/documents/${docId}`),
  getDocTemplates: (p: string) =>
    apiClient.get<{ templates: DocTemplate[] }>(`${base(p)}/documents/templates`),
};
