/**
 * API 解析对话框（增强版）
 *
 * 支持两种方式：
 * 1. 输入 OpenAPI 文档的 URL
 * 2. 上传本地 JSON 文件
 */
"use client";

import * as React from "react";
import { useState } from "react";
import { Upload, FileCode, Loader2, CheckCircle2, FolderOpen, Link as LinkIcon } from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Input } from "@/features/testlab/legacy/components/ui/input";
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
type Step = "input" | "parsing" | "preview" | "success";

interface QualityRow {
  method: string;
  path: string;
  summary: string;
  tag: string;
  parameter_count: number;
  warnings: string[];
}

interface PreviewPayload {
  filename: string;
  spec: any;
  quality: {
    rows: QualityRow[];
    summary: { total: number; need_review: number };
  };
}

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
  const [parseResult, setParseResult] = useState<any>(null);
  const [previewData, setPreviewData] = useState<PreviewPayload | null>(null);

  // 重置表单
  const resetForm = () => {
    setCurrentStep("input");
    setSourceType("file");
    setUrl("");
    setSelectedFile(null);
    setParsing(false);
    setParseResult(null);
    setPreviewData(null);
  };

  const handleOpenChange = (open: boolean) => {
    if (!open) {
      resetForm();
    }
    onOpenChange(open);
  };

  // 选择文件
  const SUPPORTED_EXTS = [".json", ".yaml", ".yml", ".docx", ".pdf"];
  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) {
      const ext = "." + (file.name.split(".").pop() || "").toLowerCase();
      if (!SUPPORTED_EXTS.includes(ext)) {
        toast.error("请选择 JSON / YAML / Word(docx) / PDF 格式的文件");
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

      if (sourceType === "file" && [".docx", ".pdf"].includes(fileExt)) {
        // Word/PDF:AI 转换,先预览(质量报告),人工确认后才入库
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
        if (!response.ok) {
          const error = await response.json().catch(() => ({}));
          throw new Error(error.detail || error.message || '解析失败');
        }
        const result = await response.json();
        setParseResult(result);
        setCurrentStep("success");
        onSuccess?.();
        const diff = result.diff || {};
        toast.success(
          `OpenAPI 文档解析成功！新增 ${diff.new ?? 0} · 变更 ${diff.changed ?? 0} · 未变 ${diff.unchanged ?? 0} · 移除 ${diff.removed ?? 0}`
        );
        return;
      }

      const fileContent =
        sourceType === "file"
          ? JSON.parse(await selectedFile!.text())
          : { url: url.trim() };

      await importSpec(fileContent);
    } catch (error: any) {
      console.error("解析 OpenAPI 失败:", error);
      toast.error(error.message || "解析 OpenAPI 文件失败，请检查文件格式或 URL 是否可访问");
      setCurrentStep("input");
    } finally {
      setParsing(false);
    }
  };

  // 调增量解析接口入库(预览确认与 JSON/URL 直达共用)
  const importSpec = async (spec: any) => {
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
      }),
    });

    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || error.message || '解析失败');
    }

    const result = await response.json();
    setParseResult(result);
    setCurrentStep("success");

    // 触发成功回调
    onSuccess?.();
    const diff = result.diff || {};
    toast.success(
      `OpenAPI 文档解析成功！新增 ${diff.new ?? 0} · 变更 ${diff.changed ?? 0} · 未变 ${diff.unchanged ?? 0} · 移除 ${diff.removed ?? 0}`
    );
  };

  // 预览页确认导入
  const handleConfirmImport = async () => {
    if (!previewData) return;
    setParsing(true);
    try {
      await importSpec(previewData.spec);
    } catch (error: any) {
      console.error("导入失败:", error);
      toast.error(error.message || "导入失败,请重试");
    } finally {
      setParsing(false);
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
            {currentStep === "preview" && "解析预览"}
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
              "AI 已提取接口清单,请复核方法/路径/参数,确认无误后导入(尚未写入)"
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
                    accept=".json,.yaml,.yml,.docx,.pdf"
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
                              支持 OpenAPI JSON/YAML 或 Word、PDF 接口文档，最大 20MB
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
                    <li>✓ 按标签分组的父文件夹（如 "Activities"）</li>
                    <li>✓ 每个接口的子文件夹（如 "GET-Activities", "POST-Activities"）</li>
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
              </div>
              <p className="mt-2 text-xs text-muted-foreground">
                Word/PDF 文档由 AI 提取接口信息并转换为 OpenAPI 结构，请确保文档中包含接口路径、请求方法与参数说明。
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
                /\.(docx|pdf)$/i.test(selectedFile.name);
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

        {/* 预览步骤（Word/PDF AI 转换结果复核） */}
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
                    ，其中 <span className="font-bold">{previewData.quality.summary.need_review}</span> 个信息不完整，导入前请重点复核
                  </>
                ) : (
                  "，结构完整"
                )}
              </span>
              <span className="text-xs text-muted-foreground shrink-0 ml-3">{previewData.filename}</span>
            </div>

            {/* 接口清单 */}
            <div className="rounded-lg border max-h-80 overflow-y-auto divide-y">
              {previewData.quality.rows.map((row, index) => (
                <div key={index} className="px-3 py-2.5 text-sm">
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
                          className="text-xs text-orange-600 dark:text-orange-400 flex items-start gap-1"
                        >
                          <span className="shrink-0">⚠</span>
                          <span>{warning}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              ))}
            </div>

            <p className="text-xs text-muted-foreground">
              以上接口由 AI 从文档中提取，确认无误后点击「确认导入」写入项目；如有明显错误请重新选择更规范的文档。
            </p>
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

            {/* 统计信息 */}
            <div className="grid grid-cols-2 gap-4">
              <div className="rounded-lg border p-4 text-center">
                <div className="text-2xl font-bold text-primary">
                  {parseResult.total_tags || parseResult.tag_folders?.length || 0}
                </div>
                <div className="text-xs text-muted-foreground mt-1">标签分组</div>
              </div>
              <div className="rounded-lg border p-4 text-center">
                <div className="text-2xl font-bold text-primary">
                  {parseResult.total_endpoints || 0}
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

            {/* 提取质量报告（Word/PDF AI 转换） */}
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
                  {parseResult.removed_endpoints.map((ep: any, index: number) => (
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
                  {parseResult.tag_folders.map((folder: any, index: number) => (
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
                    <li>3. 使用"AI 生成测试"按钮生成测试用例</li>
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
                onClick={() => resetForm()}
                disabled={parsing}
              >
                重新选择
              </Button>
              <Button
                onClick={handleConfirmImport}
                disabled={parsing}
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
