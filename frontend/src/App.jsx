import { useEffect, useRef, useState } from 'react'
import { AnimatePresence } from 'framer-motion'
import { api } from './api.js'
import { EntryMasthead, EntrySlogan, FormReveal, TripScreen } from './EntryMotion.jsx'
import PlanResults, { PlanFeedback } from './PlanResults.jsx'
import TripForm from './TripForm.jsx'
import { useEntryMotion } from './useEntryMotion.js'
import cloudMark from './assets/earlygo-mark.svg'
import stationDesktop from './assets/rail-dawn.jpg'
import stationMobile from './assets/rail-dawn-mobile.jpg'

const blankForm = {
  origin: '',
  destination: '',
  arrivalDate: '',
  arrivalTime: '',
  visitHotel: false,
  hotelName: '',
  preferredMode: '',
  allowedModes: [],
  highSpeedOnly: false,
  allowFallback: true,
  originCity: '',
  destinationCity: '',
  departureHub: null,
  arrivalHub: null,
}

const replayRouteFields = ['origin', 'destination', 'arrivalDate', 'arrivalTime']
const choiceFieldForInput = {
  originCity: 'origin',
  destinationCity: 'destination',
  departureHub: 'departure_hub',
  arrivalHub: 'arrival_hub',
}

function fieldsFromExample(example) {
  return {
    origin: example.origin.text,
    destination: example.destination.text,
    originMatch: example.origin,
    destinationMatch: example.destination,
    arrivalDate: example.arrival_date,
    arrivalTime: example.arrival_clock,
    visitHotel: Boolean(example.hotel),
    hotelName: example.hotel?.hotel?.text ?? '',
    preferredMode: example.transport?.preferred_modes?.[0] ?? '',
    allowedModes: example.transport?.allowed_modes ?? [],
    highSpeedOnly: example.transport?.high_speed_only ?? false,
    allowFallback: example.transport?.allow_fallback ?? true,
    originCity: '',
    destinationCity: '',
    departureHub: example.departure_hub ?? null,
    arrivalHub: example.arrival_hub ?? null,
  }
}

function placeCity(manual, match) {
  return manual.trim() || match?.city || undefined
}

function hubHint(hint) {
  const text = hint?.text.trim()
  return text ? { ...hint, text } : undefined
}

function hasPlan(result) {
  return result?.variants.some((variant) => variant.nodes.length > 0)
}

