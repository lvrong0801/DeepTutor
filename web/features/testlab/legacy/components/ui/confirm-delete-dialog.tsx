/**
 * ConfirmDeleteDialog — testlab 统一删除确认弹窗
 *
 * 设计原则:
 * - 基于 radix AlertDialog,套 testlab tailwind token (bg-destructive 等),与全站一致
 * - 默认 danger tone,但支持 info / warning 用于「关闭 / 卸载 / 取消」类二次确认
 * - **confirmText 二次确认**: destroyable=true 时,要求用户输入指定词(通常是对象名)才能点删除;
 *   用于高风险对象: 项目 / 整库 / 不可逆操作。默认 false(常规删除无需输入)
 * - **busy 状态**: onConfirm 期间按钮 Loader2 转圈,禁止 Esc / outside click 关闭
 * - 一个 dialog 同时表达「单删」与「批量删」(count > 1 时描述可显式列出 count)
 *
 * 用法:
 *   const [open, setOpen] = useState(false)
 *   const [busy, setBusy] = useState(false)
 *   <ConfirmDeleteDialog
 *     open={open} onOpenChange={setOpen}
 *     title="删除场景"
 *     description={`即将删除场景 "${name}",该操作不可撤销。`}
 *     confirmLabel="删除"
 *     busy={busy}
 *     onConfirm={async () => { setBusy(true); try { await api.delete(); setOpen(false) } finally { setBusy(false) } }}
 *   />
 */

import * as React from "react"
import { AlertTriangle, Loader2, Trash2 } from "lucide-react"

import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/features/testlab/legacy/components/ui/alert-dialog"
import { Button } from "@/features/testlab/legacy/components/ui/button"
import { Input } from "@/features/testlab/legacy/components/ui/input"
import { cn } from "@/features/testlab/legacy/lib/utils"

type Tone = "danger" | "warning" | "info"

export interface ConfirmDeleteDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** 弹窗标题(主文案). 默认 "确认删除" */
  title?: string
  /** 主要描述文案(单行 / React 节点)。 */
  description?: React.ReactNode
  /** 要删除的对象高亮 chips(如名称)。 单删传 1 个名字,批量传 N 个名字。 */
  targetLabel?: string | string[]
  /** 受影响数量的下挂明细(如「同时删除 12 个用例 / 3 个数据集」)。 */
  cascadeNote?: React.ReactNode
  /** 删除按钮文字. 默认 "删除" */
  confirmLabel?: string
  /** 取消按钮文字. 默认 "取消" */
  cancelLabel?: string
  /** 视觉 / 语义色调;默认 danger(删除语义) */
  tone?: Tone
  /** 高风险模式: 用户必须输入该字符串才能点删除按钮(常见: 项目名 / "DELETE") */
  requireTextMatch?: string
  /** 自定义输入提示占位. 默认 `请输入 ${requireTextMatch}` */
  requireTextPlaceholder?: string
  /** 提交回调;若返 Promise,组件自动 busy 直到 resolve/reject */
  onConfirm: () => void | Promise<void>
  /** Esc 关闭钩子;busy 时内部屏蔽。AlertDialog 始终是 modal,无 outside click 关闭需求 */
  onEscapeKeyDown?: (e: KeyboardEvent) => void
  /** 提交按钮是否处于 pending(父级控制,组件也会根据 Promise 自动判定) */
  busy?: boolean
  /** 需要盘点或校验完成，但当前未在请求中：禁用确认并允许取消。 */
  confirmDisabled?: boolean
  /** busy 期间按钮文字. 默认 "正在删除…" */
  busyLabel?: string
  /** Dialog 内容 className 微调 */
  contentClassName?: string
}

const TONE_ICON_BG: Record<Tone, string> = {
  danger: "bg-destructive/10 text-destructive",
  warning: "bg-amber-500/10 text-amber-600 dark:text-amber-400",
  info: "bg-primary/10 text-primary",
}

const TONE_CONFIRM_CLS: Record<Tone, string> = {
  danger: "bg-destructive text-destructive-foreground hover:bg-destructive/90",
  warning: "bg-amber-600 text-white hover:bg-amber-700 dark:bg-amber-500 dark:hover:bg-amber-600",
  info: "bg-primary text-primary-foreground hover:bg-primary/90",
}

const TONE_ICON: Record<Tone, React.ElementType> = {
  danger: Trash2,
  warning: AlertTriangle,
  info: AlertTriangle,
}

