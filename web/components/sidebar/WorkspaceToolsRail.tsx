'use client'

/**
 * 「工作台」 rail 入口:仅在 collapsed=true 的 rail 状态下渲染。
 *
 * 2026-11-06 用户报告: 折叠主侧栏后「日历/待办/Co-Writer」整组子菜单消失,看起来
 * 像折叠失效。本组件在 rail 上加一个「工作台」剪影,hover 弹出浮层列出 3 个子菜单项,
 * 点选后跳走,rail 保持折叠。
 *
 * 与 CategoryBody 中展开的 home shelf Section(groupId=workspace)是同一份数据。
 * 复用 SidebarShell 里的翻译约定(navigation.workspace 在 zh/en 资源里都有);
 * 子项的 label 当前是 Eng 文案(与 CategoryBody 在折叠态下用的 t(...) 同),
 * 因为 i18n 缺独立 zh key,统一用 fallback 英文标签保持一致。
 */

import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { CalendarDays, Columns3, PenLine, LayoutGrid } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { m, AnimatePresence, useReducedMotion } from 'framer-motion'
import Tooltip from '@/shared/ui/Tooltip'

interface Tool {
  href: string
  label: string
  icon: typeof CalendarDays
}

const TOOLS: Tool[] = [
  { href: '/calendar',  label: 'Calendar',   icon: CalendarDays },
  { href: '/kanban',    label: 'Task Board', icon: Columns3 },
  { href: '/co-writer', label: 'Co-Writer',  icon: PenLine },
]

export default function WorkspaceToolsRail() {
  const { t } = useTranslation()
  const pathname = usePathname()
  const reduced = useReducedMotion()
  const [open, setOpen] = useState(false)
  const closeTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const isActivePath = (href: string) =>
    pathname === href || pathname.startsWith(`${href}/`)

  // 路由变化后自动收起浮层
  useEffect(() => {
    setOpen(false)
  }, [pathname])

  // 鼠标离开时延迟关,避免在移向浮层的路上瞬间消失
  const scheduleClose = () => {
    if (closeTimer.current) clearTimeout(closeTimer.current)
    closeTimer.current = setTimeout(() => setOpen(false), 120)
  }
  const cancelClose = () => {
    if (closeTimer.current) {
      clearTimeout(closeTimer.current)
      closeTimer.current = null
    }
  }
  useEffect(
    () => () => {
      if (closeTimer.current) clearTimeout(closeTimer.current)
    },
    [],
  )

  const title = t('navigation.workspace')

  return (
    <div
      className="dt-workspace-rail"
      onPointerEnter={event => {
        if (event.pointerType !== 'touch') {
          cancelClose()
          setOpen(true)
        }
      }}
      onPointerLeave={scheduleClose}
    >
      <Tooltip label={title} side="right">
        <button
          type="button"
          className="dt-nav-icon"
          aria-label={title}
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={() => setOpen(o => !o)}
        >
          <LayoutGrid size={17} strokeWidth={1.6} />
        </button>
      </Tooltip>

      <AnimatePresence>
        {open && (
          <m.div
            role="menu"
            aria-label={title}
            initial={{ opacity: reduced ? 1 : 0, x: reduced ? 0 : -4 }}
            animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: reduced ? 1 : 0, x: reduced ? 0 : -4 }}
            transition={{ duration: reduced ? 0 : 0.14, ease: [0.22, 1, 0.36, 1] }}
            className="dt-workspace-rail-flyout"
            onPointerEnter={cancelClose}
            onPointerLeave={scheduleClose}
          >
            <div className="dt-workspace-rail-flyout-title">{title}</div>
            {TOOLS.map(tool => {
              const Icon = tool.icon
              const active = isActivePath(tool.href)
              return (
                <Link
                  key={tool.href}
                  href={tool.href}
                  prefetch={false}
                  role="menuitem"
                  aria-current={active ? 'page' : undefined}
                  className={`dt-workspace-rail-item ${active ? 'is-active' : ''}`}
                  onClick={() => setOpen(false)}
                >
                  <Icon size={14} strokeWidth={1.6} />
                  <span>{tool.label}</span>
                </Link>
              )
            })}
          </m.div>
        )}
      </AnimatePresence>
    </div>
  )
}
