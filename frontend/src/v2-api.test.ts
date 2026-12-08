import { afterEach, expect, it, vi } from 'vitest'
import { ApiError, createRun, resolveConfirmation } from './v2-api'

afterEach(() => vi.unstubAllGlobals())

it('sends the active role, network flag and candidate batch to V2', async () => {
  const fetchMock = vi.fn().mockResolvedValue(Response.json({ run_id: 'run-1' }))
  vi.stubGlobal('fetch', fetchMock)
  const input = { user_input: '选第2家', role: 'rear_passenger', network_off: false, candidate_batch_id: 'batch-1' } as const
  await createRun(input)
  expect(fetchMock).toHaveBeenCalledWith('/api/v2/runs', expect.objectContaining({
    method: 'POST', body: JSON.stringify(input),
  }))
})

it('preserves the finalized task when the server rejects a stale confirmation', async () => {
  const result = { operation_id: 'op/a', run_id: 'r1', task: { task_id: 't1', status: 'expired' } }
  const fetchMock = vi.fn().mockResolvedValue(Response.json({
    error: { message: '确认已过期' }, result,
  }, { status: 409 }))
  vi.stubGlobal('fetch', fetchMock)
  const response = resolveConfirmation('op/a', 'confirm', 'driver')
  await expect(response).rejects.toBeInstanceOf(ApiError)
  await expect(response).rejects.toMatchObject({ status: 409, result })
  expect(fetchMock).toHaveBeenCalledWith('/api/v2/confirmations/op%2Fa', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ decision: 'confirm', role: 'driver' }),
  }))
})

it.each([
  ['confirm', 'rear_passenger', '这项操作由其他音区发起。', 403],
  ['confirm', 'driver', '当前车辆未驻车，操作不可用。', 409],
  ['cancel', 'driver', '', 200],
] as const)('sends %s with the active %s role', async (decision, role, message, status) => {
  const fetchMock = vi.fn().mockResolvedValue(Response.json(
    status === 200 ? { task: { status: 'cancelled' } } : { error: { message } }, { status },
  ))
  vi.stubGlobal('fetch', fetchMock)
  const response = resolveConfirmation('op-a', decision, role)
  if (status === 200) await expect(response).resolves.toMatchObject({ task: { status: 'cancelled' } })
  else await expect(response).rejects.toMatchObject({ status, message })
  expect(fetchMock).toHaveBeenCalledWith('/api/v2/confirmations/op-a', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ decision, role }),
  }))
})

it('delivers temperature progress before the final result, including split UTF-8 frames', async () => {
  const encoder = new TextEncoder()
  let stream!: ReadableStreamDefaultController<Uint8Array>
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new ReadableStream<Uint8Array>({
    start(controller) { stream = controller },
  }))))
  const onProgress = vi.fn()
  const request = createRun({ user_input: '调温，顺路找店', role: 'driver', network_off: false }, onProgress)
  const frame = encoder.encode('{"type":"progress","task":{"message":"已调温"}}\n')
  stream.enqueue(frame.slice(0, frame.length - 6))
  stream.enqueue(frame.slice(frame.length - 6))
  await vi.waitFor(() => expect(onProgress).toHaveBeenCalledWith({ message: '已调温' }))
  stream.enqueue(encoder.encode('{"type":"complete","record":{"run_id":"run-1"}}\n'))
  stream.close()
  await expect(request).resolves.toEqual({ run_id: 'run-1' })
})
