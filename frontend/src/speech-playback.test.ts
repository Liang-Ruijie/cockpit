import { afterEach, expect, it, vi } from 'vitest'
import { SpeechPlayback } from './speech-playback'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

class TestUtterance {
  constructor(readonly text: string) {}
  lang = ''
  rate = 1
  voice: SpeechSynthesisVoice | null = null
  onstart?: (() => void) | null
  onend?: (() => void) | null
  onerror?: (() => void) | null
}

const mandarin = { lang: 'zh-CN', localService: true }
const remote = { lang: 'zh-CN', localService: false }

class TestSpeech extends EventTarget {
  voices = [remote, { lang: 'en-US', localService: true }, mandarin]
  getVoices = () => this.voices
  speak = vi.fn<(utterance: TestUtterance) => void>()
  cancel = vi.fn()
}

function mockSpeech() {
  const engine = new TestSpeech()
  vi.stubGlobal('speechSynthesis', engine)
  vi.stubGlobal('SpeechSynthesisUtterance', TestUtterance)
  return engine
}

it('starts native Chinese playback directly without any network request', () => {
  const engine = mockSpeech()
  const fetcher = vi.fn()
  vi.stubGlobal('fetch', fetcher)
  const phases = vi.fn()
  new SpeechPlayback(phases).play('后排已调到 24 度')

  expect(fetcher).not.toHaveBeenCalled()
  expect(engine.speak).toHaveBeenCalledOnce()
  const [utterance] = engine.speak.mock.calls[0]
  expect(utterance).toMatchObject({
    text: '后排已调到 24 度', lang: 'zh-CN', voice: mandarin, rate: 1.05,
  })
  expect(phases).toHaveBeenLastCalledWith('loading')
  utterance.onstart?.()
  expect(phases).toHaveBeenLastCalledWith('speaking')
  utterance.onend?.()
  expect(phases).toHaveBeenLastCalledWith('idle')
  expect(engine.cancel).not.toHaveBeenCalled()
})

it('cancels native speech on stop and replacement, and ignores stale events', () => {
  const engine = mockSpeech()
  const phases = vi.fn()
  const playback = new SpeechPlayback(phases)
  playback.play('第一条')
  const [first] = engine.speak.mock.calls[0]
  first.onstart?.()
  const staleEnd = first.onend
  playback.play('第二条')
  expect(engine.cancel).toHaveBeenCalledOnce()
  const [second] = engine.speak.mock.calls[1]
  second.onstart?.()
  staleEnd?.()
  expect(phases).toHaveBeenLastCalledWith('speaking')
  playback.stop()
  expect(engine.cancel).toHaveBeenCalledTimes(2)
  expect(phases).toHaveBeenLastCalledWith('idle')
})

it('allows the browser to load its voice list without ever choosing a remote voice', () => {
  const engine = mockSpeech()
  engine.voices = [remote]
  const playback = new SpeechPlayback()
  playback.play('稍候')
  expect(engine.speak).not.toHaveBeenCalled()
  engine.voices = [remote, mandarin]
  engine.dispatchEvent(new Event('voiceschanged'))
  expect(engine.speak).toHaveBeenCalledOnce()
  playback.stop()
})

it('returns to idle quietly if no local Chinese voice appears', () => {
  vi.useFakeTimers()
  const engine = mockSpeech()
  engine.voices = [remote]
  const phases = vi.fn()
  new SpeechPlayback(phases).play('请看屏幕')
  vi.runAllTimers()
  expect(phases.mock.calls).toEqual([['loading'], ['idle']])
  expect(engine.speak).not.toHaveBeenCalled()
  expect(engine.cancel).not.toHaveBeenCalled()
})

it('returns to idle silently on native playback errors', () => {
  const engine = mockSpeech()
  const phases = vi.fn()
  new SpeechPlayback(phases).play('请看屏幕')
  engine.speak.mock.calls[0][0].onerror?.()
  expect(phases).toHaveBeenLastCalledWith('idle')
})

it('silently skips playback when speech synthesis is unavailable', () => {
  vi.stubGlobal('speechSynthesis', undefined)
  const phases = vi.fn()
  new SpeechPlayback(phases).play('请看屏幕')
  expect(phases).not.toHaveBeenCalled()
})
