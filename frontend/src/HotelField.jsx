import { useEffect, useId, useState } from 'react'
import { motion, useIsPresent } from 'framer-motion'
import { api } from './api.js'

export default function HotelField({ value, city, disabled, reducedMotion, onChange, onSelect }) {
  const inputId = useId()
  const listId = inputId + '-suggestions'
  const present = useIsPresent()
  const [open, setOpen] = useState(false)
  const [composing, setComposing] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1)
  const [lookup, setLookup] = useState(null)
  const query = value.trim()
  const searching = present && open && !disabled && !composing && query.length >= 2
  const visibleLookup = searching && lookup?.query === query && lookup.city === city ? lookup : null
  const options = visibleLookup?.options ?? []

  useEffect(() => {
    if (!searching) return
    const controller = new AbortController()
    const timer = window.setTimeout(async () => {
      try {
        const { data } = await api.get('/places/suggest', {
          params: { q: query, city, kind: 'hotel' },
          signal: controller.signal,
          timeout: 5000,
        })
        if (!controller.signal.aborted) setLookup({ query, city, options: data })
      } catch {
        if (!controller.signal.aborted) setLookup({ query, city, options: [], failed: true })
      }
    }, 300)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [searching, query, city])

  function closeList() {
    setOpen(false)
    setActiveIndex(-1)
  }

  function choose(option) {
    onSelect(option)
    closeList()
  }

  function handleKeyDown(event) {
    if (event.nativeEvent.isComposing || composing) return
    if (event.key === 'Escape') {
      closeList()
      return
    }
    if (!options.length) return
    if (event.key === 'Enter' && options[activeIndex]) {
      event.preventDefault()
      choose(options[activeIndex])
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      const next = event.key === 'ArrowDown'
        ? (activeIndex + 1) % options.length
        : (Math.max(activeIndex, 0) + options.length - 1) % options.length
      setActiveIndex(next)
      document.getElementById(listId + '-' + next)?.scrollIntoView({ block: 'nearest' })
    }
  }

  return (
    <motion.div
      initial={reducedMotion ? false : { height: 0, opacity: 0 }}
      animate={{ height: 'auto', opacity: 1 }}
      exit={{ height: 0, opacity: 0 }}
      transition={{ duration: reducedMotion ? 0 : 0.24, ease: 'easeInOut' }}
      className="overflow-hidden"
      inert={!present}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) closeList()
      }}
    >
      <div className="grid gap-1.5 px-1 pb-1 pt-2">
        <label htmlFor={inputId} className="text-sm font-semibold">酒店名称（选填）</label>
        <input
          id={inputId}
          className="cloud-input"
          name="hotelName"
          placeholder="留空由 EarlyGo 推荐"
          autoComplete="off"
          maxLength={80}
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={options.length > 0}
          aria-controls={options.length ? listId : undefined}
          aria-activedescendant={options[activeIndex] ? listId + '-' + activeIndex : undefined}
          value={value}
          onChange={(event) => {
            setOpen(true)
            setActiveIndex(-1)
            onChange(event)
          }}
          onFocus={() => setOpen(true)}
          onKeyDown={handleKeyDown}
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={() => setComposing(false)}
        />
        {options.length > 0 && (
          <ul id={listId} role="listbox" aria-label="酒店建议" className="hotel-suggestions">
            {options.map((option, index) => {
              const address = [option.district || option.city, option.address].filter(Boolean).join(' · ')
              return (
                <li
                  key={option.id}
                  id={listId + '-' + index}
                  role="option"
                  aria-selected={activeIndex === index}
                  tabIndex={-1}
                  className="flex min-h-11 cursor-pointer flex-col justify-center break-words px-3 py-2 text-sm aria-selected:bg-white/[.15]"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => choose(option)}
                >
                  <span className="font-semibold">{option.name}</span>
                  {address && <span className="mt-0.5 text-xs text-muted">{address}</span>}
                </li>
              )
            })}
          </ul>
        )}
        {visibleLookup?.failed && (
          <p role="status" className="text-xs text-muted">酒店联想暂不可用，可直接填写名称。</p>
        )}
      </div>
    </motion.div>
  )
}
