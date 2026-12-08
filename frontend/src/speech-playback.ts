export type SpeechPhase = 'idle' | 'loading' | 'speaking'

const START_WAIT_MS = 3000

function localChineseVoice(engine: SpeechSynthesis): SpeechSynthesisVoice | undefined {
  const voices = engine.getVoices().filter((voice) => voice.localService)
  return voices.find((voice) => /^(?:zh-CN|zh-Hans(?:-CN)?|cmn-CN)$/i.test(voice.lang))
    ?? voices.find((voice) => /^(?:zh|zh-TW|cmn(?:-TW)?)$/i.test(voice.lang))
}

export class SpeechPlayback {
  constructor(private readonly onPhase: (phase: SpeechPhase) => void = () => {}) {}

  private endCurrent?: (cancel: boolean) => void

  stop(): void {
    this.endCurrent?.(true)
  }

  play(text: string): void {
    this.stop()
    const engine = globalThis.speechSynthesis
    if (!engine || typeof SpeechSynthesisUtterance !== 'function' || !text.trim()) return

    const utterance = new SpeechSynthesisUtterance(text)
    utterance.lang = 'zh-CN'
    utterance.rate = 1.05
    let queued = false

    const finish = (cancel: boolean) => {
      if (this.endCurrent !== finish) return
      this.endCurrent = undefined
      clearTimeout(startTimer)
      engine.removeEventListener('voiceschanged', start)
      utterance.onstart = null
      utterance.onend = null
      utterance.onerror = null
      if (cancel && queued) engine.cancel()
      this.onPhase('idle')
    }

    const start = () => {
      if (this.endCurrent !== finish || queued) return
      const voice = localChineseVoice(engine)
      if (!voice) return
      engine.removeEventListener('voiceschanged', start)
      utterance.voice = voice
      queued = true
      try {
        engine.speak(utterance)
      } catch {
        finish(false)
      }
    }

    const startTimer = setTimeout(() => finish(true), START_WAIT_MS)
    this.endCurrent = finish
    utterance.onstart = () => {
      if (this.endCurrent !== finish) return
      clearTimeout(startTimer)
      this.onPhase('speaking')
    }
    utterance.onend = () => finish(false)
    utterance.onerror = () => finish(false)
    engine.addEventListener('voiceschanged', start)
    this.onPhase('loading')
    start()
  }
}
