import { act, renderHook } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { allLearningActivity, type LearningSources } from '@/lib/learning-dashboard'
import { categoryForPath, partnerSessionHref, isNavigationTargetActive } from '@/lib/navigation'
import { useCategoryNavigation } from '@/components/sidebar/CategoryNavigation'

const navigation = vi.hoisted(() => ({ pathname: '/testlab/projects/PR-1/test-cases' }))
vi.mock('next/navigation', () => ({ usePathname: () => navigation.pathname }))
vi.mock('@/hooks/useAuthStatus', () => ({ useAuthStatus: () => ({ learningPolicy: null }) }))

it('keeps old feature URLs in their new categories', () => {
  for (const path of ['/chat/old-session', '/co-writer/old-document', '/kanban'])
    expect(categoryForPath(path)).toBe('home')
  // Entering from a project card changes only the URL. The category must still
  // follow that URL back to the project-specific TestLab navigation.
  for (const path of [
    '/testlab',
    '/testlab/projects',
    '/testlab/projects/token_factory/test-cases',
    '/testlab/projects/token_factory/web-tests',
    '/testlab/projects/token_factory/web-tests/datasets',
    '/testlab/projects/token_factory/web-tests/scenarios',
    '/testlab/projects/token_factory/web-tests/reports',
  ])
    expect(categoryForPath(path)).toBe('testlab')
  for (const path of ['/learning/books/old-book', '/learning/reading/old-material'])
    expect(categoryForPath(path)).toBe('learning')
  for (const path of ['/space', '/space/chat-history', '/knowledge-bases/old-kb', '/notebooks/old-notebook'])
    expect(categoryForPath(path)).toBe('resources')
  // The account's own places, the same in every workspace.
  for (const path of ['/personalization', '/agents', '/space/mcp', '/space/skills', '/space/personas', '/memory/l1'])
    expect(categoryForPath(path)).toBe('personalization')
  expect(categoryForPath('/partners/groups/old-group')).toBe('partners')
})

it('keeps TestLab selected after visiting home and opening Web tests', () => {
  const { result, rerender } = renderHook(() => useCategoryNavigation())
  act(() => result.current.select('home'))
  expect(result.current.category).toBe('home')

  navigation.pathname = '/testlab/projects/PR-1/web-tests'
  rerender()
  expect(result.current.category).toBe('testlab')
  for (const suffix of ['datasets', 'scenarios', 'reports']) {
    navigation.pathname = `/testlab/projects/PR-1/web-tests/${suffix}`
    rerender()
    expect(result.current.category).toBe('testlab')
  }
})

it('retains duplicate question IDs from distinct workspaces and preserves exact origin in links', () => {
  const sources: LearningSources = {
    books: [],
    mastery: [],
    reading: [],
    watching: [],
    practice: [
      {
        id: 1,
        question: 'Original question',
        updated_at: 20,
        created_at: 1,
        content_workspace_id: '',
      },
      {
        id: 1,
        question: 'Workspace question',
        updated_at: 30,
        created_at: 2,
        content_workspace_id: 'ws_other',
      },
    ],
  }
  const rows = allLearningActivity(sources)
  expect(new Set(rows.map(row => row.key)).size).toBe(2)
  expect(rows.map(row => row.href)).toEqual([
    '/learning/practice?question=1&dt_workspace=ws_other',
    '/learning/practice?question=1&dt_workspace=',
  ])
  expect(sources.practice?.[0].question).toBe('Original question')
})

it('encodes partner identities and session keys independently without rewriting them', () => {
  const url = new URL(
    partnerSessionHref({ kind: 'partner', owner_id: '研究伙伴', session_key: 'web:old/+?' }),
    'https://example.test'
  )
  expect(decodeURIComponent(url.pathname)).toBe('/partners/研究伙伴')
  expect(url.searchParams.get('session')).toBe('web:old/+?')
})

it('highlights only the open question in its original workspace', () => {
  const path = '/learning/practice'
  const query = new URLSearchParams('question=7&dt_workspace=research')
  expect(
    isNavigationTargetActive('/learning/practice?question=7&dt_workspace=research', path, query)
  ).toBe(true)
  expect(
    isNavigationTargetActive('/learning/practice?question=8&dt_workspace=research', path, query)
  ).toBe(false)
  expect(isNavigationTargetActive('/learning/practice?question=7&dt_workspace=', path, query)).toBe(
    false
  )
  expect(isNavigationTargetActive('/learning', path, query)).toBe(true)
})
