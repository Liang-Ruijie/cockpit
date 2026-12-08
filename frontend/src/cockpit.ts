import './cockpit.css'
import { carStageMarkup, confirmsControl, flashTemperature, showCar, temperatureCommand, vehicleCommand, type VehicleControl } from './car-stage'
import { actionName, activeCandidateBatch, archiveExpiredConfirmations, candidateContent, canRespond, remainingSeconds, resultSummary, roleName, routeContent, runContent } from './cockpit-view'
import {
  ApiError, createRun, fetchRun, fetchState, resolveConfirmation, sendDemoEvent,
  type CandidateBatch, type ConfirmResult, type Decision, type DemoEvent, type PendingConfirmation, type Role, type RunRecord, type State,
} from './v2-api'
import { SpeechPlayback, type SpeechPhase } from './speech-playback'

function element<T extends HTMLElement>(id: string): T {
  const el = document.getElementById(id)
  if (!el) throw new Error(`Missing #${id}`)
  return el as T
}

const stage = element('car-stage')
const route = element('route')
const connection = element('connection')
const depart = element<HTMLButtonElement>('depart')
const park = element<HTMLButtonElement>('park')
const arrive = element<HTMLButtonElement>('arrive')
const networkOff = element<HTMLInputElement>('network-off')
const roles = Array.from(document.querySelectorAll<HTMLInputElement>('input[name="role"]'))
const activity = element('activity')
const candidates = element('route-candidates')
const contextScroll = element('context-scroll')
const runHistory = element<HTMLDetailsElement>('run-history')
const historyResults = element('history-results')
const vehicleControls = element('vehicle-controls')
const chargePort = element<HTMLButtonElement>('charge-port')
const vehicleButtons = Array.from(vehicleControls.querySelectorAll<HTMLButtonElement>('[data-control]'))
const command = element<HTMLFormElement>('command')
const assistant = element('assistant')
const voiceOutput = element<HTMLInputElement>('voice-output')
const motionFeedback = element('arrival-suggestion')
const stopSpeechButton = element<HTMLButtonElement>('stop-speech')
const speechStatus = element('speech-status')
const empty = element('empty')
const confirmationArea = element('confirmations')
const feedback = element('feedback')
const input = element<HTMLInputElement>('user-input')
const send = element<HTMLButtonElement>('send')
const presets = Array.from(document.querySelectorAll<HTMLButtonElement>('[data-preset]'))

const mixedCommand = '后排调到 24 度，再点杯冰美式'
const presetActions: Record<string, { text: string; role?: Role; offline?: boolean }> = {
  mixed: { text: mixedCommand },
  offline: { text: mixedCommand, offline: true },
  comfort: { text: '有点冷' },
  parking: { text: '记住我喜欢好停车的店' },
  trunk: { text: '打开电动尾门', role: 'driver' },
  reject: { text: '打开电动尾门', role: 'rear_passenger' },
  services: { text: '放首周杰伦的歌，今天天气怎么样' },
}

interface PendingView { runId: string; role: Role; confirmation: PendingConfirmation }
interface RunView { record: RunRecord; node: HTMLElement }
const runs = new Map<string, RunView>()
const pendingViews = new Map<string, PendingView>()
const pendingStorageKey = 'cockpit-v2-pending-runs'
const sessionId = Array.from(crypto.getRandomValues(new Uint8Array(16)), (value) =>
  value.toString(16).padStart(2, '0')).join('')
const readings = {
  motion: element('motion'), left: element('left-door'), right: element('right-door'),
  trunk: element('trunk'), lock: element('lock'), wiper: element('wiper'), chargePort: element('charge-port-state'),
}

let state: State | null = null
let busy = false
let connected = false
let candidateFingerprint = ''
let offlineCandidates: CandidateBatch | undefined
let dismissedBatchId: string | undefined
let latestRunId: string | undefined
const speech = new SpeechPlayback(showSpeechPhase)
let stateRequest = 0
let pendingFingerprint = ''

stage.innerHTML = carStageMarkup

const role = () => roles.find((option) => option.checked)?.value as Role ?? 'driver'
const isOpen = (value: 'open' | 'closed') => value === 'open' ? '已打开' : '已关闭'
const errorMessage = (error: unknown) => error instanceof ApiError ? error.message : '暂时无法连接座舱服务，请重试。'

function stopSpeech(): void {
  speech.stop()
  speechStatus.hidden = true
}

