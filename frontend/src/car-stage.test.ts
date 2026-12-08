import { expect, it } from 'vitest'
import { carStageMarkup, confirmsControl, temperatureCommand, vehicleCommand } from './car-stage'
import type { Vehicle } from './v2-api'

const parked: Vehicle = {
  climate: { driver: 29, front_passenger: 17, rear: 26 },
  motion: 'parked', trunk: 'closed', left_sliding_door: 'closed', right_sliding_door: 'open',
  door_lock: 'locked', wiper: 'high', source: 'simulation',
}

it('derives touch commands from reported car state', () => {
  expect(vehicleCommand(parked, 'left')).toBe('打开左侧电动移门')
  expect(vehicleCommand(parked, 'right')).toBe('关闭右侧电动移门')
  expect(vehicleCommand(parked, 'trunk')).toBe('打开电动尾门')
  expect(vehicleCommand({ ...parked, trunk: 'open' }, 'trunk')).toBe('关闭电动尾门')
  expect(vehicleCommand(parked, 'lock')).toBe('解锁车门')
  expect(vehicleCommand({ ...parked, door_lock: 'unlocked' }, 'lock')).toBe('锁上车门')
  expect(vehicleCommand(parked, 'wiper')).toBe('关闭雨刮')
  expect(vehicleCommand({ ...parked, wiper: 'off' }, 'wiper')).toBe('打开雨刮')
})

it('ties a second tap to the matching pending capability and side', () => {
  const left = { intent: 'sliding_door.open', params: { side: 'left' } }
  expect(confirmsControl(left, 'left')).toBe(true)
  expect(confirmsControl(left, 'right')).toBe(false)
  expect(confirmsControl(left, 'trunk')).toBe(false)
  expect(confirmsControl({ intent: 'trunk.open', params: {} }, 'trunk')).toBe(true)
})

it('uses one-degree steps for each zone and disables steps beyond the valid range', () => {
  expect(temperatureCommand(parked, 'driver', 1)).toBe('主驾空调调到30度')
  expect(temperatureCommand(parked, 'rear', -1)).toBe('后排空调调到25度')
  expect(temperatureCommand(parked, 'front_passenger', -1)).toBeUndefined()
  expect(temperatureCommand(parked, 'front_passenger', 1)).toBe('副驾空调调到18度')
  expect(temperatureCommand({ ...parked, climate: { ...parked.climate, rear: 32 } }, 'rear', 1))
    .toBe('后排空调调到HI')
  expect(temperatureCommand(parked, 'rear', 2)).toBeUndefined()
  expect(carStageMarkup).toContain('aria-label="升高后排温度"')
})
