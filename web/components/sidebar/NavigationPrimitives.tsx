'use client'
import { isNavigationTargetActive } from '@/lib/navigation'
import { useEffect, useState, type ReactNode } from 'react'
import Link from 'next/link'
import { usePathname, useSearchParams } from 'next/navigation'
import { ChevronDown, type LucideIcon } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import Tooltip from '@/shared/ui/Tooltip'
import { useSidebarDrawer } from '@/components/layout/AppShell'

const GROUP_OPEN_KEY = 'deeptutor.sidebar.collapsedGroups'

function readGroupOpen(groupId: string): boolean | null {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.localStorage.getItem(GROUP_OPEN_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Record<string, boolean>
    return typeof parsed?.[groupId] === 'boolean' ? parsed[groupId] : null
  } catch {
    return null
  }
}

function writeGroupOpen(groupId: string, open: boolean) {
  if (typeof window === 'undefined') return
  try {
    const raw = window.localStorage.getItem(GROUP_OPEN_KEY)
    const parsed = raw ? (JSON.parse(raw) as Record<string, boolean>) : {}
    parsed[groupId] = open
    window.localStorage.setItem(GROUP_OPEN_KEY, JSON.stringify(parsed))
  } catch {
    /* 存不进去也不影响当前会话 */
  }
}

export function NavigationRow({
  href,
  label,
  icon: Icon,
  detail,
  active,
  children,
  trailing,
}: {
  href: string
  label: string
  icon?: LucideIcon
  detail?: string
  active?: boolean
  children?: ReactNode
  trailing?: ReactNode
}) {
  const drawer = useSidebarDrawer()
  const pathname = usePathname()
  const search = useSearchParams()
  const selected =
    active ?? isNavigationTargetActive(href, pathname, new URLSearchParams(search.toString()))
  return (
    <Tooltip label={label} description={detail} as="div" side="right">
      <Link
        href={href}
        prefetch={false}
        onClick={event => {
          if (!event.metaKey && !event.ctrlKey && !event.shiftKey) drawer?.close()
        }}
        aria-current={selected ? 'page' : undefined}
        className={`dt-navigation-row ${selected ? 'is-active' : ''}`}
      >
        {children ?? (Icon && <Icon size={16} strokeWidth={1.6} />)}
        <span className="min-w-0 flex-1 truncate">{label}</span>
        {trailing ??
          (detail && (
            <span className="max-w-[34%] truncate text-[11px] text-muted-foreground">{detail}</span>
          ))}
      </Link>
    </Tooltip>
  )
}
/**
 * A shelf's lead entry — the shelf's own home — set apart from the lists
 * beneath it, with room for one action on its right.
 */
export function OverviewRow({
  href,
  label,
  icon: Icon,
  action,
}: {
  href: string
  label: string
  icon: LucideIcon
  action?: ReactNode
}) {
  const drawer = useSidebarDrawer()
  const pathname = usePathname()
  const selected = pathname === href
  return (
    <div className={`dt-overview-row ${selected ? 'is-active' : ''}`}>
      <Link
        href={href}
        prefetch={false}
        aria-current={selected ? 'page' : undefined}
        onClick={event => {
          if (!event.metaKey && !event.ctrlKey && !event.shiftKey) drawer?.close()
        }}
      >
        <Icon size={16} strokeWidth={1.6} />
        <span>{label}</span>
      </Link>
      {action}
    </div>
  )
}
export function Section({
  title,
  action,
  children,
  collapsible = false,
  groupId,
  active = false,
  defaultOpen = true,
}: {
  title: string
  action?: ReactNode
  children: ReactNode
  /** 分组可折叠：标题行变成开关，子项收进一个高度动画里。 */
  collapsible?: boolean
  /** 记忆开合状态用的键（同一个分组跨会话保持）。 */
  groupId?: string
  /** 分组内有页面处于激活态时强制展开，避免「当前页看不见」。 */
  active?: boolean
  defaultOpen?: boolean
}) {
  const [open, setOpen] = useState(defaultOpen)

  useEffect(() => {
    if (!collapsible || !groupId) return
    // 挂载后再读本地记录，避免水合不一致
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setOpen(readGroupOpen(groupId) ?? defaultOpen)
  }, [collapsible, groupId, defaultOpen])

  if (!collapsible) {
    return (
      <section className="dt-navigation-section">
        <div className="dt-navigation-heading">
          <span>{title}</span>
          {action}
        </div>
        {children}
      </section>
    )
  }

  const expanded = open || active
  return (
    <section className="dt-navigation-section">
      <div className="dt-navigation-heading">
        <button
          type="button"
          onClick={() => {
            const next = !expanded
            setOpen(next)
            if (groupId) writeGroupOpen(groupId, next)
          }}
          aria-expanded={expanded}
          className="group/section flex min-w-0 flex-1 items-center gap-1.5 text-left transition-colors hover:text-[var(--foreground)]"
        >
          <span className="flex w-[13px] shrink-0 items-center justify-center">
            <ChevronDown
              size={13}
              strokeWidth={1.8}
              className={`transition-transform duration-200 ${expanded ? '' : '-rotate-90'}`}
            />
          </span>
          <span className="min-w-0 flex-1 truncate">{title}</span>
        </button>
        {action}
      </div>
      <div
        className={`grid transition-[grid-template-rows] duration-200 ease-[cubic-bezier(0.32,0.72,0,1)] motion-reduce:transition-none ${
          expanded ? 'grid-rows-[1fr]' : 'grid-rows-[0fr]'
        }`}
        inert={!expanded}
        aria-hidden={!expanded}
      >
        <div className="overflow-hidden">{children}</div>
      </div>
    </section>
  )
}

export function Status({
  loading,
  error,
  retry,
}: {
  loading: boolean
  error: boolean
  retry: () => void
}) {
  const { t } = useTranslation()
  if (loading)
    return (
      <div aria-busy="true" className="space-y-3 px-3 py-4">
        {[0, 1, 2].map(value => (
          <div key={value} className="h-3 w-4/5 animate-pulse rounded bg-muted" />
        ))}
      </div>
    )
  return error ? (
    <div className="px-3 py-2 text-xs text-muted-foreground" role="status">
      {t('navigation.loadError')}{' '}
      <button className="underline" onClick={retry}>
        {t('Retry')}
      </button>
    </div>
  ) : null
}
export const matches = (label: string, query: string) =>
  label.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())