export function ConfirmDeleteDialog(props: ConfirmDeleteDialogProps) {
  const {
    open,
    onOpenChange,
    title = "确认删除",
    description,
    targetLabel,
    cascadeNote,
    confirmLabel = "删除",
    cancelLabel = "取消",
    tone = "danger",
    requireTextMatch,
    requireTextPlaceholder,
    onConfirm,
    onEscapeKeyDown,
    busy: busyProp,
    confirmDisabled = false,
    busyLabel = "正在删除…",
    contentClassName,
  } = props

  const [internalBusy, setInternalBusy] = React.useState(false)
  const [typed, setTyped] = React.useState("")
  const busy = busyProp ?? internalBusy

  // open 重置 typed,避免上次输入残留
  React.useEffect(() => {
    if (!open) setTyped("")
  }, [open])

  const needMatch = Boolean(requireTextMatch && requireTextMatch.length > 0)
  const matched = !needMatch || typed === requireTextMatch

  const Icon = TONE_ICON[tone]

  const handleConfirm = async () => {
    if (busy || confirmDisabled || !matched) return
    try {
      const ret = onConfirm()
      if (ret && typeof (ret as Promise<void>).then === "function") {
        setInternalBusy(true)
        await ret
      }
    } finally {
      setInternalBusy(false)
    }
  }

  // busy 时阻止 Esc 关闭;AlertDialog 始终 modal,无 outside click 关闭需求
  const blockEscape = (e: KeyboardEvent) => {
    if (busy) e.preventDefault()
    onEscapeKeyDown?.(e)
  }

  const labels = Array.isArray(targetLabel) ? targetLabel : targetLabel ? [targetLabel] : []

  return (
    <AlertDialog open={open} onOpenChange={(v) => { if (!busy) onOpenChange(v) }}>
      <AlertDialogContent
        className={cn("sm:max-w-[520px]", contentClassName)}
        onEscapeKeyDown={blockEscape as any}
      >
        <AlertDialogHeader>
          <div className="flex items-start gap-3">
            <div
              className={cn(
                "mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-full",
                TONE_ICON_BG[tone]
              )}
              aria-hidden
            >
              <Icon className="h-4 w-4" />
            </div>
            <div className="flex-1 space-y-1.5 min-w-0">
              <AlertDialogTitle className="leading-tight">{title}</AlertDialogTitle>
              {description && (
                <AlertDialogDescription className="text-sm leading-relaxed">
                  {description}
                </AlertDialogDescription>
              )}
            </div>
          </div>
        </AlertDialogHeader>

        {labels.length > 0 && (
          <div className="rounded-md border bg-muted/40 px-3 py-2">
            {labels.length <= 3 ? (
              <div className="flex flex-wrap gap-1.5">
                {labels.map((l, i) => (
                  <span
                    key={i}
                    className="inline-flex items-center rounded bg-background border px-2 py-0.5 text-xs font-medium text-foreground"
                    title={l}
                  >
                    <span className="truncate max-w-[280px]">{l}</span>
                  </span>
                ))}
              </div>
            ) : (
              <div className="text-xs text-muted-foreground">
                共 <span className="font-medium text-foreground">{labels.length}</span> 项:
                <span className="ml-1 text-foreground">{labels.slice(0, 2).join(" · ")}</span>
                <span className="ml-1">等</span>
              </div>
            )}
          </div>
        )}

        {cascadeNote && (
          <div className="rounded-md bg-amber-500/10 border border-amber-500/30 px-3 py-2 text-xs leading-relaxed text-amber-700 dark:text-amber-300">
            {cascadeNote}
          </div>
        )}

        {needMatch && (
          <div className="space-y-1.5">
            <div className="text-xs text-muted-foreground">
              此操作不可撤销。请输入 <span className="font-mono font-medium text-foreground px-1 rounded bg-muted">{requireTextMatch}</span> 以确认。
            </div>
            <Input
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              placeholder={requireTextPlaceholder ?? `请输入 ${requireTextMatch}`}
              disabled={busy}
              autoFocus
              className="font-mono text-sm"
            />
          </div>
        )}

        <AlertDialogFooter>
          <Button
            type="button"
            variant="outline"
            onClick={() => onOpenChange(false)}
            disabled={busy}
          >
            {cancelLabel}
          </Button>
          <Button
            type="button"
            onClick={handleConfirm}
            disabled={busy || confirmDisabled || !matched}
            className={cn("gap-1.5", TONE_CONFIRM_CLS[tone])}
          >
            {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            {busy ? busyLabel : confirmLabel}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

// 兼容旧名(若以后写作 ConfirmDialog 也可以)
export { ConfirmDeleteDialog as ConfirmDialog }
