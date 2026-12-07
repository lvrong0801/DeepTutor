/**
 * API 解析对话框（增强版）
 *
 * 支持两种方式：
 * 1. 输入 OpenAPI 文档的 URL
 * 2. 上传本地 JSON 文件
 */
"use client";

import { useState } from "react";
import { Upload, FileCode, Loader2, CheckCircle2, FolderOpen, Link as LinkIcon } from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { toast } from "sonner";

interface APIParseDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectIdentifier: string;
  onSuccess?: () => void;
}

type SourceType = "url" | "file";
type Step = "input" | "parsing" | "preview" | "approval" | "success";

interface QualityIssue {
  code: string;
  field: string;
  message: string;
  severity: "review" | "info";
}

interface EvidenceLocation {
  locator: string;
  line_start: number;
  line_end: number;
  excerpt_hash: string;
}

interface RefinementMeta {
  status?: string;
  changed_fields?: string[];
  source?: EvidenceLocation[];
  error?: string;
  changes?: Record<string, { before?: unknown; after?: unknown }>;
}

interface QualityRow {
  method: string;
  path: string;
  summary: string;
  tag: string;
  parameter_count: number;
  warnings: string[];
  issues?: QualityIssue[];
  severity?: "review" | "info";
  refinement?: RefinementMeta;
}

type OpenAPISpec = Record<string, unknown>;

interface PreviewPayload {
  filename: string;
  spec: OpenAPISpec;
  quality: {
    rows: QualityRow[];
    summary: { total: number; need_review: number; info_count?: number };
  };
}

const REFINEMENT_LABELS: Record<string, string> = {
  completed: "已补充，待复核",
  no_source: "未定位到原文",
  failed: "未能自动补充",
  no_change: "未产生有效补充",
  not_required: "未请求补充",
};

const REFINEMENT_SOURCES: Record<string, string> = {
  matched_api_path: "原文接口段",
  explicit_shared_section: "原文公共段",
};

interface ContractChange {
  id: string;
  message: string;
  level?: string;
}

interface ApprovalScope {
  change_key: string;
  operation: string;
  level: string;
  changes: ContractChange[];
}

interface ContractReport {
  status?: string;
  error?: string;
  approval_scopes?: ApprovalScope[];
  // 仅用于兼容旧报告的展示；审批请求只使用 approval_scopes.change_key。
  operation_changes?: Record<string, ContractChange[]>;
}

interface ApprovalRequest {
  change_key: string;
  reason: string;
  expires_at: string;
}

interface ApprovalFormEntry extends ApprovalRequest {
  reason: string;
  expires_at: string;
}

interface ImportResult {
  spec_version_id?: string;
  total_tags?: number;
  total_endpoints?: number;
  tag_folders?: { folder_name: string; endpoint_count: number }[];
  removed_endpoints?: { display_name: string }[];
  diff?: Partial<Record<"new" | "changed" | "unchanged" | "removed", number>>;
  contract_check?: ContractReport;
}

type PendingImport =
  | { kind: "spec"; spec: OpenAPISpec; source: "llm" | "openapi"; conversionConfirmed: boolean }
  | { kind: "yaml"; file: File };

const getErrorMessage = (error: unknown, fallback: string) =>
  error instanceof Error ? error.message : fallback;

const METHOD_COLORS: Record<string, string> = {
  GET: "bg-green-100 text-green-700 dark:bg-green-950/50 dark:text-green-400",
  POST: "bg-blue-100 text-blue-700 dark:bg-blue-950/50 dark:text-blue-400",
  PUT: "bg-orange-100 text-orange-700 dark:bg-orange-950/50 dark:text-orange-400",
  PATCH: "bg-purple-100 text-purple-700 dark:bg-purple-950/50 dark:text-purple-400",
  DELETE: "bg-red-100 text-red-700 dark:bg-red-950/50 dark:text-red-400",
};

