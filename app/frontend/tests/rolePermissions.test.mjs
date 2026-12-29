import assert from 'node:assert/strict'
import test from 'node:test'
import { desktopRoles, permissionLabel } from '../src/pages/auth/rolePermissions.ts'

test('desktop shows only built-ins and assigned historical roles without changing their grants', () => {
  const records = [
    { id: 5, built_in: false, permission_keys: ['methods.read'] },
    { id: 6, built_in: false, permission_keys: ['users.read', 'audit.read'] },
    { id: 1, built_in: true, permission_keys: ['roles.write', 'users.write', 'audit.read'] }
  ]
  const before = structuredClone(records)
  const roles = desktopRoles(records, [{ role_ids: [6] }])
  assert.deepEqual(roles.map(role => [role.id, role.permission_keys]), [[6, ['users.read']], [1, ['users.write']]])
  assert.deepEqual(records, before)
})

test('read-only details distinguish current permissions from retired permissions', () => {
  assert.equal(permissionLabel('hardware-acquisition.read', []), '历史转角任务：查看')
  assert.equal(permissionLabel('results.export', []), '历史分析结果：导出（已退役）')
})
