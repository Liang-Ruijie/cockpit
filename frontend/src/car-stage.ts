import type { Action, Vehicle } from './v2-api'
import vehicleArt from './assets/vehicle.svg?raw'
import { vehiclePoses } from './assets/vehicle-poses'

const zones = [
  { key: 'driver', label: '主驾' },
  { key: 'front_passenger', label: '副驾' },
  { key: 'rear', label: '后排' },
] as const

const zonesMarkup = zones.map(({ key, label }) => `
  <div class="zone zone-${key}" data-zone="${key}">
    <span>${label}设定</span>
    <div class="zone-value"><strong data-temperature="${key}">—</strong><small>°C</small></div>
    <div class="temperature-controls" role="group" aria-label="${label}温度">
      <button type="button" data-step="-1" aria-label="降低${label}温度" disabled>−</button>
      <button type="button" data-step="1" aria-label="升高${label}温度" disabled>+</button>
    </div>
  </div>`).join('')

const carMarkup = vehicleArt.replace('<svg ', '<svg class="car-model vehicle-art" ') + `
  <svg class="car-model vehicle-effects" viewBox="-11 0 222 400" aria-hidden="true">
    <defs>
      <clipPath id="cockpit-windshield"><path d="M49 99Q100 87 151 99L145 136Q101 145 55 136Z"/></clipPath>
    </defs>
    <rect class="climate-halo" data-halo="driver" x="57" y="176" width="38" height="60" rx="10"/>
    <rect class="climate-halo" data-halo="front_passenger" x="105" y="176" width="38" height="60" rx="10"/>
    <rect class="climate-halo" data-halo="rear" x="57" y="245" width="86" height="52" rx="10"/>
    <g clip-path="url(#cockpit-windshield)" fill="none" stroke="#0b111b" stroke-width="2.5" stroke-linecap="round">
      <path class="wiper-arm wiper-left" d="M57 134L93 127"/>
      <path class="wiper-arm wiper-right" d="M106 135L146 126"/>
    </g>
    <g class="model-lock" transform="translate(100 140)" fill="none" stroke="currentColor" stroke-width="1.8">
      <rect x="-8" y="-4" width="16" height="13" rx="3" fill="#12202b" stroke="none"/>
      <path class="closed-lock" d="M-4 -4v-3a4 4 0 0 1 8 0v3"/>
      <path class="open-lock" d="M-4 -4v-3a4 4 0 0 1 8 0"/>
      <rect x="-6" y="-3" width="12" height="10" rx="2"/>
    </g>
  </svg>`

const poseNodes = new WeakMap<HTMLElement, Element[]>()

function showBodyPose(stage: HTMLElement, vehicle: Vehicle): void {
  let nodes = poseNodes.get(stage)
  if (!nodes) {
    const art = stage.querySelector('.vehicle-art')
    if (!art) return
    nodes = [art, ...art.querySelectorAll('*')]
    poseNodes.set(stage, nodes)
  }
  const poses = {
    left: vehicle.left_sliding_door === 'open',
    right: vehicle.right_sliding_door === 'open',
    tail: vehicle.trunk === 'open',
  }
  for (const key of ['left', 'right', 'tail'] as const) {
    for (const [index, attributes] of vehiclePoses[key]) {
      const node = nodes[index]
      for (const [name, closed, opened] of attributes) {
        const value = poses[key] ? opened : closed
        if (value === null) node.removeAttribute(name)
        else if (node.getAttribute(name) !== value) node.setAttribute(name, value)
      }
    }
  }
}

export const carStageMarkup = carMarkup + zonesMarkup

export function showCar(stage: HTMLElement, vehicle: Vehicle): void {
  stage.dataset.leftDoor = vehicle.left_sliding_door
  stage.dataset.rightDoor = vehicle.right_sliding_door
  stage.dataset.trunk = vehicle.trunk
  stage.dataset.lock = vehicle.door_lock
  stage.dataset.wiper = vehicle.wiper
  showBodyPose(stage, vehicle)
  for (const { key } of zones) {
    const value = vehicle.climate[key]
    const number = stage.querySelector(`[data-temperature="${key}"]`)
    const mode = value === 17 ? 'LO' : value === 33 ? 'HI' : undefined
    const text = mode ?? (Number.isFinite(value) ? String(value) : '—')
    const unit = number?.nextElementSibling
    if (unit) unit.textContent = mode ? '' : '°C'
    if (number && number.textContent !== text) {
      if (number.textContent !== '—' && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        number.animate([{ opacity: 0.6, transform: 'translateY(3px)' }, { opacity: 1, transform: 'translateY(0)' }], 220)
      }
      number.textContent = text
    }
  }
}

export function flashTemperature(stage: HTMLElement, zone: unknown): void {
  const zones = zone === 'front' ? ['driver', 'front_passenger'] : [zone]
  for (const key of zones) {
    if (key !== 'driver' && key !== 'front_passenger' && key !== 'rear') continue
    for (const node of stage.querySelectorAll(`[data-zone="${key}"], [data-halo="${key}"]`)) {
      if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        node.animate([{ opacity: 0.92 }, { opacity: 0.45 }, { opacity: 1 }], { duration: 560 })
      }
    }
  }
}

export type VehicleControl = 'left' | 'right' | 'trunk' | 'lock' | 'wiper'

export function vehicleCommand(vehicle: Vehicle, control: VehicleControl): string {
  switch (control) {
    case 'left': return vehicle.left_sliding_door === 'open' ? '关闭左侧电动移门' : '打开左侧电动移门'
    case 'right': return vehicle.right_sliding_door === 'open' ? '关闭右侧电动移门' : '打开右侧电动移门'
    case 'trunk': return vehicle.trunk === 'open' ? '关闭电动尾门' : '打开电动尾门'
    case 'lock': return vehicle.door_lock === 'locked' ? '解锁车门' : '锁上车门'
    case 'wiper': return vehicle.wiper === 'off' ? '打开雨刮' : '关闭雨刮'
  }
}

export function confirmsControl(action: Action, control: VehicleControl): boolean {
  if (control === 'left' || control === 'right') {
    return action.intent === 'sliding_door.open' && action.params.side === control
  }
  if (control === 'trunk') return action.intent === 'trunk.open'
  return control === 'lock' && action.intent === 'door.unlock'
}

export function temperatureCommand(vehicle: Vehicle, zone: string | undefined, step: number): string | undefined {
  const setting = zones.find(({ key }) => key === zone)
  if (!setting || (step !== 1 && step !== -1)) return
  const current = vehicle.climate[setting.key]
  if (!Number.isInteger(current)) return
  const target = current < 17 && step > 0 ? 17 : current + step
  if (target < 17 || target > 33) return
  const label = target === 17 ? 'LO' : target === 33 ? 'HI' : `${target}度`
  return `${setting.label}空调调到${label}`
}
