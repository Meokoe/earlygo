import { motion, useIsPresent } from 'framer-motion'
import cloudMark from './assets/earlygo-mark.svg'

const move = { duration: 0.67, ease: [0.3, 0.05, 0.2, 1] }
const hiddenForm = { opacity: 0, clipPath: 'inset(0% 0% 100% 0%)' }
const visibleForm = { opacity: 1, clipPath: 'none' }

export function EntryMasthead({ catalog, phase }) {
  const centered = phase === 'brand'
  const docking = phase === 'brand-dock'

  return (
    <header className="px-4 py-4 sm:px-8 sm:py-5">
      <div className={centered
        ? 'fixed inset-0 z-20 flex items-center justify-center'
        : 'flex items-center justify-between gap-3'}
      >
        <motion.div
          layout={centered || docking ? 'position' : false}
          className="flex min-w-0 items-center gap-3"
          initial={centered ? { opacity: 0, scale: 1.38 } : false}
          animate={{ opacity: 1, scale: centered ? 1.38 : 1 }}
          transition={{ opacity: { duration: 0.65 }, scale: move, layout: move }}
        >
          <img src={cloudMark} alt="" className="h-9 w-11 shrink-0 sm:h-11 sm:w-[3.25rem]" />
          <div>
            <h1 className="font-brand text-2xl font-bold leading-none tracking-tight sm:text-3xl">EarlyGo</h1>
            <p className="mt-1 text-xs text-muted">提前出行规划智能助手</p>
          </div>
        </motion.div>
        {catalog && !centered && (
          <motion.p
            initial={phase === 'ready' ? false : { opacity: 0 }}
            animate={{ opacity: docking ? 0 : 1 }}
            transition={{ duration: 0.3 }}
            className="shrink-0 rounded-full border border-white/20 bg-canvas/60 px-2.5 py-1 text-xs text-muted"
          >
            {catalog.data_mode === 'cache' ? '录制回放' : '实时数据'}
          </motion.p>
        )}
      </div>
    </header>
  )
}

export function EntrySlogan({ phase }) {
  const centered = phase === 'slogan'
  const visible = phase !== 'brand' && phase !== 'brand-dock'

  return (
    <div className={centered
      ? 'fixed inset-0 z-10 grid place-items-center px-4'
      : 'mb-5 sm:mb-7'}
    >
      <motion.h2
        layout={centered || phase === 'slogan-dock' ? 'position' : false}
        initial={false}
        animate={{ opacity: visible ? 1 : 0, scale: centered ? 1.02 : 1 }}
        transition={{ opacity: { duration: phase === 'ready' ? 0 : 0.65 }, scale: move, layout: move }}
        aria-hidden={!visible}
        className="mx-auto w-fit max-w-full text-center text-[clamp(1.65rem,5vw,3.25rem)] font-bold leading-tight text-cloud"
      >
        每时每刻，准时到达
      </motion.h2>
    </div>
  )
}

export function FormReveal({ phase, children }) {
  const revealing = phase === 'form'
  const ready = phase === 'ready'
  const frames = {
    opacity: [0, 1, 1],
    clipPath: [hiddenForm.clipPath, 'inset(0% 0% 77% 0%)', 'inset(0% 0% 0% 0%)'],
  }
  const appearance = ready ? visibleForm : hiddenForm

  return (
    <motion.div
      initial={false}
      animate={revealing ? frames : appearance}
      transition={revealing ? { duration: 1.05, times: [0, 0.23, 1], ease: 'easeInOut' } : { duration: 0 }}
      inert={!ready}
    >
      {children}
    </motion.div>
  )
}

export function TripScreen({ children, className, reducedMotion }) {
  const present = useIsPresent()

  return (
    <motion.main
      className={className}
      initial={reducedMotion ? false : { opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      exit={reducedMotion ? { opacity: 1 } : { opacity: 0, y: -6 }}
      transition={{ duration: reducedMotion ? 0 : 0.23, ease: 'easeOut' }}
      inert={!present}
    >
      {children}
    </motion.main>
  )
}