function showSpeechPhase(phase: SpeechPhase): void {
  const restoreFocus = phase !== 'speaking' && document.activeElement === stopSpeechButton
  stopSpeechButton.hidden = phase !== 'speaking'
  if (restoreFocus) voiceOutput.focus()
  speechStatus.hidden = phase === 'idle'
  speechStatus.textContent = phase === 'loading' ? '正在准备播报' : phase === 'speaking' ? '正在播报' : ''
}

function speak(text: string): void {
  if (!voiceOutput.checked || !text) return
  speech.play(text)
}

function showFeedback(message: string): void {
  feedback.hidden = !message
  feedback.textContent = message
}

function showConnection(ok: boolean): void {
  connected = ok
  connection.dataset.state = !ok ? 'stale' : networkOff.checked ? 'offline' : 'ready'
  const text = !ok ? state ? '车况待更新' : '本地服务未连接' : networkOff.checked ? '模拟断网' : '联网'
  if (connection.textContent !== text) connection.textContent = text
}

function acceptState(snapshot: State): void {
  showConnection(true)
  if (state && JSON.stringify(state) === JSON.stringify(snapshot)) return
  state = snapshot
  const vehicle = snapshot.vehicle
  if (offlineCandidates?.route_revision !== snapshot.navigation.revision) offlineCandidates = undefined
  assistant.dataset.motion = vehicle.motion
  showCar(stage, vehicle)
  readings.motion.dataset.motion = vehicle.motion
  readings.motion.textContent = vehicle.motion === 'parked' ? '已驻车' : '行驶中'
  readings.left.textContent = isOpen(vehicle.left_sliding_door)
  readings.right.textContent = isOpen(vehicle.right_sliding_door)
  readings.trunk.textContent = isOpen(vehicle.trunk)
  readings.chargePort.textContent = isOpen(vehicle.charge_port ?? 'closed')
  readings.chargePort.dataset.active = String(vehicle.charge_port === 'open')
  chargePort.setAttribute('aria-label', vehicle.charge_port === 'open' ? '模拟关闭充电口盖' : '模拟打开充电口盖')
  readings.lock.textContent = vehicle.door_lock === 'locked' ? '已锁' : '已解锁'
  readings.wiper.textContent = { off: '关闭', low: '低速', high: '高速' }[vehicle.wiper]
  readings.left.dataset.active = String(vehicle.left_sliding_door === 'open')
  readings.right.dataset.active = String(vehicle.right_sliding_door === 'open')
  readings.trunk.dataset.active = String(vehicle.trunk === 'open')
  readings.lock.dataset.active = String(vehicle.door_lock === 'unlocked')
  readings.wiper.dataset.active = String(vehicle.wiper !== 'off')
  route.innerHTML = routeContent(snapshot.navigation)
  renderCandidates()
}

function renderCandidates(): void {
  if (!state) return
  const route = state.navigation
  const preview = offlineCandidates && networkOff.checked ? offlineCandidates : undefined
  const active = activeCandidateBatch(route, dismissedBatchId)
  const batch = preview ? (preview.id === dismissedBatchId ? undefined : preview) : active
  const fingerprint = batch ? JSON.stringify([batch, route.waypoints, route.destination, route.status, Boolean(preview)]) : ''
  if (fingerprint === candidateFingerprint) return
  candidateFingerprint = fingerprint
  candidates.innerHTML = batch ? candidateContent(batch, route, Boolean(preview)) : ''
}

function syncControls(): void {
  const locked = busy
  const parked = state?.vehicle.motion === 'parked'
  const moving = state?.vehicle.motion === 'moving'
  const canEnter = connected && !locked
  assistant.dataset.busy = String(busy)
  for (const radio of roles) radio.disabled = locked
  networkOff.disabled = !canEnter
  input.readOnly = locked
  input.disabled = !connected
  send.disabled = !canEnter
  const sendLabel = busy ? '处理中' : '发送'
  if (send.textContent !== sendLabel) send.textContent = sendLabel
  depart.disabled = !canEnter || !parked
  park.disabled = !canEnter || !moving
  arrive.hidden = !parked || state?.navigation.status !== 'active'
  arrive.disabled = !canEnter || arrive.hidden
  depart.setAttribute('aria-pressed', String(moving))
  park.setAttribute('aria-pressed', String(parked))
  const canTouchCar = !locked && connected && parked
  chargePort.disabled = !canTouchCar
  chargePort.title = parked ? '模拟充电口盖操作' : '请驻车后操作'
  for (const button of vehicleButtons) {
    button.disabled = !canTouchCar
    if (state) {
      const control = button.dataset.control as VehicleControl
      const pending = touchConfirmation(control)
      const label = pending ? `取消${actionName(pending.confirmation.action)}` : vehicleCommand(state.vehicle, control)
      button.setAttribute('aria-label', label)
      button.title = moving ? '请驻车后操作' : label
      button.dataset.pending = String(Boolean(pending))
    }
  }
  for (const button of stage.querySelectorAll<HTMLButtonElement>('[data-step]')) {
    button.disabled = !canTouchCar || !state || !temperatureCommand(
      state.vehicle, button.closest<HTMLElement>('[data-zone]')?.dataset.zone, Number(button.dataset.step),
    )
  }
  const batch = connected && state ? activeCandidateBatch(state.navigation, dismissedBatchId) : undefined
  for (const preset of presets) {
    preset.disabled = !canEnter
  }
  for (const button of candidates.querySelectorAll<HTMLButtonElement>('button[data-pick]')) {
    button.disabled = locked || button.dataset.advisory === 'true' ||
      button.dataset.selected === 'true' || button.dataset.batch !== batch?.id
  }
  syncConfirmations()
}

