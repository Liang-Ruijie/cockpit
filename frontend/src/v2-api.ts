export type Role = 'driver' | 'rear_passenger' | 'guest'
export type DemoEvent = 'depart' | 'park' | 'arrive' | 'open_charge_port' | 'close_charge_port'
export type Decision = 'confirm' | 'cancel'

export interface Vehicle {
  climate: { driver: number; front_passenger: number; rear: number }
  motion: 'parked' | 'moving'
  trunk: 'closed' | 'open'
  left_sliding_door: 'closed' | 'open'
  right_sliding_door: 'closed' | 'open'
  door_lock: 'locked' | 'unlocked'
  charge_port?: 'open' | 'closed'
  wiper: 'off' | 'low' | 'high'
  source: 'simulation'
}
export type Coordinate = [longitude: number, latitude: number]
interface Point { id: string; name: string; location?: Coordinate | null; address?: string | null }
type MapSource = 'simulation' | 'amap'
export interface Candidate extends Point {
  distance_km: number
  detour_minutes: number
  travel_minutes?: number | null
  parking: string | null
  matches_parking_preference?: boolean
}
export interface CandidateBatch {
  id: string
  route_revision: number
  items: Candidate[]
  source?: MapSource
}
export interface Navigation {
  status: 'idle' | 'active' | 'arrived'
  origin: Point | null
  destination: Point | null
  waypoints: Point[]
  eta_minutes: number | null
  revision: number
  candidates: CandidateBatch | null
  source: MapSource
  polyline?: Coordinate[]
  steps?: { instruction: string; start_index: number }[]
  distance_km?: number | null
  duration_seconds?: number | null
}
export interface State { vehicle: Vehicle; navigation: Navigation }
export interface Action { intent: string; params: Record<string, unknown> }
export interface PendingConfirmation {
  operation_id: string
  action: Action
  expires_at: string
}
export interface Task {
  task_id: string
  action: Action
  route: 'edge_fast_path' | 'local_simulation' | 'cloud'
  duration_ms: number
  status: 'success' | 'needs_clarification' | 'pending_confirm' | 'cancelled' | 'expired' | 'rejected' | 'failed'
  message: string
  error_code: string | null
  execution_source?: 'vehicle_simulator' | 'media_sandbox' | 'weather_sandbox' | 'amap_weather' | 'order_sandbox' | 'cloud_advice' | null
  evidence_status: 'verified' | 'unchanged' | 'rejected' | 'failed' | null
  evidence: { source: 'simulation'; before: Record<string, unknown>; after: Record<string, unknown> } | null
  confirmation: PendingConfirmation | null
}
interface TraceEvent {
  seq: number
  type: string
  task_id: string
  route: Task['route']
  duration_ms: number
  task: Task
}
export interface RunRecord {
  schema_version: '2'
  run_id: string
  user_input: string
  role: Role
  network_off: boolean
  duration_ms: number
  route: Task['route'] | 'hybrid'
  tasks: Task[]
  trace: TraceEvent[]
  pending_confirmations: PendingConfirmation[]
  cards: { type: 'route' | 'route_candidates'; task_id: string; navigation: Navigation }[]
}
export interface ConfirmResult { operation_id: string; run_id: string; task: Task }

export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly result?: ConfirmResult) {
    super(message)
  }
}

async function fetchResponse(path: string, body?: object): Promise<Response> {
  const response = await fetch('/api/v2' + path, body === undefined ? { cache: 'no-store' } : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    const data = (await response.json().catch(() => null)) as
      { error?: { message?: string }; result?: ConfirmResult } | null
    throw new ApiError(data?.error?.message ?? `请求失败，请稍后重试（${response.status}）`, response.status, data?.result)
  }
  return response
}

async function request<T>(path: string, body?: object): Promise<T> {
  return (await fetchResponse(path, body)).json() as Promise<T>
}

const runPath = (id: string) => '/runs/' + encodeURIComponent(id)
export const fetchState = () => request<State>('/state')
export const fetchRun = (id: string) => request<RunRecord>(runPath(id))
export const traceUrl = (id: string) => '/api/v2' + runPath(id) + '/trace.jsonl'

interface RunInput {
  user_input: string
  role: Role
  network_off: boolean
  candidate_batch_id?: string
  session_id?: string
}

type RunEvent =
  | { type: 'progress'; task: Task }
  | { type: 'complete'; record: RunRecord }
  | { type: 'error'; message: string }

export async function createRun(body: RunInput, onProgress?: (task: Task) => void): Promise<RunRecord> {
  if (!onProgress) return request<RunRecord>('/runs', body)
  const response = await fetchResponse('/runs/stream', body)
  const incomplete = () => new ApiError('执行结果未完整返回，请先核对车况。', 502)
  const reader = response.body?.pipeThrough(new TextDecoderStream()).getReader()
  if (!reader) throw incomplete()
  let buffer = ''
  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) throw incomplete()
      const lines = (buffer + value).split('\n')
      buffer = lines.pop() ?? ''
      for (const line of lines) {
        if (!line) continue
        const event = JSON.parse(line) as RunEvent
        if (event.type === 'complete') return event.record
        if (event.type === 'error') throw new ApiError(event.message, 502)
        onProgress(event.task)
      }
    }
  } catch (error) {
    if (error instanceof ApiError) throw error
    throw incomplete()
  } finally {
    reader.releaseLock()
  }
}
export const sendDemoEvent = (event: DemoEvent) => request<State & { suggestion: string | null; notice: string | null }>('/demo/events', { event })
export const resolveConfirmation = (id: string, decision: Decision, role: Role, networkOff = false) =>
  request<ConfirmResult>('/confirmations/' + encodeURIComponent(id), { decision, role, ...(networkOff ? { network_off: true } : {}) })
