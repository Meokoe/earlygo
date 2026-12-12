import { useCallback, useEffect, useState } from 'react'
import { useReducedMotion } from 'framer-motion'

const stages = {
  brand: { duration: 3500, next: 'brand-dock' },
  'brand-dock': { duration: 680, next: 'slogan' },
  slogan: { duration: 3500, next: 'slogan-dock' },
  'slogan-dock': { duration: 680, next: 'form' },
  form: { duration: 1050, next: 'ready' },
}

export function useEntryMotion() {
  const reducedMotion = useReducedMotion()
  const [step, setStep] = useState(() => reducedMotion ? 'ready' : 'brand')
  const phase = reducedMotion ? 'ready' : step
  const stage = stages[phase]
  const mayAdvance = phase === 'brand' || phase === 'slogan'
  const advance = useCallback(() => {
    if (stage) setStep((current) => current === phase ? stage.next : current)
  }, [phase, stage])

  useEffect(() => {
    if (!stage) return

    const timer = window.setTimeout(advance, stage.duration)
    const preference = window.matchMedia('(prefers-reduced-motion: reduce)')
    function onMotionChange(event) {
      if (event.matches) setStep('ready')
    }
    function onKeyDown(event) {
      if (event.key === 'Escape') {
        setStep('ready')
      } else if (mayAdvance && !event.repeat && (event.key === 'Enter' || event.key === ' ')) {
        event.preventDefault()
        advance()
      }
    }

    preference.addEventListener('change', onMotionChange)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.clearTimeout(timer)
      preference.removeEventListener('change', onMotionChange)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [advance, mayAdvance, stage])

  return { phase, advance: mayAdvance ? advance : undefined, reducedMotion }
}