async function refreshState(): Promise<void> {
  const id = ++stateRequest
  try {
    const snapshot = await fetchState()
    if (id === stateRequest) acceptState(snapshot)
  } catch {
    if (id === stateRequest) showConnection(false)
  } finally {
    if (id === stateRequest) syncControls()
  }
}

function savePendingRuns(): void {
  try {
    sessionStorage.setItem(pendingStorageKey, JSON.stringify([...new Set([...pendingViews.values()].map((item) => item.runId))]))
  } catch {
    // Current-page confirmations remain available if browser storage is disabled.
  }
}

function showRun(record: RunRecord, follow = false): void {
  const prior = runs.get(record.run_id)
  const article = prior?.node ?? document.createElement('article')
  const traceOpen = article.querySelector('details')?.open ?? false
  article.className = 'run-record'
  article.innerHTML = runContent(record, traceOpen)
  if (follow || !latestRunId) {
    const previous = latestRunId && runs.get(latestRunId)
    if (previous && previous.node !== article) historyResults.prepend(previous.node)
    latestRunId = record.run_id
    activity.append(article)
  } else if (!prior) {
    historyResults.prepend(article)
  }
  runHistory.hidden = !historyResults.childElementCount
  runs.set(record.run_id, { node: article, record })
  empty.hidden = true
  for (const [id, item] of pendingViews) {
    if (item.runId === record.run_id) pendingViews.delete(id)
  }
  for (const confirmation of record.pending_confirmations) {
    pendingViews.set(confirmation.operation_id, { runId: record.run_id, role: record.role, confirmation })
  }
  savePendingRuns()
  syncControls()
  if (follow) contextScroll.scrollTop = 0
}

function syncConfirmations(): void {
  const fingerprint = JSON.stringify([...pendingViews])
  if (fingerprint !== pendingFingerprint) {
    pendingFingerprint = fingerprint
    confirmationArea.replaceChildren()
    for (const [id, item] of pendingViews) {
      const row = document.createElement('section')
      row.className = 'confirm-bar'
      row.dataset.operation = id
      const order = item.confirmation.action.intent === 'order.coffee'
      row.innerHTML = `
        <div class="confirm-description">
          <small>${roleName[item.role]} · ${order ? '模拟订单待确认' : '车控二次确认'}</small>
          <strong data-action></strong>
          <span data-confirm-hint></span>
        </div>
        <div class="confirm-buttons">
          <button type="button" class="control-button" data-decision="cancel">取消</button>
          <button type="button" class="confirm-primary" data-decision="confirm">${order ? '确认模拟下单' : '确认执行'}</button>
        </div>`
      const label = row.querySelector('[data-action]')
      if (label) {
        const { product, quantity } = item.confirmation.action.params
        label.textContent = order && typeof product === 'string' && typeof quantity === 'number'
          ? `${product} × ${quantity}` : actionName(item.confirmation.action)
      }
      confirmationArea.append(row)
    }
  }
  for (const row of confirmationArea.querySelectorAll<HTMLElement>('[data-operation]')) {
    const item = row.dataset.operation ? pendingViews.get(row.dataset.operation) : undefined
    if (!item) continue
    const seconds = remainingSeconds(item.confirmation.expires_at)
    const enabled = connected && canRespond(item.confirmation, item.role, role(), busy)
    row.dataset.expired = String(seconds === 0)
    const hint = row.querySelector('[data-confirm-hint]')
    const moving = state?.vehicle.motion === 'moving'
    const orderOffline = item.confirmation.action.intent === 'order.coffee' && networkOff.checked
    const copy = !seconds ? '确认已过期，请重新发起'
      : role() !== item.role ? `切换到${roleName[item.role]}后处理 · ${seconds} 秒`
      : moving ? `驻车后可确认 · ${seconds} 秒` : orderOffline ? `联网后可确认 · ${seconds} 秒` : `剩余 ${seconds} 秒`
    if (hint && hint.textContent !== copy) hint.textContent = copy
    for (const button of row.querySelectorAll('button')) {
      button.disabled = !enabled || (button.dataset.decision === 'confirm' && (moving || orderOffline))
    }
  }
}

