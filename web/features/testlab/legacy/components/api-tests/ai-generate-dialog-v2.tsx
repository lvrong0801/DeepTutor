/**
 * API 测试生成对话框（重构版）
 *
 * 工作流程：
 * 1. 上传并解析 OpenAPI 文件 -> 创建文件夹结构
 * 2. 显示解析结果 -> 用户可以查看和继续操作
 */
"use client";

import * as React from "react";
import { useState } from "react";
import { Sparkles, Loader2, Link as LinkIcon, Upload, FileCode, CheckCircle2, FolderOpen } from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { toast } from "sonner";
import { uploadSchema } from "@/features/testlab/legacy/lib/api/api-tests";

type SchemaSource = "url" | "file";
type Step = "upload" | "success";

interface AIGenerateAPITestDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectIdentifier: string;
  onSuccess?: () => void;
  onOpenChat?: (prompt: string) => void;
}

export function AIGenerateAPITestDialog({
  open,
  onOpenChange,
  projectIdentifier,
  onSuccess,
  onOpenChat,
}: AIGenerateAPITestDialogProps) {
  const [currentStep, setCurrentStep] = useState<Step>("upload");
  const [schemaSource, setSchemaSource] = useState<SchemaSource>("url");
  const [schemaUrl, setSchemaUrl] = useState("");
  const [schemaFile, setSchemaFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [parseResult, setParseResult] = useState<any>(null);
  const [previewQuality, setPreviewQuality] = useState<any>(null);

  // 重置表单
  const resetForm = () => {
    setCurrentStep("upload");
    setSchemaSource("url");
    setSchemaUrl("");
    setSchemaFile(null);
    setUploading(false);
    setParseResult(null);
    setPreviewQuality(null);
  };

  const handleOpenChange = (open: boolean) => {
    if (!open) {
      resetForm();
    }
    onOpenChange(open);
  };

  // 处理 OpenAPI 上传和解析
  const handleUploadAndParse = async () => {
    if (schemaSource === "url" && !schemaUrl.trim()) {
      toast.error("请输入 Schema URL");
      return;
    }
    if (schemaSource === "file" && !schemaFile) {
      toast.error("请选择 Schema 文件");
      return;
    }

    // 如果提供了 onOpenChat，使用聊天界面
    if (onOpenChat) {
      const chatPrompt = `请帮我解析这个 OpenAPI 文档并创建文件夹结构。

${schemaSource === "url" ? `Schema URL: ${schemaUrl}` : `已上传文件: ${schemaFile?.name}`}

请帮我：
1. 解析 OpenAPI 文档
2. 按标签分组创建父文件夹（如 "Activities"）
3. 为每个接口创建子文件夹（如 "GET-Activities", "POST-Activities"）
4. 提取完整的接口信息`;

      onOpenChat(chatPrompt);
      resetForm();
      return;
    }

    // 直接调用 API 解析
    setUploading(true);
    try {
      const fileExt =
        schemaSource === "file" && schemaFile
          ? "." + (schemaFile.name.split(".").pop() || "").toLowerCase()
          : "";
      let response: Response;

      if (schemaSource === "file" && schemaFile && [".docx", ".pdf"].includes(fileExt)) {
        // Word/PDF:AI 转换,先取预览(质量报告不落库),再自动确认导入
        const form = new FormData();
        form.append("project_identifier", projectIdentifier);
        form.append("file", schemaFile);
        const previewResp = await fetch(`/api/v2/preview-api-doc-file`, {
          method: 'POST',
          body: form,
        });
        if (!previewResp.ok) {
          const error = await previewResp.json().catch(() => ({}));
          throw new Error(error.detail || error.message || '解析失败');
        }
        const preview = await previewResp.json();
        if (!preview.quality?.rows?.length) {
          throw new Error("未能从文档中识别出任何接口,请检查文档内容");
        }
        setPreviewQuality(preview.quality);
        response = await fetch(`/api/v2/upload-openapi`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({
            project_identifier: projectIdentifier,
            parent_folder_id: null,
            file_content: preview.spec,
            create_structure: true
          }),
        });
      } else if (schemaSource === "file" && schemaFile && fileExt !== ".json") {
        // YAML:multipart 提交,由后端直接解析
        const form = new FormData();
        form.append("project_identifier", projectIdentifier);
        form.append("file", schemaFile);
        response = await fetch(`/api/v2/upload-api-doc-file`, {
          method: 'POST',
          body: form,
        });
      } else {
        const fileContent =
          schemaSource === "file" && schemaFile
            ? JSON.parse(await schemaFile.text())
            : null;

        response = await fetch(`/api/v2/upload-openapi`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({
            project_identifier: projectIdentifier,
            parent_folder_id: null,
            file_content: fileContent || { url: schemaUrl },
            create_structure: true
          }),
        });
      }

      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.detail || error.message || '解析失败');
      }

      const result = await response.json();
      setParseResult(result);
      setCurrentStep("success");

      const diff = result.diff || {};
      toast.success(
        `解析成功！新增 ${diff.new ?? 0} · 变更 ${diff.changed ?? 0} · 未变 ${diff.unchanged ?? 0} · 移除 ${diff.removed ?? 0}`
      );
      onSuccess?.();

    } catch (error: any) {
      console.error("解析 OpenAPI 失败:", error);
      toast.error(error.message || "解析 OpenAPI 文件失败，请稍后重试");
    } finally {
      setUploading(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-3xl max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-xl">
            <Sparkles className="h-5 w-5 text-primary" />
            {currentStep === "upload" ? "上传 OpenAPI 文档" : "解析成功！"}
          </DialogTitle>
          <DialogDescription className="text-base">
            {currentStep === "upload"
              ? "上传 OpenAPI/Swagger 文档，自动创建文件夹结构并提取接口信息"
              : "已成功创建文件夹结构，现在可以查看和生成测试"
            }
          </DialogDescription>

          {/* 安全提示 */}
          <div className="flex items-center gap-2 rounded-lg bg-green-50 px-3 py-2 text-sm text-green-700 mt-3">
            <svg className="h-4 w-4 shrink-0" viewBox="0 0 20 20" fill="currentColor">
              <path fillRule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z" clipRule="evenodd" />
            </svg>
            <span>您的数据是安全的，不会用于 AI 训练</span>
          </div>
        </DialogHeader>

        {currentStep === "upload" && (
          <div className="space-y-6 py-4">
            {/* Schema 来源选择 */}
            <div className="space-y-3">
              <Label>Schema 来源</Label>
              <div className="flex gap-3">
                <Button
                  type="button"
                  variant={schemaSource === "url" ? "default" : "outline"}
                  onClick={() => setSchemaSource("url")}
                  className="flex-1"
                >
                  <LinkIcon className="mr-2 h-4 w-4" />
                  URL 链接
                </Button>
                <Button
                  type="button"
                  variant={schemaSource === "file" ? "default" : "outline"}
                  onClick={() => setSchemaSource("file")}
                  className="flex-1"
                >
                  <Upload className="mr-2 h-4 w-4" />
                  上传文件
                </Button>
              </div>
            </div>

            {/* URL 输入 */}
            {schemaSource === "url" && (
              <div className="space-y-2">
                <Label htmlFor="schemaUrl">
                  OpenAPI/Swagger URL <span className="text-destructive">*</span>
                </Label>
                <Input
                  id="schemaUrl"
                  value={schemaUrl}
                  onChange={(e) => setSchemaUrl(e.target.value)}
                  placeholder="https://api.example.com/openapi.json"
                />
                <p className="text-xs text-muted-foreground">
                  支持公开的 OpenAPI/Swagger JSON URL
                </p>
              </div>
            )}

            {/* 文件上传 */}
            {schemaSource === "file" && (
              <div className="space-y-2">
                <Label>
                  接口文档 <span className="text-destructive">*</span>
                </Label>
                <div className="border-2 border-dashed rounded-lg p-8 text-center">
                  <input
                    type="file"
                    id="schemaFile"
                    accept=".json,.yaml,.yml,.docx,.pdf"
                    className="hidden"
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      if (file) {
                        setSchemaFile(file);
                      }
                    }}
                  />
                  <label htmlFor="schemaFile" className="cursor-pointer">
                    <div className="flex flex-col items-center gap-3">
                      <FileCode className="h-10 w-10 text-muted-foreground" />
                      <div>
                        <p className="text-sm font-medium">
                          {schemaFile?.name || "点击选择接口文档"}
                        </p>
                        <p className="text-xs text-muted-foreground mt-1">
                          支持 OpenAPI JSON/YAML 或 Word、PDF 接口文档,最大 20MB
                        </p>
                      </div>
                    </div>
                  </label>
                </div>
              </div>
            )}

            {/* 说明 */}
            <div className="rounded-lg bg-blue-50 p-4 text-sm text-blue-700">
              <div className="flex items-start gap-2">
                <FolderOpen className="h-5 w-5 shrink-0 mt-0.5" />
                <div>
                  <p className="font-medium mb-1">将自动创建以下结构：</p>
                  <ul className="space-y-1 text-xs">
                    <li>• 按标签分组的父文件夹（如 "Activities"）</li>
                    <li>• 每个接口的子文件夹（如 "GET-Activities", "POST-Activities"）</li>
                    <li>• 提取完整的接口信息（参数、请求体、响应等）</li>
                    <li>• 可以在左侧文件夹树中查看所有接口</li>
                  </ul>
                </div>
              </div>
            </div>
          </div>
        )}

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
              <h3 className="text-lg font-semibold">{parseResult.summary?.message || "解析成功"}</h3>
              <p className="text-sm text-muted-foreground">
                {parseResult.summary?.structure || "文件夹结构已创建"}
              </p>
            </div>

            {/* 增量差异 */}
            <div className="grid grid-cols-5 gap-3">
              <div className="rounded-lg border p-3 text-center">
                <div className="text-xl font-bold text-primary">{parseResult.total_endpoints || 0}</div>
                <div className="text-xs text-muted-foreground mt-1">接口总数</div>
              </div>
              <div className="rounded-lg border border-green-200 bg-green-50 dark:bg-green-950/30 p-3 text-center">
                <div className="text-xl font-bold text-green-600">{parseResult.diff?.new ?? 0}</div>
                <div className="text-xs text-green-700 dark:text-green-300 mt-1">新增</div>
              </div>
              <div className="rounded-lg border border-orange-200 bg-orange-50 dark:bg-orange-950/30 p-3 text-center">
                <div className="text-xl font-bold text-orange-600">{parseResult.diff?.changed ?? 0}</div>
                <div className="text-xs text-orange-700 dark:text-orange-300 mt-1">已变更</div>
              </div>
              <div className="rounded-lg border p-3 text-center">
                <div className="text-xl font-bold text-muted-foreground">{parseResult.diff?.unchanged ?? 0}</div>
                <div className="text-xs text-muted-foreground mt-1">未变更</div>
              </div>
              <div className="rounded-lg border border-gray-300 bg-gray-50 dark:bg-gray-900/30 p-3 text-center">
                <div className="text-xl font-bold text-gray-500">{parseResult.diff?.removed ?? 0}</div>
                <div className="text-xs text-gray-500 mt-1">已移除</div>
              </div>
            </div>

            {/* 提取质量报告（Word/PDF AI 转换） */}
            {previewQuality && (
              previewQuality.summary?.need_review > 0 ? (
                <div className="rounded-lg border border-orange-200 bg-orange-50/50 dark:bg-orange-950/20 p-4 text-sm">
                  <p className="font-medium mb-2 text-orange-700 dark:text-orange-300">
                    以下 {previewQuality.summary.need_review} 个接口信息可能不完整，建议对照原文档核对：
                  </p>
                  <ul className="space-y-1.5 text-xs max-h-40 overflow-y-auto">
                    {previewQuality.rows
                      .filter((row: any) => row.warnings?.length > 0)
                      .map((row: any, index: number) => (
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
                  <span>全部 {previewQuality.summary?.total ?? 0} 个接口结构完整，未发现明显缺失。</span>
                </div>
              )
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
                <Sparkles className="h-5 w-5 shrink-0 mt-0.5" />
                <div>
                  <p className="font-medium mb-1">下一步操作：</p>
                  <ul className="space-y-1 text-xs">
                    <li>• 在左侧文件夹树中查看所有接口</li>
                    <li>• 点击接口查看详细信息</li>
                    <li>• 使用 AI 助手为特定接口生成测试</li>
                  </ul>
                </div>
              </div>
            </div>
          </div>
        )}

        {currentStep === "upload" && uploading && (
          <div className="flex flex-col items-center justify-center py-16 space-y-6">
            {(() => {
              const isAIDoc = !!(schemaFile && /\.(docx|pdf)$/i.test(schemaFile.name));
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
                        : "创建文件夹结构并提取接口信息"}
                    </p>
                  </div>
                </>
              );
            })()}
          </div>
        )}

        <DialogFooter className="gap-2">
          {currentStep === "upload" && (
            <>
              <Button
                variant="outline"
                onClick={() => onOpenChange(false)}
                disabled={uploading}
              >
                取消
              </Button>
              <Button
                onClick={handleUploadAndParse}
                disabled={uploading}
              >
                {uploading ? (
                  <>
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    处理中...
                  </>
                ) : (
                  <>
                    <Sparkles className="mr-2 h-4 w-4" />
                    解析并创建结构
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
                  onSuccess?.();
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
