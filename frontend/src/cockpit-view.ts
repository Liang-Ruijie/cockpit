import { traceUrl, type Action, type CandidateBatch, type Navigation, type PendingConfirmation, type Role, type RunRecord, type Task } from './v2-api'

function h(value: unknown): string {
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

export const roleName: Record<Role, string> = { driver: '主驾', rear_passenger: '后排', guest: '乘客' }

export function actionName(action: Action): string {
  const names: Record<string, string> = {
    'climate.set': '空调温度', 'trunk.open': '打开电动尾门', 'trunk.close': '关闭电动尾门',
    'door.lock': '锁上车门', 'door.unlock': '解锁车门', 'wiper.set': '雨刮',
    'door.close': action.params.scope === 'all' ? '关闭移门和尾门' : '关闭电动移门',
    'nav.start': '规划路线', 'nav.search_along_route': '顺路找地点',
    'nav.add_waypoint': '添加途经点', 'nav.remove_waypoint': '移除途经点', 'preference.parking': '停车偏好',
    'manual.query': '车书问答', clarify: '补充指令', unsupported: '能力范围',
    'media.play': '媒体播放', 'media.control': '媒体控制', 'weather.query': '天气', 'general.advice': '出行与用车建议', 'order.coffee': '咖啡订单',
  }
  if (action.intent === 'sliding_door.open' || action.intent === 'sliding_door.close') {
    const side = action.params.side === 'left' ? '左侧' : action.params.side === 'right' ? '右侧' : ''
    return (action.intent.endsWith('.open') ? '打开' : '关闭') + side + '电动移门'
  }
  return names[action.intent] ?? '座舱任务'
}

export function remainingSeconds(expiresAt: string, now = Date.now()): number {
  const deadline = Date.parse(expiresAt)
  return Number.isFinite(deadline) ? Math.max(0, Math.ceil((deadline - now) / 1000)) : 0
}

export function canRespond(pending: PendingConfirmation, actor: Role, current: Role, busy: boolean, now = Date.now()): boolean {
  return !busy && actor === current && remainingSeconds(pending.expires_at, now) > 0
}

export function routeContent(route: Navigation): string {
  if (!route.destination) {
    return '<h2>尚未开始导航</h2><p>试试「导航去于田大厦」。</p>'
  }
  const waypointItems = route.waypoints.map((point, index) => `<li><i></i><div><small>途经点 ${index + 1}</small><strong>${h(point.name)}</strong></div></li>`).join('')
  const eta = route.eta_minutes == null ? '—' : `${h(route.eta_minutes)} <small>分钟</small>`
  const address = route.destination.address || (route.destination.id === 'yutian_tower' ? '上海市嘉定区安亭镇于田南路 111 号' : '')
  const source = route.source === 'amap' ? '高德路线' : '模拟导航'
  return `<div class="route-head">
    <div><div class="route-kicker">${route.status === 'arrived' ? `已抵达 · ${source}` : source}</div>
      <h2>${h(route.destination.name)}</h2>
      ${address ? `<p class="route-address">${h(address)}</p>` : ''}
    </div>
    <span class="route-eta"><small>预计用时</small> <b>${eta}</b></span>
    </div>
    <ol class="route-stops">
      <li><i></i><div><small>起点</small><strong>${h(route.origin?.name ?? '—')}</strong></div></li>
      ${waypointItems}
      <li class="destination"><i></i><div><small>终点</small><strong>${h(route.destination.name)}</strong></div></li>
    </ol>`
}

const taskStatus: Record<Task['status'], [string, string]> = {
  success: ['已完成', 'ok'],
  needs_clarification: ['待补充', 'notice'],
  pending_confirm: ['待确认', 'notice'],
  cancelled: ['已取消', 'neutral'],
  expired: ['已过期', 'neutral'],
  rejected: ['已拒绝', 'bad'],
  failed: ['未完成', 'bad'],
}

function taskMessage(task: Task, role?: Role): string {
  if (task.status === 'success' && ['climate.set', 'wiper.set', 'nav.add_waypoint', 'nav.remove_waypoint'].includes(task.action.intent)) {
    return task.message
  }
  const message = task.message
    .replace(/^尾门涉及车外安全，后排无权开启。/, '后排无权开启电动尾门。尾门涉及车外安全。')
    .replace(/^已从模拟车况读回确认。/, '')
    .replace('个模拟沿途地点', '个沿途地点')
    .replace(/的模拟路线。$/, '的路线。')
    .replace('已更新模拟路线', '已更新路线')
  if (message === '当前角色无权执行该车控操作。' && role === 'rear_passenger') {
    return `后排无权操作「${actionName(task.action)}」，请切换到主驾。`
  }
  return message
}

const decisionPath: Record<Task['route'], string> = {
  edge_fast_path: '端侧快路径', cloud: '云端规划', local_simulation: '本地规则',
}

const executor: Record<NonNullable<Task['execution_source']>, string> = {
  vehicle_simulator: '模拟车控', media_sandbox: '模拟媒体', weather_sandbox: '模拟天气',
  amap_weather: '高德实时天气', order_sandbox: '模拟点单', cloud_advice: '只读建议',
}

function taskContent(task: Task, role: Role): string {
  const [label, tone] = taskStatus[task.status]
  const provenance = [decisionPath[task.route], task.execution_source && executor[task.execution_source]].filter(Boolean).join(' · ')
  return `<li class="result-task">
    <div class="task-heading"><span class="run-seat">${roleName[role]}</span><strong>${h(actionName(task.action))}</strong><span class="task-badge" data-tone="${tone}">${label}</span></div>
    <p>${h(taskMessage(task, role))}</p>
    <small class="task-source">${h(provenance)}${task.evidence_status === 'verified' ? ' · 状态已读回' : ''}</small>
  </li>`
}

export function resultSummary(tasks: Task[], cards: RunRecord['cards'] = []): string {
  return tasks.map((task) => {
    if (task.status === 'pending_confirm') return task.action.intent === 'order.coffee'
      ? '咖啡订单已预览，请确认模拟下单。' : `${actionName(task.action)}，请二次确认。`
    if (task.action.intent === 'weather.query' && task.status === 'success') {
      return `${task.execution_source === 'amap_weather' ? '高德实时天气' : '模拟天气'}，${task.message}`
    }
    const top = cards.find((card) => card.task_id === task.task_id && card.type === 'route_candidates')
      ?.navigation.candidates?.items[0]
    const message = taskMessage(task)
    const summary = (task.action.intent === 'manual.query' ? message.split(' 来源：', 1)[0] : message).trim()
    if (!top || task.status !== 'success') return summary
    const match = top.matches_parking_preference ? '，匹配您的停车偏好' : ''
    return `${summary}首选${top.name}${match}。`
  }).filter(Boolean).join(' ').slice(0, 450)
}

export function activeCandidateBatch(route: Navigation, dismissed?: string): CandidateBatch | undefined {
  const batch = route.candidates
  return route.status !== 'arrived' && batch && batch.id !== dismissed && batch.route_revision === route.revision
    ? batch : undefined
}

export function candidateContent(batch: CandidateBatch, route: Navigation, advisory = false): string {
  const selectedStops = [...route.waypoints, ...(route.destination ? [route.destination] : [])]
  const nearby = route.status !== 'active'
  const canSelect = !advisory && !nearby && !(route.source === 'amap' && batch.source === 'simulation')
  const title = advisory ? '断网模拟候选' : nearby ? '附近候选' : '沿途候选'
  const source = batch.source === 'amap' ? '高德' : '模拟'
  return `<section class="candidate-card">
      <header><h3>${title} <small class="candidate-source">${source}</small></h3><button type="button" class="card-icon" data-dismiss-candidates aria-label="关闭沿途候选">×</button></header>
      <ol>${batch.items.map((point, index) => {
        const selected = selectedStops.some((stop) => stop.id === point.id || stop.name === point.name)
        return `<li><button type="button" class="candidate" data-pick="${index + 1}" data-batch="${h(batch.id)}"${selected ? ' data-selected="true"' : ''}${canSelect && !selected ? '' : ' disabled'}
          ${canSelect ? '' : ' data-advisory="true"'} aria-label="${selected ? '已选' : `选择第 ${index + 1} 家`} ${h(point.name)}">
          <span class="candidate-index">${selected ? '✓' : index + 1}</span>
          <span class="candidate-info"><strong>${h(point.name)}${selected ? ' <span class="selected-label">已选</span>' : ''}</strong>
            <small class="candidate-detail">${h(point.distance_km)} km · ${h(point.parking ?? '停车信息未知')}</small>
            ${point.address ? `<small class="candidate-detail">${h(point.address)}</small>` : ''}
            ${point.matches_parking_preference ? '<small class="parking-match candidate-detail">匹配您的停车偏好</small>' : ''}</span>
          <span class="detour candidate-detail">${nearby || (route.source === 'simulation' && batch.source === 'amap') ? '约' : '多'} ${h(point.detour_minutes)} 分钟</span>
        </button></li>`
      }).join('')}</ol>
    </section>`
}

export function archiveExpiredConfirmations(record: RunRecord, now = Date.now()): RunRecord {
  const expired = new Set(record.pending_confirmations.filter(({ expires_at }) => {
    const expires = Date.parse(expires_at)
    return Number.isFinite(expires) && now >= expires + 5000
  }).map(({ operation_id }) => operation_id))
  if (!expired.size) return record
  return {
    ...record,
    tasks: record.tasks.map((task) =>
      task.confirmation && expired.has(task.confirmation.operation_id) ? {
        ...task, status: 'expired', confirmation: null,
        message: '确认已过期，请重新发起指令。', error_code: 'confirmation_expired',
      } : task),
    pending_confirmations: record.pending_confirmations.filter(({ operation_id }) => !expired.has(operation_id)),
  }
}

export function runContent(record: RunRecord, traceOpen: boolean): string {
  const trace = record.trace.map((entry) =>
    `#${entry.seq} ${entry.type} · ${entry.task_id} · ${entry.route} · ${entry.duration_ms} ms\n${JSON.stringify(entry.task, null, 2)}`).join('\n\n')
  return `<div class="driving-result"><span class="run-seat">${roleName[record.role]}</span> ${h(resultSummary(record.tasks, record.cards))}</div>
    <div class="parked-result">
    <ul class="result-tasks">${record.tasks.map((task) => taskContent(task, record.role)).join('')}</ul>
    <details class="trace-drawer"${traceOpen ? ' open' : ''}>
      <summary class="card-icon" aria-label="查看 Trace 与导出" title="查看 Trace 与导出">
        <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h8l4 4v14H6zM14 3v5h4M9 12l2 2-2 2m4 0h2"/></svg>
      </summary>
      <div class="trace-inner">
        <a href="${h(traceUrl(record.run_id))}" download="${h('trace-' + record.run_id + '.jsonl')}">下载 JSONL</a>
        <pre>${h(trace)}</pre>
      </div>
    </details></div>`
}