function archiveExpiredRuns(): void {
  for (const id of new Set([...pendingViews.values()].map(({ runId }) => runId))) {
    const current = runs.get(id)?.record
    if (!current) continue
    const archived = archiveExpiredConfirmations(current)
    if (archived === current) continue
    showRun(archived)
    // Reading the run lets the backend finalize the expiry and author its Trace.
    void fetchRun(id).then((updated) => {
      if (runs.get(id)?.record === archived) showRun(archiveExpiredConfirmations(updated))
    }).catch(() => { /* The card remains expired when the service is offline. */ })
  }
}

async function restorePending(): Promise<void> {
  let ids: unknown
  try {
    ids = JSON.parse(sessionStorage.getItem(pendingStorageKey) ?? '[]')
  } catch { return }
  if (!Array.isArray(ids)) return
  const results = await Promise.allSettled(ids.filter((id): id is string => typeof id === 'string').map(fetchRun))
  for (const result of results) {
    if (result.status === 'fulfilled') showRun(result.value)
  }
}

async function perform<T>(action: () => Promise<T>): Promise<T | undefined> {
  if (busy) return
  busy = true
  stopSpeech()
  ++stateRequest // Ignore a poll that began before this mutation.
  showFeedback('')
  motionFeedback.hidden = true
  syncControls()
  try {
    return await action()
  } catch (error) {
    showFeedback(errorMessage(error))
  } finally {
    await refreshState()
    busy = false
    syncControls()
  }
}

function submit(text: string, batch: string | undefined, clearInput: boolean): void {
  if (!connected || busy) return
  if (!text.trim()) {
    input.focus()
    return
  }
  void perform(async () => {
    const progressMessages: string[] = []
    const record = await createRun({
      user_input: text.trim(), role: role(), network_off: networkOff.checked, session_id: sessionId,
      ...(batch ? { candidate_batch_id: batch } : {}),
    }, (task) => {
      progressMessages.push(task.message)
      motionFeedback.textContent = progressMessages.join(' ') + ' 后续任务处理中…'
      motionFeedback.hidden = false
      void refreshState()
    })
    motionFeedback.hidden = true
    if (clearInput && input.value === text) input.value = ''
    const offlineTask = record.tasks.find((task) => task.error_code === 'network_unavailable')
    if (record.tasks.some((task) => task.action.intent.startsWith('nav.'))) offlineCandidates = record.cards.find((card) => card.task_id === offlineTask?.task_id)?.navigation.candidates ?? undefined
    showRun(record, true)
    return record
  }).then((record) => {
    if (!record) return
    for (const { action, status, evidence_status } of record.tasks) {
      if (action.intent === 'climate.set' && status === 'success' &&
          (evidence_status === 'verified' || evidence_status === 'unchanged')) flashTemperature(stage, action.params.zone)
    }
    renderCandidates()
    speak(resultSummary(record.tasks, record.cards))
  })
}

function applyResult(result: ConfirmResult): void {
  const view = runs.get(result.run_id)
  if (!view) return
  const prior = view.record
  showRun({
    ...prior,
    tasks: prior.tasks.map((task) => task.task_id === result.task.task_id ? result.task : task),
    pending_confirmations: prior.pending_confirmations.filter((item) => item.operation_id !== result.operation_id),
  }, true)
}

async function respond(item: PendingView, decision: Decision): Promise<string> {
  const id = item.confirmation.operation_id
  let result
  try {
    result = await resolveConfirmation(id, decision, role(), networkOff.checked)
  } catch (error) {
    if (!(error instanceof ApiError)) throw error
    showFeedback(error.message)
    if (!error.result) return error.message
    result = error.result
  }
  applyResult(result)
  // The action response contains a task. Load the server-authored Trace update separately.
  try {
    showRun(await fetchRun(item.runId))
  } catch {
    showFeedback('确认结果已收到，Trace 暂时无法同步。可以下载完整记录。')
  }
  return resultSummary([result.task])
}

function answerConfirmation(item: PendingView, decision: Decision): void {
  void perform(() => respond(item, decision)).then((message) => {
    if (message) speak(message)
  })
}

