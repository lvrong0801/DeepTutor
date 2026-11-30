import assert from 'node:assert/strict'
import test from 'node:test'
import { canCreateSubfolder, visibleFolderFunctions } from '../features/testlab/legacy/components/web-tests/folder-level.ts'

test('Web 一级文件夹能创建二级文件夹', () => {
  assert.equal(canCreateSubfolder('web_test', undefined), true)
  assert.equal(canCreateSubfolder('web_test', null), true)
})

test('Web 二级文件夹及拖拽目标不能继续创建第三级', () => {
  assert.equal(canCreateSubfolder('web_test', 'root-id'), false)
})

test('复用树的其他测试模块保留原有层级能力', () => {
  assert.equal(canCreateSubfolder('api_scenario', 'root-id'), true)
  assert.equal(canCreateSubfolder('api_test', null), true)
})

test('旧功能包装层与目录同名时不再在目录树重复出现', () => {
  const functions = [
    { id: 'same', display_name: ' 账单管理 ' },
    { id: 'other', display_name: '其他功能' },
  ]
  assert.deepEqual(visibleFolderFunctions('账单管理', functions), [functions[1]])
  assert.deepEqual(visibleFolderFunctions('空目录', undefined), [])
})