export function APIParseDialog({
  open,
  onOpenChange,
  projectIdentifier,
  onSuccess,
}: APIParseDialogProps) {
  const [currentStep, setCurrentStep] = useState<Step>("input");
  const [sourceType, setSourceType] = useState<SourceType>("file");
  const [url, setUrl] = useState("");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [parsing, setParsing] = useState(false);
  const [submittingApproval, setSubmittingApproval] = useState(false);
  const [parseResult, setParseResult] = useState<ImportResult | null>(null);
  const [previewData, setPreviewData] = useState<PreviewPayload | null>(null);
  const [conversionConfirmed, setConversionConfirmed] = useState(false);
  const [expandedRefinement, setExpandedRefinement] = useState<string | null>(null);
  const [approvalOperations, setApprovalOperations] = useState<ApprovalFormEntry[]>([]);
  const [approvalScopes, setApprovalScopes] = useState<ApprovalScope[]>([]);
  const [pendingImport, setPendingImport] = useState<PendingImport | null>(null);
  const [contractCheck, setContractCheck] = useState<ContractReport | null>(null);
  const [formError, setFormError] = useState("");

  const readEndpointError = async (response: Response) => {
    const payload = (await response.json().catch(() => ({}))) as Record<string, unknown>;
    const detail = payload.detail;
    if (typeof detail === "object" && detail !== null) {
      const report = detail as ContractReport & { error?: string };
      return { ...report, message: report.error || payload.message as string || "解析失败" };
    }
    return { message: typeof detail === "string" ? detail : "解析失败" } as ContractReport & { message: string };
  };

  const showSuccess = (result: ImportResult) => {
    setContractCheck(result.contract_check ?? null);
    setParseResult(result);
    setCurrentStep("success");
    onSuccess?.();
    const diff = result.diff ?? {};
    toast.success(
      `OpenAPI 文档解析成功！新增 ${diff.new ?? 0} · 变更 ${diff.changed ?? 0} · 未变 ${diff.unchanged ?? 0} · 移除 ${diff.removed ?? 0}`
    );
  };

  // 重置表单
  const resetForm = () => {
    setCurrentStep("input");
    setSourceType("file");
    setUrl("");
    setSelectedFile(null);
    setParsing(false);
    setSubmittingApproval(false);
    setParseResult(null);
    setPreviewData(null);
    setConversionConfirmed(false);
    setExpandedRefinement(null);
    setApprovalOperations([]);
    setApprovalScopes([]);
    setPendingImport(null);
    setContractCheck(null);
    setFormError("");
  };

  const handleOpenChange = (open: boolean) => {
    if (!open) {
      resetForm();
    }
    onOpenChange(open);
  };

  // 选择文件
  const SUPPORTED_EXTS = [".json", ".yaml", ".yml", ".docx", ".pdf", ".md"];
  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) {
      const ext = "." + (file.name.split(".").pop() || "").toLowerCase();
      if (!SUPPORTED_EXTS.includes(ext)) {
        toast.error("请选择 JSON / YAML / Word(docx) / PDF / Markdown(md) 格式的文件");
        return;
      }
      if (file.size > 20 * 1024 * 1024) {
        toast.error("文件大小不能超过 20MB");
        return;
      }
      setSelectedFile(file);
    }
  };

  // 解析 OpenAPI 文件
  const handleParse = async () => {
    // 验证输入
    if (sourceType === "url" && !url.trim()) {
      toast.error("请输入 URL 地址");
      return;
    }
    if (sourceType === "file" && !selectedFile) {
      toast.error("请选择文件");
      return;
    }

    setParsing(true);
    setCurrentStep("parsing");

    try {
      const fileExt = sourceType === "file" && selectedFile
        ? "." + (selectedFile.name.split(".").pop() || "").toLowerCase()
        : "";

      if (sourceType === "file" && [".docx", ".pdf", ".md"].includes(fileExt)) {
        // Word/PDF/Markdown:AI 转换,先预览(质量报告),人工确认后才入库
        const form = new FormData();
        form.append("project_identifier", projectIdentifier);
        form.append("file", selectedFile!);
        const response = await fetch('/api/v2/preview-api-doc-file', {
          method: 'POST',
          body: form,
        });
        if (!response.ok) {
          const error = await response.json().catch(() => ({}));
          throw new Error(error.detail || error.message || '解析失败');
        }
        const preview = (await response.json()) as PreviewPayload;
        if (!preview.quality?.rows?.length) {
          throw new Error("未能从文档中识别出任何接口,请检查文档内容");
        }
        setPreviewData(preview);
        setCurrentStep("preview");
        return;
      }

      if (sourceType === "file" && [".yaml", ".yml"].includes(fileExt)) {
        // YAML:multipart 直导(机械解析,与 JSON 同等确定性)
        const form = new FormData();
        form.append("project_identifier", projectIdentifier);
        form.append("file", selectedFile!);
        const response = await fetch('/api/v2/upload-api-doc-file', {
          method: 'POST',
          body: form,
        });
        setPendingImport({ kind: "yaml", file: selectedFile! });
        if (!response.ok) {
          const error = await readEndpointError(response);
          if (response.status === 409 && (error.approval_scopes || error.operation_changes)) {
            prepareApprovals(error);
            return;
          }
          throw new Error(error.message);
        }
        showSuccess((await response.json()) as ImportResult);
        return;
      }

      const fileContent =
        sourceType === "file"
          ? JSON.parse(await selectedFile!.text()) as OpenAPISpec
          : { url: url.trim() };

      await importSpec(fileContent, { source: "openapi", conversionConfirmed: false });
    } catch (error: unknown) {
      console.error("解析 OpenAPI 失败:", error);
      toast.error(getErrorMessage(error, "解析 OpenAPI 文件失败，请检查文件格式或 URL 是否可访问"));
      setPendingImport(null);
      setCurrentStep("input");
    } finally {
      setParsing(false);
    }
  };

  const prepareApprovals = (report: ContractReport & { message?: string }) => {
    const scopes = (report.approval_scopes ?? []).filter((scope) => scope.level === "ERR");
    setApprovalScopes(scopes);
    setApprovalOperations(scopes.map(({ change_key }) => ({ change_key, reason: "", expires_at: "" })));
    setContractCheck(report);
    // 冲突报告保留在审批上下文，不作为普通异常退回 input。
    setFormError(report.message || report.error || "发现破坏性变更，请逐项填写审批理由和有效期");
    setCurrentStep("approval");
  };

  // 调增量解析接口入库(预览确认与 JSON/URL 直达共用)
  const importSpec = async (
    spec: OpenAPISpec,
    options: { source: "llm" | "openapi"; conversionConfirmed: boolean },
    approvals: ApprovalRequest[] = [],
  ) => {
    setPendingImport({ kind: "spec", spec, ...options });
    const response = await fetch('/api/v2/upload-openapi', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        project_identifier: projectIdentifier,
        parent_folder_id: null,
        file_content: spec,
        create_structure: true,
        ...options,
        conversion_confirmed: options.conversionConfirmed,
        approvals,
      }),
    });

    if (!response.ok) {
      const error = await readEndpointError(response);
      if (response.status === 409 && (error.approval_scopes || error.operation_changes)) {
        prepareApprovals(error);
        return;
      }
      throw new Error(error.message);
    }

    showSuccess((await response.json()) as ImportResult);
  };

  // 预览页确认导入
  const unresolvedRequiredPaths = previewData?.quality.rows.reduce(
    (count, row) => count + (row.issues ?? []).filter(
      issue => issue.code === "required_path_parameter",
    ).length,
    0,
  ) ?? 0;

  const handleConfirmImport = async () => {
    if (!previewData) return;
    if (unresolvedRequiredPaths > 0) {
      const message = `仍有 ${unresolvedRequiredPaths} 个必填 path 参数未补齐，请先对照原文补齐再导入`;
      setFormError(message);
      toast.error(message);
      return;
    }
    if (!conversionConfirmed) {
      const message = "请先勾选“已逐项复核并确认 AI 转换结果”，再执行导入";
      setFormError(message);
      toast.error(message);
      return;
    }
    setParsing(true);
    setFormError("");
    try {
      await importSpec(previewData.spec, { source: "llm", conversionConfirmed: true });
    } catch (error: unknown) {
      console.error("导入失败:", error);
      const message = getErrorMessage(error, "导入失败，请重试");
      setFormError(message);
      toast.error(message);
    } finally {
      setParsing(false);
    }
  };

  const updateApproval = (index: number, field: "reason" | "expires_at", value: string) => {
    setApprovalOperations((current) => current.map((entry, entryIndex) => (
      entryIndex === index ? { ...entry, [field]: value } : entry
    )));
    setFormError("");
  };

  const handleSubmitApprovals = async () => {
    if (!pendingImport) {
      setFormError("待审批文档已丢失，请返回后重新选择并解析");
      return;
    }
    const missing = approvalOperations.findIndex(({ reason, expires_at }) => !reason.trim() || !expires_at);
    if (missing >= 0) {
      setFormError(`请为第 ${missing + 1} 项破坏性变更填写审批理由和到期时间`);
      return;
    }
    let approvals: ApprovalRequest[];
    try {
      approvals = approvalOperations.map(({ change_key, reason, expires_at }) => ({
        change_key,
        reason: reason.trim(),
        expires_at: new Date(expires_at).toISOString(),
      }));
    } catch {
      setFormError("到期时间无效，请重新选择完整的日期和时间");
      return;
    }

    setParsing(true);
    setSubmittingApproval(true);
    setFormError("");
    try {
      if (pendingImport.kind === "spec") {
        await importSpec(pendingImport.spec, pendingImport, approvals);
      } else {
        // 原 File 未被读取或改写；重试时重新附带完整 multipart 和审批。
        const form = new FormData();
        form.append("project_identifier", projectIdentifier);
        form.append("file", pendingImport.file);
        form.append("conversion_confirmed", "false");
        form.append("approvals", JSON.stringify(approvals));
        const response = await fetch('/api/v2/upload-api-doc-file', { method: 'POST', body: form });
        if (!response.ok) {
          const error = await readEndpointError(response);
          if (response.status === 409 && (error.approval_scopes || error.operation_changes)) {
            prepareApprovals(error);
            return;
          }
          throw new Error(error.message);
        }
        showSuccess((await response.json()) as ImportResult);
      }
    } catch (error: unknown) {
      console.error("审批重试失败:", error);
      const message = getErrorMessage(error, "审批重试失败，请检查后重试");
      setFormError(message);
      toast.error(message);
    } finally {
      setParsing(false);
      setSubmittingApproval(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-xl">
            <FileCode className="h-5 w-5 text-primary" />
            {currentStep === "input" && "API 文档解析"}
            {currentStep === "parsing" && "正在解析..."}
            {currentStep === "preview" && (parsing ? "正在导入..." : "解析预览")}
            {currentStep === "approval" && (submittingApproval ? "正在提交审批..." : "破坏性变更审批")}
            {currentStep === "success" && "解析成功！"}
          </DialogTitle>
          <DialogDescription className="text-base">
            {currentStep === "input" &&
              "支持输入 URL 或上传 JSON / YAML / Word / PDF 文件，自动创建文件夹结构并提取接口信息"
            }
            {currentStep === "parsing" &&
              "正在解析文档并创建文件夹结构，请稍候..."
            }
            {currentStep === "preview" &&
              (parsing ? "正在提交已人工确认的转换稿并检查契约，请稍候..." : "AI 已提取接口清单,请复核方法/路径/参数,确认无误后导入(尚未写入)")
            }
            {currentStep === "approval" &&
              (submittingApproval ? "正在提交逐项审批并继续导入，请稍候..." : "仅对报告提供的 change_key 审批；每项均需填写具体理由和带时区的到期时间")
            }
            {currentStep === "success" &&
              "文档解析成功，文件夹结构已创建！"
            }
          </DialogDescription>

          {/* 安全提示 */}
          {currentStep === "input" && (
            <div className="flex items-center gap-2 rounded-lg bg-green-50 px-3 py-2 text-sm text-green-700 mt-3">
              <svg className="h-4 w-4 shrink-0" viewBox="0 0 20 20" fill="currentColor">
                <path fillRule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z" clipRule="evenodd" />
              </svg>
              <span>您的数据是安全的，不会用于 AI 训练</span>
            </div>
          )}
        </DialogHeader>

        {/* 输入步骤 */}
        {currentStep === "input" && (
          <div className="space-y-6 py-4">
            {/* 来源选择 */}
            <div className="space-y-3">
              <Label>选择来源方式</Label>
              <div className="flex gap-3">
                <Button
                  type="button"
                  variant={sourceType === "url" ? "default" : "outline"}
                  onClick={() => setSourceType("url")}
                  className="flex-1"
                >
                  <LinkIcon className="mr-2 h-4 w-4" />
                  URL 地址
                </Button>
                <Button
                  type="button"
                  variant={sourceType === "file" ? "default" : "outline"}
                  onClick={() => setSourceType("file")}
                  className="flex-1"
                >
                  <Upload className="mr-2 h-4 w-4" />
                  上传文件
                </Button>
              </div>
            </div>

            {/* URL 输入 */}
            {sourceType === "url" && (
              <div className="space-y-2">
                <Label htmlFor="apiUrl">
                  OpenAPI/Swagger URL <span className="text-destructive">*</span>
                </Label>
                <Input
                  id="apiUrl"
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                  placeholder="https://api.example.com/openapi.json"
                />
                <p className="text-xs text-muted-foreground">
                  支持公开的 OpenAPI/Swagger JSON URL
                </p>
              </div>
            )}

            {/* 文件上传 */}
            {sourceType === "file" && (
              <div className="space-y-2">
                <Label>
                  选择接口文档 <span className="text-destructive">*</span>
                </Label>
                <div className="border-2 border-dashed rounded-lg p-8 text-center hover:border-primary transition-colors">
                  <input
                    type="file"
                    id="openapiFile"
                    accept=".json,.yaml,.yml,.docx,.pdf,.md,text/markdown"
                    className="hidden"
                    onChange={handleFileSelect}
                  />
                  <label htmlFor="openapiFile" className="cursor-pointer">
                    <div className="flex flex-col items-center gap-3">
                      {selectedFile ? (
                        <>
                          <FileCode className="h-12 w-12 text-primary" />
                          <div>
                            <p className="text-sm font-medium">{selectedFile.name}</p>
                            <p className="text-xs text-muted-foreground mt-1">
                              {(selectedFile.size / 1024).toFixed(2)} KB
                            </p>
                          </div>
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={(e) => {
                              e.preventDefault();
                              setSelectedFile(null);
                            }}
                          >
                            重新选择
                          </Button>
                        </>
                      ) : (
                        <>
                          <Upload className="h-12 w-12 text-muted-foreground" />
                          <div>
                            <p className="text-sm font-medium">点击选择文件</p>
                            <p className="text-xs text-muted-foreground mt-1">
                              支持 OpenAPI JSON/YAML 或 Word、PDF、Markdown 接口文档，最大 20MB
                            </p>
                          </div>
                        </>
                      )}
                    </div>
                  </label>
                </div>
              </div>
            )}

            {/* 说明信息 */}
            <div className="rounded-lg bg-blue-50 p-4 text-sm text-blue-700">
              <div className="flex items-start gap-2">
                <FolderOpen className="h-5 w-5 shrink-0 mt-0.5" />
                <div>
                  <p className="font-medium mb-2">将自动创建以下结构：</p>
                  <ul className="space-y-1 text-xs">
                    <li>✓ 按标签分组的父文件夹（如 &ldquo;Activities&rdquo;）</li>
                    <li>✓ 每个接口的子文件夹（如 &ldquo;GET-Activities&rdquo;、&ldquo;POST-Activities&rdquo;）</li>
                    <li>✓ 提取完整的接口信息（参数、请求体、响应等）</li>
                    <li>✓ 重复上传同一文档不会产生重复接口，只做增量更新（新增/变更/移除自动识别）</li>
                    <li>✓ 点击接口查看详情并生成测试</li>
                  </ul>
                </div>
              </div>
            </div>

            {/* 支持格式说明 */}
            <div className="rounded-lg border p-4 text-sm">
              <p className="font-medium mb-2">支持的文件格式：</p>
              <div className="grid grid-cols-3 gap-2 text-xs text-muted-foreground">
                <div>• OpenAPI 3.0.x (JSON)</div>
                <div>• OpenAPI 3.1.x (JSON)</div>
                <div>• Swagger 2.0 (JSON)</div>
                <div>• Word 接口文档 (.docx)</div>
                <div>• PDF 接口文档 (.pdf)</div>
                <div>• YAML (.yaml/.yml)</div>
                <div>• Markdown 接口文档 (.md)</div>
              </div>
              <p className="mt-2 text-xs text-muted-foreground">
                Word/PDF/Markdown 文档由 AI 提取接口信息并转换为 OpenAPI 结构，请确保文档中包含接口路径、请求方法与参数说明。
              </p>
            </div>
          </div>
        )}

        {/* 解析中步骤 */}
        {currentStep === "parsing" && (
          <div className="flex flex-col items-center justify-center py-16 space-y-6">
            {(() => {
              const isAIDoc =
                sourceType === "file" &&
                selectedFile &&
                /\.(docx|pdf|md)$/i.test(selectedFile.name);
              return (
                <>
                  <div className="relative">
                    <div className="absolute inset-0 bg-primary/20 rounded-full animate-ping" />
                    <Loader2 className="relative h-16 w-16 animate-spin text-primary" />
                  </div>
                  <div className="text-center space-y-2">
                    <h3 className="text-lg font-semibold">
                      {isAIDoc ? "AI 正在识别接口并转换..." : "正在解析 OpenAPI 文档..."}
                    </h3>
                    <p className="text-sm text-muted-foreground">
                      {isAIDoc
                        ? "正在从文档中提取接口信息并转换为 OpenAPI 结构,文档较大时可能需要一分钟"
                        : `${sourceType === "url" ? "从 URL 获取并" : ""}创建文件夹结构并提取接口信息`}
                    </p>
                  </div>
                </>
              );
            })()}
          </div>
        )}

        {/* 预览步骤（Word/PDF/Markdown AI 转换结果复核） */}
        {currentStep === "preview" && previewData && (
          <div className="space-y-4 py-4">
            {/* 摘要条 */}
            <div
              className={`rounded-lg border p-3 text-sm flex items-center justify-between ${
                previewData.quality.summary.need_review > 0
                  ? "border-orange-200 bg-orange-50 dark:bg-orange-950/30 text-orange-700 dark:text-orange-300"
                  : "border-green-200 bg-green-50 dark:bg-green-950/30 text-green-700 dark:text-green-300"
              }`}
            >
              <span>
                共识别 <span className="font-bold">{previewData.quality.summary.total}</span> 个接口
                {previewData.quality.summary.need_review > 0 ? (
                  <>
                    ，需重点复核 <span className="font-bold">{previewData.quality.summary.need_review}</span> 个
                    {(previewData.quality.summary.info_count ?? 0) > 0 && <>，普通提示 {previewData.quality.summary.info_count} 个</>}；请分别处理
                  </>
                ) : (previewData.quality.summary.info_count ?? 0) > 0 ? (
                  <>，未发现需重点复核的缺失，普通提示 {previewData.quality.summary.info_count} 个</>
                ) : (
                  "，结构未发现明显缺失"
                )}
              </span>
              <span className="text-xs text-muted-foreground shrink-0 ml-3">{previewData.filename}</span>
            </div>

            {/* 接口清单 */}
            <div className="rounded-lg border max-h-80 overflow-y-auto divide-y">
              {previewData.quality.rows.map((row) => (
                <div key={`${row.method}:${row.path}`} className="px-3 py-2.5 text-sm">
                  <div className="flex items-center gap-2">
                    <span
                      className={`inline-block w-16 text-center rounded px-1.5 py-0.5 text-xs font-semibold shrink-0 ${
                        METHOD_COLORS[row.method] || "bg-gray-100 text-gray-700"
                      }`}
                    >
                      {row.method}
                    </span>
                    <span className="font-mono text-xs break-all">{row.path}</span>
                  </div>
                  <div className="mt-1 flex items-center gap-2 pl-[4.5rem] text-xs text-muted-foreground">
                    {row.summary && <span className="truncate">{row.summary}</span>}
                    {row.tag && <span className="shrink-0 rounded bg-muted px-1.5 py-0.5">{row.tag}</span>}
                    <span className="shrink-0">{row.parameter_count} 个参数</span>
                  </div>
                  {row.warnings.length > 0 && (
                    <ul className="mt-1 pl-[4.5rem] space-y-0.5">
                      {row.warnings.map((warning, wIndex) => (
                        <li
                          key={wIndex}
                          className={`text-xs flex items-start gap-1 ${row.severity === "info" ? "text-muted-foreground" : "text-orange-600 dark:text-orange-400"}`}
                        >
                          <span className="shrink-0">⚠</span>
                          <span>{warning}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                  {row.refinement?.status && row.refinement.status !== "not_required" && (
                    <div className="mt-2 pl-[4.5rem]">
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-auto px-0 text-xs text-blue-700 dark:text-blue-300"
                        onClick={() => setExpandedRefinement(
                          expandedRefinement === `${row.method}:${row.path}`
                            ? null
                            : `${row.method}:${row.path}`,
                        )}
                        aria-expanded={expandedRefinement === `${row.method}:${row.path}`}
                        aria-label={`查看 ${row.method} ${row.path} 的补充记录`}
                      >
                        {REFINEMENT_LABELS[row.refinement.status] ?? row.refinement.status} · 查看补充记录
                      </Button>
                      {expandedRefinement === `${row.method}:${row.path}` && (
                        <div className="mt-1 space-y-2 rounded border bg-muted/20 p-2 text-xs">
                          <p>修改字段：{row.refinement.changed_fields?.join("、") || "无"}</p>
                          {row.refinement.error && <p className="text-orange-600">原因：{row.refinement.error}</p>}
                          {(row.refinement.source?.length ?? 0) > 0 ? row.refinement.source?.map((source, index) => (
                            <p key={index}>
                              {REFINEMENT_SOURCES[source.locator] ?? source.locator}：第 {source.line_start}–{source.line_end} 行，
                              摘要哈希 <code>{source.excerpt_hash}</code>
                            </p>
                          )) : <p>没有可追踪的原文定位，未请求模型补充。</p>}
                          {Object.entries(row.refinement.changes ?? {}).map(([field, difference]) => (
                            <div key={field} className="space-y-1">
                              <p className="font-medium">{field}</p>
                              <div className="grid gap-1 md:grid-cols-2">
                                <pre className="whitespace-pre-wrap break-all rounded bg-background p-1">补前：{JSON.stringify(difference.before ?? null)}</pre>
                                <pre className="whitespace-pre-wrap break-all rounded bg-background p-1">补后：{JSON.stringify(difference.after ?? null)}</pre>
                              </div>
                            </div>
                          ))}
                          <p className="text-muted-foreground">来源定位仅供复核，不代表字段已由事实确认；记录不包含示例正文。</p>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              ))}
            </div>

            <p className="text-xs text-muted-foreground">
              以上接口由 AI 从文档中提取。必须逐项复核方法、路径、参数和警告，并明确勾选确认后才会写入项目；仅点击按钮不代表已确认。
            </p>
            <div className="rounded-md border border-orange-200 bg-orange-50/50 p-3">
              <div className="flex items-start gap-2">
                <Checkbox
                  id="llm-conversion-confirmed"
                  checked={conversionConfirmed}
                  disabled={unresolvedRequiredPaths > 0}
                  onCheckedChange={(checked) => {
                    setConversionConfirmed(checked === true);
                    setFormError("");
                  }}
                  aria-describedby="llm-conversion-confirmation"
                  className="mt-0.5"
                />
                <div className="space-y-1">
                  <Label htmlFor="llm-conversion-confirmed" className="cursor-pointer text-sm font-medium">
                    已逐项复核并确认 AI 转换结果 <span className="text-destructive">*</span>
                  </Label>
                  <p id="llm-conversion-confirmation" className="text-xs text-muted-foreground">
                    {unresolvedRequiredPaths > 0 && <>仍有 {unresolvedRequiredPaths} 个必填 path 参数未补齐，需先对照原文完善。 </>}
                    {conversionConfirmed
                      ? "已明确确认；导入后仍需关注契约检查和版本审批状态。"
                      : "未勾选确认，不能导入。请逐项核对清单与原文后勾选；确认后仍需关注契约检查和版本审批状态。"}
                  </p>
                </div>
              </div>
            </div>
            {formError && <p role="alert" className="text-sm text-destructive">{formError}</p>}
          </div>
        )}

        {/* 破坏性变更逐项审批 */}
        {currentStep === "approval" && (
          <div className="space-y-4 py-4">
            {formError && (
              <p role="alert" className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-sm text-destructive">
                {formError}
              </p>
            )}
            {approvalScopes.length === 0 ? (
              <div className="rounded-lg border p-3 space-y-3">
                <p className="text-sm text-muted-foreground">
                  当前 409 报告没有可提交的 change_key 审批范围，不能以整个 operation 替代审批。请返回并重新解析，获取最新报告。
                </p>
                {Object.entries(contractCheck?.operation_changes ?? {}).map(([operation, changes]) => (
                  <section key={operation} className="space-y-1 text-xs">
                    <p className="font-medium">旧报告 operation（仅供查看）：{operation}</p>
                    <ul className="list-disc pl-5 text-muted-foreground">
                      {changes.filter(({ level }) => level === "ERR").map((change) => (
                        <li key={`${operation}-${change.id}-${change.message}`}>
                          {change.id}：{change.message}
                        </li>
                      ))}
                    </ul>
                  </section>
                ))}
              </div>
            ) : approvalScopes.map((scope, index) => (
              <section key={scope.change_key} className="rounded-lg border p-3 space-y-3">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="rounded bg-destructive/10 px-1.5 py-0.5 font-mono text-xs text-destructive">
                    {scope.level}
                  </span>
                  <span className="font-medium">{scope.operation}</span>
                  <code className="break-all text-xs text-muted-foreground">{scope.change_key}</code>
                </div>
                <ul className="list-disc space-y-1 pl-5 text-xs text-muted-foreground">
                  {scope.changes.map((change) => (
                    <li key={`${scope.change_key}-${change.id}-${change.message}`}>
                      <span className="font-mono">{change.id}</span>：{change.message}
                    </li>
                  ))}
                </ul>
                <div className="space-y-1.5">
                  <Label htmlFor={`approval-reason-${index}`}>
                    审批理由 <span className="text-destructive">*</span>
                  </Label>
                  <Textarea
                    id={`approval-reason-${index}`}
                    value={approvalOperations[index]?.reason ?? ""}
                    onChange={(event) => updateApproval(index, "reason", event.target.value)}
                    placeholder="说明业务影响、兼容性处理，以及为何允许这一项变更"
                    className="min-h-[68px]"
                    required
                    disabled={parsing}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor={`approval-expires-${index}`}>
                    审批到期时间 <span className="text-destructive">*</span>
                  </Label>
                  <Input
                    id={`approval-expires-${index}`}
                    type="datetime-local"
                    value={approvalOperations[index]?.expires_at ?? ""}
                    onChange={(event) => updateApproval(index, "expires_at", event.target.value)}
                    required
                    disabled={parsing}
                  />
                  <p className="text-xs text-muted-foreground">
                    按浏览器本地时区选择；提交时转换为带时区的 ISO 8601 时间。不能只按 operation 整组放行。
                  </p>
                </div>
              </section>
            ))}
          </div>
        )}

        {/* 成功步骤 */}
        {currentStep === "success" && parseResult && (
          <div className="space-y-6 py-4">
            {/* 成功图标 */}
            <div className="flex justify-center">
              <div className="rounded-full bg-green-100 p-4">
                <CheckCircle2 className="h-12 w-12 text-green-600" />
              </div>
            </div>

            {/* 成功消息 */}
            <div className="text-center space-y-2">
              <h3 className="text-lg font-semibold">解析成功！</h3>
              <p className="text-sm text-muted-foreground">
                OpenAPI 文档已成功解析，文件夹结构已创建
              </p>
            </div>

            <div className="rounded-lg border p-3 text-sm space-y-2">
              <div className="flex justify-between gap-3">
                <span className="text-muted-foreground">规格版本 ID</span>
                <code className="break-all text-xs" data-testid="spec-version-id">
                  {parseResult.spec_version_id || "响应未提供"}
                </code>
              </div>
              <div className="flex justify-between gap-3">
                <span className="text-muted-foreground">契约状态</span>
                <span className="font-medium" data-testid="contract-status">
                  {parseResult.contract_check?.status || "响应未提供"}
                </span>
              </div>
              <p className="text-xs leading-5 text-muted-foreground">
                baseline：已建立新基线；reviewed：已完成契约复核；approved：破坏性变更已按 scope 获批；unchanged：文档未发生变化。以上状态仅表示本次契约处理结果，AI 转换稿仍按预览清单和人工确认留痕。
              </p>
            </div>

            {/* 统计信息 */}
            <div className="grid grid-cols-2 gap-4">
              <div className="rounded-lg border p-4 text-center">
                <div className="text-2xl font-bold text-primary">
                  {parseResult.total_tags ?? parseResult.tag_folders?.length ?? 0}
                </div>
                <div className="text-xs text-muted-foreground mt-1">标签分组</div>
              </div>
              <div className="rounded-lg border p-4 text-center">
                <div className="text-2xl font-bold text-primary">
                  {parseResult.total_endpoints ?? 0}
                </div>
                <div className="text-xs text-muted-foreground mt-1">文档接口总数</div>
              </div>
            </div>

            {/* 增量差异 */}
            {parseResult.diff && (
              <div className="grid grid-cols-4 gap-3">
                <div className="rounded-lg border border-green-200 bg-green-50 dark:bg-green-950/30 p-3 text-center">
                  <div className="text-xl font-bold text-green-600">{parseResult.diff.new ?? 0}</div>
                  <div className="text-xs text-green-700 dark:text-green-300 mt-1">新增</div>
                </div>
                <div className="rounded-lg border border-orange-200 bg-orange-50 dark:bg-orange-950/30 p-3 text-center">
                  <div className="text-xl font-bold text-orange-600">{parseResult.diff.changed ?? 0}</div>
                  <div className="text-xs text-orange-700 dark:text-orange-300 mt-1">已变更</div>
                </div>
                <div className="rounded-lg border p-3 text-center">
                  <div className="text-xl font-bold text-muted-foreground">{parseResult.diff.unchanged ?? 0}</div>
                  <div className="text-xs text-muted-foreground mt-1">未变更</div>
                </div>
                <div className="rounded-lg border border-gray-300 bg-gray-50 dark:bg-gray-900/30 p-3 text-center">
                  <div className="text-xl font-bold text-gray-500">{parseResult.diff.removed ?? 0}</div>
                  <div className="text-xs text-gray-500 mt-1">已移除</div>
                </div>
              </div>
            )}

            {/* 提取质量报告（Word/PDF/Markdown AI 转换） */}
            {previewData?.quality && (
              previewData.quality.summary.need_review > 0 ? (
                <div className="rounded-lg border border-orange-200 bg-orange-50/50 dark:bg-orange-950/20 p-4 text-sm">
                  <p className="font-medium mb-2 text-orange-700 dark:text-orange-300">
                    以下 {previewData.quality.summary.need_review} 个接口信息可能不完整，建议对照原文档核对：
                  </p>
                  <ul className="space-y-1.5 text-xs max-h-40 overflow-y-auto">
                    {previewData.quality.rows
                      .filter((row) => row.warnings.length > 0)
                      .map((row, index) => (
                        <li key={index}>
                          <span className="font-mono">{row.method} {row.path}</span>
                          <span className="text-orange-600 dark:text-orange-400">
                            {" "}— {row.warnings.join("；")}
                          </span>
                        </li>
                      ))}
                  </ul>
                </div>
              ) : (
                <div className="rounded-lg border border-green-200 bg-green-50 dark:bg-green-950/30 p-3 text-sm text-green-700 dark:text-green-300 flex items-center gap-2">
                  <CheckCircle2 className="h-4 w-4 shrink-0" />
                  <span>全部 {previewData.quality.summary.total} 个接口结构完整，未发现明显缺失。</span>
                </div>
              )
            )}

            {/* 已移除接口清单 */}
            {parseResult.removed_endpoints && parseResult.removed_endpoints.length > 0 && (
              <div className="rounded-lg border border-orange-200 bg-orange-50/50 dark:bg-orange-950/20 p-4 text-sm">
                <p className="font-medium mb-2 text-orange-700 dark:text-orange-300">
                  以下接口已不在文档中（保留数据并标记为已移除）：
                </p>
                <ul className="space-y-1 text-xs text-muted-foreground max-h-32 overflow-y-auto">
                  {parseResult.removed_endpoints.map((ep, index) => (
                    <li key={index} className="font-mono">• {ep.display_name}</li>
                  ))}
                </ul>
              </div>
            )}

            {/* 文件夹列表 */}
            {parseResult.tag_folders && parseResult.tag_folders.length > 0 && (
              <div className="space-y-2">
                <Label className="text-sm font-medium">标签文件夹：</Label>
                <div className="rounded-lg border p-4 space-y-2 max-h-48 overflow-y-auto">
                  {parseResult.tag_folders.map((folder, index) => (
                    <div key={index} className="flex items-center gap-2 text-sm">
                      <FolderOpen className="h-4 w-4 text-primary" />
                      <span className="font-medium">{folder.folder_name}</span>
                      <span className="text-muted-foreground">({folder.endpoint_count} 个接口)</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* 下一步提示 */}
            <div className="rounded-lg bg-blue-50 p-4 text-sm text-blue-700">
              <div className="flex items-start gap-2">
                <FolderOpen className="h-5 w-5 shrink-0 mt-0.5" />
                <div>
                  <p className="font-medium mb-1">下一步操作：</p>
                  <ul className="space-y-1 text-xs">
                    <li>1. 在左侧文件夹树中查看所有接口</li>
                    <li>2. 点击接口节点查看详细信息</li>
                    <li>3. 使用&ldquo;AI 生成测试&rdquo;按钮生成测试用例</li>
                  </ul>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 底部按钮 */}
        <DialogFooter className="gap-2">
          {currentStep === "input" && (
            <>
              <Button
                variant="outline"
                onClick={() => onOpenChange(false)}
                disabled={parsing}
              >
                取消
              </Button>
              <Button
                onClick={handleParse}
                disabled={(!url && sourceType === "url") || (!selectedFile && sourceType === "file") || parsing}
              >
                {parsing ? (
                  <>
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    解析中...
                  </>
                ) : (
                  <>
                    <FileCode className="mr-2 h-4 w-4" />
                    开始解析
                  </>
                )}
              </Button>
            </>
          )}

          {currentStep === "preview" && previewData && (
            <>
              <Button
                variant="outline"
                onClick={() => {
                  setCurrentStep("input");
                  setFormError("");
                  setConversionConfirmed(false);
                }}
                disabled={parsing}
              >
                返回修改
              </Button>
              <Button
                onClick={handleConfirmImport}
                disabled={parsing || !conversionConfirmed || unresolvedRequiredPaths > 0}
                aria-describedby={!conversionConfirmed ? "llm-conversion-confirmation" : undefined}
              >
                {parsing ? (
                  <>
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    导入中...
                  </>
                ) : (
                  <>
                    <CheckCircle2 className="mr-2 h-4 w-4" />
                    确认导入（{previewData.quality.summary.total} 个接口）
                  </>
                )}
              </Button>
            </>
          )}

          {currentStep === "approval" && (
            <>
              <Button
                variant="outline"
                onClick={() => {
                  if (previewData) {
                    setCurrentStep("preview");
                    setFormError("");
                  } else {
                    setCurrentStep("input");
                    setPendingImport(null);
                    setApprovalOperations([]);
                    setApprovalScopes([]);
                    setFormError("");
                  }
                }}
                disabled={parsing}
              >
                返回{previewData ? "预览" : "修改"}
              </Button>
              <Button onClick={handleSubmitApprovals} disabled={parsing || approvalScopes.length === 0}>
                {parsing ? (
                  <>
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    审批提交中...
                  </>
                ) : (
                  "提交审批并继续导入"
                )}
              </Button>
            </>
          )}

          {currentStep === "success" && (
            <>
              <Button
                variant="outline"
                onClick={() => {
                  resetForm();
                }}
              >
                再解析一个
              </Button>
              <Button
                onClick={() => {
                  onOpenChange(false);
                }}
              >
                <CheckCircle2 className="mr-2 h-4 w-4" />
                完成，查看接口
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
