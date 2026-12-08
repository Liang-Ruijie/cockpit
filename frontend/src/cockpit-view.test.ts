import { describe, expect, it } from 'vitest'
import { activeCandidateBatch, archiveExpiredConfirmations, candidateContent, canRespond, remainingSeconds, resultSummary, routeContent, runContent } from './cockpit-view'
import type { Navigation, PendingConfirmation, RunRecord, Task } from './v2-api'

const deadline = Date.parse('2026-12-04T00:02:00Z')
const pending: PendingConfirmation = {
  operation_id: 'op-1', action: { intent: 'trunk.open', params: {} }, expires_at: new Date(deadline).toISOString(),
}

describe('confirmation eligibility', () => {
  it('rounds up display seconds and disables at the exact deadline', () => {
    expect(remainingSeconds(pending.expires_at, deadline - 1001)).toBe(2)
    expect(remainingSeconds(pending.expires_at, deadline - 1)).toBe(1)
    expect(canRespond(pending, 'driver', 'driver', false, deadline - 1)).toBe(true)
    expect(canRespond(pending, 'driver', 'driver', false, deadline)).toBe(false)
    expect(remainingSeconds(pending.expires_at, deadline + 1)).toBe(0)
  })

  it('does not enable a malformed expiry, a different seat or a second in-flight action', () => {
    expect(canRespond({ ...pending, expires_at: 'invalid' }, 'driver', 'driver', false, 0)).toBe(false)
    expect(canRespond(pending, 'driver', 'rear_passenger', false, deadline - 1000)).toBe(false)
    expect(canRespond(pending, 'driver', 'driver', true, deadline - 1000)).toBe(false)
  })
})

const route: Navigation = {
  status: 'active', origin: { id: 'start', name: '安亭旭辉公元附近' }, destination: { id: 'yutian_tower', name: '于田大厦' },
  waypoints: [{ id: 'stop', name: '星巴克（上海嘉亭荟店）' }], eta_minutes: 38, revision: 2, candidates: null, source: 'simulation',
}

it('shows stop order, ETA and the destination even after arrival', () => {
  const content = routeContent({ ...route, status: 'arrived' })
  expect(content).toContain('已抵达')
  expect(content).toContain('预计用时')
  expect(content).toContain('38')
  expect(content).toContain('于田南路 111 号')
  expect(content).toMatch(/安亭旭辉公元附近[\s\S]*星巴克（上海嘉亭荟店）[\s\S]*于田大厦/)
})

it('escapes candidate content, binds selection to its batch and keeps JSONL in collapsed details', () => {
  const record: RunRecord = {
    schema_version: '2', run_id: 'id/with-space', user_input: '<script>alert(1)</script>',
    role: 'rear_passenger', network_off: false, duration_ms: 1, route: 'local_simulation',
    tasks: [], trace: [], pending_confirmations: [],
    cards: [{
      type: 'route_candidates', task_id: 't1',
      navigation: { ...route, candidates: {
        id: 'batch" onclick="boom', route_revision: 2,
        items: [{ id: 'c', name: '<svg onload=boom>', distance_km: 2, detour_minutes: 4, parking: null, matches_parking_preference: true }],
      } },
    }],
  }
  const batch = record.cards[0].navigation.candidates
  if (!batch) throw new Error('Expected a candidate batch')
  const content = candidateContent(batch, route) + runContent(record, false)
  expect(content).not.toContain('<script>')
  expect(content).not.toContain('<svg onload')
  expect(content).toContain('data-batch="batch&quot; onclick=&quot;boom"')
  expect(content).toContain('停车信息未知')
  expect(content).toContain('匹配您的停车偏好')
  expect(content).toMatch(/<details class="trace-drawer">[\s\S]*\/api\/v2\/runs\/id%2Fwith-space\/trace\.jsonl/)
  expect(runContent(record, true)).toContain('<details class="trace-drawer" open>')
})

it('keeps the first recommendation and the reason in the driving and voice summary', () => {
  const cards: RunRecord['cards'] = [{
    type: 'route_candidates', task_id: 't1', navigation: {
      ...route, candidates: { id: 'batch', route_revision: 2, items: [
        { id: 'c1', name: '星巴克（上海嘉亭荟店）', distance_km: 2, detour_minutes: 6, parking: '有地面车位', matches_parking_preference: true },
        { id: 'c2', name: '星巴克（安亭老街店）', distance_km: 3, detour_minutes: 8, parking: null },
      ] },
    },
  }]
  const tasks: RunRecord['tasks'] = [{
    task_id: 't1', action: { intent: 'nav.search_along_route', params: {} }, route: 'local_simulation',
    duration_ms: 1, status: 'success', message: '找到 2 个模拟沿途地点。', error_code: null,
    evidence_status: null, evidence: null, confirmation: null,
  }]
  expect(resultSummary(tasks, cards)).toBe('找到 2 个沿途地点。首选星巴克（上海嘉亭荟店），匹配您的停车偏好。')
})