function motionEvent(event: DemoEvent): void {
  void perform(async () => {
    let updated: Awaited<ReturnType<typeof sendDemoEvent>>
    try {
      updated = await sendDemoEvent(event)
    } catch (error) {
      if (event !== 'depart' || !(error instanceof ApiError) || error.status !== 422) throw error
      showFeedback(error.message)
      return error.message
    }
    acceptState(updated)
    const feedback = updated.notice ?? updated.suggestion
    if (feedback) {
      motionFeedback.textContent = feedback
      motionFeedback.hidden = false
    }
    return feedback
  }).then((feedback) => {
    if (feedback) speak(feedback)
  })
}

command.addEventListener('submit', (event) => {
  event.preventDefault()
  submit(input.value, undefined, true)
})

stopSpeechButton.addEventListener('click', stopSpeech)
voiceOutput.addEventListener('change', stopSpeech)
networkOff.addEventListener('change', () => {
  if (!networkOff.checked) offlineCandidates = undefined
  showConnection(connected)
  renderCandidates()
  syncControls()
})
roles.forEach((control) => control.addEventListener('change', () => {
  stopSpeech()
  syncControls()
}))
depart.addEventListener('click', () => motionEvent('depart'))
park.addEventListener('click', () => motionEvent('park'))
arrive.addEventListener('click', () => motionEvent('arrive'))
chargePort.addEventListener('click', () => {
  if (!chargePort.disabled && state) {
    motionEvent(state.vehicle.charge_port === 'open' ? 'close_charge_port' : 'open_charge_port')
  }
})

for (const button of presets) {
  button.addEventListener('click', () => {
    const action = presetActions[button.dataset.preset ?? '']
    if (!action || button.disabled) return
    if (action.role) {
      for (const control of roles) control.checked = control.value === action.role
    }
    if (action.offline !== undefined) networkOff.checked = action.offline
    showConnection(connected)
    renderCandidates()
    submit(action.text, undefined, false)
  })
}

function touchConfirmation(control: VehicleControl): PendingView | undefined {
  return [...pendingViews.values()].find((item) =>
    item.role === role() && remainingSeconds(item.confirmation.expires_at) > 0
      && confirmsControl(item.confirmation.action, control))
}

vehicleControls.addEventListener('click', (event) => {
  const button = (event.target as Element).closest<HTMLButtonElement>('button[data-control]')
  if (!button || button.disabled || state?.vehicle.motion !== 'parked') return
  const control = button.dataset.control as VehicleControl
  const pending = touchConfirmation(control)
  if (pending) answerConfirmation(pending, 'cancel')
  else submit(vehicleCommand(state.vehicle, control), undefined, false)
})

stage.addEventListener('click', (event) => {
  const button = (event.target as Element).closest<HTMLButtonElement>('button[data-step]')
  if (!button || button.disabled || state?.vehicle.motion !== 'parked') return
  const text = temperatureCommand(
    state.vehicle, button.closest<HTMLElement>('[data-zone]')?.dataset.zone, Number(button.dataset.step),
  )
  if (text) submit(text, undefined, false)
})

candidates.addEventListener('click', (event) => {
  const target = event.target as Element
  if (target.closest('[data-dismiss-candidates]') && state) {
    dismissedBatchId = (networkOff.checked ? offlineCandidates?.id : undefined) ?? state.navigation.candidates?.id
    renderCandidates()
    syncControls()
    return
  }
  const button = target.closest<HTMLButtonElement>('button[data-pick]')
  if (!button || button.disabled || !button.dataset.pick || !button.dataset.batch) return
  submit(`选第${button.dataset.pick}家`, button.dataset.batch, false)
})

confirmationArea.addEventListener('click', (event) => {
  const button = (event.target as Element).closest<HTMLButtonElement>('button[data-decision]')
  const id = button?.closest<HTMLElement>('[data-operation]')?.dataset.operation
  const item = id ? pendingViews.get(id) : undefined
  const decision = button?.dataset.decision
  if (!item || !connected || button?.disabled || !canRespond(item.confirmation, item.role, role(), busy)) return
  if (decision === 'cancel' || (decision === 'confirm' && state?.vehicle.motion === 'parked')) {
    answerConfirmation(item, decision)
  }
})

syncControls()
void refreshState().then(() => {
  if (!input.disabled && !input.readOnly && document.activeElement === document.body &&
      window.matchMedia('(pointer: fine)').matches) input.focus()
})
void restorePending()
window.setInterval(() => {
  if (!busy && !document.hidden) void refreshState()
}, 2200)
window.setInterval(() => {
  archiveExpiredRuns()
  syncConfirmations()
}, 250)
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && !busy) void refreshState()
})
