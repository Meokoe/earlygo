import { useId, useRef, useState } from 'react'
import { AnimatePresence, motion, useIsPresent } from 'framer-motion'
import AdvancedTripOptions from './AdvancedTripOptions.jsx'
import HotelField from './HotelField.jsx'
import MapPickerDialog from './MapPickerDialog.jsx'
import PlacePicker from './PlacePicker.jsx'
import { transportModes } from './transportModes.js'

const placeChoiceLabels = {
  origin: '起点',
  destination: '目的地',
  departure_hub: '出发枢纽',
  arrival_hub: '到达枢纽',
}

function PlaceChoice({ choice, onSelect }) {
  const inputId = useId()
  const descriptions = choice.candidates.map((place) => (
    [...new Set([place.name, place.city, place.district, place.address].filter(Boolean))].join(' · ')
  ))
  return (
    <div className="grid min-w-0 gap-1.5 text-sm font-semibold">
      <label htmlFor={inputId}>确认{placeChoiceLabels[choice.field]}</label>
      <select
        id={inputId}
        className="cloud-input"
        value={choice.selectedId ?? ''}
        onChange={(event) => onSelect(choice.field, event.target.value)}
      >
        <option value="" disabled>选择一个匹配地点</option>
        {choice.candidates.map((place, index) => (
          <option key={place.id} value={place.id}>
            {descriptions[index]}
            {descriptions.indexOf(descriptions[index]) !== descriptions.lastIndexOf(descriptions[index])
              && place.coordinates && ' · ' + place.coordinates}
          </option>
        ))}
      </select>
    </div>
  )
}

function PlanningCancel({ onCancel, reducedMotion }) {
  const button = useRef(null)
  const present = useIsPresent()
  const offset = { opacity: 0, y: -8, scale: 0.97 }

  return (
    <motion.div
      initial={reducedMotion ? false : offset}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      exit={offset}
      transition={{ duration: reducedMotion ? 0 : 0.23, ease: 'easeOut' }}
      className="plan-fixed-action mt-3 flex justify-center"
      onAnimationComplete={() => {
        if (present) button.current?.scrollIntoView({ block: 'nearest', behavior: reducedMotion ? 'auto' : 'smooth' })
      }}
    >
      <button
        ref={button}
        type="button"
        className="cloud-action cloud-cancel min-h-14 w-56 max-w-full"
        disabled={!present}
        onClick={onCancel}
      >
        还没想好，取消规划
      </button>
    </motion.div>
  )
}