const pendingTask: Task = {
  task_id: 't1', action: pending.action, route: 'edge_fast_path', duration_ms: 1,
  status: 'pending_confirm', message: '请确认尾门。', error_code: null,
  evidence_status: null, evidence: null, confirmation: pending,
}
const pendingRun: RunRecord = {
  schema_version: '2', run_id: 'r1', user_input: '打开电动尾门', role: 'driver',
  network_off: false, duration_ms: 1, route: 'edge_fast_path',
  tasks: [pendingTask], trace: [], pending_confirmations: [pending], cards: [],
}

it('shows a clear, role-specific denial on the original rear-seat card', () => {
  const content = runContent({ ...pendingRun, role: 'rear_passenger', tasks: [{
    ...pendingTask, status: 'rejected', confirmation: null, error_code: 'unauthorized',
    message: '尾门涉及车外安全，后排无权开启。尾门仍关闭，请由主驾在驻车后确认。',
  }] }, false)
  expect(content).toContain('class="run-seat">后排</span>')
  expect(content).toContain('后排无权开启电动尾门。尾门涉及车外安全。')
  expect(content).toContain('aria-label="查看 Trace 与导出"')
  expect(content).not.toContain('<summary>Trace 与导出</summary>')
})

it('archives a confirmation five seconds after the disabled countdown reaches zero', () => {
  expect(archiveExpiredConfirmations(pendingRun, deadline + 4999)).toBe(pendingRun)
  const archived = archiveExpiredConfirmations(pendingRun, deadline + 5000)
  expect(archived.pending_confirmations).toEqual([])
  expect(archived.tasks[0]).toMatchObject({ status: 'expired', confirmation: null })
  expect(archived.trace).toBe(pendingRun.trace)
  expect(runContent(archived, false)).toContain('已过期')
})

it('marks chosen stops and dismisses a candidate batch without carrying it across routes', () => {
  const batch = { id: 'batch', route_revision: 2, items: [
    { id: 'stop', name: '星巴克（上海嘉亭荟店）', parking: null, distance_km: 1, detour_minutes: 5 },
    { id: 'selected-destination', name: '于田大厦', parking: null, distance_km: 2, detour_minutes: 8 },
  ] }
  const nav = { ...route, candidates: batch }
  expect(activeCandidateBatch(nav)).toBe(batch)
  expect(activeCandidateBatch(nav, batch.id)).toBeUndefined()
  expect(activeCandidateBatch({ ...nav, revision: 3 })).toBeUndefined()
  const markup = candidateContent(batch, nav)
  expect(markup.match(/data-selected="true" disabled/g)).toHaveLength(2)
  expect(markup).toContain('aria-label="关闭沿途候选"')
  expect(markup).not.toContain('模拟数据')
})

it('identifies cloud planning and sandbox execution separately for an order preview', () => {
  const task: Task = { ...pendingTask, route: 'cloud', execution_source: 'order_sandbox',
    message: '冰美式 × 1，模拟价 ¥18。确认后生成模拟未支付订单，系统不代扣款。',
    action: { intent: 'order.coffee', params: {} },
  }
  const content = runContent({ ...pendingRun, tasks: [task] }, false)
  expect(content).toContain('咖啡订单')
  expect(content).toContain('云端规划 · 模拟点单')
  expect(content).toContain('模拟价 ¥18')
  expect(resultSummary([task])).toBe('咖啡订单已预览，请确认模拟下单。')
})

it('never reads sandbox weather as a live forecast', () => {
  const task: Task = { ...pendingTask, status: 'success', confirmation: null, execution_source: 'weather_sandbox',
    message: '上海 · 多云 · 20°C。', action: { intent: 'weather.query', params: {} },
  }
  expect(resultSummary([task])).toBe('模拟天气，上海 · 多云 · 20°C。')
})

it('reads live weather with its actual provider instead of the simulation prefix', () => {
  const task: Task = { ...pendingTask, status: 'success', confirmation: null, execution_source: 'amap_weather',
    message: '上海目前多云，20°C。', action: { intent: 'weather.query', params: {} },
  }
  expect(resultSummary([task])).toBe('高德实时天气，上海目前多云，20°C。')
  expect(runContent({ ...pendingRun, tasks: [task] }, false)).toContain('高德实时天气')
})

it.each([
  ['climate.set', '已为您将后排温度从 26°C 调低至 24°C。'],
  ['wiper.set', '已将雨刮从关闭调至低速。'],
  ['nav.add_waypoint', '已将嘉亭荟咖啡店加入途经点，预计多绕行 6 分钟，当前总预计 38 分钟，终点仍是武汉园博园。'],
] as const)('preserves the server transition in both the card and speech for %s', (intent, message) => {
  const task: Task = {
    ...pendingTask, action: { intent, params: {} }, status: 'success', confirmation: null, message,
  }
  expect(runContent({ ...pendingRun, tasks: [task], pending_confirmations: [] }, false)).toContain(message)
  expect(resultSummary([task])).toBe(message)
})
