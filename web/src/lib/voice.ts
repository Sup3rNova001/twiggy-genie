import { useCallback, useEffect, useRef, useState } from 'react'

// Browser Web Speech API (Chrome/Edge). en-IN copes well with Hinglish.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Recognition = any

function recognitionCtor(): (new () => Recognition) | null {
  const w = window as unknown as Record<string, unknown>
  return (w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null) as (new () => Recognition) | null
}

export const speechSupported = () => recognitionCtor() !== null

export function useSpeechInput(onFinal: (text: string) => void) {
  const [listening, setListening] = useState(false)
  const [interim, setInterim] = useState('')
  const rec = useRef<Recognition | null>(null)

  const stop = useCallback(() => rec.current?.stop(), [])
  const start = useCallback(() => {
    const Ctor = recognitionCtor()
    if (!Ctor) return
    const r = new Ctor()
    r.lang = 'en-IN'
    r.interimResults = true
    r.continuous = false
    r.onresult = (e: Recognition) => {
      let text = ''
      let final = false
      for (const res of e.results) {
        text += res[0].transcript
        final = final || res.isFinal
      }
      setInterim(text)
      if (final) {
        setInterim('')
        onFinal(text.trim())
      }
    }
    r.onend = () => setListening(false)
    r.onerror = () => setListening(false)
    rec.current = r
    setListening(true)
    r.start()
  }, [onFinal])

  useEffect(() => () => rec.current?.abort(), [])
  return { listening, interim, start, stop }
}

export function speak(text: string) {
  if (!('speechSynthesis' in window) || !text) return
  window.speechSynthesis.cancel()
  const clean = text.replace(/[*_`#>|]/g, '').replace(/₹/g, ' rupees ').slice(0, 600)
  const u = new SpeechSynthesisUtterance(clean)
  u.lang = 'en-IN'
  window.speechSynthesis.speak(u)
}