export default function TripForm({
  fields, onChange, onEditPlace, onCommitPlace, onSubmit, onCancel, onSelectHotel,
  placeChoices, onSelectPlaceChoice,
  originCity, destinationCity, hotelCity,
  pending, error, mode, examples, selectedExample, onLoadExample, reducedMotion,
}) {
  const recordedTrips = Object.entries(examples)
  const submitButton = useRef(null)
  const [mapTarget, setMapTarget] = useState(null)

  function submit(event) {
    if (mapTarget) setMapTarget(null)
    onSubmit(event)
  }

  return (
    <>
      <form onSubmit={submit} className="cloud-panel px-5 py-6 sm:px-9 sm:py-8" aria-busy={pending}>
        <fieldset disabled={pending} className="grid min-w-0 gap-4 disabled:opacity-70">
          <div className="route-fields">
            <PlacePicker
              side="origin"
              label="从哪里出发"
              placeholder="地标、地址或上车点"
              value={fields.originMatch ?? { text: fields.origin }}
              city={originCity}
              mode={mode}
              disabled={pending}
              onEdit={onEditPlace}
              onCommit={onCommitPlace}
              onOpenMap={setMapTarget}
            />
            <PlacePicker
              side="destination"
              label="要去哪里"
              placeholder="地标、地址或入口"
              value={fields.destinationMatch ?? { text: fields.destination }}
              city={destinationCity}
              mode={mode}
              disabled={pending}
              onEdit={onEditPlace}
              onCommit={onCommitPlace}
              onOpenMap={setMapTarget}
            />
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <label className="grid min-w-0 gap-1.5 text-sm font-semibold">
              到达日期
              <input
                className="cloud-input"
                name="arrivalDate"
                type="date"
                required
                value={fields.arrivalDate}
                onChange={onChange}
              />
            </label>
            <label className="grid min-w-0 gap-1.5 text-sm font-semibold">
              你希望几点到达（北京时间）
              <input
                className="cloud-input"
                name="arrivalTime"
                type="time"
                required
                value={fields.arrivalTime}
                onChange={onChange}
              />
            </label>
          </div>

          <div>
            <div className="grid gap-3 sm:grid-cols-2 sm:items-end">
              <label className="grid min-w-0 gap-1.5 text-sm font-semibold">
                交通偏好
                <select className="cloud-input" name="preferredMode" value={fields.preferredMode} onChange={onChange}>
                  <option value="">自动</option>
                  {Object.entries(transportModes).map(([id, label]) => (
                    <option key={id} value={id}>{label}优先</option>
                  ))}
                </select>
              </label>
              <label className="flex min-h-11 cursor-pointer items-center gap-3 text-sm font-semibold">
                <input
                  className="size-5 shrink-0 accent-focus"
                  name="visitHotel"
                  type="checkbox"
                  checked={fields.visitHotel}
                  onChange={onChange}
                />
                先去酒店放行李吗
              </label>
            </div>
            <AnimatePresence initial={false}>
              {fields.visitHotel && (
                <HotelField
                  key="hotel"
                  value={fields.hotelName}
                  city={hotelCity}
                  disabled={pending}
                  reducedMotion={reducedMotion}
                  onChange={onChange}
                  onSelect={onSelectHotel}
                />
              )}
            </AnimatePresence>
          </div>

          <AdvancedTripOptions fields={fields} onChange={onChange} disabled={pending} />

          {placeChoices.length > 0 && (
            <section aria-labelledby="place-choice-heading" className="grid min-w-0 gap-3">
              <h3 id="place-choice-heading" className="text-sm font-semibold text-ink">请选择本次行程的匹配地点</h3>
              {placeChoices.map((choice) => <PlaceChoice key={choice.field} choice={choice} onSelect={onSelectPlaceChoice} />)}
            </section>
          )}

          {recordedTrips.length > 0 && (
            <label className="grid min-w-0 gap-1.5 border-t border-white/[.15] pt-3 text-sm text-muted sm:grid-cols-[auto_minmax(0,1fr)] sm:items-center sm:gap-3">
              载入回放样例
              <select
                className="cloud-input"
                value={selectedExample}
                onChange={(event) => onLoadExample(event.target.value)}
              >
                <option value="" disabled>选择录制行程</option>
                {recordedTrips.map(([id, example]) => (
                  <option key={id} value={id}>{id} · {example.origin.text} → {example.destination.text}</option>
                ))}
              </select>
            </label>
          )}
        </fieldset>

        <button ref={submitButton} className="cloud-action mt-5 w-full" type="submit" disabled={pending}>
          {pending && (
            <span aria-hidden="true" className="size-4 rounded-full border-2 border-black/20 border-t-canvas motion-safe:animate-spin" />
          )}
          <span role="status">{pending ? '正在规划行程…' : '查看出行方案'}</span>
        </button>
        {error && <p role="alert" className="mt-3 text-sm text-red-200">{error}</p>}
      </form>
      {mapTarget && !pending && (
        <MapPickerDialog target={mapTarget} onClose={() => setMapTarget(null)} />
      )}
      <AnimatePresence initial={false}>
        {pending && (
          <PlanningCancel
            key="cancel"
            onCancel={() => {
              onCancel()
              window.requestAnimationFrame(() => submitButton.current?.focus({ preventScroll: true }))
            }}
            reducedMotion={reducedMotion}
          />
        )}
      </AnimatePresence>
    </>
  )
}