export default function App() {
  const [form, setForm] = useState(blankForm)
  const [catalog, setCatalog] = useState(null)
  const [mode, setMode] = useState('live')
  const [result, setResult] = useState(null)
  const [savedResult, setSavedResult] = useState(null)
  const [selectedItinerary, setSelectedItinerary] = useState('')
  const [placeChoices, setPlaceChoices] = useState([])
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const activeRequest = useRef(null)
  const { phase, advance, reducedMotion } = useEntryMotion()

  useEffect(() => {
    const controller = new AbortController()
    api.get('/health', { signal: controller.signal, timeout: 5000 })
      .then(({ data }) => setMode(data.data_mode === 'cache' ? 'cache' : 'live'))
      .catch(() => {
        if (!controller.signal.aborted) setMode('live')
      })
    api.get('/examples', { signal: controller.signal, timeout: 5000 })
      .then(({ data }) => setCatalog(data))
      .catch(() => {
        // Custom trips are available even if the example catalog is unreachable.
      })
    return () => {
      controller.abort()
      const request = activeRequest.current
      activeRequest.current = null
      request?.abort()
    }
  }, [])

  const examples = mode === 'cache' ? catalog?.requests ?? {} : {}
  const normalizedFields = {
    ...form,
    origin: form.origin.trim(),
    destination: form.destination.trim(),
    hotelName: form.visitHotel ? form.hotelName.trim() : '',
  }
  const [exampleId, replay] = Object.entries(examples).find(([, example]) => {
    const fields = fieldsFromExample(example)
    return replayRouteFields.every((key) => fields[key] === normalizedFields[key])
  }) ?? []
  const originCity = placeCity(form.originCity, form.originMatch)
  const destinationCity = placeCity(form.destinationCity, form.destinationMatch)
  const showResults = hasPlan(result)

  function clearFeedback() {
    setError('')
    setResult(null)
  }

  function clearPlaceChoice(field) {
    setPlaceChoices((current) => current.some((choice) => choice.field === field)
      ? current.filter((choice) => choice.field !== field)
      : current)
  }

  function selectPlaceChoice(field, selectedId) {
    setPlaceChoices((current) => current.map((choice) => choice.field === field
      ? { ...choice, selectedId }
      : choice))
    setError('')
  }

  function changeField(event) {
    const { name, value, checked, type } = event.target
    if (choiceFieldForInput[name]) clearPlaceChoice(choiceFieldForInput[name])
    setForm((current) => {
      const next = { ...current, [name]: type === 'checkbox' ? checked : value }
      if (name === 'hotelName') next.hotelMatch = null
      if (name === 'departureHub' || name === 'arrivalHub') next[name] = { text: value }
      if (name === 'allowedModes') {
        next.allowedModes = checked
          ? [...current.allowedModes, value]
          : current.allowedModes.filter((mode) => mode !== value)
      }
      return next
    })
    clearFeedback()
  }

  function selectHotel(option) {
    setForm((current) => ({
      ...current,
      hotelName: option.name,
      hotelMatch: { text: option.name, match_id: option.id, city: option.city },
    }))
    clearFeedback()
  }

  function editPlace(side) {
    clearPlaceChoice(side)
    const match = side + 'Match'
    setForm((current) => current[match] ? { ...current, [match]: null } : current)
    clearFeedback()
  }

  function commitPlace(side, hint) {
    clearPlaceChoice(side)
    const match = hint.coordinates || 'match_id' in hint ? hint : null
    setForm((current) => ({ ...current, [side]: hint.text, [side + 'Match']: match }))
    clearFeedback()
  }

  function loadExample(id) {
    if (!id) return
    setForm(fieldsFromExample(examples[id]))
    setPlaceChoices([])
    setSavedResult(null)
    setSelectedItinerary('')
    clearFeedback()
  }

  async function submit(event) {
    event.preventDefault()
    if (activeRequest.current) return
    const { arrivalDate, arrivalTime, visitHotel, hotelName } = normalizedFields
    const inputs = new FormData(event.currentTarget)
    const origin = String(inputs.get('origin') ?? form.origin).trim()
    const destination = String(inputs.get('destination') ?? form.destination).trim()
    if (!origin || !destination) {
      setError('请填写起点和目的地。')
      return
    }

    const recordedRoute = origin === normalizedFields.origin && destination === normalizedFields.destination ? replay : undefined
    const route = recordedRoute ?? {
      arrival_date: arrivalDate,
      arrival_clock: arrivalTime,
    }
    const originMatch = form.originMatch?.text === origin ? form.originMatch : null
    const destinationMatch = form.destinationMatch?.text === destination ? form.destinationMatch : null
    const recordedHotel = recordedRoute?.hotel?.hotel
    const hotelHint = form.hotelMatch ?? (recordedHotel?.text === hotelName ? recordedHotel : { text: hotelName })
    const draft = {
      ...route,
      origin: { ...(originMatch ?? { text: origin }), city: placeCity(form.originCity, originMatch) },
      destination: { ...(destinationMatch ?? { text: destination }), city: placeCity(form.destinationCity, destinationMatch) },
      departure_hub: hubHint(form.departureHub),
      arrival_hub: hubHint(form.arrivalHub),
      transport: {
        preferred_modes: form.preferredMode ? [form.preferredMode] : [],
        allowed_modes: form.allowedModes,
        high_speed_only: form.highSpeedOnly,
        allow_fallback: form.allowFallback,
      },
      hotel: visitHotel ? { purpose: 'drop_bags', hotel: hotelName ? hotelHint : null } : null,
    }

    const confirmed = {}
    for (const choice of placeChoices) {
      const hint = draft[choice.field]
      if (!hint || hint.text !== choice.query || (hint.city ?? null) !== (choice.city ?? null)) continue
      const candidate = choice.candidates.find((place) => place.id === choice.selectedId)
      if (!candidate) {
        setError('请先确认匹配到的地点。')
        return
      }
      confirmed[choice.field] = { text: hint.text, match_id: candidate.id, city: candidate.city }
      draft[choice.field] = { ...confirmed[choice.field], city: hint.city || candidate.city }
    }

    const controller = new AbortController()
    activeRequest.current = controller
    setForm((current) => ({
      ...current,
      origin,
      destination,
      originMatch: confirmed.origin ?? originMatch,
      destinationMatch: confirmed.destination ?? destinationMatch,
      departureHub: confirmed.departure_hub ?? current.departureHub,
      arrivalHub: confirmed.arrival_hub ?? current.arrivalHub,
    }))
    setPlaceChoices([])
    setPending(true)
    clearFeedback()
    try {
      const { data } = await api.post('/plan', draft, { signal: controller.signal })
      if (activeRequest.current !== controller) return
      const choices = data.place_choices?.filter((choice) => choice.candidates.length)
      if (data.status === 'needs_input' && choices?.length) setPlaceChoices(choices)
      if (hasPlan(data)) {
        setSavedResult(data)
        setSelectedItinerary('')
      }
      setResult(data)
    } catch {
      if (activeRequest.current === controller) setError('请求失败，请重试')
    } finally {
      if (activeRequest.current === controller) {
        activeRequest.current = null
        setPending(false)
      }
    }
  }

  function cancelPlan() {
    const request = activeRequest.current
    if (!request) return
    activeRequest.current = null
    request.abort()
    setPending(false)
  }

  return (
    <div className="relative isolate flex min-h-svh flex-col">
      <picture className="station-scene pointer-events-none fixed inset-0 -z-10" aria-hidden="true">
        <source media="(max-width: 767px)" srcSet={stationMobile} />
        <img src={stationDesktop} alt="" fetchPriority="high" className="h-full w-full object-cover object-[55%_53%]" />
      </picture>
      <EntryMasthead catalog={catalog && { ...catalog, data_mode: mode }} phase={phase} />

      <AnimatePresence initial={false} mode="wait" onExitComplete={() => window.scrollTo(0, 0)}>
        {showResults ? (
          <TripScreen
            key="results"
            className="mx-auto w-full max-w-6xl px-4 pb-10 pt-2 sm:px-8 sm:pt-6"
            reducedMotion={reducedMotion}
          >
            <PlanResults
              result={result}
              selectedItinerary={selectedItinerary}
              onSelectItinerary={setSelectedItinerary}
              onBack={() => setResult(null)}
            />
          </TripScreen>
        ) : (
          <TripScreen
            key="form"
            className="plan-input-screen mx-auto flex w-full max-w-[692px] flex-1 flex-col justify-center px-4 pb-8 pt-3 sm:pb-16"
            reducedMotion={reducedMotion}
          >
            <EntrySlogan phase={phase} />
            <FormReveal phase={phase}>
              <TripForm
                fields={form}
                onChange={changeField}
                onEditPlace={editPlace}
                onCommitPlace={commitPlace}
                onSubmit={submit}
                onCancel={cancelPlan}
                onSelectHotel={selectHotel}
                placeChoices={placeChoices}
                onSelectPlaceChoice={selectPlaceChoice}
                originCity={originCity}
                destinationCity={destinationCity}
                hotelCity={destinationCity ?? replay?.destination.city}
                pending={pending}
                error={error}
                mode={mode}
                examples={examples}
                selectedExample={exampleId ?? ''}
                onLoadExample={loadExample}
                reducedMotion={reducedMotion}
              />
              {result && <PlanFeedback result={result} />}
              {savedResult && !pending && (
                <div className="plan-fixed-action mt-3 flex justify-center">
                  <button
                    type="button"
                    className="cloud-action cloud-cancel min-h-14 px-5"
                    onClick={() => setResult(savedResult)}
                  >
                    返回查看出行方案
                  </button>
                </div>
              )}
              <footer className="mt-7 flex items-end justify-center gap-1 text-muted sm:hidden">
                <img src={cloudMark} alt="" className="h-12 w-14" />
                <span lang="en" className="font-brand text-sm font-bold">Created By Meokoe</span>
              </footer>
            </FormReveal>
          </TripScreen>
        )}
      </AnimatePresence>

      {phase !== 'ready' && (
        <button
          type="button"
          className="intro-cover fixed inset-0 z-30 touch-manipulation bg-transparent focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-5px] focus-visible:outline-focus"
          data-phase={phase}
          aria-label="继续入场动画"
          aria-disabled={!advance}
          onClick={advance}
        />
      )}
    </div>
  )
}
