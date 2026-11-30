"use client";

import { useState, type DragEvent } from "react";
import { FileText, Loader2, RefreshCw, X } from "lucide-react";
import { formatBytes } from "@/lib/doc-attachments";

/** DSH-compatible presentation states; each chat owns its real parser. */
export interface ComposerAttachmentItem {
  id: string;
  filename: string;
  kind: "image" | "file";
  size?: number;
  previewUrl?: string;
  status?: "uploading" | "ready" | "error";
  progress?: number;
  error?: string;
  detail?: string;
}

interface Props {
  items: ComposerAttachmentItem[];
  onRemove: (id: string) => void;
  onRetry?: (id: string) => void;
  onAddFiles?: (files: File[]) => void;
  disabled?: boolean;
}

export function DshAttachmentRail({ items, onRemove, onRetry, onAddFiles, disabled = false }: Props) {
  const [preview, setPreview] = useState<ComposerAttachmentItem | null>(null);
  const [dragging, setDragging] = useState(false);
  if (!onAddFiles && items.length === 0) return null;
  return (
    <>
      <div
        aria-label="待发送附件"
        className={`flex max-w-full gap-2 overflow-x-auto px-2 pt-2 ${dragging ? "rounded-xl bg-[var(--primary)]/[0.06]" : ""}`}
        onDragEnter={event => { event.preventDefault(); if (!disabled) setDragging(true); }}
        onDragOver={event => event.preventDefault()}
        onDragLeave={event => {
          if (!event.currentTarget.contains(event.relatedTarget as Node)) setDragging(false);
        }}
        onDrop={event => {
          event.preventDefault();
          setDragging(false);
          if (!disabled) onAddFiles?.(Array.from(event.dataTransfer.files));
        }}
      >
        {items.map(item => {
          const uploading = item.status === "uploading";
          const failed = item.status === "error";
          return (
            <div key={item.id} className="relative w-[190px] shrink-0 overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--background)] shadow-sm">
              <div className="flex gap-2 p-2">
                {item.kind === "image" && item.previewUrl ? (
                  <button
                    type="button"
                    aria-label={`查看原图 ${item.filename}`}
                    onClick={() => setPreview(item)}
                    className="relative h-12 w-12 shrink-0 overflow-hidden rounded-lg bg-[var(--muted)]"
                  >
                    {/* Browser-owned blob/data previews use DSH-style native images. */}
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img src={item.previewUrl} alt={item.filename} className="h-full w-full object-cover" />
                    {uploading ? <Loader2 className="absolute inset-0 m-auto animate-spin text-white" size={16} /> : null}
                  </button>
                ) : (
                  <span className="grid h-12 w-12 shrink-0 place-items-center rounded-lg bg-[var(--muted)] text-[var(--muted-foreground)]">
                    <FileText size={20} strokeWidth={1.6} />
                  </span>
                )}
                <div className="min-w-0 flex-1 py-0.5">
                  <div className="truncate text-[12px] font-medium text-[var(--foreground)]" title={item.filename}>{item.filename}</div>
                  <div className={`mt-0.5 truncate text-[11px] ${failed ? "text-[var(--destructive)]" : "text-[var(--muted-foreground)]"}`}>
                    {failed ? (item.error || "解析失败") : uploading ? (item.detail || "正在解析…") : (item.detail || "已就绪")}
                  </div>
                  <div className="mt-0.5 text-[10px] text-[var(--muted-foreground)]">{item.size === undefined ? "" : formatBytes(item.size)}</div>
                </div>
                <button
                  type="button"
                  aria-label={`移除附件 ${item.filename}`}
                  onClick={() => onRemove(item.id)}
                  className="grid h-5 w-5 shrink-0 place-items-center rounded-full text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                >
                  <X size={12} />
                </button>
              </div>
              {uploading && item.progress !== undefined ? (
                <div className="h-0.5 bg-[var(--muted)]">
                  <div className="h-full bg-[var(--primary)]" style={{ width: `${Math.min(100, Math.max(0, item.progress * 100))}%` }} />
                </div>
              ) : null}
              {failed && onRetry ? (
                <button
                  type="button"
                  className="flex w-full items-center justify-center gap-1 border-t border-[var(--border)] py-1.5 text-[11px] text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                  onClick={() => onRetry(item.id)}
                >
                  <RefreshCw size={11} />重试
                </button>
              ) : null}
            </div>
          );
        })}
      </div>
      {preview ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`原图预览 ${preview.filename}`}
          className="fixed inset-0 z-[100] grid place-items-center bg-black/80 p-8"
          onClick={() => setPreview(null)}
        >
          <button
            type="button"
            aria-label="关闭原图预览"
            onClick={() => setPreview(null)}
            className="absolute right-5 top-5 z-10 rounded-full bg-black/40 p-2 text-white"
          >
            <X size={22} />
          </button>
          {/* The lightbox intentionally displays the user's original bytes. */}
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={preview.previewUrl}
            alt={preview.filename}
            className="max-h-full max-w-full object-contain"
            onClick={event => event.stopPropagation()}
          />
        </div>
      ) : null}
    </>
  );
}
